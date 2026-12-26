"""What the sidecar asks of Apple's Contacts framework to change a card that exists (GLB-4.03), and
nothing more.

`CardUpdater` has one operation, **add the marker**: it appends one date labeled `added by
Glovebox` to a card's labeled dates. It fetches the card's dates and no other field, so that no
name, number, address, photo, note or other date of the card is in the object that is saved, and
it changes and removes no date that is there. It refuses a card that already has the mark, and a
card that the named container does not hold: an update names no container in the framework, so the
updater looks the card up in the one the caller names, and an empty identifier (the framework's
default container) is refused before anything is built. There is **no way to take a date off, to
set a name, a number or an address, to delete a card or a group, to merge or to link**: the other
changes the sync needs (`docs/prd/contacts-sync.md`, "The narrow change to the no-update
contract") are GLB-4.04's and get their own operations then.

Nothing here decides. `contacts/updater.py` is the PyObjC implementation, the fourth file that
imports the framework, loaded only when a card is to be changed; which cards, in which order, what
is read before and after and what is done when a save fails are `contacts/marking.py`'s, over this
protocol, where a fake proves them, failing at every point. A save may be only partly done and its
answer says nothing of what is there: the caller reads the book back.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from glovebox.contacts.guard import ContainerRecord


class UpdaterFailed(Exception):
    """A call of the framework failed or could not be made: the card is not in the container, it
    already has the mark, or the framework raised. The message is never the framework's: the caller
    turns this into one fixed line."""


@dataclass(frozen=True)
class Saved:
    """The framework's answer to one save, which says nothing of what is there."""

    ok: bool


class CardUpdater(Protocol):
    def containers(self) -> Sequence[ContainerRecord]:
        """Every container with its counts, listed afresh: the guard of a test container is
        checked on it before each save."""
        ...

    def add_marker(self, container: str, card: str, day: date) -> Saved:
        """One save request: the card with the identifier `card`, looked up in `container` (an
        empty one is refused), gets one more date, labeled `added by Glovebox` and holding `day`.
        Every other date of the card stays as it is. Raises `UpdaterFailed`, with nothing saved,
        for a card that the container does not hold or one that has the mark already; a save the
        framework refuses is `Saved(ok=False)`. Either may leave part of it done."""
        ...
