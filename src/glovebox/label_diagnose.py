"""`glovebox label diagnose`: why a label matches no stored item (GLB-2.07).

After a write, `label suggest` reported earlier labels as 170 identities, 182 items and 146
identities with no item (GLB-2.06). Whether those 146 are absences to expect or labels under a
spelling the gate never stores is a question about the gate's own database, so this command asks
it, on the gate host, read-only, and prints counts only: no identity, label, name, digest or
message content, in the output, in a log or in an error.

A label reaches an item through `items.contact_digest`, the keyed digest of the sender's
canonical identity. For each labeled identity the command checks whether an item sits under its
digest. For one with none it gives the first reason that holds, in this order:

- the label row cannot match: its digest is not the key's digest of its identity;
- the same sender is stored under another spelling of the key (the canonical spelling, or, for a
  phone number and a WhatsApp ID, the other forms of the same number). If that spelling is itself
  a label with items, the contact is served and the absence is an alternate key (expected); if it
  is not labeled, the label sits under the wrong key (an evidenced mismatch);
- the identity is not in the spelling the gate canonicalises to, so no item is ever stored under
  it (`not_canonical`, evidenced by the identity alone);
- the gate holds no account of a kind that could deliver this kind of identity (expected), or
  holds one that has stored no item at all (undetermined);
- the rest: absence alone, which is never read as a mismatch.

Whether an absence is "no message received in the window" or "mail sent only" is in no table of
the gate (it keeps the sender's digest of a received message, and of a sent one only the thread
and the minute), so both stay in the undetermined rows and are never counted as expected.
"""

import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Final, NamedTuple, TextIO

from glovebox.access import AccessError
from glovebox.labels import NO_DIGEST, contact_digest, sender_identity
from glovebox.sources import IMAP_MAIL_KINDS

BUSY_TIMEOUT_SECONDS = 5
UNREADABLE = "the gate database cannot be read: GLOVEBOX_DB must name the service's file"
NO_KEY = "the database holds labels but no digest key; is GLOVEBOX_DB the service's file?"
NO_LABELS = "the database holds no labeled identity; is GLOVEBOX_DB the service's database file?"
# What the one read may touch: the identity and digest of a label (never its text), the digest and
# the source kind of an item, the source kind of an account, and the gate's digest key.
READABLE: Final = frozenset(
    {
        ("contact_labels", "identity"),
        ("contact_labels", "digest"),
        ("items", "contact_digest"),
        ("items", "source_kind"),
        ("accounts", "source_kind"),
        ("meta", "key"),
        ("meta", "value"),
    }
)
LABELS = "select identity, digest from contact_labels"
ITEMS_BY_DIGEST = "select contact_digest, count(contact_digest) from items group by contact_digest"
ITEMS_BY_KIND = "select source_kind, count(source_kind) from items group by source_kind"
ACCOUNTS_BY_KIND = "select source_kind, count(source_kind) from accounts group by source_kind"
KEY = "select value from meta where key = 'handle_key'"

