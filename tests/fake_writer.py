"""A fake of the writes to Contacts (GLB-3.07): the `CardWriter` over a `FakeBook`, so that what a
save leaves in Contacts is what the next read of the book shows.

It records every call and every save request, so that a test can say what was asked (each save
names the pinned container, a card holds nothing but what is permitted, no private ID is in any
save), and it fails a chosen save the ways a framework can: refusing it, doing part of it, doing
all of it and still answering no, raising, being interrupted, or answering yes and doing nothing.
Nothing in it touches Contacts.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import count

from glovebox.contacts.card import Card
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.writer_api import (
    GROUP_NAME,
    AddCard,
    AddGroup,
    GroupRecord,
    NewCard,
    Saved,
    SaveRequest,
    WriterFailed,
)
from tests.fake_book import FakeBook

PIN = "CONTAINER-OF-THE-PIN"

# How a save fails. Each is a thing a framework can do and nothing proves it cannot.
REFUSED = "refused"  # does nothing, answers no
PARTIAL = "partial"  # adds the card but not its place in the group, answers no
LOST = "lost"  # does all of it and answers no
RAISES = "raises"  # does nothing and raises
INTERRUPTED = "interrupted"  # does all of it and is interrupted before answering
INTERRUPTED_BEFORE = "interrupted_before"  # is interrupted before doing anything
OUTSIDE = "outside"  # adds the card, not its place in the group, and answers yes
SILENT = "silent"  # answers yes and does nothing


@dataclass
class FakeWriter:
    book: FakeBook
    container: str = PIN
    groups_named: list[str] = field(default_factory=lambda: [GROUP_NAME])
    # Save number (counting the group's) -> how it fails.
    fails: dict[int, str] = field(default_factory=dict)
    # Save number -> something that happens as that save begins: the world moving under a run.
    before_save: dict[int, Callable[[], None]] = field(default_factory=dict)
    is_default: bool = False
    extra_cards: int = 0  # cards the container is said to hold besides the book's

    def __post_init__(self) -> None:
        self.saves: list[SaveRequest] = []
        self.calls: list[str] = []
        self.made: list[NewCard] = []
        self._groups: dict[str, str] = {}
        self._members: dict[str, set[str]] = {}
        for name in self.groups_named:
            self._add_group(name)
        self._ids = count(1)

    def _add_group(self, name: str) -> str:
        identifier = f"group-{len(self._groups) + 1}"
        self._groups[identifier] = name
        self._members[identifier] = set()
        return identifier

    # -- the interface

    def containers(self) -> Sequence[ContainerRecord]:
        self.calls.append("containers")
        cards = len(self.book.holds()) + self.extra_cards
        return [ContainerRecord(self.container, "local", cards, len(self._groups), self.is_default)]

    def groups(self, container: str) -> Sequence[GroupRecord]:
        self.calls.append(f"groups:{container}")
        return [GroupRecord(identifier, name) for identifier, name in self._groups.items()]

    def members(self, group: str) -> frozenset[str]:
        self.calls.append("members")
        return frozenset(self._members[group])

    def save(self, request: SaveRequest) -> Saved:
        self.saves.append(request)
        number = len(self.saves)
        self.calls.append(f"save:{number}")
        if (move := self.before_save.get(number)) is not None:
            move()
        how = self.fails.get(number)
        if how == INTERRUPTED_BEFORE:
            raise KeyboardInterrupt
        if how == RAISES:
            raise WriterFailed
        if how in (REFUSED, SILENT):
            return Saved(ok=how == SILENT)
        for operation in request.operations:
            if isinstance(operation, AddGroup):
                self._add_group(operation.name)
            elif isinstance(operation, AddCard):
                self._add_card(operation, in_group=how not in (PARTIAL, OUTSIDE))
        if how == INTERRUPTED:
            raise KeyboardInterrupt
        return Saved(ok=how not in (PARTIAL, LOST))

    # -- what a save does

    def _add_card(self, operation: AddCard, *, in_group: bool) -> None:
        identifier = f"card-{next(self._ids)}"
        card = operation.card
        self.made.append(card)
        self.book.add(
            Card(
                given_name=card.given,
                family_name=card.family,
                emails=card.emails,
                numbers=card.numbers,
                marked=bool(card.marker.note or card.marker.day),
            )
        )
        if in_group and operation.group is not None:
            self._members[operation.group].add(identifier)

    # -- what a test asks

    def group_count(self) -> int:
        return len(self._groups)

    def member_count(self) -> int:
        return sum(len(members) for members in self._members.values())
