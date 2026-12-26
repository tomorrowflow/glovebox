"""The plan of `glovebox contacts handover` (GLB-4.03, `docs/prd/contacts-sync.md`, "The handover"),
computed from one read.

Everything here is a pure function of its arguments: no Contacts, no database, no terminal. The
handover hands the operator's own **adopted** cards over to Glovebox: it adds the mark `added by
Glovebox` to the adopted cards of the pinned container that do not carry it, so that the sync may
later add numbers and addresses to them, and it offers a duplicates group for each set of cards
that share a number or an address when at least one of them carries the mark. The two lists are
decided here and nothing else:

* **adopted** is the rule of `label import` (`plan.find_adoption`): a card that holds an
  identity that only it holds and that the gate has a label for, or that a messenger-only
  identity of the gate is tied to alone. A card is never adopted for its name;
* **to mark** are the adopted cards of the pinned container that carry no mark, and only those:
  an adopted card of another container is counted and never marked, because every write is made
  in the one pinned container, and a card that carries the mark is never offered twice;
* **sets** are the duplicates sets of `contacts duplicates` that may be grouped and in which a card
  carries the mark *when the run begins*; one of which a group named `Glovebox: duplicates N` holds
  at least two cards already is not offered another;
* two or more cards of **one label** that no set joins are counted for the operator's eye and
  never joined: nothing is joined by a name.

Without `names` (not a terminal) the plan is counts and fixed words, so that no name, number,
address or identifier of a card leaves the terminal.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from glovebox.contacts.card import card_label, card_name
from glovebox.contacts.duplicates import DuplicateSet, Fate, find_duplicates, member_name
from glovebox.contacts.framework_api import StoredCard
from glovebox.contacts.group_book import GroupRead
from glovebox.contacts.plan import Adoption, find_adoption
from glovebox.label_import import shown


@dataclass(frozen=True)
class ToMark:
    """An adopted card of the pinned container that carries no mark."""

    identifier: str  # the framework's, never shown
    name: str  # for the terminal; empty for a card with no name


@dataclass(frozen=True)
class SharedLabel:
    """One label that two or more of the cards that are marked or adopted carry, with no set that
    joins them all. A count for the operator's eye: nothing is joined by it."""

    label: str  # for the terminal
    cards: int


@dataclass(frozen=True)
class HandoverPlan:
    container: str
    cards_read: int
    region: str | None
    unreadable: int  # cards that could not be read: they are in no list
    national: int  # numbers in national form that no default region joined
    adopted_marked: int
    adopted_unmarked: int
    to_mark: tuple[ToMark, ...]
    elsewhere: int  # adopted, unmarked, in another container: counted, never marked
    sets: tuple[DuplicateSet, ...]  # that may be grouped and have a card that carries the mark
    offered: tuple[DuplicateSet, ...]  # of those, the ones no group holds yet
    ungrouped: int  # sets with a marked card that are not grouped: too many cards, or not here
    gate_only: int  # numbers and addresses the gate labels that no card holds
    shared_labels: tuple[SharedLabel, ...]
    taken: tuple[str, ...]  # the names of the groups of a reserved name that are there now

    @property
    def adopted(self) -> int:
        return self.adopted_marked + self.adopted_unmarked

    @property
    def empty(self) -> bool:
        """Nothing for the operator to answer."""
        return not (self.to_mark or self.offered)


class _Split(NamedTuple):
    readable: list[StoredCard]
    adoption: Adoption
    to_mark: list[ToMark]  # adopted, in the pinned container, unmarked
    marked: int  # adopted cards that carry the mark
    elsewhere: int  # adopted, unmarked, in another container


def _split_adopted(
    read: GroupRead,
    labeled: Collection[str],
    ties: Sequence[tuple[str, str]],
    country_code: str | None,
) -> _Split:
    """The readable cards of `read`, their adoption and which of the adopted cards may be marked:
    the one place that says so."""
    readable = [stored for stored in read.cards if stored.card.problem is None]
    adoption = find_adoption([stored.card for stored in readable], labeled, ties, country_code)
    to_mark: list[ToMark] = []
    marked = elsewhere = 0
    for place in adoption.adopted:
        stored = readable[place]
        if stored.card.marked:
            marked += 1
        elif stored.container == read.pinned:
            to_mark.append(ToMark(stored.identifier, card_name(stored.card) or ""))
        else:
            elsewhere += 1
    return _Split(readable, adoption, to_mark, marked, elsewhere)


