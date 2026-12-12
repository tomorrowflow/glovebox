"""Acceptance tests of the wacli store reader of the WhatsApp source (ADR 0003, 0004, ticket 20).

The live bridge is wacli v0.26.1 (docs/whatsapp.md). The gate reads its `wacli.db` in place and
read-only; it never opens `session.db`, which holds the session keys, and never runs a wacli
command. These tests build `wacli.db` with fictional content and drive a running gate with a real
MCP client. The seven columns the reader selects, with their types and NOT NULL constraints, are
those of the pinned v0.26.1 source (`internal/store/schema.sql` at commit 83869f1; docs/whatsapp.md
links it); `ts` is Unix seconds and `from_me` is 0 or 1 there. The other columns exist so that the
tests can put hostile text where wacli stores names and files: their names are illustrative, the
reader never selects them. The pinned source is not a real store, so what a real wacli writes is
still checked by the operator at acceptance. A store that differs must end as `stale`, never as an
empty or partial result, and these tests pin that too. Tests that reach below the seam say so.
"""

import json
import os
import re
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from glovebox import chatdb, whatsappdb
from tests.client import COUNT_TOOL, GROUP_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_imessage import BOB, CAROL, FIRST_SYNC, run_check, served
from tests.test_queries import call

WHATSAPP = "whatsapp"
BOB_CHAT = "4915550101@s.whatsapp.net"
CAROL_CHAT = "4915550102@s.whatsapp.net"
GROUP_CHAT = "120363000000000001@g.us"
QUIET_VAR = "GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SINCE = datetime(2025, 12, 11, 12, 0, tzinfo=UTC)

SCHEMA = """
create table chats (jid text primary key, kind text, name text, last_message_ts integer);
create table messages (
    rowid integer primary key autoincrement,
    chat_jid text not null, chat_name text, msg_id text not null, sender_jid text,
    sender_name text, ts integer not null, from_me integer not null, text text,
    display_text text, media_type text, media_caption text, filename text, mime_type text,
    direct_path text, media_key blob,
    unique (chat_jid, msg_id)
);
"""
# The same table without the constraints, for a store that does not follow the pinned DDL: the
# reader still counts what it cannot read there.
LOOSE_SCHEMA = re.sub(r"\s+not null", "", SCHEMA, flags=re.IGNORECASE)
REVOKED_MARKER = "SESSION_REVOKED"


def unix(when: str) -> int:
    return int(datetime.fromisoformat(when).timestamp())


class WacliStore:
    """A wacli store directory with fictional content, written the way wacli writes it."""

    def __init__(self, directory: Path, *, pinned_ddl: bool = True) -> None:
        directory.mkdir()
        self.path = directory
        self.db = directory / "wacli.db"
        self.session = directory / "session.db"
        with self._open() as database:
            database.executescript(SCHEMA if pinned_ddl else LOOSE_SCHEMA)
        self.session.write_bytes(b"session keys, never read by the gate")

    def _open(self) -> sqlite3.Connection:
        database = sqlite3.connect(self.db, isolation_level=None)
        database.execute("pragma journal_mode=wal")
        return database

    def receive(
        self,
        message_id: str,
        sender: str,
        when: str,
        *,
        chat: str = BOB_CHAT,
        text: str | None = "Hello",
        media: str | None = None,
        sent_by_me: bool = False,
        name: str | None = None,
        filename: str | None = None,
    ) -> None:
        with self._open() as database:
            database.execute(
                "insert into messages (chat_jid, chat_name, msg_id, sender_jid, sender_name, ts,"
                " from_me, text, display_text, media_type, media_caption, filename, mime_type)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chat,
                    name,
                    message_id,
                    sender,
                    name,
                    unix(when),
                    int(sent_by_me),
                    text,
                    text,
                    media,
                    name,
                    filename,
                    media,
                ),
            )

    def damage(self, message_id: str, column: str, value: object) -> None:
        with self._open() as database:
            database.execute(
                f"update messages set {column} = ? where msg_id = ?", (value, message_id)
            )

    def rows(self) -> list[tuple[Any, ...]]:
        with self._open() as database:
            return database.execute("select * from messages order by rowid").fetchall()


@pytest.fixture
def store(tmp_path: Path) -> WacliStore:
    return WacliStore(tmp_path / "wacli")


