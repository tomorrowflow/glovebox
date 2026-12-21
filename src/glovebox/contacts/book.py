"""The `Book` seam: where the commands get their people from.

A book reads every card it holds and hands them over as plain records. It has no way to change
or delete a card; the writes of later tickets are separate, and each is confined to what that
ticket needs.
"""

from typing import Protocol

from glovebox.contacts.card import Card


class BookError(Exception):
    """A book could not be read."""


class BookUnreadable(BookError):
    """The book is there but cannot be read; the message is the reason."""


class BookEmpty(BookError):
    """The book was read and holds no card."""


class Book(Protocol):
    def cards(self) -> list[Card]:
        """Every card of the book, in its order, read now."""
        ...
