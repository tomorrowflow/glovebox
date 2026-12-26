"""What the sidecar asks of Contacts to change a card that exists (GLB-4.03), and nothing more.

`CardUpdater` has two operations and no more: **add the marker**, which appends one date labeled
`added by Glovebox` to a card's dates, and **add a card to a group** of the reserved name
`Glovebox: duplicates N`, which changes no field of the card. There is **no way to take a date off,
to set a name, a number, an address or a note, to read any field, to delete a card or a group, to
merge or to link**: the other changes the sync needs (`docs/prd/contacts-sync.md`, "The narrow
change to the no-update contract") are GLB-4.04's and get their own operations then.

Both go through the Contacts application, not through the framework's save, because the framework
refuses every save of a card that carries a note (Core Data error 134092: since macOS 13 the note
needs an entitlement that a Python process cannot have, even when only the dates change, and a
membership in a group is such a save). `contacts/updater.py` is the implementation: one fixed
script run by `osascript`, the card and the group named by identifier in the arguments and never in
the text of the script. Before each call it asks the framework to prove what it names: the card is
in the container, the group is a reserved one of that container, and an empty container (the
framework's default) is refused before the application is asked.

Nothing here decides. Which cards, in which order, what is read before and after and what is done
when a call fails are `contacts/marking.py`'s and `contacts/grouping.py`'s, over this protocol,
where a fake proves them, failing at every point. An answer says nothing of what is there: the
callers read the book back through the framework.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from glovebox.contacts.guard import ContainerRecord


class UpdaterFailed(Exception):
    """A call could not be made or did not finish: the card or the group is not in the container,
    the framework failed, or the application could not be started or did not answer in time. The
    message is never theirs: the caller turns this into one fixed line."""


@dataclass(frozen=True)
class Saved:
    """What the application answered to one call: yes or no, which says nothing of what is there."""

    ok: bool


class CardUpdater(Protocol):
    def containers(self) -> Sequence[ContainerRecord]:
        """Every container with its counts, listed afresh: the guard of a test container is
        checked on it before each call."""
        ...

    def add_marker(self, container: str, card: str, day: date) -> Saved:
        """The card with the identifier `card`, which `container` holds (an empty container is
        refused), gets one more date, labeled `added by Glovebox` and holding `day`. Every other
        date of the card stays as it is. Raises `UpdaterFailed`, with nothing done, for a card that
        the container does not hold; the call may be refused or leave part of it done."""
        ...

    def add_to_group(self, container: str, group: str, card: str) -> Saved:
        """The card with the identifier `card`, which `container` holds, joins the group with the
        identifier `group`, which must be a group of a reserved name (`RESERVED_GROUP`) of
        `container`. No field of the card changes. Raises `UpdaterFailed`, with nothing done,
        for a card or a group that the container does not hold or a group that is not a reserved
        one; the call may be refused or leave part of it done."""
        ...