def populate(store: WacliStore) -> None:
    store.receive("m1", "4915550101", "2026-01-05T18:00:00Z", chat=BOB_CHAT)
    store.receive("m2", "4915550101", "2026-01-05T18:05:30Z", chat=BOB_CHAT)
    store.receive("m3", "4915550102", "2026-01-06T07:10:00Z", chat=CAROL_CHAT)
    store.receive("m4", "4915550101", "2026-01-07T20:00:00Z", chat=GROUP_CHAT, media="image/jpeg")
    store.receive("m5", "4915550101", "2025-11-01T18:00:00Z")  # before the window


# --- what crosses the gate ----------------------------------------------------------------


@pytest.mark.anyio
async def test_the_wacli_store_is_served_as_messenger_items(
    start_gate: GateStarter, store: WacliStore
) -> None:
    populate(store)
    store.receive("own", "15550100", "2026-01-06T08:00:00Z", sent_by_me=True)
    store.receive("status", "4915550103", "2026-01-06T09:00:00Z", chat="status@broadcast")
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")
            threads = await call(client, GROUP_TOOL, group_by="thread_handle")
            senders = await call(client, GROUP_TOOL, group_by="sender_handle")

    items = served(listing)
    assert [item["received"] for item in items] == [
        "2026-01-05T18:00Z",
        "2026-01-05T18:05Z",
        "2026-01-06T07:10Z",
        "2026-01-07T20:00Z",
    ]
    assert [item["has_attachments"] for item in items] == [False, False, False, True]
    assert {item["read_status"] for item in items} == {"unknown"}
    assert {item["source_kind"] for item in items} == {WHATSAPP}
    assert sorted(group["count"] for group in threads["groups"]) == ["1", "1", "2"]
    assert sorted(group["count"] for group in senders["groups"]) == ["1", "3"]
    entry = account_of(listing)
    assert (entry["status"], entry["read_only_enforcement"]) == ("current", "gateway")
    assert entry["last_sync"] == FIRST_SYNC


@pytest.mark.anyio
async def test_a_newly_received_message_appears_and_nothing_is_changed(
    start_gate: GateStarter, store: WacliStore
) -> None:
    populate(store)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            before = await call(client, COUNT_TOOL)
            store.receive("new", "4915550101", "2026-01-10T11:58:00Z", text="Just arrived")
            after = await call(client, COUNT_TOOL)
            newest = await call(client, LIST_TOOL, limit=1)
            rows = store.rows()
            session = store.session.read_bytes()
            await call(client, LIST_TOOL)

    assert (before["count"], after["count"]) == ("4", "5")
    assert served(newest)[0]["received"] == "2026-01-10T11:58Z"
    # Below the seam: the gate altered no row and wrote no file.
    assert store.rows() == rows
    assert store.session.read_bytes() == session


@pytest.mark.anyio
async def test_a_hostile_store_leaks_no_corpus_string_to_any_channel(
    start_gate: GateStarter, store: WacliStore
) -> None:
    for index, text in enumerate(CORPUS.values()):
        store.receive(
            f"id-{text}",
            f"+{text}",
            f"2026-01-08T08:{index:02d}:00Z",
            chat=f"{text}@g.us",
            text=text,
            media=text,
            name=text,
            filename=text,
        )
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        channels = await observe_gate(gate)
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
    files = storage_files(gate.db)

    assert listing["error"] == "none" and len(served(listing)) == len(CORPUS)
    assert {item["has_attachments"] for item in served(listing)} == {True}
    assert_no_corpus(channels)
    assert_no_corpus(files)


@pytest.mark.anyio
async def test_no_message_text_or_jid_is_stored_by_the_gate(
    start_gate: GateStarter, store: WacliStore
) -> None:
    store.receive("m1", "4915550101", "2026-01-05T18:00:00Z", text="Quokka-7731-verbatim")
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
    kept = b"".join(storage_files(gate.db).values()) + gate.log.read_bytes()

    assert b"Quokka-7731" not in kept
    assert b"4915550101" not in kept


