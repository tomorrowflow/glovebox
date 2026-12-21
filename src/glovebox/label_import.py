"""The plan for importing contact labels from a vCard address book (GLB-1.47, ADR 0001 addendum).

The operator runs the import on the gate host, reads this plan and confirms it; a label that
comes out of it is operator-authored for that reason, so the plan only ever proposes what the
label rule and the identity rules already allow, and skips the rest instead of rewriting it
(a name that breaks the rule is labeled by hand with `label add`). A number is taken only in
international form: no default country is assumed. Existing labels are never removed.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from glovebox.access import Access
from glovebox.contacts.card import Card, card_label, card_name
from glovebox.formats import LABEL_RULE, is_label
from glovebox.labels import (
    PHONE_NUMBER,
    contact_identity,
    is_mailbox,
    sender_identity,
)

# E.164: a plus sign, a country code that does not start with 0, at most 15 digits in all.
E164 = re.compile(r"\+[1-9][0-9]{6,14}")
SHOWN_NAME_LENGTH = 60

NO_NAME = "the card has no name"
NOT_A_LABEL = f"the name is not a valid label ({LABEL_RULE}); label the contact with `label add`"
NOTHING_USABLE = "no usable address or number"
NOT_AN_ADDRESS = "not a usable email address"
NOT_A_NUMBER = "not a usable phone number"
NO_COUNTRY_CODE = "the number does not start with + and a country code, and none is guessed"


@dataclass(frozen=True)
class Entry:
    identity: str
    label: str
    previous: str | None  # the label the contact has now, if any

    @property
    def changed(self) -> bool:
        return self.previous != self.label

    @property
    def mark(self) -> str:
        if self.previous is None:
            return "new"
        return f"relabel ({self.previous} → {self.label})" if self.changed else "same"


@dataclass(frozen=True)
class Skipped:
    card: str  # the card as the operator finds it in the file: its number and its name
    reason: str


@dataclass(frozen=True)
class Plan:
    entries: tuple[Entry, ...]  # by identity
    skipped: tuple[Skipped, ...]  # in the order of the file

    def selection(self) -> list[tuple[str, tuple[str, ...]]]:
        """What to write, as `write_labels` takes it: each label with the identities that are
        new or relabeled under it."""
        grouped: dict[str, list[str]] = {}
        for entry in self.entries:
            if entry.changed:
                grouped.setdefault(entry.label, []).append(entry.identity)
        return [(label, tuple(identities)) for label, identities in grouped.items()]

    def lines(self) -> list[str]:
        """The plan as the operator reads it: one line per contact, then the skipped entries."""
        lines = [f"{entry.identity}\t{entry.label}\t{entry.mark}" for entry in self.entries]
        if self.skipped:
            lines += ["", "skipped:"]
            lines += [f"  {skipped.card}: {skipped.reason}" for skipped in self.skipped]
        return lines


def plan_import(cards: Sequence[Card], existing: Mapping[str, str]) -> Plan:
    """What importing `cards` would do, given the labels that `existing` already holds."""
    skipped: list[Skipped] = []
    claims: dict[str, dict[str, list[str]]] = {}  # identity -> label -> the cards that name it
    for number, card in enumerate(cards, start=1):
        name = card_name(card)
        shown_card = f"card {number}" + (f' "{shown(name)}"' if name else "")
        reason = _card_problem(card)
        if reason is not None:
            skipped.append(Skipped(shown_card, reason))
            continue
        label = card_label(card) or ""
        if not card.emails and not card.numbers:
            skipped.append(Skipped(shown_card, NOTHING_USABLE))
        values = [(text, *address_identity(text)) for text in card.emails]
        values += [(text, *number_identity(text)) for text in card.numbers]
        for text, identity, problem in values:
            if identity is None:
                skipped.append(Skipped(shown_card, f"{problem}: {shown(text)}"))
            elif shown_card not in (named := claims.setdefault(identity, {}).setdefault(label, [])):
                named.append(shown_card)
    entries = []
    for identity, labels in sorted(claims.items()):
        if len(labels) > 1:
            for named in labels.values():
                skipped += [
                    Skipped(shown_card, f"{identity} is also in a card with another name")
                    for shown_card in named
                ]
            continue
        (label,) = labels
        entries.append(Entry(identity, label, existing.get(identity)))
    return Plan(tuple(entries), tuple(skipped))


def write_labels(
    access: Access, selected: Sequence[tuple[str, Sequence[str]]], *, insert_only: bool = False
) -> int:
    """Label every identity under its label, in one transaction (all or none), and return how
    many identities were labeled. It is the one write path of `label import` and, through
    `write_label_identities`, of `label suggest`; it never removes a label. `label import` may
    relabel; with `insert_only`, as `label suggest` writes, an identity that has a label when the
    write happens keeps it."""
    return len(write_label_identities(access, selected, insert_only=insert_only))


def write_label_identities(
    access: Access, selected: Sequence[tuple[str, Sequence[str]]], *, insert_only: bool = False
) -> list[str]:
    """`write_labels`, returning the identities its transaction labeled instead of their number."""
    pairs = [(identity, label) for label, identities in selected for identity in identities]
    return access.write_contact_labels(pairs, insert_only=insert_only)


def _card_problem(card: Card) -> str | None:
    if card.problem is not None:
        return card.problem
    label = card_label(card)
    if not label:
        return NO_NAME
    return None if is_label(label) else NOT_A_LABEL


def address_identity(text: str) -> tuple[str | None, str]:
    """The canonical mailbox key `label add` would use for this address, or None and why not."""
    address = _without_scheme(text, "mailto:")
    if address != text.strip():
        address = address.split("?", 1)[0]  # a mailto URI may add header fields: `?subject=...`
    identity = contact_identity(address)
    if identity is None or not is_mailbox(identity):
        return None, NOT_AN_ADDRESS
    return identity, ""


def number_text(text: str) -> str:
    """The number as written, without a `tel:` URI wrapper (vCard 4.0) and its parameters
    (`;ext=`), and without the "(0)" that some write after the country code: it is not dialed
    from abroad and is no part of the key."""
    return _without_scheme(text, "tel:").split(";", 1)[0].replace("(0)", "")


def number_identity(text: str) -> tuple[str | None, str]:
    """The E.164 key the messenger sources use for this number, or None and why not."""
    number = number_text(text)
    if not PHONE_NUMBER.fullmatch(number):
        return None, NOT_A_NUMBER
    if not number.startswith("+"):
        return None, NO_COUNTRY_CODE
    identity = sender_identity(number)
    if identity is None or not E164.fullmatch(identity):
        return None, NOT_A_NUMBER
    return identity, ""


def _without_scheme(text: str, scheme: str) -> str:
    stripped = text.strip()
    return stripped[len(scheme) :] if stripped.lower().startswith(scheme) else stripped


def shown(text: str) -> str:
    """`text` for the operator's terminal: cut short, and with every character that is not
    printable (a control or an escape code from a hostile card) written as an escape."""
    cut = text if len(text) <= SHOWN_NAME_LENGTH else text[:SHOWN_NAME_LENGTH] + "..."
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in cut)
