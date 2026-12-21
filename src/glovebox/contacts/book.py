"""The `Book` seam: where the commands get their people from.

A book reads every card it holds and hands them over as plain records. It has no way to change
or delete a card; the writes of later tickets are separate, and each is confined to what that
ticket needs.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from glovebox.contacts.card import Card


class BookUnreadable(Exception):
    """The book is there but cannot be read; the message is the reason."""


class BookEmpty(Exception):
    """The book was read and holds no card."""


class Book(Protocol):
    def cards(self) -> list[Card]:
        """Every card of the book, in its order, read now."""
        ...


class Refusal(Enum):
    """Why a live read is not the whole book. Each is one fixed line (`BookRefused`): a part of
    the book is never reconciled, and a missing account is never read as "every card was
    deleted". The line names no card, no container and no identifier."""

    NO_READER = "reading Contacts is not available in this release"
    PERMISSION = (
        "Contacts did not give full access: enable Terminal under System Settings, "
        "Privacy & Security, Contacts"
    )
    NO_PIN = "the config pins no container to read: run `glovebox contacts check` and pin one"
    CONTAINER_MISSING = "the pinned container is not there (is the account signed in?)"
    ENUMERATION = "the cards could not be read to the end"


class BookRefused(Exception):
    """A live read that is not the whole book: nothing was read and nothing is proposed. The
    message is the fixed line of the refusal."""

    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class BookRead:
    """One whole read of a live book: every card, and how many containers it came from. The
    containers' count is the only thing besides the cards that the gate keeps of a confirmed run."""

    cards: tuple[Card, ...]
    containers: int
    container: str  # the pinned container in fixed words: its name and type, never a card


class LiveBook(Protocol):
    def read(self) -> BookRead:
        """Every card now, or `BookRefused`: never a part of the book."""
        ...