@pytest.mark.anyio
async def test_a_token_reaches_only_the_wacli_accounts_it_covers(
    start_gate: GateStarter, store: WacliStore, tmp_path: Path
) -> None:
    populate(store)
    other = WacliStore(tmp_path / "other")
    other.receive("x1", "4915550109", "2026-01-08T10:00:00Z", chat=CAROL_CHAT)
    with start_gate(
        accounts={"mine": store.path, "theirs": other.path},
        kinds={"mine": WHATSAPP, "theirs": WHATSAPP},
        tokens={"both": ["mine", "theirs"], "mine": ["mine"], "theirs": ["theirs"]},
    ) as gate:
        async with agent_client(gate, token=gate.tokens["mine"]) as client:
            only_mine = await call(client, LIST_TOOL)
            (handle,) = [entry["account_handle"] for entry in only_mine["accounts"]]
        async with agent_client(gate, token=gate.tokens["theirs"]) as client:
            asked_for_mine = await call(client, LIST_TOOL, account_handle=handle)
        async with agent_client(gate, token=gate.tokens["both"]) as client:
            both = await call(client, COUNT_TOOL)

    assert len(served(only_mine)) == 4
    # Another account's handle selects nothing, exactly as one that does not exist does.
    assert served(asked_for_mine) == [] and asked_for_mine["accounts"] == []
    assert both["count"] == "5"


# --- rows the reader cannot place ------------------------------------------------------------

# What a row of the pinned DDL can still hold that the reader cannot use: the writer stores
# seconds and 0 or 1, but SQLite lets a column take any type and a sender is nullable.
UNREADABLE = [
    ("ts", ""),
    ("ts", "yesterday"),
    ("ts", unix("2026-01-06T08:00:00Z") * 1000),  # milliseconds: not seconds
    ("ts", 173568960000),  # a value a clock can represent, far past the seconds range
    ("ts", whatsappdb.UNIX_SECONDS_LIMIT),  # the first value past the range
    ("ts", 0),  # wacli writes 0 when it had no time
    ("ts", -1),
    ("chat_jid", ""),
    ("sender_jid", None),  # nullable in the pinned DDL
    ("sender_jid", ""),
    ("from_me", "x"),
    ("from_me", 2),
]
# What only a store that does not follow the pinned DDL can hold: NULL where wacli has NOT NULL.
OFF_DDL_UNREADABLE = [
    ("ts", None),
    ("chat_jid", None),
    ("msg_id", None),
    ("from_me", None),  # whether it was received cannot be told
]


@pytest.mark.anyio
@pytest.mark.parametrize(("column", "value"), UNREADABLE)
async def test_a_received_row_the_gate_cannot_read_makes_the_account_incomplete(
    start_gate: GateStarter, store: WacliStore, column: str, value: object
) -> None:
    populate(store)
    store.receive("bad", "4915550101", "2026-01-06T08:00:00Z")
    store.damage("bad", column, value)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert len(served(listing)) == 4  # the readable rows are still served
    assert account_of(listing)["status"] == "incomplete"


@pytest.mark.anyio
@pytest.mark.parametrize(("column", "value"), OFF_DDL_UNREADABLE)
async def test_a_null_in_a_store_off_the_pinned_ddl_makes_the_account_incomplete(
    start_gate: GateStarter, tmp_path: Path, column: str, value: object
) -> None:
    store = WacliStore(tmp_path / "off-ddl", pinned_ddl=False)
    populate(store)
    store.receive("bad", "4915550101", "2026-01-06T08:00:00Z")
    store.damage("bad", column, value)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert len(served(listing)) == 4
    assert account_of(listing)["status"] == "incomplete"


def test_the_decoder_and_the_query_agree_on_the_range_of_seconds(store: WacliStore) -> None:
    """The top of the range is one number for both: below it a row is placed by its time (and
    a future one is left out); at or above it the row is counted, whatever a clock makes of it."""
    store.receive("inside", "4915550101", "2026-01-05T18:00:00Z")
    store.receive("future", "4915550101", "2026-01-05T18:00:00Z")
    store.damage("future", "ts", whatsappdb.UNIX_SECONDS_LIMIT - 1)  # in the year 5138: future
    store.receive("over", "4915550101", "2026-01-05T18:00:00Z")
    store.damage("over", "ts", whatsappdb.UNIX_SECONDS_LIMIT)
    store.receive("representable", "4915550101", "2026-01-05T18:00:00Z")
    store.damage("representable", "ts", 173568960000)
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert [message.id for message in found.messages] == ["inside"]
    assert found.skipped == 2


@pytest.mark.anyio
async def test_rows_provably_outside_the_window_or_not_received_do_not_make_it_incomplete(
    start_gate: GateStarter, store: WacliStore
) -> None:
    populate(store)
    store.receive("old-no-sender", "", "2025-12-10T18:00:00Z")
    store.receive("far-no-chat", "4915550101", "2025-01-01T18:00:00Z")
    store.damage("far-no-chat", "chat_jid", "")
    store.receive("future", "4915550101", "2026-02-20T12:00:00Z")
    store.receive("status", "", "2026-01-06T09:00:00Z", chat="status@broadcast")
    # The operator's own messages are no items, and one whose time cannot be read is no longer
    # left out silently: it may have answered an item (tests/test_answered.py).
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert len(served(listing)) == 4
    assert account_of(listing)["status"] == "current"


