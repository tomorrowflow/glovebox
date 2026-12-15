"""`glovebox answered stats`: why items read `answered: unknown` (GLB-1.83).

The operator runs it on the gate host. The tests give it the shape production showed for
Signal, many incoming items, no message of the operator's recorded after any of them and one
item the bridge could vouch for, through the real bridge, and read the command's output as the
operator does. It prints counts and the operator's own account names, nothing else.
"""

import json
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from glovebox import db
from glovebox.access import Access
from glovebox.answered_stats import COLUMNS
from glovebox.classification import PENDING
from glovebox.sources import SourceGap, SourceItem, SourceMailbox, SourceOutgoing
from glovebox.store import AnsweredCounts, Store
from tests.client import LIST_TOOL, agent_client
from tests.conftest import GateStarter, clean_environment, operator
from tests.test_answered import (
    MESSENGER,
    answered_by_received,
    at,
    covered,
    hear,
    mine,
    wrote,
)
from tests.test_gate import write_fixture
from tests.test_messenger import OPERATOR, conversation, messenger, say
from tests.test_queries import call
from tests.test_signal import CAROL, DAVE, SIGNAL
from tests.test_signal_bridge import add_account, running_bridge
from tests.test_signal_bridge import message as signal_message

SYNCED = "2026-01-10T12:00Z"  # the pinned `NOW` of `tests/conftest.py`, to the minute


def answered_rows(output: str) -> dict[str, dict[str, str]]:
    """The command's table as rows by account name."""
    header, *rows = [line.split("\t") for line in output.strip().splitlines()]
    assert header == ["account", "source", "last_sync", *COLUMNS]
    return {row[0]: dict(zip(header, row, strict=True)) for row in rows}


def counts(row: dict[str, str]) -> tuple[int, ...]:
    return tuple(int(row[column]) for column in COLUMNS)


