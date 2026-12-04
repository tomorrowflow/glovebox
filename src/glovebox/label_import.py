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

from glovebox.formats import LABEL_RULE, is_label
from glovebox.labels import (
    PHONE_NUMBER,
    PLAIN_LOCAL_PART,
    QUOTED_LOCAL_PART,
    contact_identity,
    normalized_label,
    sender_identity,
)
from glovebox.vcard import Card

# E.164: a plus sign, a country code that does not start with 0, at most 15 digits in all.
E164 = re.compile(r"\+[1-9][0-9]{6,14}")
# A mail domain: labels of one or more characters between single dots, none of them a space, an
# `@` or a character that closes or separates an address.
DOMAIN_LABEL = r"[^\s@.,;:<>\"()\\]+"
DOMAIN = re.compile(rf"{DOMAIN_LABEL}(?:\.{DOMAIN_LABEL})*")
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

    def changes(self) -> list[tuple[str, str]]:
        """The (identity, label) pairs to write: what is new or relabeled."""
        return [(entry.identity, entry.label) for entry in self.entries if entry.changed]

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
        shown_card = f"card {number}" + (f' "{_shown(card.name)}"' if card.name else "")
        reason = _card_problem(card)
        if reason is not None:
            skipped.append(Skipped(shown_card, reason))
            continue
        label = normalized_label(card.name or "")
        if not card.emails and not card.numbers:
            skipped.append(Skipped(shown_card, NOTHING_USABLE))
        values = [(text, *_address_identity(text)) for text in card.emails]
        values += [(text, *_number_identity(text)) for text in card.numbers]
        for text, identity, problem in values:
            if identity is None:
                skipped.append(Skipped(shown_card, f"{problem}: {_shown(text)}"))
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


def _card_problem(card: Card) -> str | None:
    if card.problem is not None:
        return card.problem
    if not card.name:
        return NO_NAME
    return None if is_label(normalized_label(card.name)) else NOT_A_LABEL


def _address_identity(text: str) -> tuple[str | None, str]:
    """The canonical mailbox key `label add` would use for this address, or None and why not."""
    identity = contact_identity(_without_scheme(text, "mailto:"))
    if identity is None or not _is_mailbox(identity):
        return None, NOT_AN_ADDRESS
    return identity, ""


def _is_mailbox(identity: str) -> bool:
    """Whether a canonical identity is a mailbox: a local part (a dot-atom or a quoted string,
    neither empty) and a domain of non-empty labels. `contact_identity` spells an identity one
    way and does not check it, so an opaque ID or a half address would pass it."""
    quoted = QUOTED_LOCAL_PART.fullmatch(identity)
    if quoted is not None:
        local_part, domain = quoted.groups()
        return bool(local_part) and DOMAIN.fullmatch(domain) is not None
    local_part, _, domain = identity.rpartition("@")
    return (
        PLAIN_LOCAL_PART.fullmatch(local_part) is not None and DOMAIN.fullmatch(domain) is not None
    )


def _number_identity(text: str) -> tuple[str | None, str]:
    """The E.164 key the messenger sources use for this number, or None and why not."""
    # A `tel:` URI (vCard 4.0) may carry parameters (`;ext=`); the "(0)" that some write after
    # the country code is not dialed from abroad and is no part of the key.
    number = _without_scheme(text, "tel:").split(";", 1)[0].replace("(0)", "")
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


def _shown(text: str) -> str:
    """`text` for the operator's terminal: cut short, and with every character that is not
    printable (a control or an escape code from a hostile card) written as an escape."""
    cut = text if len(text) <= SHOWN_NAME_LENGTH else text[:SHOWN_NAME_LENGTH] + "..."
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in cut)
