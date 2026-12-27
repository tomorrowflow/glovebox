"""A fake of `osascript` running the script of the Contacts application (GLB-4.03): the runner of
`ContactsAppUpdater` over the `FakeContainer`s of `tests/fake_framework.py`.

It models the application as the script drives it: a card and a group are found by the identifier
that is an argument, wherever the book holds them (the application has no container to name, which
is why the updater proves the container first), the one date `added by Glovebox` is added to a card
(`Card.marked`) or one card is added to a group, and the process answers `ok` or fails. It records
every argument list it was given, so that a test can say what reached the application, and it can
fail a chosen run: a nonzero exit, an answer that is not `ok`, a process that cannot be started, one
that does not finish, or one that did its work and answered nothing. Its answer has the exit status
and the printed text and nothing else: reading the error stream is an assertion failure, since the
updater must never show what the application said. Nothing in it touches Contacts.
"""

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from tests.fake_framework import FakeContainer

FAILS = "fails"  # exits 1 and does nothing
SILENT = "silent"  # exits 0 and prints ok and does nothing
QUIET = "quiet"  # does its work and exits 0 but prints nothing
NO_PROCESS = "no_process"  # cannot be started
TIMES_OUT = "times_out"  # does not finish


@dataclass
class FakeAnswer:
    returncode: int
    stdout: str

    @property
    def stderr(self) -> str:
        raise AssertionError("the error stream of the application is never read")


@dataclass
class FakeOsascript:
    book: Sequence[FakeContainer]
    # Run number (counting from 1) -> how it fails.
    fails: dict[int, str] = field(default_factory=dict)
    runs: list[list[str]] = field(default_factory=list)

    def __call__(self, arguments: Sequence[str]) -> FakeAnswer:
        self.runs.append(list(arguments))
        how = self.fails.get(len(self.runs))
        if how == NO_PROCESS:
            raise FileNotFoundError("SENTINEL-NO-OSASCRIPT")
        if how == TIMES_OUT:
            raise subprocess.TimeoutExpired("osascript", 660)
        if how == FAILS:
            return FakeAnswer(1, "")
        _, operation, card, *rest = arguments
        if how != SILENT:
            if operation == "mark":
                self._mark(card)
            elif operation == "member":
                self._join(card, rest[0])
            elif operation == "leave":
                self._leave(card, rest[0])
            elif operation == "identities":
                self._identities(card, rest)
            elif operation == "unhint":
                self._unhint(card)
            else:
                return FakeAnswer(1, "")
        return FakeAnswer(0, "" if how == QUIET else "ok\n")

    def _mark(self, card: str) -> None:
        for each in self.book:
            if card in each.ids:
                at = each.ids.index(card)
                each.cards[at] = replace(each.cards[at], marked=True)

    def _join(self, card: str, group: str) -> None:
        for each in self.book:
            for named in each.named:
                if named.identifier == group and card not in named.members:
                    named.members.append(card)

    def _leave(self, card: str, group: str) -> None:
        for each in self.book:
            for named in each.named:
                if named.identifier == group and card in named.members:
                    named.members.remove(card)

    def _identities(self, card: str, items: Sequence[str]) -> None:
        for each in self.book:
            if card in each.ids:
                at = each.ids.index(card)
                held = each.cards[at]
                numbers = tuple(item[2:] for item in items if item.startswith("n:"))
                emails = tuple(item[2:] for item in items if item.startswith("e:"))
                # As the application on the mini does: a new number goes first in the list.
                each.cards[at] = replace(
                    held, numbers=(*numbers, *held.numbers), emails=(*emails, *held.emails)
                )

    def _unhint(self, card: str) -> None:
        for each in self.book:
            each.hinted.discard(card)
