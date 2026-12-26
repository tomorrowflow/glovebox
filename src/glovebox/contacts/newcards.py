"""New cards in Contacts for people the operator confirmed (GLB-3.07,
`docs/prd/contacts-source-of-truth.md`, "New cards" and "Stale plans and the writes").

A card is made only for a person the operator confirmed on a terminal, either in the plan's
`new card` question of `label import` or in the card question of `label suggest`, and holds
only what was confirmed: the label split at its first space into given and
family name (read again with `card_label`, it is the same label), the E.164 numbers and canonical
addresses of that person, and the mark `added by Glovebox`. No LID, no service ID, no message and
nothing else.

**Contacts first, then the gate, and no trust in a save.** The two stores share no transaction, and
nothing proves that Contacts saves a request all or nothing (the probe of GLB-3.01 asks). So the
design assumes a save may be partial and a failure may have saved something:

1. the book is read afresh, and a person any of whose identities is on a card now gets no card
   (**no card twice**): a card an interrupted run made is found by this read;
2. the group "Glovebox" of the pinned container is found, or made by a save of its own, and read
   again: two of that name, or none after the save, stop the run before any card is made;
3. each card is **one save of its own**, a card and its place in the group, so that a failure
   leaves at most that one card in an unknown state, and the first failure stops the run;
4. the book is read once more and each card is looked for by its identities, its label and its
   mark: **what is there decides, never what a save answered**;
5. only when every card is there does the caller write the gate (one confirmed transaction, as
   before). Otherwise nothing is written to the gate, and the cards that were made are marked and
   without a label, so the next run lists them as `added by Glovebox, no label`, line by line,
   while a person with no card yet is proposed again. A card made and a gate write lost leave the
   same state. A card that is in the container but outside the group is counted and never
   repaired: the operator may have taken it out.

Every save names the pinned container and the guard of a test container is checked on a fresh
listing before each (`live.pinned_container`).
"""

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import TextIO

from glovebox.access import AccessError
from glovebox.contacts.book import BookRead, BookRefused, LiveBook, Refusal
from glovebox.contacts.card import card_label
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import NotInstalled
from glovebox.contacts.identities import card_identities
from glovebox.contacts.live import pinned_container
from glovebox.contacts.lock import container_lock
from glovebox.contacts.marker import NOTE, marker_line
from glovebox.contacts.writer_api import (
    GROUP_NAME,
    AddCard,
    AddGroup,
    CardWriter,
    Marker,
    NewCard,
    SaveRequest,
    WriterFailed,
)
from glovebox.label_import import E164

type WriterFactory = Callable[[], CardWriter]

NOT_WRITTEN = "nothing was written to the gate: run again"
NO_WRITER = "no card is added: --config names the container that cards are added to"
INTERRUPTED = (
    "interrupted: nothing was written to the gate; cards may have been added to Contacts, "
    "and the next run finds them"
)
CARDS_KEPT = "the cards that were added stay in Contacts, and the next run finds them"
GATE_UNWRITABLE = "the gate database could not be written"


class Failure(Enum):
    """Why cards were not all added. Each is one fixed line: no name, number or identifier."""

    GROUP_AMBIGUOUS = f'more than one group is named "{GROUP_NAME}" in the pinned container'
    GROUP_NOT_MADE = f'the group "{GROUP_NAME}" is not there after it was saved'
    CONTAINER = "the pinned container is not as it was"
    UNAVAILABLE = "Contacts could not be written to"
    REFUSED = "Contacts did not accept a card"
    NOT_READ_BACK = "a card that was saved is not there when the book is read again"
    READ_FAILED = "the cards could not be read back after the save"
    UNREADABLE_CARD = "a card of the book could not be read, so no card is added"


class CardsNotAdded(Exception):
    """Cards were not all added, so nothing is written to the gate. `added` is how many of the
    `wanted` cards the book shows afterwards (None where it could not be read) and `outside` how
    many of those are not confirmed in the group."""

    def __init__(self, failure: Failure, added: int | None, wanted: int, outside: int = 0) -> None:
        super().__init__(failure.value)
        self.failure = failure
        self.added = added
        self.wanted = wanted
        self.outside = outside

    def lines(self) -> list[str]:
        found = "" if self.added is None else f": {self.added} of {self.wanted} cards are there"
        if self.outside:
            found += f", {self.outside} not confirmed in the group"
        return [f"{self.failure.value}{found}", NOT_WRITTEN]


