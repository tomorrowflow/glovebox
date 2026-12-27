"""`glovebox contacts sync`: apply what the operator changed in Contacts to the gate's labels,
hold what is not safe to apply, and record the state (GLB-4.02, `docs/prd/contacts-sync.md`,
"The sync run" steps 1 to 3, 6 and 7, and "Contacts to the gate"; steps 4 and 5, the gate to
Contacts, are GLB-4.04's and are in `contacts/outward.py`).

One run reads the book once, computes the plan of `label import` (`contacts/plan.py`, unchanged)
and applies, with nobody asked:

- the renames of adopted cards, unless this run has more than 10 rename lines (all are held);
- the new identities of adopted cards and the labels that follow their card (origin `contacts`);
- the removal lines that a complete read proposes, only when two complete reads in a row, at
  least 10 minutes apart, both missed the number or address, and only while this run's lines and
  those applied in the last 24 hours are at most 5: a batch over that is held whole.

A `new card` line, a marked card with no label and everything kept as stored are never applied;
they stay the questions of the terminal commands. After a read that is not the whole book (the
guard of `plan._withheld_reason`, measured against a baseline that only rises by itself) no
removal is applied. The write is one transaction (`Access.apply_sync`) that checks what each line
expects the identity to hold now, so that a `label add` landing in between fails it whole; the
record of the run is written in it (`sync_record`). Nothing is written to Contacts here; the
gate to Contacts writes only where the config says `write_contacts`.

The output and the record are counts and fixed words, on a terminal too: no name, number,
address or identifier, and a failure is one fixed line. The lock of the container is held by the
caller for the whole run (`contacts/lock.py`), and the run is the same whatever has happened
before it: one that was killed at any point is repaired by the next, and two in a row leave the
state of one.
"""

import sqlite3
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TextIO

from glovebox.access import Access, AccessError, LabelChange
from glovebox.contacts.book import BookRefused, LiveBook, Refusal
from glovebox.contacts.limit import RUN_LIMIT_SECONDS, RunTimedOut, run_limit
from glovebox.contacts.outward import STOPPED_WORDS, Contribution, Outward
from glovebox.contacts.plan import Line, Plan
from glovebox.contacts.reconcile import plan_of
from glovebox.formats import minute
from glovebox.label_import import shown
from glovebox.suggest.events import SuggestError
from glovebox.suggest.numbers import country_code
from glovebox.sync_record import (
    BLOCKED,
    HELD,
    INCOMPLETE_READ,
    OK,
    PERMISSION_LOST,
    REMOVAL_LIMIT,
    RENAME_LIMIT,
    SEEN_AFTER,
    Counts,
    SyncMemory,
    SyncRecord,
    SyncRun,
    state_of,
)
from glovebox.written_record import WrittenChanged, WrittenChanges

PERMISSION_REFUSALS = frozenset(
    {
        Refusal.PERMISSION_UNANSWERED,
        Refusal.PERMISSION_DENIED,
        Refusal.PERMISSION_RESTRICTED,
        Refusal.PERMISSION_LIMITED,
        Refusal.PERMISSION_UNKNOWN,
    }
)
NO_RECORD = "there is no run of the Contacts sync to forget"
TIMED_OUT = (
    f"the Contacts sync ran longer than {RUN_LIMIT_SECONDS // 60} minutes and was stopped: "
    "the state is blocked, and the next run starts again from what both stores hold"
)


@dataclass(frozen=True)
class Decision:
    """What one run applies and holds, and what it remembers: the changes to the gate, the counts
    and the state, and the identities a complete read missed and that are still there (None after
    a read that was not complete). The identities a read saw on a card, which any read makes the
    gate forget the miss of, are `Plan.present`."""

    changes: tuple[LabelChange, ...]
    counts: Counts
    state: str
    missing: tuple[str, ...] | None
    complete: bool


