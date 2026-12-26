"""`glovebox label import`: read the book and the gate's labels, show the plan, ask,
and write what the operator confirmed (GLB-3.04, `docs/prd/contacts-source-of-truth.md`).

Only a terminal is asked: elsewhere the plan is its counts and nothing is asked or written, and
there is no `--yes`, so a run nobody answers changes nothing. Anything but a `y` leaves that
section as it is, and nothing is remembered: the same lines are in the next plan. After the last
answer the book and the labels are read again and the plan is computed again; if it differs from
the one that was shown nothing is written. The gate's write is one transaction that checks the
label each line expects (`Access.apply_reconciliation`), and nothing is written outside it, a
time included: a read the operator did not confirm leaves no trace.

A confirmed `new card` line makes a card (GLB-3.07, `contacts/newcards.py`): **Contacts first,
then the gate**. The cards are made and read back before the gate is written, and the gate write
carries the changes that follow them (the labels the gate wrote for that number or address take
the origin Contacts) with everything else the operator confirmed. If cards could not all be made
nothing is written to the gate at all: the cards that were made are marked and have no label
there, which the next run lists as `added by Glovebox, no label`, and the people with no card yet
come back as `new card` lines.
"""

from collections.abc import Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import TextIO

from glovebox.access import Access, AccessError, LabelChange, Reconciled
from glovebox.contacts.book import BookRead, LiveBook
from glovebox.contacts.newcards import (
    NO_WRITER,
    Added,
    CardMaker,
    Wish,
    add_or_report,
    gate_write_after_cards,
)
from glovebox.contacts.plan import Line, Plan, line_text, lines_of, plan_reconciliation
from glovebox.label_import import shown
from glovebox.suggest.numbers import country_code

STALE = "the address book or the labels changed while the plan was open: run again"
NOTHING_TO_CHANGE = "nothing to change"
NOTHING_CONFIRMED = "nothing confirmed, nothing written"
NO_CARD_MADE = "no card was made: each person is on a card now: run again"


def reconcile(
    access: Access,
    book: LiveBook,
    *,
    now: datetime,
    region: str | None,
    fewer_cards: bool,
    out: TextIO,
    stdin: TextIO,
    cards: CardMaker | None = None,
) -> int:
    """Run the reconciliation; the exit status (1 when the operator was asked and confirmed
    nothing, and when cards that were confirmed could not all be made). A refused read or a stale
    plan is an error. `cards` makes the cards of the confirmed `new card` lines: with none, such a
    line is offered, and a `y` says that no card can be added."""
    code = country_code(region) if region is not None else None
    shown = _plan(access, book, region, code, fewer_cards)
    terminal = stdin.isatty() and out.isatty()
    for line in lines_of(shown, names=terminal):
        print(line, file=out)
    if not terminal:
        return 0
    if shown.empty:
        print(NOTHING_TO_CHANGE, file=out)
        return 0
    changes, wanted = _confirmed(shown, _Asker(out, stdin))
    if wanted and cards is None:
        print(NO_WRITER, file=out)
        wanted = []
        if not changes:
            return 1
    if not changes and not wanted:
        print(NOTHING_CONFIRMED, file=out)
        return 1
    if _plan(access, book, region, code, fewer_cards) != shown:
        raise AccessError(STALE)
    made = Added((), 0)
    if wanted and cards is not None:
        # The wishes: one number or address each, the label, nothing else.
        wishes = [Wish.of(line.label, line.identities) for line in wanted]
        day = now.astimezone(UTC).date()
        if (result := add_or_report(cards, wishes, day=day, country_code=code, out=out)) is None:
            return 1
        made = result
        # A person who got no card because one is there now keeps the lines for the next run.
        changes += [change for line in made.made_of(wanted) for change in line.changes]
        if not changes and not made.count:
            print(NO_CARD_MADE, file=out)
            return 1
    # The write is made under the lock of the container, as the cards were: the sync does not
    # run while it is made, and a sync that is running refuses it (GLB-4.02).
    with gate_write_after_cards(made.count, out), cards.exclusive() if cards else nullcontext():
        access.apply_reconciliation(changes, [], _reconciled(shown, now, made.count))
    print(f"wrote {len(changes)} label changes", file=out)
    return 0