@dataclass(frozen=True)
class Wish:
    """A card to make: the confirmed label and the identities of the person that a card holds."""

    label: str
    numbers: tuple[str, ...]
    emails: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.numbers and not self.emails:
            raise ValueError("a card needs a number or an address")

    @classmethod
    def of(cls, label: str, keys: Iterable[str]) -> "Wish":
        """The card of `label` for `keys`, each an E.164 number or a canonical address."""
        distinct = list(dict.fromkeys(keys))
        numbers = tuple(key for key in distinct if E164.fullmatch(key))
        return cls(label, numbers, tuple(key for key in distinct if key not in numbers))

    @property
    def identities(self) -> frozenset[str]:
        return frozenset((*self.numbers, *self.emails))


@dataclass(frozen=True)
class Added:
    """What `CardMaker.add` did: for each wish, in order, whether its card was made and is there
    (False: one of its identities was on a card already, so none was made), and how many of the
    cards made are not confirmed in the group."""

    made: tuple[bool, ...]
    outside_group: int

    @property
    def count(self) -> int:
        return sum(self.made)

    def made_of[T](self, items: Sequence[T]) -> list[T]:
        """The `items` (one for each wish, in order) whose card was made."""
        return [item for item, was_made in zip(items, self.made, strict=True) if was_made]

    def line(self) -> str:
        """What was done, in counts."""
        text = f'added {self.count} card{"s" if self.count != 1 else ""} to "{GROUP_NAME}"'
        if skipped := len(self.made) - self.count:
            text += f"; {skipped} not made, the person is on a card now"
        if self.outside_group:
            text += f"; {self.outside_group} not confirmed in the group (not put there again)"
        return text


def new_card(wish: Wish, day: date, marker: str) -> NewCard:
    """The card of a wish: its label split at its first space (a label with no space is the given
    name alone), the numbers and addresses, and the mark in the form the config names."""
    given, _, family = wish.label.partition(" ")
    mark = Marker(note=marker_line(day)) if marker == NOTE else Marker(day=day)
    return NewCard(given, family, wish.numbers, wish.emails, mark)


class CardMaker:
    """Adds cards to the pinned container of the config, over a writer and a live book."""

    def __init__(self, config: ContactsConfig, book: LiveBook, factory: WriterFactory) -> None:
        self._config = config
        self._book = book
        self._factory = factory

    def exclusive(self) -> AbstractContextManager[None]:
        """The lock of the pinned container (`contacts/lock.py`, beside the gate's database),
        which the cards are made under and the gate is written under; none where the config
        names no gate database."""
        if self._config.gate_db is None:
            return nullcontext()
        return container_lock(self._config.gate_db.parent, self._config.container)

    def add(self, wishes: Sequence[Wish], *, day: date, country_code: str | None) -> Added:
        """Make the cards of `wishes`, as the module's steps say, and return what is there; a
        failure is `CardsNotAdded` (or `BookRefused` where nothing was begun) and leaves nothing
        for the caller to write to the gate."""
        if not wishes:
            return Added((), 0)
        before = self._book.read()
        if any(card.problem is not None for card in before.cards):
            # An identity on a card that could not be read is invisible: nobody is known to be on
            # no card, so no card is made.
            raise CardsNotAdded(Failure.UNREADABLE_CARD, 0, len(wishes))
        todo = self._cards_to_make(wishes, before, country_code)
        if not todo:
            return Added((False,) * len(wishes), 0)
        try:
            writer = self._factory()
        except NotInstalled:
            raise BookRefused(Refusal.NO_READER) from None
        attempted: list[int] = []
        failure: Failure | None = None
        group: str | None = None
        members_before: frozenset[str] | None = None
        try:
            group = self._group(writer)
            members_before = _members(writer, group)
            for place in todo:
                self._guard(writer)
                attempted.append(place)
                card = new_card(wishes[place], day, self._config.marker)
                saved = writer.save(SaveRequest(self._config.container, (AddCard(card, group),)))
                if not saved.ok:
                    failure = Failure.REFUSED
                    break
        except _Stopped as stopped:
            failure = stopped.failure
        except BookRefused:
            failure = Failure.CONTAINER
        except WriterFailed:
            failure = Failure.UNAVAILABLE
        try:
            after = self._book.read()
        except BookRefused:
            raise CardsNotAdded(Failure.READ_FAILED, None, len(todo)) from None
        present = sum(_is_there(after, wishes[place], country_code) for place in attempted)
        outside = _outside_group(writer, group, members_before, present)
        if failure is None and present < len(attempted):
            failure = Failure.NOT_READ_BACK
        if failure is not None:
            raise CardsNotAdded(failure, present, len(todo), outside)
        return Added(tuple(place in todo for place in range(len(wishes))), outside)

    def _cards_to_make(
        self, wishes: Sequence[Wish], read: BookRead, country_code: str | None
    ) -> list[int]:
        """The wishes whose identities are on no card in `read` and in no earlier wish."""
        taken = {
            found.value
            for card in read.cards
            if card.problem is None
            for found in card_identities(card, country_code)
        }
        todo = []
        for place, wish in enumerate(wishes):
            if wish.identities & taken:
                continue
            taken |= wish.identities
            todo.append(place)
        return todo

    def _guard(self, writer: CardWriter) -> None:
        """The pin is still one container, and a test container still passes its guard."""
        pinned_container(writer.containers(), self._config)

    def _group(self, writer: CardWriter) -> str:
        """The identifier of the group "Glovebox" of the pinned container, made by a save of its
        own where there is none; what is listed afterwards decides, not the save's answer."""
        pin = self._config.container
        named = _named(writer, pin)
        if not named:
            self._guard(writer)
            writer.save(SaveRequest(pin, (AddGroup(GROUP_NAME),)))
            named = _named(writer, pin)
            if len(named) != 1:
                raise _Stopped(Failure.GROUP_NOT_MADE if not named else Failure.GROUP_AMBIGUOUS)
        if len(named) > 1:
            raise _Stopped(Failure.GROUP_AMBIGUOUS)
        return named[0]


