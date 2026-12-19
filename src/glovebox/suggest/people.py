"""The people of a vCard address book and the identities that stand for each.

One person is one card. Its identities are every mail address and phone number on it, in the
canonical spelling the labels use (`labels.contact_identity`, so the same on both sides of a
match), the numbers that were rewritten from national form, and a WhatsApp ID for each number
whose ID occurs in the WhatsApp store. An identity that two cards share is dropped from both:
whichever name the operator meant would be a guess, so the plan asks them to choose one
(`suggest/unproposed.py`). An identity that already has a label is left alone.
"""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from glovebox.formats import is_label
from glovebox.label_import import E164, address_identity
from glovebox.labels import normalized_label
from glovebox.suggest.numbers import card_number_identity
from glovebox.suggest.whatsapp import DIRECT_SUFFIX
from glovebox.vcard import Card


@dataclass(frozen=True)
class Identity:
    value: str
    kind: Literal["card", "rewritten", "whatsapp"]


@dataclass(frozen=True)
class Person:
    label: str
    identities: tuple[Identity, ...]  # distinct, in the order of the card


@dataclass(frozen=True)
class Resolved:
    """A person after the shared and the already labeled identities are dealt with."""

    label: str
    matching: frozenset[str]  # every identity whose events count for the person
    unlabeled: tuple[Identity, ...]  # the ones that would be labeled: they have no label yet

    @property
    def labeled(self) -> bool:
        """Every identity of the person already has a label, so there is nothing to propose."""
        return not self.unlabeled


@dataclass(frozen=True)
class Resolution:
    people: list[Resolved]
    # Identities on two or more cards, dropped from all -> the name on each of those cards, in
    # the order of the address book (one entry per card, so two cards of one name count twice).
    shared: Mapping[str, tuple[str, ...]]
    already_labeled: int  # identities left alone because they have a label

    @property
    def duplicates(self) -> int:
        return len(self.shared)


def people_of(cards: Sequence[Card], country_code: str | None) -> tuple[list[Person], int]:
    """The people with a usable name and at least one identity, and the number of cards skipped
    because they could not be read or their name is no valid label (never rewritten here: a
    label is the card's name)."""
    people: list[Person] = []
    skipped = 0
    for card in cards:
        name = normalized_label(card.name or "")
        if card.problem is not None or not is_label(name):
            skipped += 1
            continue
        found: dict[str, Identity] = {}
        for email in card.emails:
            identity, _ = address_identity(email)
            if identity is not None:
                found.setdefault(identity, Identity(identity, "card"))
        for number in card.numbers:
            identity, rewritten = card_number_identity(number, country_code)
            if identity is not None and (identity not in found or found[identity].kind != "card"):
                found[identity] = Identity(identity, "rewritten" if rewritten else "card")
        if found:
            people.append(Person(name, tuple(found.values())))
    return people, skipped


def card_names(cards: Sequence[Card], country_code: str | None) -> dict[str, tuple[str, ...]]:
    """The names on every card that holds an identity, the cards that were skipped included, for
    `--find` to match by name. They are never shown or offered as a label: a skipped card's name
    is no valid label, or the card could not be read with confidence."""
    names: dict[str, list[str]] = {}
    for card in cards:
        if not card.name:
            continue
        name = normalized_label(card.name)
        values = [address_identity(email)[0] for email in card.emails]
        values += [card_number_identity(number, country_code)[0] for number in card.numbers]
        for identity in values:
            if identity is not None and name not in names.setdefault(identity, []):
                names[identity].append(name)
    return {identity: tuple(found) for identity, found in names.items()}


def whatsapp_id(number: str) -> str:
    """The WhatsApp ID of an E.164 number (`+4915…`)."""
    return f"{number[1:]}{DIRECT_SUFFIX}"


def without_unmatched_rewrites(
    people: Sequence[Person], found_identities: Collection[str]
) -> list[Person]:
    """Each person without the numbers rewritten from national form that nothing was found
    under: a rewritten number is a guess, and is kept only where it matched, as a number or
    through its WhatsApp ID. `found_identities` holds the identities of the messages and the
    IDs the WhatsApp store holds."""
    return [
        replace(
            person,
            identities=tuple(
                identity
                for identity in person.identities
                if identity.kind != "rewritten"
                or identity.value in found_identities
                or whatsapp_id(identity.value) in found_identities
            ),
        )
        for person in people
    ]


def with_whatsapp_ids(people: Sequence[Person], known_ids: Collection[str]) -> list[Person]:
    """Each person with the WhatsApp ID of every number that occurs in the WhatsApp store: an ID
    that is not there is never derived."""
    result = []
    for person in people:
        derived = [
            Identity(jid, "whatsapp")
            for identity in person.identities
            if E164.fullmatch(identity.value)
            and (jid := whatsapp_id(identity.value)) in known_ids
            and jid not in {other.value for other in person.identities}
        ]
        result.append(replace(person, identities=person.identities + tuple(derived)))
    return result


def resolve(people: Sequence[Person], labels: Mapping[str, str]) -> Resolution:
    """Drop the identities that two or more cards share, and set aside those that have a label."""
    holders: defaultdict[str, list[str]] = defaultdict(list)
    for person in people:
        for identity in person.identities:
            holders[identity.value].append(person.label)
    shared = {value: tuple(found) for value, found in holders.items() if len(found) > 1}
    labeled = {
        identity.value
        for person in people
        for identity in person.identities
        if identity.value not in shared and identity.value in labels
    }
    resolved = []
    for person in people:
        kept = [identity for identity in person.identities if identity.value not in shared]
        if kept:
            resolved.append(
                Resolved(
                    person.label,
                    frozenset(identity.value for identity in kept),
                    tuple(identity for identity in kept if identity.value not in labeled),
                )
            )
    return Resolution(resolved, shared, len(labeled))