def _reconciled(plan: Plan, now: datetime, made: int = 0) -> Reconciled:
    """What the gate keeps of this run: the cards the book holds now, those just made included.
    A read that held its removals back is not a baseline: keeping what the last confirmed run
    saw stops a short read, once confirmed for something else, from making the next one look
    whole."""
    if plan.withheld is None or plan.last is None:
        return Reconciled(now, plan.containers, plan.cards_read + made)
    return Reconciled(now, plan.last.containers, plan.last.cards)


def _plan(
    access: Access, book: LiveBook, region: str | None, code: str | None, fewer_cards: bool
) -> Plan:
    return plan_of(access, book.read(), region, code, fewer_cards)


def plan_of(
    access: Access, read: BookRead, region: str | None, code: str | None, fewer_cards: bool
) -> Plan:
    """The plan for one read of the book and the labels, ties and last reconciliation the gate
    holds now. Nothing is written: `label suggest` prints its counts first. The read is measured
    against the baseline, which is the last confirmed reconciliation and what a complete run of
    the Contacts sync saw since, if that was more (GLB-4.02)."""
    stored = {
        identity: (label, origin) for identity, label, origin in access.contact_label_origins()
    }
    return plan_reconciliation(
        read,
        stored,
        access.contact_ties(),
        access.baseline(),
        region=region,
        country_code=code,
        fewer_cards=fewer_cards,
    )


class _Asker:
    """Questions on the terminal. The end of the input and anything but `y` are a no."""

    def __init__(self, out: TextIO, stdin: TextIO) -> None:
        self._out = out
        self._stdin = stdin

    def yes(self, question: str) -> bool:
        return self.reply(question).strip().lower() == "y"

    def reply(self, question: str) -> str:
        self._out.write(f"{question} ")
        self._out.flush()
        return self._stdin.readline()

    def section(self, question: str, lines: Sequence[Line]) -> list[Line]:
        """The lines of a section the operator confirmed: all of them for `y`, those answered
        one by one for `p`, none otherwise."""
        answer = self.reply(f"{question} [y/N/p]").strip().lower()
        if answer == "y":
            return list(lines)
        if answer != "p":
            return []
        return [line for line in lines if self.yes(f"{line_text(line)}? [y/N]")]


def _confirmed(plan: Plan, asker: _Asker) -> tuple[list[LabelChange], list[Line]]:
    """Ask the questions after the whole plan: what the answers change in the gate at once, and
    the `new card` lines confirmed, whose changes wait until their cards are made."""
    changes: list[LabelChange] = []
    wanted: list[Line] = []
    if plan.bulk or plan.follows:
        parts = [
            f"{len(plan.new)} new" if plan.new else "",
            f"{len(plan.renames)} renamed" if plan.renames else "",
            f"{len(plan.follows)} that follow their card" if plan.follows else "",
        ]
        question = f"apply {', '.join(part for part in parts if part)}?"
        answer = asker.reply(f"{question} [y/N/p]").strip().lower()
        if answer == "y":
            chosen, follow = list(plan.bulk), True
        elif answer == "p":
            chosen = [line for line in plan.bulk if asker.yes(f"{line_text(line)}? [y/N]")]
            follow = bool(plan.follows) and asker.yes(
                f"{len(plan.follows)} that follow their card? [y/N]"
            )
        else:
            chosen, follow = [], False
        changes += [change for line in chosen for change in line.changes]
        if follow:
            changes += plan.follows
    if plan.removals:
        count = len(plan.removals)
        removed = asker.section(f"remove {count} label{'s' if count > 1 else ''}?", plan.removals)
        changes += [change for line in removed for change in line.changes]
    if plan.new_cards:
        count = len(plan.new_cards)
        wanted = asker.section(
            f'add {count} card{"s" if count > 1 else ""} to "Glovebox" in {shown(plan.container)}?',
            plan.new_cards,
        )
    for line in plan.marked:
        if asker.yes(f"{line_text(line)}? [y/N]"):
            changes += line.changes
    return changes, wanted
