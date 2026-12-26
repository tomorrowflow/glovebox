"""A fake of the update that marks a card (GLB-4.03): the `CardUpdater` over the `FakeContainer`s of
`tests/fake_framework.py`, so that what a save leaves in Contacts is what the next read shows.

It keeps the contract of `updater_api.py`: a card is looked up in the container it is given and
refused if that container does not hold it or it carries the mark already, and the only thing a
save changes is that one date. It records every save, so that a test can say what was asked (each
save names the pinned container, no card of another container is ever saved, no card is saved
twice), and it fails a chosen save the ways a framework can: refusing it, doing part of it and
more, doing all of it and still answering no, raising, being interrupted, or answering yes and
doing nothing. Nothing in it touches Contacts.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date

from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.updater_api import Saved, UpdaterFailed
from tests.fake_framework import FakeContainer

# How a save fails. Each is a thing a framework can do and nothing proves it cannot.
REFUSED = "refused"  # does nothing, answers no
PARTIAL = "partial"  # marks the card and takes its first number off, answers no
LOST = "lost"  # marks the card and answers no
RAISES = "raises"  # does nothing and raises
INTERRUPTED = "interrupted"  # marks the card and is interrupted before answering
INTERRUPTED_BEFORE = "interrupted_before"  # is interrupted before doing anything
SILENT = "silent"  # answers yes and does nothing
STRAY = "stray"  # marks the card, changes its nickname too, and answers yes


@dataclass
class FakeUpdater:
    containers_held: Sequence[FakeContainer]
    # Save number (counting from 1) -> how it fails.
    fails: dict[int, str] = field(default_factory=dict)
    # Save number -> something that happens as that save begins: the world moving under a run.
    before_save: dict[int, Callable[[], None]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.saves: list[tuple[str, str, date]] = []
        self.calls: list[str] = []

    def containers(self) -> Sequence[ContainerRecord]:
        self.calls.append("containers")
        return [each.record() for each in self.containers_held]

    def add_marker(self, container: str, card: str, day: date) -> Saved:
        self.saves.append((container, card, day))
        number = len(self.saves)
        self.calls.append(f"save:{number}")
        if (move := self.before_save.get(number)) is not None:
            move()
        how = self.fails.get(number)
        if how == INTERRUPTED_BEFORE:
            raise KeyboardInterrupt
        if how == RAISES:
            raise UpdaterFailed
        held = [each for each in self.containers_held if container and each.identifier == container]
        if not held or card not in held[0].ids or held[0].cards[held[0].ids.index(card)].marked:
            raise UpdaterFailed
        if how in (REFUSED, SILENT):
            return Saved(ok=how == SILENT)
        at = held[0].ids.index(card)
        current = held[0].cards[at]
        changed = replace(current, marked=True)
        if how == PARTIAL:
            changed = replace(changed, numbers=current.numbers[1:])
        if how == STRAY:
            changed = replace(changed, nickname="SENTINEL-CHANGED")
        held[0].cards[at] = changed
        if how == INTERRUPTED:
            raise KeyboardInterrupt
        return Saved(ok=how not in (PARTIAL, LOST))

    def saved_cards(self) -> list[str]:
        """The identifiers of the cards that a save was asked for, in order."""
        return [card for _, card, _ in self.saves]
