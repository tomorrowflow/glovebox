"""After the write: how many stored items each label matches (GLB-2.05).

A label reaches an item through `items.contact_digest`, the keyed digest of the sender's identity,
and a label whose identity is not the one the gate sees for a sender matches nothing. So the run
counts, in the gate's database and in one read, the items whose digest is that of each identity it
just labeled, and as one total those of the labels that were there before.

This is a third thing the sidecar reads of the gate's database, after the labels and the names of
the accounts' login files, and it reads the least that does it: the connection is opened
read-only and `query_only`, and its authorizer allows `SELECT`, the `count` function and a read of
the three columns of `contact_labels` and of `items.contact_digest`, and nothing else. What is
printed is counts: no item, no text, no sender, no handle, and no digest.
"""

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from glovebox.suggest.events import SuggestError

BUSY_TIMEOUT_SECONDS = 5
READABLE = frozenset(
    {
        ("contact_labels", "identity"),
        ("contact_labels", "digest"),
        ("contact_labels", "label"),
        ("items", "contact_digest"),
    }
)
# Each labeled identity with the number of stored items whose digest is its own.
COUNTS = (
    "select contact_labels.identity, contact_labels.label, count(items.contact_digest)"
    " from contact_labels left join items on items.contact_digest = contact_labels.digest"
    " group by contact_labels.identity"
)
UNREADABLE = "the gate database cannot be read: check `gate_db`"


@dataclass(frozen=True)
class LabelMatch:
    """One label just written, however many contacts were confirmed under it: the identities this
    run stored it under, how many of them have a stored item, and how many stored items that is
    in all."""

    label: str
    identities: int
    matching: int
    items: int


@dataclass(frozen=True)
class Matches:
    """The labels written by this run, each with its count, and the total of the others."""

    written: tuple[LabelMatch, ...]
    earlier_identities: int
    earlier_items: int
    earlier_unmatched: int  # the earlier identities under which no stored item sits


def authorize(action: int, first: str | None, second: str | None, *_: str | None) -> int:
    """Count the items under a label's digest, and read nothing else."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and second == "count":
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and (first, second) in READABLE:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def read_matches(gate_db: Path, inserted: Sequence[str]) -> Matches:
    """The counts after a write that labeled the identities `inserted`, as its transaction
    reports them (`Access.write_contact_labels`). Each of them is counted once, under the label
    stored for it, and the identities of one label are one row; every other label in the database
    is an earlier one, however it got there, including an identity that another command labeled
    first. An item has one digest, so it is in at most one identity's count."""
    stored = _counts(gate_db)
    ours = frozenset(inserted)
    by_label: dict[str, list[int]] = {}
    for identity in dict.fromkeys(inserted):
        if identity in stored:
            label, items = stored[identity]
            by_label.setdefault(label, []).append(items)
    written = tuple(
        LabelMatch(label, len(counts), sum(1 for n in counts if n), sum(counts))
        for label, counts in by_label.items()
    )
    earlier = [items for identity, (_, items) in stored.items() if identity not in ours]
    return Matches(written, len(earlier), sum(earlier), sum(1 for items in earlier if not items))


def lines(matches: Matches) -> list[str]:
    """The report, counts and the operator's own labels only."""
    report = ["stored items each label matches, counted in the gate's database after the write:"]
    for matched in matches.written:
        report.append(
            f"  {matched.label}: {_many(matched.items, 'item', 'items')} under "
            f"{matched.matching} of {_many(matched.identities, 'identity', 'identities')}"
        )
    report.append(
        f"  earlier labels: {_many(matches.earlier_identities, 'identity', 'identities')}, "
        f"{_many(matches.earlier_items, 'item', 'items')}, "
        f"{_many(matches.earlier_unmatched, 'identity', 'identities')} with no item"
    )
    return report


def _many(count: int, one: str, other: str) -> str:
    return f"{count} {one if count == 1 else other}"


def _counts(gate_db: Path) -> dict[str, tuple[str, int]]:
    """Every labeled identity with its label and the number of stored items under it, from one
    statement, so from one snapshot: a refresh of the gate cannot fall between two reads."""
    try:
        with closing(
            sqlite3.connect(
                f"{gate_db.absolute().as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_SECONDS
            )
        ) as database:
            database.execute("pragma query_only = on")
            database.set_authorizer(authorize)
            rows = database.execute(COUNTS).fetchall()
    except sqlite3.Error:
        # Fixed text: the error may quote names from the file.
        raise SuggestError(UNREADABLE) from None
    return {str(identity): (str(label), int(count)) for identity, label, count in rows}
