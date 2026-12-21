"""The plain card record, and the name a card is labeled with.

A provider fills the record from its own source and decides nothing else: which name becomes
the label, and whether that name is a valid label, are settled here and by the label rule.
"""

from dataclasses import dataclass

from glovebox.labels import normalized_label


@dataclass(frozen=True)
class Card:
    """One person as the address book holds them. Text is kept exactly as the card has it:
    nothing is trimmed, and an empty field is the empty string."""

    given_name: str = ""
    family_name: str = ""
    organization: str = ""
    nickname: str = ""  # found by `--find`; never a label
    emails: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    problem: str | None = None  # why the card was not read; nothing else is set then
    marked: bool = False  # the note or field that says Glovebox made it; no authority (GLB-3.00)


def card_name(card: Card) -> str | None:
    """The given name and the family name, each as the card holds it and joined by one space
    where both are there; the organization only if both are empty; None if all three are. A
    field that is only spaces is not empty, so it is never passed over for the next one: it
    makes a name that the label rule refuses. The nickname, a prefix, a middle name and a
    suffix are never part of it."""
    name = " ".join(part for part in (card.given_name, card.family_name) if part)
    return name or card.organization or None


def card_label(card: Card) -> str | None:
    """`card_name` in Unicode normal form C, the form a label is written in. It is only the
    candidate: a name that fails the label rule (`formats.is_label`) is never trimmed or
    rewritten, and the card is skipped."""
    name = card_name(card)
    return None if name is None else normalized_label(name)
