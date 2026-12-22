"""New cards in Contacts for people the operator confirmed (GLB-3.07,
`docs/prd/contacts-source-of-truth.md`, "New cards" and "Stale plans and the writes").

A card is made only for a person the operator confirmed on a terminal, either in the plan's
`new card` question of `label import --contacts` or in the card question of `label suggest
--contacts`, and holds only what was confirmed: the label split at its first space into given and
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

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum

from glovebox.contacts.book import BookRead, BookRefused, LiveBook, Refusal
from glovebox.contacts.card import card_label
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import NotInstalled
from glovebox.contacts.identities import card_identities
from glovebox.contacts.live import pinned_container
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


class CardsNotAdded(Exception):
    """Cards were not all added, so nothing is written to the gate. `added` is how many of the
    `wanted` cards the book shows afterwards (None where it could not be read)."""

    def __init__(self, failure: Failure, added: int | None, wanted: int) -> None:
        super().__init__(failure.value)
        self.failure = failure
        self.added = added
        self.wanted = wanted

    def lines(self) -> list[str]:
        found = "" if self.added is None else f": {self.added} of {self.wanted} cards are there"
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

    def add(self, wishes: Sequence[Wish], *, day: date, country_code: str | None) -> Added:
        """Make the cards of `wishes`, as the module's steps say, and return what is there; a
        failure is `CardsNotAdded` (or `BookRefused` where nothing was begun) and leaves nothing
        for the caller to write to the gate."""
        if not wishes:
            return Added((), 0)
        todo = self._cards_to_make(wishes, self._book.read(), country_code)
        if not todo:
            return Added((False,) * len(wishes), 0)
        pin = self._config.container
        try:
            writer = self._factory()
        except NotInstalled:
            raise BookRefused(Refusal.NO_READER) from None
        attempted: list[int] = []
        outside = 0
        failure: Failure | None = None
        try:
            group = self._group(writer)
            known = _members(writer, group)
            for place in todo:
                self._guard(writer)
                attempted.append(place)
                card = new_card(wishes[place], day, self._config.marker)
                outcome = writer.save(SaveRequest(pin, (AddCard(card, group),)))
                if not outcome.ok:
                    failure = Failure.REFUSED
                    break
                # A save that added a card adds one member of the group, or the card is outside.
                members = _members(writer, group)
                if known is None or members is None or members <= known:
                    outside += 1
                known = members if members is not None else known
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
        if failure is None and present < len(attempted):
            failure = Failure.NOT_READ_BACK
        if failure is not None:
            raise CardsNotAdded(failure, present, len(todo))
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


def _members(writer: CardWriter, group: str) -> frozenset[str] | None:
    """Who is in the group now, or None where that cannot be asked: then no card is confirmed
    in it."""
    try:
        return writer.members(group)
    except WriterFailed:
        return None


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
