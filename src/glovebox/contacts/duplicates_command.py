"""`glovebox contacts duplicates`: show the sets of duplicate cards, ask, and replace the groups of
earlier runs with the groups of this one (GLB-3.08, `docs/prd/contacts-source-of-truth.md`).

Only a terminal is asked: elsewhere the plan is its counts and nothing is asked, written or
removed, and there is no `--yes`. Anything but a `y` leaves Contacts as it is. A confirmed run
removes every group named `Glovebox: duplicates N` in the pinned container (the names are reserved:
such a group is the sidecar's whoever made it) and then makes the groups of the sets it finds now,
so that the state afterwards depends on the cards and the answers alone: a set the operator merged
is gone with its group, and a set not yet merged gets its group again. A group that cannot be
removed or made does not stop the others: the counts and the framework's error numbers are
printed, and no repair by a rerun is promised. A group that will not go stays as it is and keeps
its name; a set whose number it holds is made under the next free number and the run says so
(`set 1 made as Glovebox: duplicates 3`), so that one stuck group keeps no other set from its
group. `--cleanup` removes the groups and makes none.
Removing a group removes no card, and nothing here changes, deletes, merges or links one. After the
last answer the book is read again and the plan computed again, under the lock of the container
(`GroupBook.exclusive`) that the writes are made under; if the plan differs from the one shown, or
another run holds the lock, nothing is written. The gate's database is opened read-only, for the
ties and the labels, and never written.
"""

import sqlite3
from pathlib import Path
from typing import TextIO

from glovebox.access import AccessError
from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.duplicates import (
    DuplicateSet,
    DuplicatesPlan,
    find_duplicates,
    lines_of,
    member_name,
)
from glovebox.contacts.framework_api import GroupRecord
from glovebox.contacts.group_book import GroupBook
from glovebox.label_import import shown
from glovebox.readonly import authorizer, read_only
from glovebox.suggest.numbers import country_code

STALE = "the address book changed while the plan was open: run again"
NOTHING_TO_CHANGE = "nothing to change"
NOTHING_CONFIRMED = "nothing confirmed, nothing written"
GATE_UNREADABLE = "the gate's database cannot be read for its ties: is it made by this release?"

_GATE_READS = {
    ("contact_labels", "identity"),
    ("contact_ties", "identity"),
    ("contact_ties", "card_identity"),
}  # also read by the handover (`handover_command.py`), which reads nothing more of the gate


def duplicates(
    book: GroupBook,
    gate_db: Path | None,
    *,
    region: str | None,
    cleanup: bool,
    out: TextIO,
    stdin: TextIO,
) -> int:
    """Run the command; the exit status (1 when the operator was asked and confirmed nothing). A
    refused read, a stale plan and a group that could not be written are errors. `gate_db` is the
    gate's database, read-only, for the ties and the labels; `--cleanup` passes none."""
    code = country_code(region) if region is not None else None
    first = _plan(book, gate_db, code, cleanup)
    terminal = stdin.isatty() and out.isatty()
    for line in lines_of(first, names=terminal, cleanup=cleanup):
        print(line, file=out)
    if not terminal:
        return 0
    groupable = () if cleanup else first.groupable
    if not (first.earlier or groupable):
        print(NOTHING_TO_CHANGE, file=out)
        return 0
    chosen = _confirmed(Asker(out, stdin), first, groupable, cleanup)
    if chosen is None:
        print(NOTHING_CONFIRMED, file=out)
        return 1
    removing, creating = chosen
    # The check and the write are one step under the lock of the container: two runs that both
    # confirmed cannot both pass the check before either has written. The one that finds the lock
    # held is refused (it never waits); one that starts after the other has finished finds its
    # plan stale.
    with book.exclusive():
        if _plan(book, gate_db, code, cleanup) != first:
            raise AccessError(STALE)
        done = book.replace(removing, [each.group for each in creating])
    print(
        f"removed {counted(done.removed, 'group')}, created {counted(done.created, 'group')}",
        file=out,
    )
    for each in done.renumbered:
        print(f"set {each.set_number} made as {each.group_name}", file=out)
    if done.complete:
        return 0
    left = []
    if done.kept:
        left.append(f"{counted(done.kept, 'group')} could not be removed (kept as it is)")
    if done.unmade:
        left.append(f"{counted(done.unmade, 'group')} not made")
    if done.codes:
        left.append(f"framework error codes {', '.join(map(str, done.codes))}")
    print(", ".join(left), file=out)
    raise BookRefused(Refusal.GROUP_WRITE)