def decide(plan: Plan, memory: SyncMemory, now: datetime) -> Decision:
    """The pure part of a run: the table of "Contacts to the gate" applied to `plan`, with what
    the gate remembers of earlier runs (`memory`) and the time."""
    complete = plan.withheld is None
    changes: list[LabelChange] = [change for line in plan.new for change in line.changes]
    changes += plan.follows
    renames = plan.renames if len(plan.renames) <= RENAME_LIMIT else ()
    changes += [change for line in renames for change in line.changes]

    applied: tuple[Line, ...] = ()
    held_removals = plan.withheld_count
    missing: tuple[str, ...] | None = None
    if complete:
        due = tuple(line for line in plan.removals if _missed_twice(line.identities, memory, now))
        within = len(due) + memory.applied_last_day <= REMOVAL_LIMIT
        applied = due if within else ()
        held_removals = 0 if within else len(due)
        changes += [change for line in applied for change in line.changes]
        waiting = [line for line in plan.removals if line not in applied]
        missing = tuple(identity for line in waiting for identity in line.identities)

    counts = Counts(
        cards_read=plan.cards_read,
        renamed=len(renames),
        added=len(plan.new),
        follows=len(plan.follows),
        removed=len(applied),
        held_removals=held_removals,
        held_renames=len(plan.renames) - len(renames),
    )
    state = INCOMPLETE_READ if not complete else HELD if counts.held else OK
    return Decision(tuple(changes), counts, state, missing, complete)


def _missed_twice(identities: tuple[str, ...], memory: SyncMemory, now: datetime) -> bool:
    """Whether an earlier complete read, at least 10 minutes ago, missed every one of them."""
    return all(
        identity in memory.first_missed and now - memory.first_missed[identity] >= SEEN_AFTER
        for identity in identities
    )


def sync(
    access: Access,
    book: LiveBook,
    *,
    now: datetime,
    region: str | None,
    scheduled: bool,
    out: TextIO,
    outward: Outward | None = None,
) -> int:
    """One run, under the lock the caller holds; the exit status. A read the book refuses is
    recorded (`permission_lost` for the permission, `blocked` for anything else) and raised as its
    fixed line, and so is a write the gate refuses (`blocked`): nothing else is changed. With
    `outward` (GLB-4.04) the run also settles the candidates the operator answered and, where the
    config says `write_contacts`, writes to Contacts (`contacts/outward.py`). A run that outlasts
    `RUN_LIMIT_SECONDS` (GLB-4.05) is ended, recorded as `blocked` and raised as one fixed line;
    what it had committed stays, and the next run settles the rest."""
    try:
        with run_limit(RUN_LIMIT_SECONDS):
            return _read_and_apply(access, book, now, region, scheduled, out, outward)
    except RunTimedOut:
        _record_blocked(access, SyncRun(now, scheduled, BLOCKED))
        raise AccessError(TIMED_OUT) from None


def _read_and_apply(
    access: Access,
    book: LiveBook,
    now: datetime,
    region: str | None,
    scheduled: bool,
    out: TextIO,
    outward: Outward | None,
) -> int:
    try:
        read = book.read()
    except BookRefused as refused:
        state = PERMISSION_LOST if refused.reason in PERMISSION_REFUSALS else BLOCKED
        access.record_failed_sync(SyncRun(now, scheduled, state))
        raise
    code = country_code(region) if region is not None else None
    plan = plan_of(access, read, region, code, False)
    memory = access.sync_memory([i for line in plan.removals for i in line.identities], now)
    decision = decide(plan, memory, now)
    contribution = Contribution(missing=() if decision.complete else None)
    waiting = 0
    try:
        if outward is not None:
            written = access.written()
            waiting = written.waiting()
            if not decision.complete:
                contribution = Contribution(missing=None, seen=outward.seen(written, read, code))
            elif outward.wanted(written):
                contribution = outward.contribute(
                    access, written, now=now, country_code=code, changes=decision.changes
                )
                waiting = contribution.counts.waiting
        counts = replace(decision.counts, waiting_candidates=waiting)
        run = SyncRun(now, scheduled, decision.state, decision.complete, counts)
        taken = {change.contact for change in decision.changes}
        access.apply_sync(
            [*decision.changes, *(c for c in contribution.changes if c.contact not in taken)],
            run,
            missing=decision.missing,
            seen=plan.present,
            removed_lines=decision.counts.removed,
            read=(plan.containers, plan.cards_read) if decision.complete else None,
            ties=contribution.ties,
            written=WrittenChanges(contribution.steps, contribution.missing, contribution.seen),
        )
    except (BookRefused, AccessError, WrittenChanged, SuggestError, sqlite3.Error):
        _record_blocked(access, SyncRun(now, scheduled, BLOCKED))
        raise
    tidied = 0
    if outward is not None and outward.writes and contribution.active:
        with suppress(BookRefused):
            tidied = outward.tidy(access, country_code=code)
    for line in _lines(plan, decision):
        print(line, file=out)
    if contribution.active:
        for line in outward_lines(contribution, tidied):
            print(line, file=out)
    return 0


