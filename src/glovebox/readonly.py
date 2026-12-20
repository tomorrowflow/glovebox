"""How a command that is not the gate reads the gate's database: read-only, and nothing it did
not name.

The connection is opened `mode=ro` and `query_only`, and an authorizer allows `SELECT`, the
transaction statements, the `count` function and a read of the columns the caller lists, so a
statement that touches any other column, or writes, is refused by SQLite itself.
"""

import sqlite3
from collections.abc import Callable, Iterator, Set
from contextlib import closing, contextmanager
from pathlib import Path

BUSY_TIMEOUT_SECONDS = 5

type Authorizer = Callable[..., int]


def authorizer(readable: Set[tuple[str, str]]) -> Authorizer:
    """An authorizer that reads the (table, column) pairs of `readable` and counts them."""

    def authorize(action: int, first: str | None, second: str | None, *_: str | None) -> int:
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and second == "count":
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and (first, second) in readable:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return authorize


@contextmanager
def read_only(gate_db: Path, authorize: Authorizer) -> Iterator[sqlite3.Connection]:
    """The gate's database, read-only and under `authorize`. A caller that needs one snapshot
    runs its statements between `begin` and `end`."""
    with closing(
        sqlite3.connect(
            f"{gate_db.absolute().as_uri()}?mode=ro",
            uri=True,
            timeout=BUSY_TIMEOUT_SECONDS,
            isolation_level=None,
        )
    ) as database:
        database.execute("pragma query_only = on")
        database.set_authorizer(authorize)
        yield database