def _plan(book: GroupBook, gate_db: Path | None, code: str | None, cleanup: bool) -> DuplicatesPlan:
    read = book.read(with_cards=not cleanup)
    labeled, ties = gate_ties(gate_db)
    return find_duplicates(read, labeled, ties, code)


def gate_ties(gate_db: Path | None) -> tuple[set[str], list[tuple[str, str]]]:
    """The identities the gate has labels for and its ties, in one read-only snapshot. A database
    that is not there is a scratch one still to be made: it has none, and nothing makes it."""
    if gate_db is None or not gate_db.exists() or gate_db.stat().st_size == 0:
        return set(), []
    try:
        with read_only(gate_db, authorizer(_GATE_READS)) as database:
            database.execute("begin")
            labeled = {row[0] for row in database.execute("select identity from contact_labels")}
            ties = [
                (str(identity), str(card))
                for identity, card in database.execute(
                    "select identity, card_identity from contact_ties"
                )
            ]
            database.execute("end")
    except (OSError, sqlite3.Error):
        raise AccessError(GATE_UNREADABLE) from None
    return labeled, ties


class Asker:
    """Questions on the terminal. Anything but `y` is a no, and the end of the input is answered
    `q`, which the questions that have a stop (the handover's `p`) take as one."""

    def __init__(self, out: TextIO, stdin: TextIO) -> None:
        self._out = out
        self._stdin = stdin

    def reply(self, question: str) -> str:
        self._out.write(f"{question} ")
        self._out.flush()
        line = self._stdin.readline()
        # The end of the input is a `q`: it stops the questions that have one, and every other
        # question reads it as no.
        return line.strip().lower() if line else "q"

    def yes(self, question: str) -> bool:
        return self.reply(question) == "y"


def _confirmed(
    asker: Asker, plan: DuplicatesPlan, groupable: tuple[DuplicateSet, ...], cleanup: bool
) -> tuple[list[GroupRecord], list[DuplicateSet]] | None:
    """The groups to remove and the sets to make groups of, or None when nothing is confirmed."""
    earlier = list(plan.earlier)
    if cleanup:
        return (
            (earlier, []) if asker.yes(f"remove {counted(len(earlier), 'group')}? [y/N]") else None
        )
    removal = f"remove {counted(len(earlier), 'earlier group')}"
    parts = [removal] if earlier else []
    if groupable:
        parts.append(f"create {len(groupable)} in {shown(plan.container)}")
    answer = asker.reply(f"{' and '.join(parts)}? {'[y/N/p]' if groupable else '[y/N]'}")
    if answer == "y":
        return earlier, list(groupable)
    if answer != "p" or not groupable:
        return None
    # Set by set. Declining the removal keeps the earlier groups, and a set whose group is one of
    # them is not made again: two groups would carry one name.
    removed = earlier if earlier and asker.yes(f"{removal}? [y/N]") else []
    kept = {group.name for group in earlier} - {group.name for group in removed}
    made = []
    for each in groupable:
        if each.group.name in kept:
            continue
        who = ", ".join(member_name(member) for member in each.here)
        if asker.yes(f"set {each.number} ({who}): make its group? [y/N]"):
            made.append(each)
    return (removed, made) if removed or made else None


def counted(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"