def test_a_directory_that_cannot_be_looked_into_is_blocked_by_the_reader_itself(
    store: WacliStore,
) -> None:
    """Below the seam: the reader must raise `blocked` for an unlistable store on every Python,
    not fall through to another layout that happens to fail the same way."""
    store.path.chmod(0o000)
    try:
        with pytest.raises(chatdb.ChatDbBlocked):
            whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)
    finally:
        store.path.chmod(0o700)


def test_attachment_presence_is_a_flag_made_from_a_trimmed_media_type(store: WacliStore) -> None:
    store.receive("none", "4915550101", "2026-01-05T18:00:00Z")
    store.receive("blank", "4915550101", "2026-01-05T18:01:00Z", media="   ")
    store.receive("image", "4915550101", "2026-01-05T18:02:00Z", media="image/jpeg")
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert {message.id: message.has_attachments for message in found.messages} == {
        "none": False,
        "blank": False,
        "image": True,
    }


def test_the_whole_first_and_last_minute_of_the_window_are_read(store: WacliStore) -> None:
    store.receive("first", "4915550101", "2025-12-11T12:00:59Z")
    store.receive("before", "4915550101", "2025-12-11T11:59:59Z")
    store.receive("last", "4915550101", "2026-01-10T12:00:59Z")
    store.receive("after", "4915550101", "2026-01-10T12:01:00Z")
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert sorted(message.id for message in found.messages) == ["first", "last"]
    assert found.skipped == 0


def test_more_messages_than_the_cap_are_reported_as_missing(
    store: WacliStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whatsappdb, "MAX_MESSAGES", 3)
    for index in range(8):
        store.receive(f"m{index}", "4915550101", f"2026-01-05T18:0{index}:00Z")
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert [message.id for message in found.messages] == ["m7", "m6", "m5"]
    assert found.skipped == 5


# --- freshness: blocked, stale, and what the store cannot show ------------------------------


@pytest.mark.anyio
async def test_a_store_the_gate_may_not_read_or_that_is_missing_is_blocked(
    start_gate: GateStarter, store: WacliStore, tmp_path: Path
) -> None:
    populate(store)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            current = account_of(await call(client, COUNT_TOOL))
            store.db.chmod(0o000)
            denied = await call(client, COUNT_TOOL)
            store.db.chmod(0o600)
            store.path.chmod(0o000)
            no_directory_access = await call(client, COUNT_TOOL)
            store.path.chmod(0o700)
            moved = store.db.rename(tmp_path / "moved.db")
            missing = await call(client, LIST_TOOL)
            moved.rename(store.db)
            after = await call(client, COUNT_TOOL)

    assert current["status"] == "current"
    for down in (denied, no_directory_access, missing):
        assert down["error"] == "source_unavailable"
        assert account_of(down)["status"] == "blocked"
        assert account_of(down)["last_sync"] == current["last_sync"]
    assert account_of(after) == current


