"""What the live reader asks of Apple's Contacts framework (GLB-3.05), and nothing more.

`Framework` is the adapter's whole interface and every method of it reads. There is no method that
saves, changes or deletes a card, a group or a container: the first writes of Glovebox to Contacts
are a later ticket's, and they get an interface of their own. `contacts/framework.py` is the
PyObjC implementation, the one file that imports the framework; everything that decides anything
(the permission states, the pin, the guard, whether a read is whole) is in `contacts/live.py`, over
this protocol, where a fake proves it.
"""

from collections.abc import Sequence
from typing import Protocol

from glovebox.contacts.card import Card
from glovebox.contacts.guard import ContainerRecord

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
    this into one fixed line and drops what it had read."""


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
