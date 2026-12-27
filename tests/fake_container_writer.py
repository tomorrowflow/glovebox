"""A fake of the writes to Contacts over the containers of `tests/fake_framework.py` (GLB-4.04): the
`CardWriter` of the sync's candidate cards, so that what a save leaves is what the framework's next
read, the updater's proof and the book as stored all show.

It records every save request, so that a test can say what was asked (each save names the pinned
container, a candidate card holds nothing but what is permitted, no private ID is in any save), and
it fails a chosen save the ways a framework can, as `tests/fake_writer.py` does: refusing it, doing
part of it, doing all of it and still answering no, raising, being interrupted, or answering yes and
doing nothing. A card saved with a hint is a card that carries one (`FakeContainer.hinted`). Nothing
in it touches Contacts.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import count

from glovebox.contacts.card import Card
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.writer_api import (
    AddCard,
    AddGroup,
    GroupRecord,
    NewCard,
    Saved,
    SaveRequest,
    WriterFailed,
)
from tests.fake_framework import FakeContainer, FakeGroup
from tests.fake_writer import (
    INTERRUPTED,
    INTERRUPTED_BEFORE,
    LOST,
    OUTSIDE,
    PARTIAL,
    RAISES,
    REFUSED,
    SILENT,
)

__all__ = [
    "INTERRUPTED",
    "INTERRUPTED_BEFORE",
    "LOST",
    "OUTSIDE",
    "PARTIAL",
    "RAISES",
    "REFUSED",
    "SILENT",
    "ContainerWriter",
]


@dataclass
class ContainerWriter:
    container: FakeContainer
    # Save number (counting the group's) -> how it fails.
    fails: dict[int, str] = field(default_factory=dict)
    # Save number -> something that happens as that save begins: the world moving under a run.
    before_save: dict[int, Callable[[], None]] = field(default_factory=dict)
    # What a CardDAV container does to a card on its way through the server (GLB-4.06): the card as
    # the next read shows it, and whether the hint is read back at all.
    normalise: Callable[[Card], Card] | None = None
    keeps_hint: bool = True

    def __post_init__(self) -> None:
        self.saves: list[SaveRequest] = []
        self.made: list[NewCard] = []
        self.calls: list[str] = []
        self._ids = count(1)

    def containers(self) -> Sequence[ContainerRecord]:
        self.calls.append("containers")
        return [self.container.record()]

    def groups(self, container: str) -> Sequence[GroupRecord]:
        self.calls.append(f"groups:{container}")
        return [GroupRecord(group.identifier, group.name) for group in self.container.named]

    def members(self, group: str) -> frozenset[str]:
        self.calls.append("members")
        return frozenset(
            member
            for each in self.container.named
            if each.identifier == group
            for member in each.members
        )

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
                self.container.named.append(
                    FakeGroup(self.container.fresh("group"), operation.name)
                )
            elif isinstance(operation, AddCard):
                self._add_card(operation, in_group=how not in (PARTIAL, OUTSIDE))
        if how == INTERRUPTED:
            raise KeyboardInterrupt
        return Saved(ok=how not in (PARTIAL, LOST))

    def _add_card(self, operation: AddCard, *, in_group: bool) -> None:
        card = operation.card
        self.made.append(card)
        stored = Card(
            given_name=card.given,
            family_name=card.family,
            emails=card.emails,
            numbers=card.numbers,
            marked=bool(card.marker.note or card.marker.day),
        )
        identifier = self.container.add(
            stored if self.normalise is None else self.normalise(stored)
        )
        if card.hint is not None and self.keeps_hint:
            self.container.hinted.add(identifier)
        if in_group and operation.group is not None:
            for group in self.container.named:
                if group.identifier == operation.group:
                    group.members.append(identifier)
