"""A fake `Book` (GLB-3.02): the cards a test gives it, read as often as it is asked.

It stands in for every provider, so that what sits above the seam (the label of a card, the
plan, the ranking) is proved without a vCard file and without Contacts. As a live book (GLB-3.04)
it also says how many containers it read, can refuse the read the way the framework would, and
can change between two reads, so that a plan that goes stale is proved. Every name, address and
number a test gives it is fictional.
"""

from collections.abc import Callable

from glovebox.contacts.book import BookRead, BookRefused, Refusal
from glovebox.contacts.card import Card

CONTAINER = "iCloud (CardDAV, default container)"


class FakeBook:
    def __init__(
        self,
        *cards: Card,
        containers: int = 1,
        container: str = CONTAINER,
        refuses: Refusal | None = None,
    ) -> None:
        self._cards = list(cards)
        self.containers = containers
        self.container = container
        self.refuses = refuses
        self.reads = 0
        self._before_read: dict[int, Callable[[], None]] = {}

    def replace(self, *cards: Card) -> None:
        self._cards = list(cards)

    def add(self, card: Card) -> None:
        """A card that arrives in the book: what a save of the writer leaves in it (GLB-3.07)."""
        self._cards.append(card)

    def holds(self) -> tuple[Card, ...]:
        """The cards now in the book, without counting a read."""
        return tuple(self._cards)

    def before_read(self, number: int, change: Callable[[], None]) -> None:
        """Run `change` as the `number`th read starts: the book that moves under an open plan."""
        self._before_read[number] = change

    def cards(self) -> list[Card]:
        self.reads += 1
        return list(self._cards)

    def read(self) -> BookRead:
        self.reads += 1
        if (change := self._before_read.get(self.reads)) is not None:
            change()
        if self.refuses is not None:
            raise BookRefused(self.refuses)
        return BookRead(tuple(self._cards), self.containers, self.container)
