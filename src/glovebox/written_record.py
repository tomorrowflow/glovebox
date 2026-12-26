"""The written record of the Contacts sync (GLB-4.04, `docs/prd/contacts-sync.md`, "The written
record").

For every number or address the sync writes to Contacts, the gate keeps the keyed digest the gate
already computes for an identity (`contact_labels.digest`; never the number or the address, and
never a name), what it was written as and a state. It is what tells "the operator took it out
again" from "never offered", and what lets a run that died between its two stores be settled by the
next. The gate's read path reads none of it, and no tool serves it; like `sync_record` it is
outside `glovebox.contacts`, because `Access` writes it.

A state moves only along the table below, each move checked against the state the run read:

| State       | Meaning                                              | Next                          |
|-------------|------------------------------------------------------|-------------------------------|
| `intended`  | recorded in a transaction of its own **before** the  | `waiting` or `added` (settled |
|             | save to Contacts                                     | by the next read)             |
| `waiting`   | a candidate card is there, and no label              | confirmed, closed, declined   |
| `added`     | an addition is on its card and labeled               | `declined`                    |
| `confirmed` | the operator named the candidate and it is labeled   | final                         |
| `closed`    | the number or address got its label another way      | final                         |
| `declined`  | two complete reads in a row found it on no card      | final: never written again    |

`intended` is never `declined`: nothing shows that the operator ever saw it.
"""

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from glovebox.labels import contact_digest

CANDIDATE, ADDITION = "candidate", "addition"
KINDS = (CANDIDATE, ADDITION)
INTENDED, WAITING, ADDED, CONFIRMED, CLOSED, DECLINED = (
    "intended",
    "waiting",
    "added",
    "confirmed",
    "closed",
    "declined",
)
STATES = (INTENDED, WAITING, ADDED, CONFIRMED, CLOSED, DECLINED)
# The records the sync still watches: a final one is never changed again.
LIVE = (INTENDED, WAITING, ADDED)

# The caps of one run and of the whole: the sync must not fill the operator's phone with unnamed
# cards in one night (interpretation 7).
NEW_CANDIDATES_PER_RUN = 3
WAITING_LIMIT = 20
CARDS_CHANGED_PER_RUN = 10

# The moves the table above allows: (kind, from, to); a first record has no `from`.
MOVES = frozenset(
    {
        (CANDIDATE, None, INTENDED),
        (ADDITION, None, INTENDED),
        (CANDIDATE, INTENDED, WAITING),
        (CANDIDATE, INTENDED, CONFIRMED),
        (CANDIDATE, INTENDED, CLOSED),
        (CANDIDATE, WAITING, CONFIRMED),
        (CANDIDATE, WAITING, CLOSED),
        (CANDIDATE, WAITING, DECLINED),
        (ADDITION, INTENDED, ADDED),
        (ADDITION, INTENDED, CLOSED),
        (ADDITION, ADDED, DECLINED),
    }
)


class WrittenChanged(Exception):
    """A record is not in the state the run read. The message names no identity."""


@dataclass(frozen=True)
class Entry:
    """One record, by the digest of its identity."""

    digest: str
    kind: str
    state: str


@dataclass(frozen=True)
class Step:
    """One move of a record: the record of `digest` goes from `expect` (None: there is none) to
    `to`. The write checks the state it finds, so that a record never moves twice or from a state
    the run did not see, and refuses a move the table does not allow."""

    digest: str
    kind: str
    expect: str | None
    to: str


@dataclass(frozen=True)
class Written:
    """The record as one run read it, with what the run needs to look an identity up: the keyed
    digest of any identity (`digest`, the same the labels use) and the minute a complete read first
    missed each digest that is in `contacts_missing`."""

    entries: Mapping[str, Entry]
    first_missed: Mapping[str, datetime]
    key: bytes

    def digest(self, identity: str) -> str:
        return contact_digest(self.key, identity)

    def entry(self, identity: str) -> Entry | None:
        return self.entries.get(self.digest(identity))

    def waiting(self) -> int:
        """The candidate cards that wait for a name: the cap of 20 counts these."""
        return sum(
            1 for each in self.entries.values() if each.kind == CANDIDATE and each.state == WAITING
        )


@dataclass(frozen=True)
class WrittenChanges:
    """What a run writes of the record in its one transaction (`Access.apply_sync`): the moves,
    the digests of the live records that no card holds after a complete read (`missing`: None for
    an incomplete one, which declines nothing) and the digests an incomplete read saw on a card,
    whose first miss is forgotten."""

    steps: tuple[Step, ...] = ()
    missing: tuple[str, ...] | None = ()
    seen: tuple[str, ...] = ()


def read_entries(database: sqlite3.Connection) -> dict[str, Entry]:
    return {
        str(digest): Entry(str(digest), str(kind), str(state))
        for digest, kind, state in database.execute(
            "select digest, kind, state from contacts_written"
        )
    }


def write_steps(database: sqlite3.Connection, steps: Sequence[Step]) -> None:
    """Apply each step in the open transaction, or raise `WrittenChanged` before any later one: a
    record that is not in the state the step expects, a move the table forbids, or a digest named
    by two steps."""
    if len({step.digest for step in steps}) != len(steps):
        raise WrittenChanged("a record is in one step of a run only")
    for step in steps:
        if (step.kind, step.expect, step.to) not in MOVES:
            raise WrittenChanged("a record does not move that way")
        row = database.execute(
            "select kind, state from contacts_written where digest = ?", (step.digest,)
        ).fetchone()
        found = None if row is None else str(row[1])
        if found != step.expect or (row is not None and row[0] != step.kind):
            raise WrittenChanged("a record is not as the run read it")
        database.execute(
            "insert or replace into contacts_written (digest, kind, state) values (?, ?, ?)",
            (step.digest, step.kind, step.to),
        )
