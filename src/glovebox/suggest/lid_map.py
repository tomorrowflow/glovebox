"""The LID map of whatsmeow's `session.db`: which phone number a WhatsApp `@lid` is (GLB-2.01).

This is the one place the sidecar opens `session.db`, an exception to "no part of Glovebox opens
it" that holds for `glovebox label suggest` only (ADR 0001, addendum GLB-2.00, `docs/whatsapp.md`).
The file holds the session keys, so the exception is narrow in four ways:

- it is opened only when `wacli.db` has a one-to-one chat under an `@lid` ID, and only for the
  LIDs of those chats;
- SQLite opens it as a URI with `mode=ro&immutable=1`: it is never created, and SQLite writes no
  journal, no WAL and no shared-memory file, whatever the bridge is doing. A mapping that the live
  bridge wrote a moment ago and has not yet checkpointed is then not seen, and its LID stays
  unresolved. SQLite leaves the result undefined if the file changes while it is open, so a read
  during which the file's size or modification time changed joins nothing;
- the connection is `query_only` and its authorizer allows `SELECT` and a read of the two columns
  `lid` and `pn` of the map and of nothing else, so the session itself cannot be read through it;
- no whatsmeow or wacli client is started: the file is a SQLite file and is read as one.

Anything unsafe or unavailable (no file, a file that is not a database, a map that is not in the
expected form, a LID with two numbers, a value that is no number) joins nothing: the chat stays an
unresolved LID candidate. The table and column names match the schema of a live file
(`docs/whatsapp.md`, "The names the stores hold"), and a different shape fails closed.
"""

import os
import re
import sqlite3
import stat
from collections.abc import Collection, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from glovebox.label_import import E164
from glovebox.suggest.events import settled

SESSION_FILE = "session.db"
LID_SUFFIX = "@lid"
NUMBER_SUFFIX = "@s.whatsapp.net"
TABLE = "whatsmeow_lid_map"
READABLE = frozenset({(TABLE, "lid"), (TABLE, "pn")})
BUSY_TIMEOUT_SECONDS = 5
LIDS_PER_QUERY = 200  # each is asked in two spellings, so 400 of SQLite's variables

# The whole value is checked, never a part of it: the map holds the user part of an ID, or the ID
# in full. A LID in the `pn` column is no phone number, and a number in `lid` is no LID.
LID_VALUE = re.compile(rf"(?P<user>[0-9]+)(?:{re.escape(LID_SUFFIX)})?")
NUMBER_VALUE = re.compile(rf"(?P<user>[0-9]+)(?:{re.escape(NUMBER_SUFFIX)})?")

NOT_FOUND = "session.db not found beside wacli.db"
UNREADABLE = "session.db could not be read"
NOT_A_MAP = "session.db holds no LID map in the expected form"
CHANGED = "session.db changed while it was read"


@dataclass(frozen=True)
class LidMap:
    numbers: dict[str, str]  # the LID's identity (`<lid>@lid`) -> its E.164 number
    problem: str | None = None  # why nothing was joined, fixed text, if that is so
    # LIDs the map gives two numbers: no join, and no other store may join them either.
    conflicting: frozenset[str] = frozenset()


def authorize(action: int, first: str | None, second: str | None, *_: str | None) -> int:
    """Read the two columns of the map, and nothing else."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and (first, second) in READABLE:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def read_lid_map(session: Path, lids: Collection[str]) -> LidMap:
    """The numbers of the LIDs `lids` (identities, `<lid>@lid`) that the map at `session` holds."""
    try:
        before = os.stat(session)
        if not stat.S_ISREG(before.st_mode):
            return LidMap({}, UNREADABLE)
    except FileNotFoundError:
        return LidMap({}, NOT_FOUND)
    except OSError:
        return LidMap({}, UNREADABLE)
    claims: list[tuple[str, str]] = []
    try:
        with closing(
            sqlite3.connect(
                f"{session.absolute().as_uri()}?mode=ro&immutable=1",
                uri=True,
                timeout=BUSY_TIMEOUT_SECONDS,
                isolation_level=None,
            )
        ) as database:
            database.execute("pragma query_only = on")
            database.set_authorizer(authorize)
            claims.extend(_rows(database, sorted(lids)))
    except sqlite3.OperationalError as error:
        # Fixed text: the error quotes names from the file.
        form = any(part in str(error) for part in ("no such", "not authorized"))
        return LidMap({}, NOT_A_MAP if form else UNREADABLE)
    except sqlite3.Error:
        return LidMap({}, UNREADABLE)
    # `immutable=1` is undefined if the file changes while it is open, so a read that a
    # checkpoint of the live bridge could have torn is no read.
    try:
        after = os.stat(session)
    except OSError:
        return LidMap({}, UNREADABLE)
    if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
        return LidMap({}, CHANGED)
    numbers, conflicting = settled(claims)  # a LID that is two numbers is no join at all
    return LidMap(numbers, conflicting=conflicting)


def _rows(database: sqlite3.Connection, lids: list[str]) -> Iterator[tuple[str, str]]:
    """The (LID identity, E.164 number) rows for `lids` that are well formed. The map keeps the
    user part of each ID; the suffixed spelling is asked for too."""
    for start in range(0, len(lids), LIDS_PER_QUERY):
        users = [lid.removesuffix(LID_SUFFIX) for lid in lids[start : start + LIDS_PER_QUERY]]
        asked = users + [user + LID_SUFFIX for user in users]
        marks = ", ".join("?" * len(asked))
        for lid, number in database.execute(
            f"select lid, pn from {TABLE} where lid in ({marks})", asked
        ):
            if isinstance(lid, str) and isinstance(number, str):
                lid_match = LID_VALUE.fullmatch(lid)
                number_match = NUMBER_VALUE.fullmatch(number)
                if lid_match and number_match and E164.fullmatch(f"+{number_match['user']}"):
                    yield f"{lid_match['user']}{LID_SUFFIX}", f"+{number_match['user']}"
