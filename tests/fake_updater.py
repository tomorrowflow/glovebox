"""A fake of the updater that marks a card and adds it to a group (GLB-4.03): the `CardUpdater` over
the `FakeContainer`s of `tests/fake_framework.py`, so that what a call leaves in Contacts is what
the next read shows.

It keeps the contract of `updater_api.py`: a card is looked up in the container it is given and
refused if that container does not hold it, a group is refused unless that container holds it under
a reserved name, and the only thing a call changes is that one date or one membership. It records
every call, so that a test can say what was asked (each call names the pinned container, no card of
another container is ever changed, no card is marked twice), and it fails a chosen call the ways a
framework or an application can: refusing it, doing part of it and more, doing all of it and still
answering no, raising, being interrupted, or answering yes and doing nothing. Marks fail by `fails`
and `before_save`, memberships by `group_fails` and `before_join`, each counting its own calls from
1. Nothing in it touches Contacts.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from glovebox.contacts.framework_api import RESERVED_GROUP
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.updater_api import Saved, UpdaterFailed
from glovebox.contacts.writer_api import CONFIRM_GROUP_NAME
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
LATE = "late"  # does all of it, and answers no, as `LOST` does: the book shows it done

# The operations of GLB-4.04 count their own calls from 1: "identities", "leave" and "unhint".
IDENTITIES, LEAVE, UNHINT = "identities", "leave", "unhint"


@dataclass
class FakeUpdater:
    containers_held: Sequence[FakeContainer]
    # Save number (counting from 1) -> how it fails.
    fails: dict[int, str] = field(default_factory=dict)
    # Save number -> something that happens as that save begins: the world moving under a run.
    before_save: dict[int, Callable[[], None]] = field(default_factory=dict)
    # The same for the memberships: join number -> how it fails, and what happens as it begins.
    group_fails: dict[int, str] = field(default_factory=dict)
    before_join: dict[int, Callable[[], None]] = field(default_factory=dict)

    # The calls of GLB-4.04: operation -> call number -> how it fails, and what happens as it
    # begins (the world moving under a run).
    op_fails: dict[str, dict[int, str]] = field(default_factory=dict)
    op_before: dict[str, dict[int, Callable[[], None]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.saves: list[tuple[str, str, date]] = []
        self.joins: list[tuple[str, str, str]] = []
        self.calls: list[str] = []
        self.additions: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = []
        self.leaves: list[tuple[str, str, str]] = []
        self.unhints: list[tuple[str, str]] = []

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
        if not held or card not in held[0].ids:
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

    def add_to_group(self, container: str, group: str, card: str) -> Saved:
        self.joins.append((container, group, card))
        number = len(self.joins)
        self.calls.append(f"join:{number}")
        if (move := self.before_join.get(number)) is not None:
            move()
        how = self.group_fails.get(number)
        if how == INTERRUPTED_BEFORE:
            raise KeyboardInterrupt
        if how == RAISES:
            raise UpdaterFailed
        held = [each for each in self.containers_held if container and each.identifier == container]
        named = [g for each in held for g in each.named if g.identifier == group]
        if (
            not held
            or card not in held[0].ids
            or not named
            or not RESERVED_GROUP.fullmatch(named[0].name)
        ):
            raise UpdaterFailed
        if how in (REFUSED, SILENT):
            return Saved(ok=how == SILENT)
        if card not in named[0].members:
            named[0].members.append(card)
        if how == INTERRUPTED:
            raise KeyboardInterrupt
        return Saved(ok=how != LOST)

    def saved_cards(self) -> list[str]:
        """The identifiers of the cards that a save was asked for, in order."""
        return [card for _, card, _ in self.saves]

    # -- the operations of GLB-4.04

    def _begin(self, operation: str, record: list[Any], entry: Any) -> str | None:
        """Count the call, run what a test moved at its start, and say how it fails; an
        interruption before anything is done is raised here."""
        record.append(entry)
        number = len(record)
        self.calls.append(f"{operation}:{number}")
        if (move := self.op_before.get(operation, {}).get(number)) is not None:
            move()
        how = self.op_fails.get(operation, {}).get(number)
        if how == INTERRUPTED_BEFORE:
            raise KeyboardInterrupt
        if how == RAISES:
            raise UpdaterFailed
        return how

    def _container(self, container: str, card: str) -> FakeContainer:
        held = [each for each in self.containers_held if container and each.identifier == container]
        if not held or card not in held[0].ids:
            raise UpdaterFailed
        return held[0]

    def add_identities(
        self, container: str, card: str, numbers: Sequence[str], emails: Sequence[str]
    ) -> Saved:
        how = self._begin(
            IDENTITIES, self.additions, (container, card, tuple(numbers), tuple(emails))
        )
        if not numbers and not emails:
            raise UpdaterFailed
        held = self._container(container, card)
        if how in (REFUSED, SILENT):
            return Saved(ok=how == SILENT)
        at = held.ids.index(card)
        current = held.cards[at]
        added_numbers, added_emails = tuple(numbers), tuple(emails)
        if how == PARTIAL:  # only the first of them is saved
            added_numbers, added_emails = added_numbers[:1], added_emails[: 0 if numbers else 1]
        changed = replace(
            current,
            numbers=(*current.numbers, *added_numbers),
            emails=(*current.emails, *added_emails),
        )
        if how == STRAY:
            changed = replace(changed, nickname="SENTINEL-CHANGED")
        held.cards[at] = changed
        if how == INTERRUPTED:
            raise KeyboardInterrupt
        return Saved(ok=how not in (PARTIAL, LOST, LATE))

    def leave_group(self, container: str, group: str, card: str) -> Saved:
        how = self._begin(LEAVE, self.leaves, (container, group, card))
        held = self._container(container, card)
        named = [g for g in held.named if g.identifier == group]
        if not named or named[0].name != CONFIRM_GROUP_NAME:
            raise UpdaterFailed
        if how in (REFUSED, SILENT):
            return Saved(ok=how == SILENT)
        if card in named[0].members:
            named[0].members.remove(card)
        if how == INTERRUPTED:
            raise KeyboardInterrupt
        return Saved(ok=how not in (LOST, LATE))

    def remove_hint(self, container: str, card: str) -> Saved:
        how = self._begin(UNHINT, self.unhints, (container, card))
        held = self._container(container, card)
        if how in (REFUSED, SILENT):
            return Saved(ok=how == SILENT)
        held.hinted.discard(card)
        if how == INTERRUPTED:
            raise KeyboardInterrupt
        return Saved(ok=how not in (LOST, LATE))