def _record_blocked(access: Access, run: SyncRun) -> None:
    """The record of a run whose write failed; a database that cannot be written for this either
    is the same failure, and the one that is raised is the first."""
    try:
        access.record_failed_sync(run)
    except (AccessError, sqlite3.Error):
        pass


def _changed(counts: Counts) -> str:
    return (
        f"{counts.renamed} renamed, {counts.added} new,"
        f" {counts.follows} follow their card, {counts.removed} removed"
    )


def _held(counts: Counts) -> str:
    return f"held for you: {counts.held_removals} removals, {counts.held_renames} renames"


def _lines(plan: Plan, decision: Decision) -> list[str]:
    """What a run prints: the container in fixed words, counts and the state."""
    counts = decision.counts
    lines = [
        f"contacts sync: {shown(plan.container)}, {counts.cards_read} cards read,"
        f" {'complete' if decision.complete else 'incomplete'}",
    ]
    if plan.withheld is not None:
        lines.append(f"removals are not applied: {plan.withheld}")
    lines += [f"to the gate: {_changed(counts)}", _held(counts), f"state: {decision.state}"]
    return lines


def outward_lines(contribution: Contribution, tidied: int) -> list[str]:
    """What steps 4 and 5 did, as counts and fixed words: no name, number, address or ID."""
    counts = contribution.counts
    lines = [
        f"candidates: {counts.confirmed} confirmed, {counts.declined} declined,"
        f" {counts.waiting} waiting, {counts.no_valid_label} named with no valid label",
        f"to Contacts: {counts.added} numbers added, {counts.candidate_cards} candidate cards,"
        f" {counts.groups} duplicates groups",
    ]
    if counts.left:
        lines.append(f"left as they are: {counts.left} cards the application would not change")
    if counts.sources_failed:
        lines.append(f"message stores that could not be read: {counts.sources_failed}")
    if counts.clashes or counts.not_writable:
        lines.append(
            f"left alone: {counts.clashes} numbers with another label,"
            f" {counts.not_writable} cards not writable"
        )
    if counts.hint_unread:
        lines.append(f"candidate cards whose hint was not read back: {counts.hint_unread}")
    if counts.unsettled:
        lines.append(
            f"candidates left unsettled: {counts.unsettled} on a card that is not marked"
            " or not in the pinned container"
        )
    if counts.competing:
        lines.append(f"added to no card: {counts.competing} numbers that two cards ask for")
    if counts.stopped is not None:
        lines.append(f"a write to Contacts was stopped: {STOPPED_WORDS[counts.stopped]}")
    if tidied:
        lines.append(f"tidied after the gate was written: {tidied} changes")
    return lines


def status(access: Access, now: datetime, *, unscheduled: bool, out: TextIO) -> int:
    """`glovebox contacts status`: the record, as counts and fixed words. `unscheduled` first
    forgets the last scheduled run and nothing else (the way back from a sync taken out of the
    scheduler on purpose, which would read `stopped` for ever)."""
    if unscheduled and not access.forget_scheduled_sync():
        print(NO_RECORD, file=out)
    record = access.sync_record()
    for line in status_lines(record, now, access.sync_memory([], now).applied_last_day):
        print(line, file=out)
    return 0


def status_lines(record: SyncRecord | None, now: datetime, applied_last_day: int) -> list[str]:
    """What `contacts status` prints for `record` (None before the first run) at `now`."""
    state = state_of(record, now)
    if record is None:
        return [f"contacts sync: {state}"]
    counts = record.counts
    held = _held(counts)
    if record.held_since is not None:
        held += f", since {minute(record.held_since)}"
    scheduled = "never" if record.last_scheduled_run is None else minute(record.last_scheduled_run)
    complete = "never" if record.last_complete_run is None else minute(record.last_complete_run)
    return [
        f"contacts sync: {state}",
        f"last run: {minute(record.last_run)}",
        f"last scheduled run: {scheduled}",
        f"last complete run: {complete}",
        f"last read: {counts.cards_read} cards",
        f"last run changed: {_changed(counts)}",
        held,
        f"removals applied in the last 24 hours: {applied_last_day} of {REMOVAL_LIMIT}",
    ]
