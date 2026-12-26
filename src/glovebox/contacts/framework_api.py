"""What the commands ask of Apple's Contacts framework (GLB-3.05, GLB-3.08), and nothing more.

`Framework` is the adapter's whole interface. Most of it reads (GLB-3.05). Its only writes are the
three that `glovebox contacts duplicates` needs (GLB-3.08; the GLB-3.01 probe, a script with an
interface of its own, wrote groups to a test container before): add a group of the reserved name
`Glovebox: duplicates N` with members, delete a group of that name, and take the cards out of
one (the step before a deletion that the framework refused). There is no method that changes or
deletes a card, merges or links, and none that deletes any other group or a container; the card
writer of new cards is GLB-3.07's own interface (`writer_api.py`), and the one change to a card that
exists, the marker's date, is GLB-4.03's (`updater_api.py`). Its one read of a group's cards is
`group_members` (GLB-4.03). `contacts/framework.py` is the
PyObjC implementation, the one file that imports the framework; everything that decides anything
(the permission states, the pin, the guard, whether a read is whole, which groups are the
sidecar's) is in `contacts/live.py` and `contacts/group_book.py`, over this protocol, where a fake
proves it.
"""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

from glovebox.contacts.card import Card
from glovebox.contacts.guard import ContainerRecord

# The names of the groups of a `contacts duplicates` run are reserved: a group of that name in
# the pinned container is the sidecar's, whoever made it, and no other group is ever removed.
_GROUP_PREFIX = "Glovebox: duplicates "
RESERVED_GROUP = re.compile(rf"{_GROUP_PREFIX}[0-9]+\Z")


def duplicates_group_name(number: int) -> str:
    return f"{_GROUP_PREFIX}{number}"


# The words of `Framework.authorization_status`, CNAuthorizationStatus by name.
NOT_DETERMINED = "not_determined"
RESTRICTED = "restricted"
DENIED = "denied"
AUTHORIZED = "authorized"
LIMITED = "limited"


class NotInstalled(Exception):
    """The Contacts framework cannot be loaded here: not macOS, or the `contacts` extra is not
    installed."""


class FrameworkFailed(Exception):
    """A call of the framework failed. The message is never the framework's: the reader turns
    this into one fixed line and drops what it had read. `code` is the number of the framework's
    error when a save was refused (a number says nothing of a card, and is what the operator
    reports); None where there was none."""

    def __init__(self, message: str = "", *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class StoredCard:
    """A card as one container stores it (never unified with a card of another container), with
    the identifier the framework knows it by: opaque, and never shown."""

    identifier: str
    container: str
    card: Card


@dataclass(frozen=True)
class GroupRecord:
    identifier: str
    name: str


class Framework(Protocol):
    def authorization_status(self) -> str:
        """`not_determined`, `restricted`, `denied`, `authorized`, `limited`, or any other word
        for a status this release does not know."""
        ...

    def request_access(self, timeout: float) -> None:
        """Ask macOS for access and wait for the answer, at most `timeout` seconds. What came of
        it is `authorization_status`."""
        ...

    def containers(self) -> Sequence[ContainerRecord]:
        """Every container with its counts. A card is counted by its identifier alone: no field
        of a card is fetched here."""
        ...

    def all_cards(self) -> Sequence[Card]:
        """Every card of every container as Contacts shows it, a person whose cards the operator
        linked being one card."""
        ...

    def container_cards(self, container: str) -> Sequence[Card]:
        """The cards of one container, and no card of any other."""
        ...

    def stored_cards(self, container: str) -> Sequence[StoredCard]:
        """The cards of one container as it stores them, each with its identifier, and no card
        of any other container."""
        ...

    def groups(self, container: str) -> Sequence[GroupRecord]:
        """Every group of one container, by identifier and name."""
        ...

    def card_identifiers(self, container: str) -> frozenset[str]:
        """The identifiers of the cards one container stores (GLB-4.03), and nothing else about
        them: the proof, within the run, that a card is in the pinned container."""
        ...

    def group_members(self, group: str) -> frozenset[str]:
        """The identifiers of the cards in one group (GLB-4.03), and nothing else about them. They
        are good within the run, for telling which cards a group holds; none is stored."""
        ...

    def hinted_cards(self, container: str, cards: Collection[str]) -> frozenset[str]:
        """Which of the cards with the identifiers `cards` that `container` holds carry a related
        name labeled exactly `HINT_LABEL` (GLB-4.04): yes or no for each, reduced inside the
        adapter, so that no related name, and no text of one, ever leaves it. Only the cards named
        are asked about. Raises `FrameworkFailed` for an empty container."""
        ...

    def add_group(self, container: str, name: str, members: Sequence[str]) -> None:
        """One save request: a new group named `name` in `container`, holding the cards of that
        container with the identifiers `members`. Only a reserved name (`RESERVED_GROUP`) is
        accepted, and an empty container is refused: a save never falls to a default container.
        Raises `FrameworkFailed`, with nothing saved, if a member is not in the container."""
        ...

    def remove_group(self, container: str, group: str) -> None:
        """One save request: delete the group with the identifier `group`, looked up in
        `container` (an empty one is refused), if its name is a reserved one. The cards that were
        in it stay. Raises `FrameworkFailed` otherwise."""
        ...

    def empty_group(self, container: str, group: str) -> None:
        """One save request: take every card out of the group with the identifier `group`, looked
        up in `container` (an empty one is refused), if its name is a reserved one. No card is
        changed or deleted, and the group stays. It is the step before a deletion that the
        framework refused (GLB-3.08: Core Data error 134092 after the operator merged cards of a
        group). Raises `FrameworkFailed` otherwise."""
        ...
