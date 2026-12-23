"""The ties `label suggest --contacts` records with a label (GLB-3.06,
`docs/prd/contacts-source-of-truth.md`, "Ties, and people who are only an ID").

A **tie** is a fact a store recorded: a messenger-only identity (a LID, a Signal service ID, any
ID no card can hold) and the number it was found beside, the card identity of the person. It is
what lets a later rename of the card reach the ID. Nothing here infers one: the number is the one
the sources tie the ID to (`Links.number_of`), and an ID that no store ties to a number, or that
two stores tie to different ones, has none and stays in the gate alone.

Two kinds are found. A **fresh** tie belongs to an identity this run offers to label: it is written
with the confirmation of its person's line. A **newly given** tie belongs to an identity that
already has a label and has no tie to this number yet: it is listed on its person's line and
written with that line's confirmation, never by itself.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from glovebox.access import LabelTie
from glovebox.contacts.plan import join_key
from glovebox.suggest.events import Links
from glovebox.suggest.ranking import Ranked
from glovebox.suggest.unmatched import Candidate


@dataclass(frozen=True)
class TieLine:
    """The labeled IDs of one person that a store now ties to the person's number."""

    person: str  # the card's name
    key: frozenset[str]  # the identities of the card: no two people share one
    ties: tuple[LabelTie, ...]


def card_identity_of(identity: str, links: Links) -> str | None:
    """The number a store ties the messenger-only `identity` to, or None: a number, an address
    or a WhatsApp ID of a number is a spelling of a card identity and needs no tie."""
    if join_key(identity) is not None:
        return None
    number = links.number_of(identity)
    return number if number is not None and join_key(number) == number else None


def fresh_ties(
    ranked: Iterable[Ranked], candidates: Iterable[Candidate], links: Links
) -> dict[str, str]:
    """Each messenger-only identity this run could write, with the card identity it was found
    beside: for a person on a card the other IDs of their chats, tied to a number of the card,
    and for a person on no card the IDs of the candidate, tied to its number."""
    found: dict[str, str] = {}
    for entry in ranked:
        for identity in entry.chat_ids:
            target = card_identity_of(identity, links)
            if target is not None and target in entry.person.matching:
                found[identity] = target
    for candidate in candidates:
        for identity in candidate.identities:
            target = card_identity_of(identity, links)
            if target is not None and target == candidate.number:
                found[identity] = target
    return found


def newly_given(
    ranked: Iterable[Ranked],
    links: Links,
    labels: Mapping[str, str],
    known: Collection[tuple[str, str]],
) -> list[TieLine]:
    """The labeled IDs of each person that a store ties to a number of the person's card and
    that have no tie to it yet, a line for each person who has any. `known` are the ties the
    gate holds."""
    lines: list[TieLine] = []
    for entry in ranked:
        ties = tuple(
            LabelTie(identity, target, labels[identity])
            for identity in entry.labeled_ids
            if (target := card_identity_of(identity, links)) is not None
            and target in entry.person.matching
            and (identity, target) not in known
        )
        if ties:
            lines.append(TieLine(entry.person.label, entry.person.matching, ties))
    return lines


def ties_for(
    confirmed: Iterable[tuple[str, Sequence[str]]], fresh: Mapping[str, str]
) -> list[LabelTie]:
    """The ties of the identities confirmed under their labels."""
    return [
        LabelTie(identity, fresh[identity], label)
        for label, identities in confirmed
        for identity in identities
        if identity in fresh
    ]
