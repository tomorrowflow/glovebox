"""`glovebox contacts duplicates`: show the sets of duplicate cards, ask, and replace the groups of
earlier runs with the groups of this one (GLB-3.08, `docs/prd/contacts-source-of-truth.md`).

Only a terminal is asked: elsewhere the plan is its counts and nothing is asked, written or
removed, and there is no `--yes`. Anything but a `y` leaves Contacts as it is. A confirmed run
removes every group named `Glovebox: duplicates N` in the pinned container (the names are reserved:
such a group is the sidecar's whoever made it) and then makes the groups of the sets it finds now,
so that the state afterwards depends on the cards and the answers alone: a set the operator merged
is gone with its group, a set not yet merged gets its group again, and a run that was interrupted
is repaired by the next. `--cleanup` removes the groups and makes none. Removing a group removes no
card, and nothing here changes, deletes, merges or links one. After the last answer the book is
read again and the plan computed again; if it differs from the one shown, nothing is written.
"""

from typing import TextIO

from glovebox.access import Access, AccessError
from glovebox.contacts.duplicates import Duplicate, Duplicates, find_duplicates, lines_of
from glovebox.contacts.framework_api import GroupRecord
from glovebox.contacts.group_book import GroupBook
from glovebox.label_import import shown
from glovebox.suggest.numbers import country_code

STALE = "the address book changed while the plan was open: run again"
NOTHING_TO_CHANGE = "nothing to change"
NOTHING_CONFIRMED = "nothing confirmed, nothing written"


def duplicates(
    book: GroupBook,
    gate: Access | None,
    *,
    region: str | None,
    cleanup: bool,
    out: TextIO,
    stdin: TextIO,
) -> int:
    """Run the command; the exit status (1 when the operator was asked and confirmed nothing). A
    refused read, a stale plan and a group that could not be written are errors. `gate` is the
    gate's database, read for the ties and the labels, never written; `--cleanup` reads none."""
    code = country_code(region) if region is not None else None
    shown_plan = _plan(book, gate, code, cleanup)
    terminal = stdin.isatty() and out.isatty()
    for line in lines_of(shown_plan, names=terminal, cleanup=cleanup):
        print(line, file=out)
    if not terminal:
        return 0
    groupable = () if cleanup else shown_plan.groupable
    if not (shown_plan.earlier or groupable):
        print(NOTHING_TO_CHANGE, file=out)
        return 0
    asker = _Asker(out, stdin)
    chosen = _confirmed(asker, shown_plan, groupable, cleanup)
    if chosen is None:
        print(NOTHING_CONFIRMED, file=out)
        return 1
    removing, creating = chosen
    if _plan(book, gate, code, cleanup) != shown_plan:
        raise AccessError(STALE)
    book.replace(removing, [each.group for each in creating])
    print(
        f"removed {len(removing)} group{'' if len(removing) == 1 else 's'}, "
        f"created {len(creating)} group{'' if len(creating) == 1 else 's'}",
        file=out,
    )
    return 0


def _plan(book: GroupBook, gate: Access | None, code: str | None, cleanup: bool) -> Duplicates:
    read = book.read(with_cards=not cleanup)
    if gate is None:
        return find_duplicates(read, (), (), code)
    labeled = {identity for identity, _, _ in gate.contact_label_origins()}
    return find_duplicates(read, labeled, gate.contact_ties(), code)


class _Asker:
    """Questions on the terminal. The end of the input and anything but `y` are a no."""

    def __init__(self, out: TextIO, stdin: TextIO) -> None:
        self._out = out
        self._stdin = stdin

    def reply(self, question: str) -> str:
        self._out.write(f"{question} ")
        self._out.flush()
        return self._stdin.readline().strip().lower()

    def yes(self, question: str) -> bool:
        return self.reply(question) == "y"


def _confirmed(
    asker: _Asker, plan: Duplicates, groupable: tuple[Duplicate, ...], cleanup: bool
) -> tuple[list[GroupRecord], list[Duplicate]] | None:
    """The groups to remove and the sets to make groups of, or None when nothing is confirmed."""
    earlier = list(plan.earlier)
    removing = len(earlier)
    if cleanup:
        question = f"remove {_groups(removing)}? [y/N]"
        return (earlier, []) if asker.yes(question) else None
    parts = []
    if removing:
        parts.append(f"remove {removing} earlier group{'' if removing == 1 else 's'}")
    if groupable:
        parts.append(f"create {len(groupable)} in {shown(plan.container)}")
    options = "[y/N/p]" if groupable else "[y/N]"
    answer = asker.reply(f"{' and '.join(parts)}? {options}")
    if answer == "y":
        return earlier, list(groupable)
    if answer != "p" or not groupable:
        return None
    # Set by set. Declining the removal keeps the earlier groups, and a set whose group is one of
    # them is not made again: two groups would carry one name.
    removed = earlier if earlier and asker.yes(f"remove {_groups(removing)}? [y/N]") else []
    kept = {group.name for group in earlier} - {group.name for group in removed}
    made = []
    for each in groupable:
        if each.group.name in kept:
            continue
        who = ", ".join(shown(member.name) for member in each.here)
        if asker.yes(f"set {each.number} ({who}): make its group? [y/N]"):
            made.append(each)
    return (removed, made) if removed or made else None


def _groups(count: int) -> str:
    return f"{count} earlier group{'' if count == 1 else 's'}"
