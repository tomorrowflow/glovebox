"""`glovebox label import --contacts`: read the book and the gate's labels, show the plan, ask,
and write what the operator confirmed (GLB-3.04, `docs/prd/contacts-source-of-truth.md`).

Only a terminal is asked: elsewhere the plan is its counts and nothing is asked or written, and
there is no `--yes`, so a run nobody answers changes nothing. Anything but a `y` leaves that
section as it is, and nothing is remembered: the same lines are in the next plan. After the last
answer the book and the labels are read again and the plan is computed again; if it differs from
the one that was shown nothing is written. The gate's write is one transaction that checks the
label each line expects (`Access.apply_reconciliation`), and nothing is written outside it, a
time included: a read the operator did not confirm leaves no trace.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import TextIO

from glovebox.access import Access, AccessError, LabelChange, Reconciled
from glovebox.contacts.book import BookRead, LiveBook
from glovebox.contacts.plan import Line, Plan, line_text, lines_of, plan_reconciliation
from glovebox.label_import import shown
from glovebox.suggest.numbers import country_code

STALE = "the address book or the labels changed while the plan was open: run again"
NOTHING_TO_CHANGE = "nothing to change"
NOTHING_CONFIRMED = "nothing confirmed, nothing written"
NO_NEW_CARDS_YET = "a card is not added to Contacts yet: nothing was added"


def reconcile(
    access: Access,
    book: LiveBook,
    *,
    now: datetime,
    region: str | None,
    fewer_cards: bool,
    out: TextIO,
    stdin: TextIO,
) -> int:
    """Run the reconciliation; the exit status (1 when the operator was asked and confirmed
    nothing). A refused read or a stale plan is an error."""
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
    asker = _Asker(out, stdin)
    changes = _confirmed(shown, asker)
    if asker.cards_wanted:
        print(NO_NEW_CARDS_YET, file=out)
    if not changes:
        if not asker.cards_wanted:
            print(NOTHING_CONFIRMED, file=out)
        return 1
    if _plan(access, book, region, code, fewer_cards) != shown:
        raise AccessError(STALE)
    access.apply_reconciliation(changes, [], _reconciled(shown, now))
    print(f"wrote {len(changes)} label changes", file=out)
    return 0


def _reconciled(plan: Plan, now: datetime) -> Reconciled:
    """What the gate keeps of this run. A read that held its removals back is not a baseline:
    keeping what the last confirmed run saw stops a short read, once confirmed for something
    else, from making the next one look whole."""
    if plan.withheld is None or plan.last is None:
        return Reconciled(now, plan.containers, plan.cards_read)
    return Reconciled(now, plan.last.containers, plan.last.cards)


def _plan(
    access: Access, book: LiveBook, region: str | None, code: str | None, fewer_cards: bool
) -> Plan:
    return plan_of(access, book.read(), region, code, fewer_cards)


def plan_of(
    access: Access, read: BookRead, region: str | None, code: str | None, fewer_cards: bool
) -> Plan:
    """The plan for one read of the book and the labels, ties and last reconciliation the gate
    holds now. Nothing is written: `label suggest --contacts` prints its counts first."""
    stored = {
        identity: (label, origin) for identity, label, origin in access.contact_label_origins()
    }
    return plan_reconciliation(
        read,
        stored,
        access.contact_ties(),
        access.last_reconciliation(),
        region=region,
        country_code=code,
        fewer_cards=fewer_cards,
    )


class _Asker:
    """Questions on the terminal. The end of the input and anything but `y` are a no."""

    def __init__(self, out: TextIO, stdin: TextIO) -> None:
        self._out = out
        self._stdin = stdin
        self.cards_wanted = False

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


def _confirmed(plan: Plan, asker: _Asker) -> list[LabelChange]:
    """Ask the questions after the whole plan and return what the answers change in the gate."""
    changes: list[LabelChange] = []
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
        added = asker.section(
            f'add {count} card{"s" if count > 1 else ""} to "Glovebox" in {shown(plan.container)}?',
            plan.new_cards,
        )
        asker.cards_wanted = bool(added)
    for line in plan.marked:
        if asker.yes(f"{line_text(line)}? [y/N]"):
            changes += line.changes
    return changes
