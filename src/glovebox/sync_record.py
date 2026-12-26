"""The record of the Contacts sync (GLB-4.02, `docs/prd/contacts-sync.md`, "Notices, and what the
operator can see").

Counts, fixed words and minutes, never a name, a number, an address or an identifier: the record
is what `glovebox contacts status` prints and the tool `get_contacts_sync` serves, so it lives
here, outside `glovebox.contacts`, which the gate never imports. The sidecar's run writes it
(`Access.apply_sync`, `Access.record_failed_sync`) and the gate only reads it.

Four tables hold it, all in the gate's database:

- `contacts_sync`: one row, the last run: its minutes, its state and its counts;
- `contacts_baseline`: one row, the containers and cards a complete run read, which only rises
  by itself (a run of `label import` that the operator confirms replaces it with what it saw);
- `contacts_missing`: the keyed digest of each number or address that no card holds, and the
  minute a complete read first missed it, so that nothing is taken for gone on one read;
- `contacts_removals`: the minute and the number of the removal lines the sync applied, kept for
  24 hours, which the threshold counts.
"""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from glovebox.formats import MINUTE_FORMAT, minute

# The closed list of states, in the order in which the first that holds is the state.
STOPPED = "stopped"
PERMISSION_LOST = "permission_lost"
BLOCKED = "blocked"
INCOMPLETE_READ = "incomplete_read"
HELD = "held"
OK = "ok"
NEVER = "never"
STATES = (STOPPED, PERMISSION_LOST, BLOCKED, INCOMPLETE_READ, HELD, OK, NEVER)

# The states a run writes itself: `stopped` is derived from the clock by whoever reads the
# record, and `never` is the absence of one.
WRITTEN_STATES = (PERMISSION_LOST, BLOCKED, INCOMPLETE_READ, HELD, OK)

STOPPED_AFTER = timedelta(minutes=45)  # the last scheduled run is older than this
SEEN_AFTER = timedelta(minutes=10)  # a second complete read at least this long after the first
REMOVAL_LIMIT = 5  # removal lines applied in any REMOVAL_WINDOW
REMOVAL_WINDOW = timedelta(hours=24)
RENAME_LIMIT = 10  # more rename lines in one run are all held


@dataclass(frozen=True)
class Counts:
    """What one run did and held, as counts. A removal or a rename is one line, one card."""

    cards_read: int = 0
    renamed: int = 0
    added: int = 0
    follows: int = 0
    removed: int = 0
    held_removals: int = 0
    held_renames: int = 0
    waiting_candidates: int = 0

    @property
    def held(self) -> int:
        return self.held_removals + self.held_renames


@dataclass(frozen=True)
class SyncRun:
    """One run to record. `counts` is None for a run that read nothing (the permission or the
    container was refused, or the write failed): the counts of the run before it stay as they
    were, and so does the minute of the last complete run. `complete` says that the read was the
    whole book."""

    at: datetime
    scheduled: bool
    state: str
    complete: bool = False
    counts: Counts | None = None

    def __post_init__(self) -> None:
        if self.state not in WRITTEN_STATES:
            raise ValueError("a run writes one of the states a run can end in")
        if self.at.tzinfo is None:
            raise ValueError("the time of a run has a time zone")


@dataclass(frozen=True)
class SyncRecord:
    last_run: datetime
    last_scheduled_run: datetime | None
    last_complete_run: datetime | None
    state: str  # as the last run wrote it
    held_since: datetime | None
    counts: Counts

    def state_at(self, now: datetime) -> str:
        """The state the operator sees: `stopped` when a scheduled run has been and the last one
        is more than 45 minutes old, else the state the last run wrote."""
        scheduled = self.last_scheduled_run
        if scheduled is not None and now - scheduled > STOPPED_AFTER:
            return STOPPED
        return self.state


def state_of(record: SyncRecord | None, now: datetime) -> str:
    return NEVER if record is None else record.state_at(now)