@pytest.mark.anyio
async def test_a_bridge_that_was_away_leaves_the_window_unknown_and_the_command_says_why(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        # What production showed: items from before a restart of the bridge, none after which the
        # operator wrote, and one item received after it.
        bridge.history.cover(at("09:00"), at("10:00"))
        bridge.history.cover(at("11:00"), at("12:00"))
        hear(bridge, "09:10", signal_message(DAVE, 1, "first"), 1)
        hear(bridge, "09:30", signal_message(DAVE, 2, "second"), 2)
        hear(bridge, "10:20", signal_message(CAROL, 3, "in the gap"), 3)
        hear(bridge, "11:30", signal_message(DAVE, 4, "after the gap"), 4)
        document = json.loads(bridge.get()[1])
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
            stats = operator(gate.db, "answered", "stats")

    assert answered_by_received(listing) == {
        "2026-01-10T09:10Z": "unknown",
        "2026-01-10T09:30Z": "unknown",
        "2026-01-10T10:20Z": "unknown",
        "2026-01-10T11:30Z": "no",
    }
    assert stats.returncode == 0, stats.stderr
    row = answered_rows(stats.stdout)["chat"]
    assert row["source"] == SIGNAL
    # Three unknown because a gap ends after them, none because the source says nothing of the
    # operator's messages, no message of the operator's, and the spans the bridge named.
    assert counts(row) == (0, 1, 0, 3, 0, len(document["outgoing_gaps"]))
    assert len(document["outgoing_gaps"]) >= 2


@pytest.mark.anyio
async def test_a_message_of_the_operator_turns_unknown_into_yes_and_is_counted(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.history.cover(at("09:00"), at("10:00"))
        bridge.history.cover(at("11:00"), at("12:00"))
        hear(bridge, "09:30", signal_message(DAVE, 1, "before the gap"), 1)
        hear(bridge, "10:20", signal_message(CAROL, 2, "in the gap"), 2)
        hear(bridge, "11:20", wrote(CAROL, "10:40"), 3)
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                await client.call_tool(LIST_TOOL, {})
            stats = operator(gate.db, "answered", "stats")

    row = answered_rows(stats.stdout)["chat"]
    assert counts(row)[:5] == (1, 0, 0, 1, 1)


@pytest.mark.anyio
async def test_a_source_that_delivers_no_outgoing_messages_is_told_from_one_with_gaps(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    silent = write_fixture(
        tmp_path / "silent.json",
        messenger(
            conversation("dm-dave", [OPERATOR, DAVE], say("d1", DAVE, "2026-01-05T09:00:00Z")),
            conversation("dm-carol", [OPERATOR, CAROL], say("c1", CAROL, "2026-01-06T07:10:00Z")),
        ),
    )
    full = write_fixture(
        tmp_path / "full.json",
        covered(
            messenger(
                conversation(
                    "dm-dave",
                    [OPERATOR, DAVE],
                    say("d1", DAVE, "2026-01-05T09:00:00Z"),
                    mine("r1", "2026-01-05T09:30:00Z"),
                    say("d2", DAVE, "2026-01-05T10:00:00Z"),
                )
            )
        ),
    )
    with start_gate(
        accounts={"silent": silent, "full": full, "idle": tmp_path / "idle.json"},
        kinds={"silent": MESSENGER, "full": MESSENGER},
        tokens={"default": ["silent", "full"]},
    ) as gate:
        async with agent_client(gate) as client:
            await client.call_tool(LIST_TOOL, {})
        stats = operator(gate.db, "answered", "stats")

    rows = answered_rows(stats.stdout)
    assert {name: counts(row) for name, row in rows.items()} == {
        "full": (1, 1, 0, 0, 1, 0),
        "idle": (0, 0, 0, 0, 0, 0),
        "silent": (0, 0, 2, 0, 0, 0),
    }
    assert {name: row["last_sync"] for name, row in rows.items()} == {
        "full": SYNCED,
        "idle": "never",
        "silent": SYNCED,
    }


@pytest.mark.anyio
async def test_a_source_that_fails_after_a_sync_keeps_the_time_of_that_sync(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    source = write_fixture(
        tmp_path / "chat.json",
        messenger(conversation("dm", [OPERATOR, DAVE], say("d1", DAVE, "2026-01-05T09:00:00Z"))),
    )
    accounts, kinds, tokens = {"chat": source}, {"chat": MESSENGER}, {"default": ["chat"]}
    with start_gate(accounts=accounts, kinds=kinds, tokens=tokens) as gate:
        async with agent_client(gate) as client:
            await client.call_tool(LIST_TOOL, {})
    source.unlink()
    with start_gate(
        accounts=accounts, kinds=kinds, tokens=tokens, now="2026-01-10T14:00:00Z"
    ) as gate:
        async with agent_client(gate) as client:
            failed = await client.call_tool(LIST_TOOL, {})
        stats = operator(gate.db, "answered", "stats")

    assert failed.is_error
    row = answered_rows(stats.stdout)["chat"]
    assert (row["last_sync"], counts(row)) == (SYNCED, (0, 0, 1, 0, 0, 0))


@pytest.mark.parametrize("command", ["answered", "classification"])
def test_a_command_with_no_database_to_read_says_so_in_one_line_and_fails(
    command: str, tmp_path: Path
) -> None:
    environment = clean_environment(tmp_path / "glovebox.db")
    del environment["GLOVEBOX_DB"]
    stats = run_stats(command, environment, tmp_path)

    assert (stats.returncode, stats.stdout) == (1, "")
    assert "GLOVEBOX_DB is not set" in stats.stderr and len(stats.stderr.splitlines()) == 1
    assert list(tmp_path.iterdir()) == [], "it must not create the default database"


@pytest.mark.parametrize("command", ["answered", "classification"])
def test_a_command_whose_database_file_is_missing_says_so_in_one_line_and_fails(
    command: str, tmp_path: Path
) -> None:
    missing = tmp_path / "typo.db"
    stats = run_stats(command, clean_environment(missing), tmp_path)

    assert (stats.returncode, stats.stdout) == (1, "")
    assert str(missing) in stats.stderr and len(stats.stderr.splitlines()) == 1
    assert list(tmp_path.iterdir()) == [], "it must not create the database"


@pytest.mark.parametrize("command", ["answered", "classification"])
def test_a_database_with_no_accounts_says_so_in_one_line_and_fails(
    command: str, tmp_path: Path
) -> None:
    empty = tmp_path / "glovebox.db"
    Access(empty)
    stats = run_stats(command, clean_environment(empty), tmp_path)

    assert (stats.returncode, stats.stdout) == (1, "")
    assert "no accounts" in stats.stderr and len(stats.stderr.splitlines()) == 1


def run_stats(
    command: str, environment: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    """`glovebox COMMAND stats` with exactly this environment, from `cwd`."""
    return subprocess.run(
        [sys.executable, "-m", "glovebox", command, "stats"],
        env=environment,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.anyio
async def test_it_prints_counts_and_account_names_and_nothing_else(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    source = write_fixture(
        tmp_path / "chat.json",
        covered(
            messenger(
                conversation(
                    "dm",
                    [OPERATOR, DAVE],
                    say("d1", DAVE, "2026-01-05T09:00:00Z"),
                    mine("r1", "2026-01-05T09:30:00Z"),
                )
            )
        ),
    )
    with start_gate(
        accounts={"chat": source}, kinds={"chat": MESSENGER}, tokens={"default": ["chat"]}
    ) as gate:
        async with agent_client(gate) as client:
            await client.call_tool(LIST_TOOL, {})
        handles = [
            line.split("\t")[1] for line in operator(gate.db, "account", "list").stdout.splitlines()
        ]
        stats = operator(gate.db, "answered", "stats")

    assert stats.returncode == 0 and stats.stderr == ""
    words = set(re.findall(r"[A-Za-z0-9_@.+:-]+", stats.stdout))
    assert words <= {"account", "source", "last_sync", "chat", MESSENGER, SYNCED, *COLUMNS} | set(
        re.findall(r"[0-9]+", stats.stdout)
    )
    assert set(re.findall(r"2026-[0-9T:Z-]+", stats.stdout)) == {SYNCED}
    for forbidden in (*handles, DAVE):
        assert forbidden not in stats.stdout


class Rows:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class RefreshAfterFirstRead:
    """A connection that lets another writer try to commit once the first `select` it runs has
    been read to the end, the moment a live refresh could fall between the reads of one report."""

    def __init__(self, database: sqlite3.Connection, refresh: threading.Thread) -> None:
        self._database = database
        self._refresh = refresh
        self._started = False

    def execute(self, sql: str) -> sqlite3.Cursor | Rows:
        cursor = self._database.execute(sql)
        if not sql.lstrip().lower().startswith("select") or self._started:
            return cursor
        self._started = True
        rows = cursor.fetchall()
        self._refresh.start()
        # A writer that the report does not hold off has committed within this second.
        self._refresh.join(timeout=1)
        return Rows(rows)


def test_the_counts_of_one_report_come_from_one_snapshot_whatever_a_refresh_does_between_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    access, store = Access(tmp_path / "glovebox.db"), Store(tmp_path / "glovebox.db")
    account = access.add_account("chat", MESSENGER, str(tmp_path / "chat.json"))
    item = SourceItem("dm\0i1", DAVE, "dm", now - timedelta(days=1), "unknown", False, DAVE)

    def read(mailbox: SourceMailbox) -> None:
        prepared = store.prepare_mailbox(account.handle, mailbox, now)
        store.commit_mailbox(MESSENGER, prepared, "digest", now, PENDING)

    def source(outgoing: list[SourceOutgoing], gaps: list[SourceGap]) -> SourceMailbox:
        return SourceMailbox(account.handle, [item], outgoing=outgoing, outgoing_gaps=gaps)

    # Before the refresh the item is unknown because of a gap and no message is held; after it,
    # a reply is held, no gap is, and the item reads `yes`.
    read(source([], [SourceGap(None, now - timedelta(hours=1))]))
    refresh = threading.Thread(
        target=read,
        args=(source([SourceOutgoing("dm", now - timedelta(hours=2))], []),),
    )

    @contextmanager
    def reader(path: Path) -> Iterator[RefreshAfterFirstRead]:
        with closing(sqlite3.connect(path)) as database:
            yield RefreshAfterFirstRead(database, refresh)

    monkeypatch.setattr(db, "reader", reader)
    (counts,) = store.answered_counts()
    refresh.join(timeout=60)

    assert not refresh.is_alive()
    synced = "2026-01-10T12:00Z"
    assert counts == AnsweredCounts(account.handle, synced, unknown_gap=1, gaps=1)
    monkeypatch.undo()
    assert store.answered_counts() == [AnsweredCounts(account.handle, synced, yes=1, outgoing=1)]
