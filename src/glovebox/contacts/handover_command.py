"""`glovebox contacts handover`: show the plan, ask, make the duplicates groups and mark the adopted
cards (GLB-4.03, `docs/prd/contacts-sync.md`, "The handover").

The operator's own adopted cards are handed over to Glovebox once, on the terminal and by their
answer: the command never runs by itself (the sync never marks a card), has no `--yes`, and off a
terminal prints its counts and writes nothing. Anything but a `y` leaves Contacts as it is. It asks
two things, the groups first and then the marks, and each has a `p` that asks one at a time:

* `create 11 groups in ...? [y/N/p]` makes `Glovebox: duplicates N` for the sets of cards that
  share a number or an address when one of them carries the mark, under free numbers, and never
  removes a group or makes a second one for a set that has one (`handover.plan_handover`);
* `mark 112 cards in ... as writable by Glovebox? [y/N/p]` adds the mark `added by Glovebox`, dated
  the day of the run, to the adopted cards of the pinned container that carry none, and changes
  nothing of a card but that one date (`marking.CardMarker`, `updater_api.CardUpdater`). `p` asks
  card by card, `q` stops asking, which is how the first five cards are marked and looked at before
  the rest.

After the last answer the book is read again and the plan computed again, under the lock of the
container that the writes are made under (`GroupBook.exclusive`): a plan that differs from the one
shown, or another command holding the lock, writes nothing. The groups are made first; if one is
not, the counts are printed and no card is marked. A run that stops or is interrupted leaves what
is done, and a second run offers what is left: nothing is remembered but what the cards and the
groups say. Names are on a terminal only; what is printed after a write is counts. The gate's
database is opened read-only, for its labels and ties, and never written.
"""

from collections.abc import Callable, Collection
from datetime import date
from pathlib import Path
from typing import TextIO

from glovebox.access import AccessError
from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.duplicates import member_name
from glovebox.contacts.duplicates_command import (
    NOTHING_CONFIRMED,
    NOTHING_TO_CHANGE,
    STALE,
    Asker,
    counted,
    gate_ties,
)
from glovebox.contacts.group_book import GroupBook, GroupRead
from glovebox.contacts.grouping import GroupMaker
from glovebox.contacts.handover import (
    HandoverPlan,
    ToMark,
    cards_to_mark,
    lines_of,
    plan_handover,
)
from glovebox.contacts.marking import CardMarker
from glovebox.label_import import shown
from glovebox.suggest.numbers import country_code


def handover(
    book: GroupBook,
    marker: CardMarker,
    maker: GroupMaker,
    gate_db: Path,
    *,
    region: str | None,
    day: date,
    out: TextIO,
    stdin: TextIO,
) -> int:
    """Run the command; the exit status (1 when the operator was asked and confirmed nothing). A
    refused read, a stale plan and a group or a card that could not be written are errors."""
    code = country_code(region) if region is not None else None
    first = _plan(book, gate_db, code, region)
    terminal = stdin.isatty() and out.isatty()
    for line in lines_of(first, names=terminal):
        print(line, file=out)
    if not terminal:
        return 0
    if first.empty:
        print(NOTHING_TO_CHANGE, file=out)
        return 0
    asker = Asker(out, stdin)
    groups = _groups_confirmed(asker, first)
    cards = _marks_confirmed(asker, first)
    if not (groups or cards):
        print(NOTHING_CONFIRMED, file=out)
        return 1
    # The check and the writes are one step under the lock of the container: two runs that both
    # confirmed cannot both pass the check before either has written, nor can one run while the
    # Contacts sync does. A run that finds the lock held is refused and never waits.
    with book.exclusive():
        if _plan(book, gate_db, code, region) != first:
            raise AccessError(STALE)
        if groups:
            _make_groups(maker, first, groups, out)
        if cards:
            labeled, ties = gate_ties(gate_db)
            # The same rule of adoption as the plan, over each fresh read of the run.
            _mark(marker, cards, day, lambda read: cards_to_mark(read, labeled, ties, code), out)
    return 0


def _plan(book: GroupBook, gate_db: Path, code: str | None, region: str | None) -> HandoverPlan:
    read = book.read(with_members=True)
    labeled, ties = gate_ties(gate_db)
    return plan_handover(read, labeled, ties, code, region)


def _groups_confirmed(asker: Asker, plan: HandoverPlan) -> list[int]:
    """The sets (by place in `plan.offered`) the operator wants a group for."""
    offered = plan.offered
    if not offered:
        return []
    answer = asker.reply(
        f"create {counted(len(offered), 'group')} in {shown(plan.container)}? [y/N/p]"
    )
    if answer == "y":
        return list(range(len(offered)))
    if answer != "p":
        return []
    return [
        place
        for place, each in enumerate(offered)
        if asker.yes(
            f"set {each.number} ({', '.join(member_name(m) for m in each.members)}): "
            "make its group? [y/N]"
        )
    ]


def _marks_confirmed(asker: Asker, plan: HandoverPlan) -> list[ToMark]:
    """The cards the operator wants marked. `p` asks one at a time and `q`, or the end of the
    input, stops asking: the cards asked about before it are the ones chosen."""
    if not plan.to_mark:
        return []
    answer = asker.reply(
        f"mark {counted(len(plan.to_mark), 'card')} in {shown(plan.container)} "
        "as writable by Glovebox? [y/N/p]"
    )
    if answer == "y":
        return list(plan.to_mark)
    if answer != "p":
        return []
    chosen: list[ToMark] = []
    for card in plan.to_mark:
        who = shown(card.name) if card.name else "(no name)"
        reply = asker.reply(f"{who}: mark it? [y/N/q]")
        if reply == "q":
            break
        if reply == "y":
            chosen.append(card)
    return chosen


def _make_groups(maker: GroupMaker, plan: HandoverPlan, chosen: list[int], out: TextIO) -> None:
    """Make the groups and say how many are **read back** with all their cards: none is removed,
    and a name that a group holds is never used twice. A group that is not made, filled and read
    back stops the run before any card is marked."""
    done = maker.make([plan.offered[place].group for place in chosen], plan.taken)
    print(f"created {counted(done.created, 'group')}", file=out)
    for each in done.renumbered:
        print(f"set {each.set_number} made as {each.group_name}", file=out)
    if done.complete:
        return
    left = [f"{counted(done.unmade, 'group')} not made"]
    if done.codes:
        left.append(f"framework error codes {', '.join(map(str, done.codes))}")
    print(", ".join(left), file=out)
    raise BookRefused(Refusal.GROUP_MEMBERS)


def _mark(
    marker: CardMarker,
    cards: list[ToMark],
    day: date,
    due: Callable[[GroupRead], Collection[ToMark]],
    out: TextIO,
) -> None:
    done = marker.mark(cards, day=day, due=due)
    line = f"marked {done.marked} of {counted(done.wanted, 'card')}"
    print(f"{line}, {done.skipped} already marked" if done.skipped else line, file=out)
    if done.stopped is not None:
        raise BookRefused(done.stopped)
