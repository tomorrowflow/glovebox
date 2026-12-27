"""The updater: Contacts through the Contacts application (GLB-4.03, GLB-4.04).

The operator runs it on the Mac mini, in Terminal, which must be allowed to control Contacts
(System Settings, Privacy & Security, Automation: one dialog the first time), and, since GLB-4.04,
the sync runs it from the LaunchAgent, whose process needs that permission of its own (probed
first: `docs/environments.md`, "The Automation permission of the LaunchAgent"). It implements the
five operations of `updater_api.py`: add the marker, add a card to a reserved group, take a card
out of `Glovebox: to confirm` (under its exact name or the quoted form of GLB-4.06), add numbers
and addresses, and remove the hint. It does so by
running **one fixed script**, `contacts_app.applescript`, with `osascript`. The framework's
save is not used, because it refuses every save of a card that carries a note (Core Data error
134092: the note needs an entitlement that a Python process cannot have, even when only the dates
change, and a group membership is such a save). Contacts as the operator runs it has no such limit.

The write boundary is kept in this code, not in the trust of a script:

* the script is a file of the repository and nothing else is ever run: no text is built, and an
  identifier is an argument, never part of the script, so no card or group is addressed by a name
  or by anything but its identifier;
* before each call the **framework** proves what the call names: the card is in the container the
  caller names (an empty identifier, the framework's default container, is refused first), and a
  group is a group of a reserved name `Glovebox: duplicates N` of that container, whoever made it
  (`framework_api.RESERVED_GROUP`); for a mark the caller has already proved, by the plan's own
  rule, that the card is an adopted one of the pinned container (`contacts/marking.py`), and for a
  membership that it is a card of a set the plan found there (`contacts/grouping.py`);
* the script adds the one date `added by Glovebox`, one membership, numbers and addresses, or takes
  a card out of a group or the hint off a card, reads no field of a card (no note, no name) and
  prints the word `ok` or nothing; this code reads that answer and its exit
  status and nothing else of the process, so no text of the application or of an error is shown;
* an application that takes longer than the script's limit (600 seconds: the first call loads the
  whole book, which timed out at the default of two minutes on 1609 cards) or cannot be run at all
  is a failure.

What the application did is not taken from its answer: the caller reads the book back through the
framework (`contacts/marking.py`, `contacts/grouping.py`). It cannot run on the factory nodes
(Linux); `tests/test_contacts_updater.py` runs it over a fake runner of `osascript` and the fake
framework, and the real one is the operator's acceptance run.
"""

import subprocess
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Protocol

from glovebox.contacts.framework_api import RESERVED_GROUP, Framework, FrameworkFailed
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.updater_api import Saved, UpdaterFailed
from glovebox.contacts.writer_api import is_confirm_name

SCRIPT = Path(__file__).with_name("contacts_app.applescript")
OSASCRIPT = "/usr/bin/osascript"
# A little over the script's own limit of 600 seconds, so that the script gives up first.
RUN_SECONDS = 660


class Answer(Protocol):
    """What the updater reads of the process: its exit status and what it printed, nothing else."""

    returncode: int
    stdout: str


type Runner = Callable[[Sequence[str]], Answer]


def run_osascript(arguments: Sequence[str]) -> Answer:
    """`osascript` with the arguments, which are the script's path and then its arguments. Its
    error stream is captured and never read."""
    return subprocess.run(  # noqa: S603 - the program and the script are fixed
        [OSASCRIPT, *arguments],
        capture_output=True,
        text=True,
        timeout=RUN_SECONDS,
        stdin=subprocess.DEVNULL,
        check=False,
    )


class ContactsAppUpdater:
    def __init__(self, framework: Framework, runner: Runner = run_osascript) -> None:
        self._framework = framework
        self._runner = runner

    def containers(self) -> Sequence[ContainerRecord]:
        try:
            return self._framework.containers()
        except FrameworkFailed:
            raise UpdaterFailed from None

    def add_marker(self, container: str, card: str, day: date) -> Saved:
        self._prove_card(container, card)
        return self._call("mark", card, str(day.year), str(day.month), str(day.day))

    def add_to_group(self, container: str, group: str, card: str) -> Saved:
        self._prove_card(container, card)
        self._prove_group(container, group)
        return self._call("member", card, group)

    def leave_group(self, container: str, group: str, card: str) -> Saved:
        self._prove_card(container, card)
        self._prove_group(container, group, only=is_confirm_name)
        return self._call("leave", card, group)

    def add_identities(
        self, container: str, card: str, numbers: Sequence[str], emails: Sequence[str]
    ) -> Saved:
        if not numbers and not emails:
            raise UpdaterFailed
        self._prove_card(container, card)
        items = [*(f"n:{number}" for number in numbers), *(f"e:{email}" for email in emails)]
        return self._call("identities", card, *items)

    def remove_hint(self, container: str, card: str) -> Saved:
        self._prove_card(container, card)
        return self._call("unhint", card)

    # -- helpers

    def _prove_card(self, container: str, card: str) -> None:
        """The framework says the container holds the card, or `UpdaterFailed`."""
        # An empty container identifier would mean the default container.
        if not container or not card:
            raise UpdaterFailed
        try:
            held = self._framework.card_identifiers(container)
        except FrameworkFailed:
            raise UpdaterFailed from None
        if card not in held:
            raise UpdaterFailed

    def _prove_group(
        self, container: str, group: str, *, only: Callable[[str], bool] | None = None
    ) -> None:
        """The framework says the group is one of the container's and its name is a reserved one,
        or, with `only`, a name that `only` accepts."""
        try:
            listed = self._framework.groups(container)
        except FrameworkFailed:
            raise UpdaterFailed from None
        if not any(
            each.identifier == group
            and (only(each.name) if only is not None else RESERVED_GROUP.fullmatch(each.name))
            for each in listed
        ):
            raise UpdaterFailed

    def _call(self, *arguments: str) -> Saved:
        """The script with its arguments: yes when it exited 0 and printed `ok`. A process that
        cannot be run or does not finish is a failure with none of its text."""
        try:
            answer = self._runner([str(SCRIPT), *arguments])
        except (OSError, subprocess.SubprocessError):
            raise UpdaterFailed from None
        return Saved(answer.returncode == 0 and answer.stdout.strip() == "ok")
