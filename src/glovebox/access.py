"""Accounts and agent tokens: what the operator sets up and what a token may reach.

Only the operator's local command line writes here (ADR 0004); the service reads it on
every request, so a revoked token or a removed account stops working at once.

A token value is shown once, when it is issued. The database keeps its SHA-256 digest,
which cannot be presented as a token. The values are 256-bit random strings, so a fast
hash is enough: there is nothing to guess and nothing to stretch.
"""

import hashlib
import os
import re
import secrets
import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from glovebox import db
from glovebox.db import MINT_ATTEMPTS, new_handle
from glovebox.formats import (
    LABEL_RULE,
    MAX_ACCOUNTS,
    MINUTE_FORMAT,
    from_minute,
    is_label,
    minute,
)
from glovebox.labels import contact_digest, contact_identity, normalized_label
from glovebox.sources import CREDENTIALS_REQUIRED, SOURCE_KINDS
from glovebox.sync_record import (
    SyncMemory,
    SyncRecord,
    SyncRun,
    count_applied,
    forget_scheduled_run,
    from_stamp,
    log_removals,
    raise_baseline,
    read_record,
    stamp,
    write_record,
)
from glovebox.written_record import (
    Step,
    Written,
    WrittenChanges,
    read_entries,
    write_steps,
)

LIST_ACCOUNTS_OPERATION = "list_accounts"
LIST_OPERATION = "list_items"
COUNT_OPERATION = "count_items"
GROUP_OPERATION = "group_items"
LIST_COMMITMENTS_OPERATION = "list_commitments"
LIST_TOPICS_OPERATION = "list_topics"
AVAILABILITY_OPERATION = "get_availability"
LIST_EVENTS_OPERATION = "list_events"
LIST_OVERLAPS_OPERATION = "list_overlaps"
CONTACTS_SYNC_OPERATION = "get_contacts_sync"
# The read operations a token can be limited to; one name per read tool.
OPERATIONS = (
    LIST_ACCOUNTS_OPERATION,
    LIST_OPERATION,
    COUNT_OPERATION,
    GROUP_OPERATION,
    LIST_COMMITMENTS_OPERATION,
    LIST_TOPICS_OPERATION,
    AVAILABILITY_OPERATION,
    LIST_EVENTS_OPERATION,
    LIST_OVERLAPS_OPERATION,
    CONTACTS_SYNC_OPERATION,
)

ACCOUNT_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
LABEL = re.compile(r"[A-Za-z0-9 ._-]{0,64}")
TOKEN_PREFIX = "gbx_"
MIN_SUPPLIED_TOKEN_LENGTH = 32
TOKEN_PATTERN = re.compile(r"[\x21-\x7e]{1,512}")  # printable ASCII, no whitespace


class AccessError(Exception):
    """The operator asked for something that cannot be done. The message may repeat
    what the operator typed, and never a token or a credential."""


class LabelsChanged(AccessError):
    """A label is not what a reconciliation plan saw. The message names no contact."""


LABELS_CHANGED = "the labels changed while the plan was open: run again"
GATE_ORIGIN = "gate"
CONTACTS_ORIGIN = "contacts"
ORIGINS = (GATE_ORIGIN, CONTACTS_ORIGIN)


@dataclass(frozen=True)
class LabelChange:
    """One line of a reconciliation's write: the label `contact` must have when the write
    happens (`expected`, None for none) and the label it has afterwards (`label`, None to take
    it away) with its `origin`. An addition expects none, a removal ends with none, and a line
    whose label stays is a change of origin. A label that is there must also have the origin the
    plan saw (`expected_origin`; None checks none, and it means nothing for an addition): the
    same text under another owner, a `label add` that landed first, is as much a change as
    another text."""

    contact: str
    expected: str | None
    label: str | None
    origin: str = GATE_ORIGIN
    expected_origin: str | None = None


@dataclass(frozen=True)
class LabelTie:
    """A tie of a reconciliation's write: the messenger-only `identity`, the `card_identity`
    it was found beside, and the `label` the plan saw the identity end with. The write refuses
    a tie whose identity has another label (or none) by then, as it does a changed line."""

    identity: str
    card_identity: str
    label: str