PHONE: Final = "phone"
MAIL: Final = "mail"
WHATSAPP_JID: Final = "whatsapp_jid"
WHATSAPP_LID: Final = "whatsapp_lid"
SIGNAL_SERVICE_ID: Final = "signal_service_id"
OTHER: Final = "other"
KINDS: Final = (PHONE, MAIL, WHATSAPP_JID, WHATSAPP_LID, SIGNAL_SERVICE_ID, OTHER)
JID_DOMAIN: Final = "@s.whatsapp.net"
WHATSAPP_JID_FORM = re.compile(r"[0-9]+(?::[0-9]+)?@s\.whatsapp\.net")
WHATSAPP_LID_FORM = re.compile(r"[0-9]+(?::[0-9]+)?@lid")
SERVICE_ID_FORM = re.compile(r"(?:pni:)?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
PHONE_FORM = re.compile(r"\+?[0-9]+")

# The source kinds whose items can carry an identity of each kind as the sender: a number is an
# iMessage handle or a Signal number, a mail address a mailbox's sender or an iMessage handle, a
# WhatsApp ID or LID the sender of a WhatsApp message, a service ID Signal's sender where the
# number is hidden. The messenger fixture accepts any key. An identity of no known kind has none.
SOURCES: Final[Mapping[str, tuple[str, ...]]] = {
    PHONE: ("imessage", "signal", "fixture_messenger"),
    MAIL: ("fixture_mail", *IMAP_MAIL_KINDS, "o365_mail", "imessage", "fixture_messenger"),
    WHATSAPP_JID: ("whatsapp", "fixture_messenger"),
    WHATSAPP_LID: ("whatsapp", "fixture_messenger"),
    SIGNAL_SERVICE_ID: ("signal", "fixture_messenger"),
    OTHER: (),
}
# The kinds whose other spellings of the same key can be derived from the identity alone.
NUMBER_KINDS: Final = (PHONE, WHATSAPP_JID)


class Category(NamedTuple):
    """A reason an identity has no item, and how far the database vouches for it."""

    name: str
    standing: str


EXPECTED: Final = "expected"
EVIDENCED: Final = "evidenced"
UNDETERMINED: Final = "undetermined"
CATEGORIES: Final = (
    Category("no_account_for_source", EXPECTED),
    Category("alternate_key_labeled", EXPECTED),
    Category("mismatch_number_form", EVIDENCED),
    Category("mismatch_canonical_spelling", EVIDENCED),
    Category("not_canonical", EVIDENCED),
    Category("digest_not_the_identitys", EVIDENCED),
    Category("source_holds_no_items", UNDETERMINED),
    Category("absent_no_mismatch_found", UNDETERMINED),
    Category("absent_not_testable", UNDETERMINED),
)
NOT_DETERMINABLE: Final = (
    "not determinable here: when each label was written (no creation time is stored), so the "
    "earlier cohort cannot be told from labels added since",
    "not determinable here: whether an absence is no message received in the 30-day window or "
    "mail sent only (the gate keeps no recipient of a sent message)",
    "not determinable here: a WhatsApp LID or a Signal service ID against a number (the LID map "
    "and Signal's store are read by `label suggest`, not by the gate)",
)


@dataclass(frozen=True)
class Snapshot:
    """What one read of the gate's database holds, with nothing that names an item or a sender."""

    key: bytes | None
    labels: Mapping[str, str]  # identity -> stored digest
    items_by_digest: Mapping[str, int]
    items_by_kind: Mapping[str, int]
    accounts_by_kind: Mapping[str, int]

    @property
    def stored(self) -> int:
        return sum(self.items_by_digest.values())

    @property
    def no_sender(self) -> int:
        """The items whose sender has no spelling: no label matches them."""
        return self.items_by_digest.get(NO_DIGEST, 0)

    @property
    def under_labels(self) -> int:
        """The items under a label's digest; the digests are unique, so each item is once."""
        return sum(self.items_by_digest.get(digest, 0) for digest in self.labels.values())

    @property
    def under_no_label(self) -> int:
        """The items with a sender spelled, under a digest no label has."""
        labeled = set(self.labels.values())
        return sum(
            count
            for digest, count in self.items_by_digest.items()
            if digest != NO_DIGEST and digest not in labeled
        )


@dataclass(frozen=True)
class Diagnosis:
    """The counts, each identity in one kind and, if it has no item, in one reason."""

    snapshot: Snapshot
    with_item: Counter[str]  # identities by kind
    without_item: Counter[tuple[str, str]]  # identities by (reason, kind)
    items: Counter[str]  # stored items under the labels, by the kind of the label
    sources: Counter[tuple[str, tuple[str, ...]]]  # (kind, the possible sources the gate holds)


def read_snapshot(gate_db: Path) -> Snapshot:
    """The labels, item counts and accounts in one transaction, so a refresh of the gate cannot
    fall between two of them. The error is fixed text: the file's own may quote what it holds."""
    try:
        with closing(
            sqlite3.connect(
                f"{gate_db.absolute().as_uri()}?mode=ro",
                uri=True,
                timeout=BUSY_TIMEOUT_SECONDS,
                isolation_level=None,
            )
        ) as database:
            database.execute("pragma query_only = on")
            database.set_authorizer(authorize)
            database.execute("begin")
            labels = {str(row[0]): str(row[1]) for row in database.execute(LABELS)}
            by_digest = _counts(database, ITEMS_BY_DIGEST)
            by_kind = _counts(database, ITEMS_BY_KIND)
            accounts = _counts(database, ACCOUNTS_BY_KIND)
            stored_key = database.execute(KEY).fetchone() if labels else None
            database.execute("end")
    except sqlite3.Error:
        raise AccessError(UNREADABLE) from None
    return Snapshot(_key_of(stored_key, bool(labels)), labels, by_digest, by_kind, accounts)


def _key_of(row: tuple[str] | None, needed: bool) -> bytes | None:
    """The digest key of the row read, which a database with labels must have."""
    if row is None:
        if needed:
            raise AccessError(NO_KEY)
        return None
    try:
        return bytes.fromhex(row[0])
    except ValueError:
        raise AccessError(NO_KEY) from None


def authorize(action: int, first: str | None, second: str | None, *_: str | None) -> int:
    """Read the columns of `READABLE` and count them, and nothing else."""
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and second == "count":
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and (first, second) in READABLE:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _counts(database: sqlite3.Connection, statement: str) -> dict[str, int]:
    return {str(name): int(count) for name, count in database.execute(statement)}


def diagnose(snapshot: Snapshot) -> Diagnosis:
    """Put every labeled identity in one kind and, if no item sits under its digest, in one
    reason. An item has one digest and a digest belongs to one label (`contact_labels.digest` is
    unique), so no item is counted twice."""
    with_item: Counter[str] = Counter()
    without_item: Counter[tuple[str, str]] = Counter()
    items: Counter[str] = Counter()
    sources: Counter[tuple[str, tuple[str, ...]]] = Counter()
    held = frozenset(snapshot.accounts_by_kind)
    for identity, digest in snapshot.labels.items():
        kind = kind_of(identity)
        count = snapshot.items_by_digest.get(digest, 0)
        items[kind] += count
        if count:
            with_item[kind] += 1
            continue
        reason = _reason(snapshot, identity, digest, kind)
        without_item[reason, kind] += 1
        sources[kind, tuple(source for source in SOURCES[kind] if source in held)] += 1
    return Diagnosis(snapshot, with_item, without_item, items, sources)


def kind_of(identity: str) -> str:
    """The kind of a labeled identity, read from its canonical spelling when it has one."""
    spelled = sender_identity(identity) or identity
    if WHATSAPP_JID_FORM.fullmatch(spelled):
        return WHATSAPP_JID
    if WHATSAPP_LID_FORM.fullmatch(spelled):
        return WHATSAPP_LID
    if PHONE_FORM.fullmatch(spelled):
        return PHONE
    if SERVICE_ID_FORM.fullmatch(spelled):
        return SIGNAL_SERVICE_ID
    return MAIL if _is_address(spelled) else OTHER


def _is_address(spelled: str) -> bool:
    local, at, domain = spelled.rpartition("@")
    return bool(local and at and domain) and not any(c.isspace() for c in spelled)


def _reason(snapshot: Snapshot, identity: str, digest: str, kind: str) -> str:
    """Why no item sits under `identity`, the first reason that holds."""
    key = snapshot.key
    if key is None or digest != contact_digest(key, identity):
        return "digest_not_the_identitys"
    served, evidence = False, None
    for rule, variant in _variants(identity, kind):
        if variant in snapshot.labels:
            served = served or bool(snapshot.items_by_digest.get(snapshot.labels[variant]))
        elif evidence is None and snapshot.items_by_digest.get(contact_digest(key, variant)):
            evidence = rule
    if served:
        return "alternate_key_labeled"
    if evidence is not None:
        return f"mismatch_{evidence}"
    if sender_identity(identity) != identity:
        return "not_canonical"
    sources = SOURCES[kind]
    if not sources:
        return "absent_not_testable"
    present = [source for source in sources if source in snapshot.accounts_by_kind]
    if not present:
        return "no_account_for_source"
    if not any(snapshot.items_by_kind.get(source) for source in present):
        return "source_holds_no_items"
    return "absent_no_mismatch_found" if kind in (*NUMBER_KINDS, MAIL) else "absent_not_testable"


def _variants(identity: str, kind: str) -> Iterable[tuple[str, str]]:
    """The other spellings of the key the gate could store this sender under, each with the rule
    that derives it: the canonical spelling of the identity, and the other forms of a number."""
    spelled = sender_identity(identity)
    if spelled is not None and spelled != identity:
        yield "canonical_spelling", spelled
    if kind not in NUMBER_KINDS or spelled is None:
        return
    number = spelled.lstrip("+").partition("@")[0].partition(":")[0]
    for variant in (f"+{number}", number, f"{number}{JID_DOMAIN}"):
        if variant not in (identity, spelled):
            yield "number_form", variant


@dataclass(frozen=True)
class Check:
    """One sum that must come out, and whether it did."""

    name: str
    holds: bool


def checks(diagnosis: Diagnosis) -> list[Check]:
    """The sums the report rests on, each reached by two routes."""
    snapshot = diagnosis.snapshot
    labeled = len(snapshot.labels)
    with_item = sum(diagnosis.with_item.values())
    without_item = sum(diagnosis.without_item.values())
    unmatched = sum(
        1 for digest in snapshot.labels.values() if not snapshot.items_by_digest.get(digest)
    )
    return [
        Check("identities: with an item + without = labeled", with_item + without_item == labeled),
        Check("identities: the reasons add up to those without an item", without_item == unmatched),
        Check(
            "identities: the kinds add up to labeled",
            sum(diagnosis.with_item[kind] for kind in KINDS)
            + sum(count for (_, kind), count in diagnosis.without_item.items() if kind in KINDS)
            == labeled,
        ),
        Check(
            "items: under a label + under no label + no sender = stored",
            snapshot.under_labels + snapshot.under_no_label + snapshot.no_sender == snapshot.stored,
        ),
        Check(
            "items: those under a label by kind add up to those under a label",
            sum(diagnosis.items.values()) == snapshot.under_labels,
        ),
        Check(
            "items: by source add up to stored",
            sum(snapshot.items_by_kind.values()) == snapshot.stored,
        ),
    ]


def render(diagnosis: Diagnosis, out: TextIO) -> bool:
    """The tables, tab-separated and counts only; whether every check came out."""
    snapshot = diagnosis.snapshot
    labeled = len(snapshot.labels)
    with_item = sum(diagnosis.with_item.values())
    absent: Counter[str] = Counter()
    for (_, kind), count in diagnosis.without_item.items():
        absent[kind] += count
    print("label diagnose: counts only, read-only; no identity, label, digest or text", file=out)
    print(f"cohort: all {labeled} labeled identities now in the database", file=out)
    print(file=out)
    _table(
        out,
        ("totals", "count"),
        [
            ("labeled identities", labeled),
            ("with a stored item", with_item),
            ("with no stored item", labeled - with_item),
            ("stored items", snapshot.stored),
            ("under a labeled identity", snapshot.under_labels),
            ("under no label", snapshot.under_no_label),
            ("with no spelled sender", snapshot.no_sender),
        ],
    )
    _table(
        out,
        ("kind", "identities", "with_item", "no_item", "items"),
        [
            (
                kind,
                diagnosis.with_item[kind] + absent[kind],
                diagnosis.with_item[kind],
                absent[kind],
                diagnosis.items[kind],
            )
            for kind in KINDS
        ],
    )
    _table(
        out,
        ("kind", "possible_sources", "gate_holds", "ambiguous", "no_item"),
        [
            (
                kind,
                "|".join(SOURCES[kind]) or "unknown",
                "|".join(held) or "none",
                "yes" if len(held) > 1 else "no",
                count,
            )
            for (kind, held), count in sorted(diagnosis.sources.items())
        ],
    )
    _table(
        out,
        ("standing", "reason", *KINDS, "total"),
        [_reason_row(diagnosis, category) for category in CATEGORIES],
    )
    _table(
        out,
        ("source", "accounts", "items"),
        [
            (
                source,
                snapshot.accounts_by_kind.get(source, 0),
                snapshot.items_by_kind.get(source, 0),
            )
            for source in sorted({*snapshot.accounts_by_kind, *snapshot.items_by_kind})
        ],
    )
    results = checks(diagnosis)
    _table(
        out,
        ("check", "result"),
        [(check.name, "ok" if check.holds else "FAILED") for check in results],
    )
    for line in NOT_DETERMINABLE:
        print(line, file=out)
    return all(check.holds for check in results)


def _reason_row(diagnosis: Diagnosis, category: Category) -> tuple[object, ...]:
    counts = [diagnosis.without_item[category.name, kind] for kind in KINDS]
    return (category.standing, category.name, *counts, sum(counts))


def _table(out: TextIO, header: tuple[str, ...], rows: Iterable[tuple[object, ...]]) -> None:
    """A header and its rows, tab-separated, then a blank line."""
    for row in (header, *rows):
        print("\t".join(map(str, row)), file=out)
    print(file=out)


def run(gate_db: Path, out: TextIO) -> int:
    """The command: the exit status, 1 if the database cannot be read, holds no label or a sum
    does not come out."""
    snapshot = read_snapshot(gate_db)
    if not snapshot.labels:
        raise AccessError(NO_LABELS)
    return 0 if render(diagnose(snapshot), out) else 1