@dataclass(frozen=True)
class SyncMemory:
    """What an earlier run left that this one decides with: the minute a complete read first
    missed each identity it was asked about, the removal lines applied in the last 24 hours,
    and the record."""

    first_missed: dict[str, datetime]
    applied_last_day: int
    record: SyncRecord | None


def read_record(database: sqlite3.Connection) -> SyncRecord | None:
    row = database.execute(
        "select last_run, last_scheduled_run, last_complete_run, state, held_since,"
        " cards_read, renamed, added, follows, removed, held_removals, held_renames,"
        " waiting_candidates from contacts_sync"
    ).fetchone()
    if row is None:
        return None
    return SyncRecord(
        last_run=_parsed(row[0]),
        last_scheduled_run=_parsed_or_none(row[1]),
        last_complete_run=_parsed_or_none(row[2]),
        state=str(row[3]),
        held_since=_parsed_or_none(row[4]),
        counts=Counts(*(int(value) for value in row[5:])),
    )


def write_record(database: sqlite3.Connection, run: SyncRun) -> None:
    """The row of the run, with the minutes and the counts of the one before kept where this run
    does not say them: a hand run keeps the last scheduled run, a run that did not read keeps the
    counts, and `held_since` is the minute the hold began (kept while it lasts)."""
    before = read_record(database)
    at = run.at.astimezone(UTC)
    scheduled = at if run.scheduled else (before.last_scheduled_run if before else None)
    complete = at if run.complete else (before.last_complete_run if before else None)
    counts = run.counts or (before.counts if before else Counts())
    since = None
    if counts.held:
        since = before.held_since if before and before.held_since else at
    database.execute(
        "insert or replace into contacts_sync (only_row, last_run, last_scheduled_run,"
        " last_complete_run, state, held_since, cards_read, renamed, added, follows, removed,"
        " held_removals, held_renames, waiting_candidates)"
        " values (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            minute(at),
            None if scheduled is None else minute(scheduled),
            None if complete is None else minute(complete),
            run.state,
            None if since is None else minute(since),
            counts.cards_read,
            counts.renamed,
            counts.added,
            counts.follows,
            counts.removed,
            counts.held_removals,
            counts.held_renames,
            counts.waiting_candidates,
        ),
    )


def forget_scheduled_run(database: sqlite3.Connection) -> bool:
    """Forget the last scheduled run and nothing else (`contacts status --unscheduled`); False
    where there is no record."""
    return database.execute("update contacts_sync set last_scheduled_run = null").rowcount > 0


def raise_baseline(database: sqlite3.Connection, at: datetime, containers: int, cards: int) -> None:
    """Record the containers and cards a complete run read, where they are not lower than the
    baseline: by itself the baseline only rises."""
    database.execute(
        "insert into contacts_baseline (only_row, at, containers, cards) values (1, ?, ?, ?)"
        " on conflict (only_row) do update set at = excluded.at,"
        " containers = max(containers, excluded.containers), cards = max(cards, excluded.cards)",
        (minute(at.astimezone(UTC)), containers, cards),
    )


def count_applied(database: sqlite3.Connection, now: datetime) -> int:
    """The removal lines applied in the 24 hours before `now`."""
    row = database.execute(
        "select coalesce(sum(lines), 0) from contacts_removals where applied > ?",
        (minute(now.astimezone(UTC) - REMOVAL_WINDOW),),
    ).fetchone()
    return int(row[0])


def log_removals(database: sqlite3.Connection, now: datetime, lines: int) -> None:
    """Keep the lines just applied for 24 hours, and forget what is older than that."""
    at = now.astimezone(UTC)
    database.execute(
        "delete from contacts_removals where applied <= ?", (minute(at - REMOVAL_WINDOW),)
    )
    if lines:
        database.execute(
            "insert into contacts_removals (applied, lines) values (?, ?)", (minute(at), lines)
        )


def _parsed(text: object) -> datetime:
    return datetime.strptime(str(text), MINUTE_FORMAT).replace(tzinfo=UTC)


def _parsed_or_none(text: object) -> datetime | None:
    return None if text is None else _parsed(text)