@dataclass(frozen=True)
class Reconciled:
    """What the gate keeps of its last confirmed reconciliation: when it was, and how many
    containers and cards it read. Counts only; nothing of a card."""

    at: datetime
    containers: int
    cards: int


@dataclass(frozen=True)
class Account:
    name: str  # the operator's own label; agents never see it
    handle: str
    kind: str
    source: str
    credentials: Path | None
    label: str | None = None  # what the operator calls it; served to agents as `account_label`


@dataclass(frozen=True)
class TokenRecord:
    id: str
    label: str
    created: str
    revoked: str | None
    operations: tuple[str, ...]
    accounts: tuple[str, ...]  # account names


@dataclass(frozen=True)
class Grant:
    """What an authenticated token may reach: its read operations and its accounts."""

    token_id: str
    operations: frozenset[str]
    accounts: tuple[Account, ...]


def digest_of(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Access:
    def __init__(self, path: Path) -> None:
        self._path = path
        db.prepare(path)

    # --- accounts (operator) -----------------------------------------------------------

    def add_account(
        self, name: str, kind: str, source: str, credentials: Path | None = None
    ) -> Account:
        if not ACCOUNT_NAME.fullmatch(name):
            raise AccessError(
                "an account name is 1 to 63 characters: lowercase letters, digits, '.', '_' or "
                "'-', starting with a letter or digit"
            )
        if kind not in SOURCE_KINDS:
            raise AccessError(f"unknown source kind, expected one of: {', '.join(SOURCE_KINDS)}")
        if not source or not source.isprintable():
            raise AccessError("the source must be a file path or a URL")
        if kind in CREDENTIALS_REQUIRED and credentials is None:
            raise AccessError(f"source kind {kind} needs a credentials file")
        # Made absolute without following symlinks: a symlinked secret stays one.
        stored = None if credentials is None else Path(os.path.abspath(credentials))
        with db.transaction(self._path) as database:
            for _ in range(MINT_ATTEMPTS):
                handle = new_handle()
                try:
                    database.execute(
                        "insert into accounts"
                        " (handle, name, source_kind, source, credentials_file)"
                        " values (?, ?, ?, ?, ?)",
                        (handle, name, kind, source, None if stored is None else str(stored)),
                    )
                except sqlite3.IntegrityError:
                    if _account_named(database, name) is not None:
                        raise AccessError(f"an account named {name} exists already") from None
                    continue  # the handle is taken: draw another
                return Account(name, handle, kind, source, stored)
        raise AccessError("no free account handle")

    def accounts(self) -> list[Account]:
        with db.reader(self._path) as database:
            rows = database.execute(
                "select name, handle, source_kind, source, credentials_file, label from accounts"
                " order by name"
            ).fetchall()
        return [_account(row) for row in rows]

    # --- labels (operator) -------------------------------------------------------------

    def set_account_label(self, name: str, label: str | None) -> None:
        """Give an account the label agents see for it, or with None take it away. A label
        is read at every call, so the change is served from the next read on."""
        stored = None if label is None else _checked_label(label)
        with db.transaction(self._path) as database:
            if _account_named(database, name) is None:
                raise AccessError(f"no account named {name}")
            database.execute("update accounts set label = ? where name = ?", (stored, name))

    def set_contact_label(self, contact: str, label: str) -> None:
        """Label the contact with this address, number or messenger ID, or change its label.

        The gate matches the contact to a sender by the identity in its canonical spelling
        (`labels.contact_identity`), and never by anything the sender wrote about themselves.
        """
        self.set_contact_labels([(contact, label)])

    def set_contact_labels(
        self, labels: Sequence[tuple[str, str]], *, insert_only: bool = False
    ) -> int:
        """Label each (contact, label) pair as `set_contact_label` does, in one transaction:
        a pair that is refused leaves every other one unwritten. With `insert_only`, a contact
        that has a label by the time of the write (decided in the transaction, not before) keeps
        it. Returns how many contacts were labeled."""
        return len(self.write_contact_labels(labels, insert_only=insert_only))

    def write_contact_labels(
        self, labels: Sequence[tuple[str, str]], *, insert_only: bool = False
    ) -> list[str]:
        """What `set_contact_labels` writes, and the canonical identity of each contact the
        transaction labeled, in order: the ones its own statements inserted or changed, so a
        contact that another command labeled first is not among them."""
        checked = _checked_pairs(labels)
        with db.transaction(self._path) as database:
            return _insert_labels(database, checked, insert_only)

    def write_contact_labels_with_ties(
        self,
        labels: Sequence[tuple[str, str]],
        ties: Sequence[LabelTie],
        *,
        insert_only: bool = False,
    ) -> tuple[list[str], int]:
        """`write_contact_labels`, and the `ties` that were found beside the labels, in one
        transaction (GLB-3.06): the identities the transaction labeled, and how many ties it
        newly recorded. A tie is recorded only if its identity has the tie's label once the
        labels are written; one whose identity was labeled otherwise by then, a `label add` that
        landed first, is left out and not counted, as that identity keeps the label it has. No
        reconciliation is recorded: this is a write of confirmed labels, not a read of Contacts."""
        checked = _checked_pairs(labels)
        checked_ties = _checked_ties(ties)
        with db.transaction(self._path) as database:
            written = _insert_labels(database, checked, insert_only)
            tied = sum(
                database.execute(
                    "insert or ignore into contact_ties (identity, card_identity) values (?, ?)",
                    (tie.identity, tie.card_identity),
                ).rowcount
                for tie in checked_ties
                if _label_of(database, tie.identity) == tie.label
            )
        return written, tied

    def remove_contact_label(self, contact: str) -> bool:
        """Take a contact's label away; True if it had one."""
        identity = _checked_contact(contact)
        with db.transaction(self._path) as database:
            removed = _delete_label(database, identity)
        return removed > 0

    def contact_labels(self) -> list[tuple[str, str]]:
        """Every labeled contact, as its canonical identity and its label, by identity."""
        with db.reader(self._path) as database:
            rows = database.execute(
                "select identity, label from contact_labels order by identity"
            ).fetchall()
        return [(str(identity), str(label)) for identity, label in rows]

    def contact_label_origins(self) -> list[tuple[str, str, str]]:
        """Every labeled contact as its identity, its label and its origin, by identity."""
        with db.reader(self._path) as database:
            rows = database.execute(
                "select identity, label, origin from contact_labels order by identity"
            ).fetchall()
        return [(str(identity), str(label), str(origin)) for identity, label, origin in rows]

    def contact_ties(self) -> list[tuple[str, str]]:
        """Every tie, as the tied identity and the card identity it was found beside."""
        with db.reader(self._path) as database:
            rows = database.execute(
                "select identity, card_identity from contact_ties order by identity, card_identity"
            ).fetchall()
        return [(str(identity), str(card)) for identity, card in rows]

    def last_reconciliation(self) -> Reconciled | None:
        """The last confirmed reconciliation, or None before the first."""
        with db.reader(self._path) as database:
            row = database.execute("select at, containers, cards from reconciliation").fetchone()
        if row is None:
            return None
        at = datetime.strptime(row[0], MINUTE_FORMAT).replace(tzinfo=UTC)
        return Reconciled(at, int(row[1]), int(row[2]))

    def baseline(self) -> Reconciled | None:
        """What a read is measured against before its removals are proposed (GLB-4.02): the last
        confirmed reconciliation, with the larger counts a complete run of the sync saw since
        (the baseline only rises by itself; a confirmed reconciliation replaces it), or None
        before either."""
        with db.reader(self._path) as database:
            row = database.execute("select at, containers, cards from reconciliation").fetchone()
            raised = database.execute(
                "select at, containers, cards from contacts_baseline"
            ).fetchone()
        rows = [each for each in (row, raised) if each is not None]
        if not rows:
            return None
        at = from_minute(rows[0][0])
        return Reconciled(at, max(int(r[1]) for r in rows), max(int(r[2]) for r in rows))

    def sync_record(self) -> SyncRecord | None:
        """The record of the last run of the Contacts sync, or None before the first."""
        with db.reader(self._path) as database:
            return read_record(database)

    def forget_scheduled_sync(self) -> bool:
        """Forget the last scheduled run of the sync and nothing else, so that a sync taken out
        of the scheduler on purpose does not read `stopped`; False where there is no record."""
        with db.transaction(self._path) as database:
            return forget_scheduled_run(database)

    def sync_memory(self, identities: Sequence[str], now: datetime) -> SyncMemory:
        """What the sync decides a run with, in one snapshot: when a complete read first missed
        each of `identities`, the removal lines applied in the last 24 hours, the record."""
        with db.reader(self._path) as database:
            database.execute("begin")
            row = database.execute("select value from meta where key = 'handle_key'").fetchone()
            first_missed: dict[str, datetime] = {}
            if row is not None:
                key = bytes.fromhex(row[0])
                for identity in identities:
                    seen = database.execute(
                        "select first_missed from contacts_missing where digest = ?",
                        (contact_digest(key, identity),),
                    ).fetchone()
                    if seen is not None:
                        first_missed[identity] = from_stamp(seen[0])
            memory = SyncMemory(first_missed, count_applied(database, now), read_record(database))
            database.execute("end")
        return memory

    def apply_sync(
        self,
        changes: Sequence[LabelChange],
        run: SyncRun,
        *,
        missing: Sequence[str] | None,
        seen: Sequence[str],
        removed_lines: int,
        read: tuple[int, int] | None,
        ties: Sequence[LabelTie] = (),
        written: WrittenChanges | None = None,
    ) -> None:
        """Write one run of the Contacts sync in one transaction, or nothing at all: every line of
        `changes` (checked against the label and the origin it expects, as in a reconciliation),
        the identities `missing` from the book (each keeps the minute it was first missed, the
        others are forgotten; None for a read that was not complete, which cannot say what is
        missing but still forgets the first miss of each identity it `seen` on a card now),
        the `removed_lines` applied, the containers and cards `read` by a complete run (the
        baseline only rises) and the record of the run. A line whose label is not as the run read
        it refuses the whole write with `LabelsChanged` and changes nothing.

        The sync's gate to Contacts (GLB-4.04) adds to the same transaction the `ties` that a
        store's own record gave (each checked as in a reconciliation: the identity must end with
        the label the tie names) and the moves of the `written` record, each checked against the
        state the run read (`WrittenChanged`, which also changes nothing); the digests of the
        records that no card holds are remembered as missing, like the identities of a removal."""
        checked = _checked_changes(changes)
        checked_ties = _checked_ties(ties)
        extra = written or WrittenChanges()
        with db.transaction(self._path) as database:
            key = db.meta_key(database, "handle_key")
            if not all(_as_planned(database, change) for change in checked):
                raise LabelsChanged(LABELS_CHANGED)
            for change in checked:
                _write_change(database, key, change)
            for tie in checked_ties:
                if _label_of(database, tie.identity) != tie.label:
                    raise LabelsChanged(LABELS_CHANGED)
                database.execute(
                    "insert or ignore into contact_ties (identity, card_identity) values (?, ?)",
                    (tie.identity, tie.card_identity),
                )
            write_steps(database, extra.steps)
            if missing is not None:
                wanted = {contact_digest(key, identity) for identity in missing}
                _remember_missing(database, wanted | set(extra.missing or ()), run.at)
            else:
                _forget_missing(
                    database, {contact_digest(key, identity) for identity in seen} | set(extra.seen)
                )
            log_removals(database, run.at, removed_lines)
            if read is not None:
                raise_baseline(database, run.at, *read)
            write_record(database, run)

    def record_failed_sync(self, run: SyncRun) -> None:
        """Record a run that read nothing, or whose write was refused: its time and its state."""
        with db.transaction(self._path) as database:
            write_record(database, run)

    def written(self) -> Written:
        """The written record as it is now, with the keyed digest of an identity and the minute a
        complete read first missed each digest (GLB-4.04). The key is made here if the gate has
        none yet: nothing is recorded under it before."""
        with db.transaction(self._path) as database:
            key = db.meta_key(database, "handle_key")
            entries = read_entries(database)
            missed = {
                str(digest): from_stamp(seen)
                for digest, seen in database.execute(
                    "select digest, first_missed from contacts_missing"
                )
            }
        return Written(entries, missed, key)

    def record_intents(self, steps: Sequence[Step]) -> None:
        """Record what the sync is about to write to Contacts, in a transaction of its own and
        before the save, so that a run that dies between the two stores leaves a record the next
        run can settle (GLB-4.04, "The written record")."""
        with db.transaction(self._path) as database:
            write_steps(database, steps)

    def apply_reconciliation(
        self,
        changes: Sequence[LabelChange],
        ties: Sequence[LabelTie],
        reconciled: Reconciled,
    ) -> None:
        """Write a confirmed reconciliation: every line of `changes`, the `ties` (each a
        messenger-only identity, the card identity it was found beside and the label that
        identity has when the plan is done) and the time and counts of `reconciled`, in one
        transaction, or nothing at all.

        Each line is checked inside the transaction against the label its contact has by then,
        and against its origin where the line names one (`expected_origin`); one that differs
        from `expected`, whoever wrote it, or that is the same text under another owner,
        refuses the whole write with `LabelsChanged`. So is a tie whose identity, once the
        lines are applied, has another label than the tie's (or none), a tie-only plan
        included: for an identity no line touches that is the label the plan saw. A line that
        takes the label of a tied identity away contradicts its tie and is refused the same
        way. A contact whose label goes loses its ties.
        """
        checked = _checked_changes(changes)
        checked_ties = _checked_ties(ties)
        stamp = _checked_reconciled(reconciled)
        with db.transaction(self._path) as database:
            key = db.meta_key(database, "handle_key")
            if not all(_as_planned(database, change) for change in checked):
                raise LabelsChanged(LABELS_CHANGED)
            for change in checked:
                _write_change(database, key, change)
            for tie in checked_ties:
                if _label_of(database, tie.identity) != tie.label:
                    raise LabelsChanged(LABELS_CHANGED)
                database.execute(
                    "insert or ignore into contact_ties (identity, card_identity) values (?, ?)",
                    (tie.identity, tie.card_identity),
                )
            database.execute(
                "insert or replace into reconciliation (only_row, at, containers, cards)"
                " values (1, ?, ?, ?)",
                stamp,
            )
            # What the operator confirmed is the baseline now, lower or not.
            database.execute("delete from contacts_baseline")

    def set_source(self, name: str, source: str) -> None:
        """Point an existing account at another source; its handle and tokens stay.

        What was last synced came from the old source, so the account is stale until it
        is read from the new one. What the old source said of the operator's own messages
        stands for nothing of the new one: those messages and the commitments made of them, the
        spans in which they were incomplete and the fact that the source delivered them are
        dropped, and an item is `answered` `unknown` until the new source has been read.
        """
        with db.transaction(self._path) as database:
            account = _account_named(database, name)
            if account is None:
                raise AccessError(f"no account named {name}")
            database.execute("update accounts set source = ? where name = ?", (source, name))
            database.execute(
                "update sync_state set status = 'stale', outgoing_covered = 0"
                " where account_handle = ?",
                (account.handle,),
            )
            for table in ("outgoing", "outgoing_gaps", "commitments"):
                database.execute(f"delete from {table} where account_handle = ?", (account.handle,))

    def remove_account(self, name: str) -> None:
        """Remove an account, its stored items, outgoing messages and their commitments and
        calendar events, and its sync state.

        The account also leaves every token's scope.
        """
        with db.transaction(self._path) as database:
            account = _account_named(database, name)
            if account is None:
                raise AccessError(f"no account named {name}")
            for table in (
                "items",
                "outgoing",
                "outgoing_gaps",
                "commitments",
                "events",
                "sync_state",
                "token_accounts",
            ):
                database.execute(f"delete from {table} where account_handle = ?", (account.handle,))
            database.execute("delete from accounts where handle = ?", (account.handle,))

    # --- tokens (operator) -------------------------------------------------------------

    def issue_token(
        self,
        accounts: Sequence[str],
        operations: Sequence[str] = OPERATIONS,
        label: str = "",
        value: str | None = None,
        now: datetime | None = None,
    ) -> str:
        """Issue a token for `accounts` and `operations` and return its value, once.

        A caller that already holds a value (the fixture bootstrap) passes it in; the
        database stores its digest either way.
        """
        names = sorted(set(accounts))
        permitted = [operation for operation in OPERATIONS if operation in set(operations)]
        if not names:
            raise AccessError("a token needs at least one account")
        if len(names) > MAX_ACCOUNTS:
            raise AccessError(f"a token covers at most {MAX_ACCOUNTS} accounts")
        unknown = sorted(set(operations) - set(OPERATIONS))
        if unknown or not permitted:
            raise AccessError(f"operations are chosen from: {', '.join(OPERATIONS)}")
        if not LABEL.fullmatch(label):
            raise AccessError("a label is up to 64 letters, digits, spaces, '.', '_' or '-'")
        if value is None:
            value = TOKEN_PREFIX + secrets.token_urlsafe(32)
        elif len(value) < MIN_SUPPLIED_TOKEN_LENGTH or not TOKEN_PATTERN.fullmatch(value):
            raise AccessError(
                f"a token is at least {MIN_SUPPLIED_TOKEN_LENGTH} printable characters "
                "without whitespace"
            )
        created = (now or datetime.now(UTC)).strftime(MINUTE_FORMAT)
        with db.transaction(self._path) as database:
            handles = []
            for name in names:
                account = _account_named(database, name)
                if account is None:
                    raise AccessError(f"no account named {name}")
                handles.append(account.handle)
            token_id = self._insert_token(database, value, label, created)
            for handle in handles:
                database.execute("insert into token_accounts values (?, ?)", (token_id, handle))
            for operation in permitted:
                database.execute(
                    "insert into token_operations values (?, ?)", (token_id, operation)
                )
        return value

    def _insert_token(
        self, database: sqlite3.Connection, value: str, label: str, created: str
    ) -> str:
        digest = digest_of(value)
        for _ in range(MINT_ATTEMPTS):
            token_id = new_handle()
            try:
                database.execute(
                    "insert into tokens values (?, ?, ?, ?, null)",
                    (token_id, digest, label, created),
                )
            except sqlite3.IntegrityError:
                if database.execute("select 1 from tokens where digest = ?", (digest,)).fetchone():
                    raise AccessError("that token value is already in use") from None
                continue  # the id is taken: draw another
            return token_id
        raise AccessError("no free token id")

    def tokens(self) -> list[TokenRecord]:
        with db.reader(self._path) as database:
            rows = database.execute(
                "select id, label, created, revoked from tokens order by created, id"
            ).fetchall()
            records = []
            for token_id, label, created, revoked in rows:
                operations = [
                    row[0]
                    for row in database.execute(
                        "select operation from token_operations where token_id = ?", (token_id,)
                    )
                ]
                names = [
                    row[0]
                    for row in database.execute(
                        "select accounts.name from token_accounts join accounts"
                        " on accounts.handle = token_accounts.account_handle"
                        " where token_id = ? order by accounts.name",
                        (token_id,),
                    )
                ]
                records.append(
                    TokenRecord(
                        token_id,
                        label,
                        created,
                        revoked,
                        tuple(op for op in OPERATIONS if op in operations),
                        tuple(names),
                    )
                )
        return records

    def revoke_token(self, token_id: str, now: datetime | None = None) -> bool:
        """Revoke a token; True if it was active. Revoking a revoked token changes nothing."""
        revoked = (now or datetime.now(UTC)).strftime(MINUTE_FORMAT)
        with db.transaction(self._path) as database:
            row = database.execute(
                "select revoked from tokens where id = ?", (token_id,)
            ).fetchone()
            if row is None:
                # Not repeated: what was typed may be a token value pasted by mistake.
                raise AccessError("no token has that id; `token list` shows the ids")
            if row[0] is not None:
                return False
            database.execute("update tokens set revoked = ? where id = ?", (revoked, token_id))
            return True

    def ensure_fixture(self, name: str, kind: str, source: str, token: str) -> bool:
        """Make the fixture stack's account and token exist, and leave the rest alone.

        Safe to repeat at every start. The account follows `source`. A token that is
        already registered stays as it is, so one the operator revoked stays revoked.
        Returns True if the token was registered now.
        """
        with db.reader(self._path) as database:
            account = _account_named(database, name)
        if account is None:
            self.add_account(name, kind, source)
        elif account.source != source:
            self.set_source(name, source)
        with db.transaction(self._path) as database:
            known = database.execute(
                "select id, revoked from tokens where digest = ?", (digest_of(token),)
            ).fetchone()
            if known is not None:
                if known[1] is None:
                    # An account added again after the operator removed it is covered again.
                    database.execute(
                        "insert or ignore into token_accounts"
                        " select ?, handle from accounts where name = ?",
                        (known[0], name),
                    )
                return False
        self.issue_token([name], label="fixture", value=token)
        return True

    # --- the service -------------------------------------------------------------------

    def authenticate(self, presented: str) -> str | None:
        """The id of the active token with this value, else None."""
        digest = digest_of(presented)
        with db.reader(self._path) as database:
            row = database.execute(
                "select id from tokens where digest = ? and revoked is null", (digest,)
            ).fetchone()
        return None if row is None else str(row[0])

    def grant(self, token_id: str) -> Grant | None:
        """What an active token may reach, as of now; None if it is revoked or unknown."""
        with db.reader(self._path) as database:
            active = database.execute(
                "select 1 from tokens where id = ? and revoked is null", (token_id,)
            ).fetchone()
            if active is None:
                return None
            operations = frozenset(
                row[0]
                for row in database.execute(
                    "select operation from token_operations where token_id = ?", (token_id,)
                )
            )
            rows = database.execute(
                "select accounts.name, accounts.handle, accounts.source_kind, accounts.source,"
                " accounts.credentials_file, accounts.label from token_accounts join accounts"
                " on accounts.handle = token_accounts.account_handle"
                " where token_id = ? order by accounts.name",
                (token_id,),
            ).fetchall()
        return Grant(token_id, operations, tuple(_account(row) for row in rows))


def _account(row: Sequence[object]) -> Account:
    name, handle, kind, source, credentials, label = row
    return Account(
        str(name),
        str(handle),
        str(kind),
        str(source),
        None if credentials is None else Path(str(credentials)),
        None if label is None else str(label),
    )


def _account_named(database: sqlite3.Connection, name: str) -> Account | None:
    row = database.execute(
        "select name, handle, source_kind, source, credentials_file, label from accounts"
        " where name = ?",
        (name,),
    ).fetchone()
    return None if row is None else _account(row)


def _checked_label(text: str) -> str:
    """The label as it is stored: in normal form C, after the check."""
    label = normalized_label(text)
    if not is_label(label):
        raise AccessError(LABEL_RULE)
    return label


def _checked_pairs(labels: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(_checked_contact(contact), _checked_label(label)) for contact, label in labels]


def _insert_labels(
    database: sqlite3.Connection, checked: Sequence[tuple[str, str]], insert_only: bool
) -> list[str]:
    """Write each (identity, label) in `database`'s open transaction; the identities its own
    statements inserted or changed, in order."""
    key = db.meta_key(database, "handle_key")
    # A label typed or imported by the operator is the gate's own, whatever it was before.
    conflict = (
        "nothing" if insert_only else f"update set label = excluded.label, origin = '{GATE_ORIGIN}'"
    )
    written = []
    for identity, stored in checked:
        changed = database.execute(
            "insert into contact_labels (identity, digest, label) values (?, ?, ?)"
            f" on conflict (identity) do {conflict}",
            (identity, contact_digest(key, identity), stored),
        ).rowcount
        if changed:
            written.append(identity)
    return written


def _checked_changes(changes: Sequence[LabelChange]) -> list[LabelChange]:
    """The lines with canonical identities and labels in normal form C; a line that cannot
    be written, or a second line for one contact, refuses the write."""
    checked = []
    for change in changes:
        if change.origin not in ORIGINS or change.expected_origin not in (None, *ORIGINS):
            raise AccessError(f"an origin is {' or '.join(ORIGINS)}")
        label = None if change.label is None else _checked_label(change.label)
        if label is None and change.expected is None:
            raise AccessError("there is no label to take away")
        if change.expected is None and change.expected_origin is not None:
            raise AccessError("an addition has no label whose origin could be expected")
        checked.append(
            LabelChange(
                _checked_contact(change.contact),
                change.expected,
                label,
                change.origin,
                change.expected_origin,
            )
        )
    if len({change.contact for change in checked}) != len(checked):
        raise AccessError("a contact is in one line of a reconciliation only")
    return checked


def _checked_ties(ties: Sequence[LabelTie]) -> list[LabelTie]:
    """The ties with canonical identities and labels in normal form C, each once."""
    return sorted(
        {
            LabelTie(
                _checked_contact(tie.identity),
                _checked_contact(tie.card_identity),
                _checked_label(tie.label),
            )
            for tie in ties
        },
        key=lambda tie: (tie.identity, tie.card_identity, tie.label),
    )


def _checked_reconciled(reconciled: Reconciled) -> tuple[str, int, int]:
    counts = (reconciled.containers, reconciled.cards)
    if any(isinstance(count, bool) or not isinstance(count, int) or count < 0 for count in counts):
        raise AccessError("a count of a reconciliation is a whole number from 0")
    if reconciled.at.tzinfo is None:
        raise AccessError("the time of a reconciliation has a time zone")
    return (minute(reconciled.at.astimezone(UTC)), *counts)


def _as_planned(database: sqlite3.Connection, change: LabelChange) -> bool:
    """Whether the contact still has the label, and the origin, that the plan saw."""
    row = database.execute(
        "select label, origin from contact_labels where identity = ?", (change.contact,)
    ).fetchone()
    if row is None or change.expected is None:
        return row is None and change.expected is None
    return row[0] == change.expected and change.expected_origin in (None, row[1])


def _forget_missing(database: sqlite3.Connection, digests: Collection[str]) -> None:
    """Forget the first miss of each of `digests`: a read saw it on a card."""
    for digest in digests:
        database.execute("delete from contacts_missing where digest = ?", (digest,))


def _remember_missing(database: sqlite3.Connection, wanted: set[str], now: datetime) -> None:
    """Keep the minute each of `wanted` (digests) was first missed, and forget every other one:
    an identity that is back on a card is no longer missed."""
    held = {row[0] for row in database.execute("select digest from contacts_missing")}
    for digest in held - wanted:
        database.execute("delete from contacts_missing where digest = ?", (digest,))
    for digest in wanted - held:
        database.execute(
            "insert into contacts_missing (digest, first_missed) values (?, ?)",
            (digest, stamp(now)),
        )


def _label_of(database: sqlite3.Connection, identity: str) -> str | None:
    row = database.execute(
        "select label from contact_labels where identity = ?", (identity,)
    ).fetchone()
    return None if row is None else str(row[0])


def _delete_label(database: sqlite3.Connection, identity: str) -> int:
    """Take a contact's label away, and with it the ties of that identity. Returns how many
    labels went."""
    removed = database.execute("delete from contact_labels where identity = ?", (identity,))
    database.execute("delete from contact_ties where identity = ?", (identity,))
    return removed.rowcount


def _write_change(database: sqlite3.Connection, key: bytes, change: LabelChange) -> None:
    if change.label is None:
        _delete_label(database, change.contact)
    else:
        database.execute(
            "insert into contact_labels (identity, digest, label, origin) values (?, ?, ?, ?)"
            " on conflict (identity) do update"
            " set label = excluded.label, origin = excluded.origin",
            (change.contact, contact_digest(key, change.contact), change.label, change.origin),
        )


def _checked_contact(contact: str) -> str:
    identity = contact_identity(contact)
    if identity is None:
        raise AccessError("a contact is an email address, a phone number or a messenger ID")
    return identity
