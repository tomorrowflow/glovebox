"""The sets of duplicate cards, computed from one read (GLB-3.08,
`docs/prd/contacts-source-of-truth.md`, "`glovebox contacts duplicates`").

Everything here is a pure function of its arguments: no Contacts, no database, no terminal.
Two cards belong together when they share a phone number (E.164, a number in national form read
in the default region) or a canonical mail address, or when the gate ties one messenger-only
identity to identities on both. A set is everything connected that way, a card is in one set
only, and nothing is joined by a name. A set of more than `MAX_SET` cards is a shared identity (a
family's landline, a company's switchboard) and gets no group; a set with fewer than two cards in
the pinned container is listed and not grouped, since a group holds the cards of that container
only.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import Enum

from glovebox.contacts.card import card_name
from glovebox.contacts.framework_api import GroupRecord
from glovebox.contacts.group_book import GroupRead, NewGroup
from glovebox.contacts.identities import card_identities
from glovebox.contacts.plan import join_key, needs_region
from glovebox.label_import import E164, shown

MAX_SET = 5
SAME_NUMBER, SAME_ADDRESS, SAME_MESSENGER = (
    "same number",
    "same address",
    "same messenger identity",
)
REASONS = (SAME_NUMBER, SAME_ADDRESS, SAME_MESSENGER)
NO_NAME = "(no name)"


class Fate(Enum):
    GROUP = "can be grouped"  # becomes a group, if the operator says so
    SHARED = "shared identity: too many cards, no group"
    ELSEWHERE = "not grouped: fewer than two of its cards are in this container"


@dataclass(frozen=True)
class Member:
    identifier: str  # the framework's, never shown
    name: str
    here: bool  # in the pinned container
    marked: bool = False  # carries the mark `added by Glovebox` (the handover's sets, GLB-4.03)


@dataclass(frozen=True)
class Connection:
    """Cards of a set that share one thing: `members` are places in `DuplicateSet.members`."""

    reason: str
    members: tuple[int, ...]


@dataclass(frozen=True)
class DuplicateSet:
    number: int  # its place in the plan; a set that is skipped leaves a gap in the groups' names
    members: tuple[Member, ...]
    connections: tuple[Connection, ...]

    @property
    def here(self) -> tuple[Member, ...]:
        return tuple(member for member in self.members if member.here)

    @property
    def fate(self) -> Fate:
        if len(self.members) > MAX_SET:
            return Fate.SHARED
        if len(self.here) < 2:
            return Fate.ELSEWHERE
        return Fate.GROUP

    @property
    def group(self) -> NewGroup:
        return NewGroup(self.number, tuple(member.identifier for member in self.here))


@dataclass(frozen=True)
class DuplicatesPlan:
    container: str
    cards_read: int
    unreadable: int  # cards that could not be read: they are in no set
    national: int  # numbers in national form that no default region joined
    sets: tuple[DuplicateSet, ...]
    earlier: tuple[GroupRecord, ...]  # the groups of a reserved name that are there now

    @property
    def groupable(self) -> tuple[DuplicateSet, ...]:
        return tuple(each for each in self.sets if each.fate is Fate.GROUP)

    @property
    def cards_in_sets(self) -> int:
        return sum(len(each.members) for each in self.sets)


def find_duplicates(
    read: GroupRead,
    labeled: Collection[str],
    ties: Sequence[tuple[str, str]],
    country_code: str | None,
) -> DuplicatesPlan:
    """The sets of `read`'s cards. `labeled` are the identities the gate holds a label for and
    `ties` its ties (a messenger-only identity and the card identity it was found beside); a tie
    of an identity that has no label any more is no evidence."""
    cards = [stored for stored in read.cards if stored.card.problem is None]
    owners: dict[str, list[int]] = {}  # card identity -> the cards that hold it
    for place, stored in enumerate(cards):
        for found in card_identities(stored.card, country_code):
            if join_key(found.value) == found.value:
                owners.setdefault(found.value, []).append(place)

    bundles: list[tuple[str, tuple[int, ...]]] = [
        (SAME_NUMBER if E164.fullmatch(identity) else SAME_ADDRESS, tuple(places))
        for identity, places in sorted(owners.items())
        if len(places) > 1
    ]
    tied: dict[str, set[int]] = {}  # messenger-only identity -> the cards it was found beside
    for identity, card_identity in ties:
        if identity in labeled and join_key(identity) is None:
            tied.setdefault(identity, set()).update(
                owners.get(join_key(card_identity) or card_identity, ())
            )
    bundles += [
        (SAME_MESSENGER, tuple(sorted(places))) for places in tied.values() if len(places) > 1
    ]
    bundles.sort(key=lambda bundle: (REASONS.index(bundle[0]), bundle[1]))

    parent = list(range(len(cards)))

    def root(place: int) -> int:
        while parent[place] != place:
            parent[place] = parent[parent[place]]
            place = parent[place]
        return place

    for _, places in bundles:
        for other in places[1:]:
            parent[root(other)] = root(places[0])
    components: dict[int, list[int]] = {}
    for place in range(len(cards)):
        components.setdefault(root(place), []).append(place)
    joined = sorted((places for places in components.values() if len(places) > 1), key=min)

    sets: list[DuplicateSet] = []
    for number, component in enumerate(joined, start=1):
        at = {place: index for index, place in enumerate(component)}
        members = tuple(
            Member(
                cards[place].identifier,
                card_name(cards[place].card) or "",
                cards[place].container == read.pinned,
                cards[place].card.marked,
            )
            for place in component
        )
        connections = dict.fromkeys(
            Connection(reason, tuple(at[place] for place in held))
            for reason, held in bundles
            if held[0] in at
        )
        sets.append(DuplicateSet(number, members, tuple(connections)))
    national = (
        0
        if country_code is not None
        else sum(needs_region(number) for stored in cards for number in stored.card.numbers)
    )
    return DuplicatesPlan(
        container=read.container,
        cards_read=len(read.cards),
        unreadable=len(read.cards) - len(cards),
        national=national,
        sets=tuple(sets),
        earlier=read.earlier,
    )


def lines_of(plan: DuplicatesPlan, *, names: bool, cleanup: bool = False) -> list[str]:
    """The plan as the operator reads it. Without `names` (not a terminal) it is the number of
    sets, of cards in them and of earlier groups and nothing else, so that no name, number,
    address or ID of a card leaves the terminal."""
    if cleanup:
        return [f"earlier groups: {len(plan.earlier)}"]
    lines = []
    if names:
        lines.append(f"contacts: {shown(plan.container)}, {plan.cards_read} cards read")
    lines += [
        f"sets: {len(plan.sets)}",
        f"cards in sets: {plan.cards_in_sets}",
        f"earlier groups: {len(plan.earlier)}",
    ]
    if not names:
        return lines
    if plan.unreadable:
        lines.append(f"cards that could not be read, in no set: {plan.unreadable}")
    if plan.national:
        lines.append(f"numbers in national form, not joined (no default_region): {plan.national}")
    for each in plan.sets:
        lines += _set_lines(each)
    return lines


def _set_lines(each: DuplicateSet) -> list[str]:
    lines = [f"set {each.number}: {len(each.members)} cards, {each.fate.value}"]
    lines += [
        f"  {member_name(member)}{'' if member.here else ' (another account)'}"
        for member in each.members
    ]
    for connection in each.connections:
        who = ", ".join(member_name(each.members[place]) for place in connection.members)
        lines.append(f"  {connection.reason}: {who}")
    return lines


def member_name(member: Member) -> str:
    """The card's name for the terminal, cut and with no control character, or `(no name)`."""
    return shown(member.name) if member.name else NO_NAME
