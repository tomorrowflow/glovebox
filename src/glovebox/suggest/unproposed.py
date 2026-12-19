"""The people on a card that the plan did not propose (GLB-2.02).

Two kinds of line, with the same standing as a proposed person (contact days, received, score):
a **person** the operator wrote to on at least one day who is not in the list within `--top`,
either eligible and ranked below the cut, or not eligible, and an **identity that two or more
cards share**, which `people.resolve` drops from all of them. Each says why it was not proposed;
the operator decides per line, and nothing here is written in bulk or under `--yes`.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from glovebox.suggest import find
from glovebox.suggest.events import Event, Links
from glovebox.suggest.ranking import Ranked, Standing, standing_of
from glovebox.suggest.unmatched import recorded_ids


@dataclass(frozen=True)
class Unproposed:
    """A person of the address book who is not in the list within `--top`."""

    prefix: ClassVar[str] = "c"  # the tag of its lines in the plan: `c1`
    label: str  # the card's name
    identities: tuple[str, ...]  # what a label would be written under: no label yet
    # The identities of the card, with or without a label: found by, never written. The
    # other IDs of the person's chats are in `identities` only.
    held: tuple[str, ...]
    standing: Standing
    reason: str  # why the person was not proposed, in the words of the plan

    @property
    def every(self) -> tuple[str, ...]:
        """All the identities of the person, labeled or to be labeled, sorted."""
        return tuple(sorted({*self.held, *self.identities}))

    def matches(self, text: str, country_code: str | None) -> bool:
        """Whether `text` names the person: part of the name, of an identity (one that already
        has a label too) or of its digits."""
        return find.matches(text, country_code, [self.label, *self.every], self.every)


@dataclass(frozen=True)
class SharedIdentity:
    """Identities of one number (or one address) that two or more cards hold."""

    prefix: ClassVar[str] = "s"
    identities: tuple[str, ...]  # what a label would be written under: no label yet, sorted
    # The identities the cards share, with or without a label: shown and found by, never written.
    held: tuple[str, ...]
    names: tuple[str, ...]  # the distinct names of the cards that hold them, in book order
    cards: int  # how many cards hold them
    standing: Standing

    @property
    def every(self) -> tuple[str, ...]:
        """All the identities of the line, shared or to be labeled, sorted: what it shows."""
        return tuple(sorted({*self.held, *self.identities}))

    def matches(self, text: str, country_code: str | None) -> bool:
        """Whether `text` names the identities, shared or to be labeled: part of one, of their
        digits or of the name of a card that holds them."""
        return find.matches(text, country_code, [*self.every, *self.names], self.every)


def not_proposed(ranked: Sequence[Ranked], top: int) -> list[Unproposed]:
    """The people with an identity to label and at least one contact day who are not among the
    first `top` eligible ones: those ranked below the cut, then those who are not eligible,
    each best score first. Someone who only wrote to the operator has no contact day."""
    unlabeled = [entry for entry in ranked if not entry.person.labeled and entry.contact_days]
    eligible = [entry for entry in unlabeled if entry.eligible]
    below = [
        _unproposed(entry, f"eligible: rank {place}, below --top {top}")
        for place, entry in enumerate(eligible, start=1)
        if place > top
    ]
    ineligible = [
        _unproposed(entry, f"not eligible: {entry.standing.ineligible_reason}")
        for entry in unlabeled
        if not entry.eligible
    ]
    return below + ineligible


def _unproposed(entry: Ranked, reason: str) -> Unproposed:
    held = tuple(sorted(entry.person.matching))
    return Unproposed(entry.person.label, entry.identities, held, entry.standing, reason)


def find_shared(
    unowned: Iterable[Event],
    links: Links,
    labels: Mapping[str, str],
    on_cards: Collection[str],
    shared: Mapping[str, Sequence[str]],
    now: datetime,
) -> list[SharedIdentity]:
    """The shared identities with at least one contact day. An event belongs to a shared
    identity by its own identity or by the number the sources tie it to, as for a person; the
    identities that are written are those that have no label, the other IDs of the chats that
    recorded the events included (a sender ID, a LID joined to the number); the shared ones are
    kept apart, labeled or not, so that the line shows and is found by them. `shared` is each
    shared identity with the names of the cards that hold it."""
    events = list(unowned)
    groups: defaultdict[str, list[Event]] = defaultdict(list)
    for event in events:
        number = links.number_of(event.identity)
        if event.identity in shared or number in shared:
            groups[number or event.identity].append(event)
    chats = {event.identity for event in events}
    found = []
    for key, own in groups.items():
        held = [i for i in shared if (links.number_of(i) or i) == key]
        recorded = recorded_ids(own, links, chats, on_cards, key)
        identities = sorted(
            i for i in {*held, *recorded} if i not in labels and (i in shared or i not in on_cards)
        )
        standing = standing_of(own, now)
        if not identities or not standing.contact_days:
            continue
        holders = [shared[i] for i in held]
        found.append(
            SharedIdentity(
                tuple(identities),
                tuple(sorted(held)),
                tuple(dict.fromkeys(name for cards in holders for name in cards)),
                max(len(cards) for cards in holders),
                standing,
            )
        )
    return found


def in_order(entries: Iterable[Unproposed | SharedIdentity]) -> list[Unproposed | SharedIdentity]:
    """The eligible ones first, then the others, each group best score first."""

    def key(entry: Unproposed | SharedIdentity) -> tuple[bool, float, str]:
        who = entry.label if isinstance(entry, Unproposed) else entry.every[0]
        return (not entry.standing.eligible, -entry.standing.score, who)

    return sorted(entries, key=key)
