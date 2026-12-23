"""What the sidecar asks of Apple's Contacts framework to write (GLB-3.07), and nothing more.

`CardWriter` is the whole interface of the writes, apart from the reads of `framework_api.py`. It
has three kinds of operation and no more: add a group the sidecar names itself, add a card, and
put a card in a group in the same request that adds it. There is **no way to change a card that
exists, to delete a card or a group, to merge or to link**: a later ticket's group cleanup gets an
interface of its own. Every save names the container it writes to, and the framework's default
container is never meant: an empty identifier is refused before anything is built.

Nothing here decides. `contacts/writer.py` is the PyObjC implementation, the one file of the
writes that imports the framework; the rules (which cards, which group, what is read back, what is
written to the gate afterwards) are `contacts/newcards.py`'s, over this protocol, where a fake
proves them, failing at every point.

A save may be only partly done. Nothing in this interface says that a request is all or nothing
(`docs/prd/contacts-source-of-truth.md`, ticket 1, has the probe that asks), so a request carries
one card, or one group, and the callers read back what is there afterwards instead of trusting the
answer.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from glovebox.contacts.guard import ContainerRecord

# The one group the cards of the sidecar go in, in the pinned container.
GROUP_NAME = "Glovebox"


class WriterFailed(Exception):
    """A call of the framework failed or could not be made. The message is never the framework's:
    the caller turns this into one fixed line."""


@dataclass(frozen=True)
class Marker:
    """The mark `added by Glovebox` of a card the sidecar makes (`contacts/marker.py`): a note
    line, or a date field labeled with those words (`day` is its value). Exactly one is set."""

    note: str | None = None
    day: date | None = None


@dataclass(frozen=True)
class NewCard:
    """Everything a new card holds. There is no other field: no organization, no nickname, no
    postal address, no message and no private ID. Numbers are E.164 and addresses canonical."""

    given: str
    family: str
    numbers: tuple[str, ...]
    emails: tuple[str, ...]
    marker: Marker


@dataclass(frozen=True)
class AddGroup:
    name: str


@dataclass(frozen=True)
class AddCard:
    """A card to add, and the group (an identifier the writer listed) it joins in the same
    request, or None."""

    card: NewCard
    group: str | None = None


@dataclass(frozen=True)
class SaveRequest:
    container: str  # always named: the framework's default container is never used
    operations: tuple[AddGroup | AddCard, ...]


@dataclass(frozen=True)
class Saved:
    """The framework's answer to one save, which says nothing of what is there."""

    ok: bool


@dataclass(frozen=True)
class GroupRecord:
    identifier: str  # for naming the group in a request, within the run
    name: str


class CardWriter(Protocol):
    def containers(self) -> Sequence[ContainerRecord]:
        """Every container with its counts, listed afresh: the guard of a test container is
        checked on it before each save."""
        ...

    def groups(self, container: str) -> Sequence[GroupRecord]:
        """The groups of one container."""
        ...

    def members(self, group: str) -> frozenset[str]:
        """The identifiers of the cards in one group, and nothing else about them. They are good
        for telling, within the run, that a save added a member: none is ever stored."""
        ...

    def save(self, request: SaveRequest) -> Saved:
        """Execute one save request. A request the framework refuses is `Saved(ok=False)`; one
        that cannot be made at all is `WriterFailed`. Either may leave part of it done."""
        ...