class _Stopped(Exception):
    def __init__(self, failure: Failure) -> None:
        super().__init__(failure.value)
        self.failure = failure


def add_or_report(
    maker: CardMaker, wishes: Sequence[Wish], *, day: date, country_code: str | None, out: TextIO
) -> Added | None:
    """`CardMaker.add`, and what was done in counts; None, with the reason printed, where the
    cards are not all there or the run was interrupted, which leaves the gate unwritten. A
    refused book (`BookRefused`) is for the command to report, as for any read. The cards are
    made under the lock of the container (GLB-4.02): while the Contacts sync holds it, none is."""
    try:
        with maker.exclusive():
            added = maker.add(wishes, day=day, country_code=country_code)
    except CardsNotAdded as failed:
        for line in failed.lines():
            print(line, file=out)
        return None
    except KeyboardInterrupt:
        print(f"\n{INTERRUPTED}", file=out)
        return None
    print(added.line(), file=out)
    return added


@contextmanager
def gate_write_after_cards(made: int, out: TextIO) -> Iterator[None]:
    """Around the gate's write after `made` cards were made: a write that is refused, or that
    fails, says that the cards stay and the next run finds them. A database that cannot be
    written is a fixed line where cards were made, and the database's own error otherwise."""
    try:
        yield
    except (AccessError, BookRefused):
        if made:
            print(CARDS_KEPT, file=out)
        raise
    except sqlite3.Error:
        if not made:
            raise
        print(CARDS_KEPT, file=out)
        raise AccessError(GATE_UNWRITABLE) from None


def _members(writer: CardWriter, group: str) -> frozenset[str] | None:
    """Who is in the group now, or None where that cannot be asked: then no card is confirmed
    in it."""
    try:
        return writer.members(group)
    except WriterFailed:
        return None


def _outside_group(
    writer: CardWriter, group: str | None, before: frozenset[str] | None, present: int
) -> int:
    """How many of the `present` cards made are not confirmed in the group: those the group did
    not gain as members since `before`; all of them where that cannot be asked."""
    if group is None or before is None:
        return present
    after = _members(writer, group)
    return present if after is None else max(present - len(after - before), 0)


def _named(writer: CardWriter, container: str) -> list[str]:
    return [group.identifier for group in writer.groups(container) if group.name == GROUP_NAME]


def _is_there(read: BookRead, wish: Wish, country_code: str | None) -> bool:
    """Whether the card of `wish` is in `read`: one card holds its identities, it carries the
    mark and its label is the wish's, character for character."""
    holders = []
    for card in read.cards:
        if card.problem is not None:
            continue
        held = {found.value for found in card_identities(card, country_code)}
        if wish.identities & held:
            holders.append((card, held))
    if len(holders) != 1:
        return False
    card, held = holders[0]
    return card.marked and card_label(card) == wish.label and wish.identities <= held
