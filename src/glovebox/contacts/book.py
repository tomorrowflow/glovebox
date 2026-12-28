"""The `LiveBook` seam: where the commands get their people from.

A live book reads every card of the pinned container and hands them over as plain records. It
has no way to change or delete a card; the writes are separate, and each is confined to what
its command needs.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from glovebox.contacts.card import Card
from glovebox.contacts.guard import MAX_TEST_CARDS

YES_REFUSED = "--yes is not accepted: every change is confirmed on a terminal"
FILE_REFUSED = (
    "a file is not accepted: the people are read from Contacts, "
    "so give --config with a `contacts` section that pins the container"
)


class Refusal(Enum):
    """Why a live read is not the whole book. Each is one fixed line (`BookRefused`): a part of
    the book is never reconciled, and a missing account is never read as "every card was
    deleted". The line names no card, no container and no identifier."""

    NO_READER = (
        "Contacts cannot be read here: the framework is not installed "
        '(macOS only; .venv/bin/pip install -c constraints.txt -e ".[contacts]")'
    )
    PERMISSION_UNANSWERED = (
        "Contacts access was not answered: run this in Terminal.app on the Mac itself, "
        "not over SSH, and allow Terminal; to be asked again: "
        "tccutil reset AddressBook com.apple.Terminal"
    )
    PERMISSION_DENIED = (
        "Contacts access is denied: enable Terminal under System Settings, Privacy & Security, "
        "Contacts; to be asked again: tccutil reset AddressBook com.apple.Terminal"
    )
    PERMISSION_RESTRICTED = (
        "Contacts access is restricted on this Mac (a profile or Screen Time): "
        "it cannot be granted from here"
    )
    PERMISSION_LIMITED = (
        "Contacts access is limited to a selection: give Terminal full access under "
        "System Settings, Privacy & Security, Contacts"
    )
    # The same three refusals for a scheduled run (`--scheduled`, GLB-4.07): the grant is the
    # interpreter's that runs the LaunchAgent, not Terminal's (docs/environments.md, "The grant").
    # No path: the operator finds the interpreter with the command that section gives.
    SCHEDULED_PERMISSION_UNANSWERED = (
        "Contacts access was not answered for the program that runs the scheduled sync (the "
        "Python interpreter behind .venv/bin/glovebox): answer the question at the screen of the "
        "Mac; to be asked again: tccutil reset AddressBook (it clears Terminal's grant too)"
    )
    SCHEDULED_PERMISSION_DENIED = (
        "Contacts access is denied to the program that runs the scheduled sync (the Python "
        "interpreter behind .venv/bin/glovebox): enable it under System Settings, Privacy & "
        "Security, Contacts; to be asked again: tccutil reset AddressBook (it clears Terminal's "
        "grant too)"
    )
    SCHEDULED_PERMISSION_LIMITED = (
        "Contacts access is limited to a selection for the program that runs the scheduled sync "
        "(the Python interpreter behind .venv/bin/glovebox): give it full access under System "
        "Settings, Privacy & Security, Contacts"
    )
    PERMISSION_UNKNOWN = "Contacts access is in a state this release does not know: nothing read"
    NO_PIN = (
        "no container is pinned: give --config with a `contacts` section that names one "
        "(`glovebox contacts check --ids` shows the identifiers)"
    )
    CONTAINER_MISSING = "the pinned container is not there (is the account signed in?)"
    CONTAINER_AMBIGUOUS = "the pinned identifier names more than one container: nothing read"
    TEST_CONTAINER_DEFAULT = "the container marked test is the system's default: it is not read"
    TEST_CONTAINER_LARGE = (
        f"the container marked test holds more than {MAX_TEST_CARDS} cards: it is not read"
    )
    TEST_GATE_LIVE = (
        "a config marked test names a gate database that holds an account of a live source: "
        "name a scratch database"
    )
    TEST_GATE_UNREADABLE = (
        "the gate database of a config marked test cannot be read: name a scratch database"
    )
    ENUMERATION = "the cards could not be read to the end"
    GROUP_WRITE = (
        "some groups could not be removed or made: what was done stays and no card was changed; "
        "delete a group that will not go in Contacts by hand (removing a group removes no card), "
        "then run again"
    )
    GROUPS_UNREACHABLE = (
        "the container could not be reached before the groups were changed: nothing was written"
    )
    GROUPS_LOCK = (
        "the lock that lets one `contacts duplicates` run at a time change the groups cannot be "
        "made: nothing was written"
    )
    MARKS_STOPPED = (
        "the marking stopped at a card that is gone, is no longer adopted or could not be marked "
        "or read back as marked: the cards before it stay marked, and a run again offers the "
        "cards that are left; if Terminal may not control Contacts, allow it under System "
        "Settings, Privacy & Security, Automation"
    )
    GROUP_MEMBERS = (
        "a duplicates group could not be made, filled or read back with all its cards, so no card "
        "was marked: what was done stays, a group that is incomplete is never removed or made "
        "again under its name (`contacts duplicates --cleanup` removes it), and a run again makes "
        "the set's group under the next free number; if Terminal may not control Contacts, allow "
        "it under System Settings, Privacy & Security, Automation"
    )
    MARK_FORM = (
        "the handover adds the mark as a date field, and this config reads it as a note: "
        'set `"marker": "date_field"`, or leave it out'
    )
    GROUPS_BUSY = (
        "another command is changing this container or its labels (`contacts sync`, "
        "`contacts duplicates`, `label import` or `label suggest`): wait for it, then run again"
    )


SCHEDULED_WORDS = {
    Refusal.PERMISSION_UNANSWERED: Refusal.SCHEDULED_PERMISSION_UNANSWERED,
    Refusal.PERMISSION_DENIED: Refusal.SCHEDULED_PERMISSION_DENIED,
    Refusal.PERMISSION_LIMITED: Refusal.SCHEDULED_PERMISSION_LIMITED,
}  # what a scheduled run says in place of the line that names Terminal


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