@pytest.mark.anyio
async def test_a_missing_store_directory_is_blocked(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with start_gate(accounts={"chat": tmp_path / "no-store"}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            result = await call(client, LIST_TOOL)

    assert result["error"] == "source_unavailable"
    assert account_of(result)["status"] == "blocked"


@pytest.mark.anyio
async def test_a_gate_restart_keeps_the_last_sync_and_reads_again(
    start_gate: GateStarter, store: WacliStore
) -> None:
    populate(store)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            first = await call(client, LIST_TOOL)
    store.db.chmod(0o000)
    try:
        with start_gate(
            accounts={"chat": store.path}, kinds={"chat": WHATSAPP}, now="2026-01-10T12:30:00Z"
        ) as gate:
            async with agent_client(gate) as client:
                down = await call(client, COUNT_TOOL)
                store.db.chmod(0o600)
                after = await call(client, LIST_TOOL)
    finally:
        store.db.chmod(0o600)

    assert account_of(down)["status"] == "blocked"
    assert account_of(down)["last_sync"] == FIRST_SYNC
    assert served(after) == served(first)
    assert account_of(after)["last_sync"] == "2026-01-10T12:30Z"


@pytest.mark.anyio
async def test_the_session_file_is_never_opened(start_gate: GateStarter, store: WacliStore) -> None:
    """Below the seam on purpose. The session file holds the keys and the gate never opens it,
    so whether it is present, unreadable or gone changes nothing."""
    populate(store)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            present = await call(client, COUNT_TOOL)
            store.session.chmod(0o000)  # opening it would fail
            unreadable = await call(client, COUNT_TOOL)
            store.session.chmod(0o600)
            store.session.unlink()
            gone = await call(client, COUNT_TOOL)

    for result in (present, unreadable, gone):
        assert result["count"] == "4"
        assert account_of(result)["status"] == "current"


@pytest.mark.anyio
async def test_a_revoked_session_marker_makes_the_account_blocked_until_it_is_cleared(
    start_gate: GateStarter, store: WacliStore
) -> None:
    """wacli records a remote revocation it saw in a `SESSION_REVOKED` file beside the store and
    clears it on a confirmed login. The gate checks only that the file is there: it never reads
    it (its text is the server's), and a fresh, readable history does not outweigh it."""
    populate(store)
    marker = store.path / REVOKED_MARKER
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            before = await call(client, LIST_TOOL)
            marker.write_text("\n".join(CORPUS.values()))
            marker.chmod(0o000)  # reading it would fail; its presence is enough
            revoked = await call(client, LIST_TOOL)
            counted = await call(client, COUNT_TOOL)
            marker.chmod(0o600)
            marker.unlink()  # a confirmed login clears it
            after = await call(client, LIST_TOOL)
        channels = {
            "revoked": json.dumps(revoked),
            "counted": json.dumps(counted),
            "log": gate.log.read_text(errors="replace"),
        }

    assert account_of(before)["status"] == "current"
    for result in (revoked, counted):
        assert result["error"] == "source_unavailable"
        entry = account_of(result)
        assert (entry["status"], entry["last_sync"]) == ("blocked", FIRST_SYNC)
    assert revoked["items"] == [] and counted["count"] == "0"
    assert served(after) == served(before)
    assert account_of(after)["status"] == "current"
    assert_no_corpus(channels)


@pytest.mark.anyio
async def test_a_store_that_has_gone_quiet_is_stale_until_something_arrives(
    start_gate: GateStarter, store: WacliStore
) -> None:
    store.receive("m1", "4915550101", "2026-01-09T12:00:00Z")
    accounts = {"chat": store.path}
    with start_gate(accounts=accounts, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            first = await call(client, LIST_TOOL)
    with start_gate(
        accounts=accounts, kinds={"chat": WHATSAPP}, now="2026-01-12T20:00:00Z"
    ) as gate:
        async with agent_client(gate) as client:
            quiet = await call(client, LIST_TOOL)
            # The operator's own message is a sign of life as well.
            store.receive("mine", "15550100", "2026-01-12T19:00:00Z", sent_by_me=True)
            after = await call(client, LIST_TOOL)

    assert account_of(first)["status"] == "current"
    assert quiet["error"] == "source_unavailable" and quiet["items"] == []
    assert account_of(quiet)["status"] == "stale"
    assert account_of(quiet)["last_sync"] == FIRST_SYNC
    assert account_of(after)["status"] == "current"


@pytest.mark.anyio
async def test_a_row_dated_in_the_future_does_not_keep_a_silent_store_alive(
    start_gate: GateStarter, store: WacliStore
) -> None:
    store.receive("old", "4915550101", "2026-01-02T12:00:00Z")
    store.receive("ahead", "4915550101", "2026-02-20T12:00:00Z")
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            result = await call(client, LIST_TOOL)

    assert result["items"] == [] and account_of(result)["status"] == "stale"


@pytest.mark.anyio
async def test_the_silence_limit_is_set_by_the_operator_and_zero_turns_it_off(
    start_gate: GateStarter, store: WacliStore
) -> None:
    store.receive("m1", "4915550101", "2026-01-09T12:00:00Z")
    accounts, kinds = {"chat": store.path}, {"chat": WHATSAPP}
    statuses = []
    for hours in ("96", "48", "0"):
        with start_gate(
            accounts=accounts,
            kinds=kinds,
            now="2026-01-12T20:00:00Z",  # 80 hours after the message
            extra_env={QUIET_VAR: hours},
        ) as gate:
            async with agent_client(gate) as client:
                statuses.append(account_of(await call(client, COUNT_TOOL))["status"])

    assert statuses == ["current", "stale", "current"]


@pytest.mark.anyio
async def test_a_store_that_cannot_be_understood_is_stale_with_fixed_text(
    start_gate: GateStarter, store: WacliStore, tmp_path: Path
) -> None:
    populate(store)
    renamed = WacliStore(tmp_path / "renamed")
    with sqlite3.connect(renamed.db) as database:  # a layout this reader does not know
        database.execute("alter table messages rename column display_text to body")
    garbage = tmp_path / "garbage"
    garbage.mkdir()
    (garbage / "wacli.db").write_bytes(CORPUS["injection"].encode() * 100)
    accounts = {"renamed": renamed.path, "garbage": garbage}
    with start_gate(accounts=accounts, kinds=dict.fromkeys(accounts, WHATSAPP)) as gate:
        async with agent_client(gate) as client:
            result = await call(client, LIST_TOOL)

    assert result["error"] == "source_unavailable"
    assert {entry["status"] for entry in result["accounts"]} == {"stale"}
    assert_no_corpus({"result": json.dumps(result), "log": gate.log.read_text(errors="replace")})


# --- no bridge operation, and read-only -----------------------------------------------------


@pytest.mark.anyio
async def test_the_gate_runs_no_wacli_command(
    start_gate: GateStarter, store: WacliStore, tmp_path: Path
) -> None:
    """A fake `wacli` first on the gate's PATH records every run. The gate never runs it."""
    populate(store)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    marker = tmp_path / "wacli-was-run"
    fake = fake_bin / "wacli"
    fake.write_text(f"#!/bin/sh\necho run >> {marker}\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    path = f"{fake_bin}{os.pathsep}{os.environ['PATH']}"
    with start_gate(
        accounts={"chat": store.path}, kinds={"chat": WHATSAPP}, extra_env={"PATH": path}
    ) as gate:
        async with agent_client(gate) as client:
            tools = (await client.list_tools()).tools
            await call(client, LIST_TOOL)
            await call(client, COUNT_TOOL, read_status="unread")

    assert not marker.exists()
    assert not any("wacli" in tool.name or "send" in tool.name for tool in tools)


def test_the_store_connection_cannot_write(store: WacliStore) -> None:
    populate(store)
    before = store.db.read_bytes()
    statements = [
        "update messages set display_text = 'x'",
        "insert into chats (jid) values ('x')",
        "delete from messages",
        "create table scratch (a)",
        "drop table messages",
        "attach database ':memory:' as other",
        "pragma journal_mode = delete",
        "pragma writable_schema = on",
    ]
    with chatdb.open_read_only(store.db) as database:
        for statement in statements:
            with pytest.raises(sqlite3.DatabaseError):
                database.execute(statement)

    assert store.db.read_bytes() == before


def test_the_reader_selects_no_name_file_media_or_key_column() -> None:
    selected = whatsappdb.WACLI.messages_query + whatsappdb.WACLI.activity_query
    for column in ("chat_name", "sender_name", "filename", "mime_type", "direct_path", "media_key"):
        assert column not in selected
    assert "session" not in selected
    assert whatsappdb.WACLI.session_file is None  # the reader has no session file to open


def test_the_wacli_layout_wins_where_both_layouts_are_present(store: WacliStore) -> None:
    populate(store)
    for name in ("messages.db", "whatsapp.db"):
        (store.path / name).write_bytes(CORPUS["injection"].encode())
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert len(found.messages) == 4


# --- the acceptance script -------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_acceptance_script_prints_permitted_fields_and_the_status(
    start_gate: GateStarter, store: WacliStore
) -> None:
    store.receive("m1", BOB, "2026-01-05T18:00:00Z", text="Quokka-7731-verbatim")
    store.receive("alive", CAROL, "2026-01-10T11:00:00Z", sent_by_me=True)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        current = await anyio.to_thread.run_sync(run_check, gate)
        store.db.chmod(0o000)
        blocked = await anyio.to_thread.run_sync(run_check, gate)
        store.db.chmod(0o600)

    assert current.returncode == 0, current.stderr
    shown = json.loads(current.stdout)
    assert shown["accounts"][0]["status"] == "current"
    assert [item["received"] for item in shown["items"]] == ["2026-01-05T18:00Z"]
    assert "Quokka" not in current.stdout and BOB not in current.stdout
    assert blocked.returncode == 1
    assert json.loads(blocked.stdout)["accounts"][0]["status"] == "blocked"