def cards_to_mark(
    read: GroupRead,
    labeled: Collection[str],
    ties: Sequence[tuple[str, str]],
    country_code: str | None,
) -> tuple[ToMark, ...]:
    """The cards that may be marked as `read` shows them now: adopted, in the pinned container,
    readable and unmarked. The marking run asks it again on every fresh read, so that a card that
    stopped qualifying since the plan was shown is not marked (`marking.CardMarker.mark`)."""
    return tuple(_split_adopted(read, labeled, ties, country_code).to_mark)


def plan_handover(
    read: GroupRead,
    labeled: Collection[str],
    ties: Sequence[tuple[str, str]],
    country_code: str | None,
    region: str | None,
) -> HandoverPlan:
    """What the handover offers for the cards of `read` (read with its groups' members). `labeled`
    are the identities the gate holds a label for and `ties` its ties. `region` is only the word
    the plan shows; `country_code` is what joins a number in national form."""
    readable, adoption, to_mark, marked, elsewhere = _split_adopted(
        read, labeled, ties, country_code
    )
    found = find_duplicates(read, labeled, ties, country_code)
    carrying = [each for each in found.sets if any(member.marked for member in each.members)]
    sets = tuple(each for each in carrying if each.fate is Fate.GROUP)
    held = tuple(read.members.values())
    offered = tuple(
        each
        for each in sets
        if not any(len({member.identifier for member in each.here} & group) >= 2 for group in held)
    )

    # The cards of one set are joined; every other card stands alone, so that two cards of one
    # label count when something other than a set would have to join them.
    joined = {
        member.identifier: ("set", str(each.number))
        for each in found.sets
        for member in each.members
    }
    labels: dict[str, list[tuple[bool, tuple[str, str]]]] = {}
    for place in sorted({*adoption.adopted, *(n for n, s in enumerate(readable) if s.card.marked)}):
        stored = readable[place]
        label = card_label(stored.card)
        if label is not None:
            where = joined.get(stored.identifier, ("card", stored.identifier))
            labels.setdefault(label, []).append((stored.card.marked, where))
    shared_labels = tuple(
        SharedLabel(label, len(each))
        for label, each in sorted(labels.items())
        if any(carries for carries, _ in each) and len({where for _, where in each}) > 1
    )

    return HandoverPlan(
        container=read.container,
        cards_read=len(read.cards),
        region=region,
        unreadable=len(read.cards) - len(readable),
        national=found.national,
        adopted_marked=marked,
        adopted_unmarked=len(to_mark) + elsewhere,
        to_mark=tuple(to_mark),
        elsewhere=elsewhere,
        sets=sets,
        offered=offered,
        ungrouped=len(carrying) - len(sets),
        gate_only=sum(1 for key in adoption.rows if not adoption.owners.get(key)),
        shared_labels=shared_labels,
        taken=tuple(group.name for group in read.earlier),
    )


def lines_of(plan: HandoverPlan, *, names: bool) -> list[str]:
    """The plan as the operator reads it. Without `names` (not a terminal) it is counts and fixed
    words and nothing else."""
    where = plan.container
    region = f"region {plan.region}" if plan.region else "no default region"
    lines = [
        f"contacts: {where}, {plan.cards_read} cards read, {region}",
        f"adopted cards: {plan.adopted} ({plan.adopted_marked} carry the mark, "
        f"{plan.adopted_unmarked} do not)",
        "duplicates groups for marked cards that share a number or address with another card "
        f"({len(plan.sets)} sets, {len(plan.sets) - len(plan.offered)} have a group)",
        f" to mark as writable by Glovebox ({len(plan.to_mark)})",
        f" in another container, not marked ({plan.elsewhere})",
        f"kept as they are: {plan.gate_only} numbers or addresses in the gate only",
        "same label on a marked card and another adopted card, not joined "
        f"({len(plan.shared_labels)})",
    ]
    if plan.ungrouped:
        lines.append(f"sets with a marked card that are not grouped: {plan.ungrouped}")
    if plan.unreadable:
        lines.append(f"cards that could not be read, in no list: {plan.unreadable}")
    if plan.national:
        lines.append(f"numbers in national form, not joined (no default_region): {plan.national}")
    if not names:
        return lines
    for each in plan.offered:
        who = ", ".join(member_name(member) for member in each.members)
        lines.append(f"set {each.number} ({who}): no group yet")
    for shared in plan.shared_labels:
        lines.append(f"same label on {shared.cards} cards: {shown(shared.label)}")
    for card in plan.to_mark:
        lines.append(f"to mark: {shown(card.name) if card.name else '(no name)'}")
    return lines
