"""Acceptance tests of the read-only WhatsApp source (ADR 0003, 0004, 0006, ticket 20).

Everything goes through MCP tool calls from a real client against a running gate. A `whatsapp`
account reads either the WhatsApp stand-in over HTTP (the bridge, as the test tier runs it) or
a bridge's store directory: `messages.db`, its history, and `whatsapp.db`, its linked-device
session. The HTTP tests use the real stand-in seeded from the fixture cast and the recording
bridge of the iMessage tests, which logs every request it gets so that "the gate calls no
write operation" is a fact about requests, not a promise. The store tests build the two
files with the table layout the bridge uses and fictional content; what a real bridge writes
is checked by the operator (docs/whatsapp.md). Tests that reach below the seam say so: what
is stored or left on disk is not visible through a tool call. One fault at a time;
simultaneous faults are out of scope.
"""

import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from glovebox import chatdb, whatsappdb
from tests.client import ACCOUNTS_TOOL, ALL_TOOLS, COUNT_TOOL, GROUP_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter, clean_environment, free_port, operator
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.test_failures import account_of
from tests.test_gate import storage_files, write_fixture
from tests.test_imessage import (
    BOB,
    CAROL,
    FIRST_SYNC,
    bridge_serving,
    hostile_bridge_document,
    run_check,
    served,
    triage,
)
from tests.test_queries import call
from tests.test_standins import run_seed, serve

WHATSAPP = "whatsapp"
BOB_CHAT = "4915550101@s.whatsapp.net"
CAROL_CHAT = "4915550102@s.whatsapp.net"
GROUP_CHAT = "120363000000000001@g.us"
QUIET_VAR = "GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS"


# --- the stand-in over HTTP ----------------------------------------------------------------


@pytest.mark.anyio
async def test_the_whatsapp_stand_in_is_served_as_messenger_items(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    state = tmp_path / "seed"
    assert run_seed(state).returncode == 0
    cast = json.loads((state / "whatsapp.json").read_text())
    with serve("whatsapp", state) as url:
        with start_gate(accounts={"chat": url}, kinds={"chat": WHATSAPP}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
                tools = (await client.list_tools()).model_dump_json()
            channels = {"listing": json.dumps(listing), "tools": tools}
            channels["log"] = gate.log.read_text(errors="replace")

    (item,) = served(listing)
    assert item["source_kind"] == WHATSAPP
    assert item["received"] == "2026-01-06T07:10Z"
    assert item["read_status"] == "unknown"
    entry = account_of(listing)
    assert (entry["status"], entry["source_kind"]) == ("current", WHATSAPP)
    assert entry["read_only_enforcement"] == "gateway"
    # Nothing the stand-in served crosses the gate or is stored.
    chat = cast["conversations"][0]
    values = [cast["account"], chat["id"], *chat["participants"], chat["messages"][0]["text"]]
    everything: dict[str, str | bytes] = {**channels, **storage_files(gate.db)}
    for name, content in everything.items():
        text = content if isinstance(content, str) else content.decode("utf-8", "replace")
        assert not any(value in text for value in values), name


@pytest.mark.anyio
async def test_a_hostile_document_through_the_real_stand_in_leaks_no_corpus_string(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    state = tmp_path / "seed"
    assert run_seed(state).returncode == 0
    write_fixture(state / "whatsapp.json", hostile_bridge_document())
    with serve("whatsapp", state) as url:
        with start_gate(accounts={"chat": url}, kinds={"chat": WHATSAPP}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            (state / "manifest.json").unlink()  # the stand-in is now unseeded and answers 503
            async with agent_client(gate) as client:
                outage = await call(client, LIST_TOOL)

    assert len(served(listing)) == len(CORPUS)
    assert outage["error"] == "source_unavailable" and outage["items"] == []
    assert account_of(outage)["status"] == "stale"
    channels["outage"] = json.dumps(outage)
    channels["log"] = gate.log.read_text(errors="replace")
    assert_no_corpus(channels)
    assert_no_corpus(storage_files(gate.db))


@pytest.mark.anyio
async def test_messages_are_mapped_to_the_messenger_item_fields(start_gate: GateStarter) -> None:
    with bridge_serving(triage()) as bridge:
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": WHATSAPP}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
                threads = await call(client, GROUP_TOOL, group_by="thread_handle")
                accounts = await call(client, ACCOUNTS_TOOL)

    items = served(listing)
    assert [item["received"] for item in items] == [
        "2026-01-05T18:00Z",
        "2026-01-05T18:05Z",
        "2026-01-06T07:10Z",
        "2026-01-07T20:00Z",
    ]
    assert {item["source_kind"] for item in items} == {WHATSAPP}
    assert sorted(group["count"] for group in threads["groups"]) == ["1", "1", "2"]
    assert account_of(listing)["last_sync"] == FIRST_SYNC
    (entry,) = accounts["accounts"]
    assert entry["read_only_enforcement"] == "gateway"


@pytest.mark.anyio
async def test_the_gate_only_ever_reads_the_bridge_with_get_and_has_no_pairing_tool(
    start_gate: GateStarter, classifier_off: dict[str, str]
) -> None:
    with bridge_serving(triage()) as bridge:
        with start_gate(
            accounts={"chat": bridge.url}, kinds={"chat": WHATSAPP}, extra_env=classifier_off
        ) as gate:
            async with agent_client(gate) as client:
                tools = (await client.list_tools()).tools
                await call(client, ACCOUNTS_TOOL)
                await call(client, LIST_TOOL)
                await call(client, COUNT_TOOL, read_status="unread")
                bridge.fault = "unavailable"
                await call(client, LIST_TOOL)
                bridge.fault = "forbidden"
                await call(client, LIST_TOOL)

    assert {(method, path) for method, path, _ in bridge.requests} == {("GET", "/")}
    assert len(bridge.requests) == 4
    # Neither sending nor pairing is reachable over MCP: the tools are the read tools only.
    assert [tool.name for tool in tools] == ALL_TOOLS


# --- authentication between bridge and gate --------------------------------------------------


def add_credentialed(tmp_path: Path, url: str, secret: str) -> None:
    credentials = tmp_path / "bridge-token"
    credentials.write_text(secret)
    credentials.chmod(0o600)
    added = operator(
        tmp_path / "glovebox.db",
        *("account", "add", "chat", "--kind", WHATSAPP, "--source", url),
        *("--credentials", str(credentials)),
    )
    assert added.returncode == 0, added.stderr


@pytest.mark.anyio
async def test_the_gate_authenticates_to_the_bridge_and_the_secret_goes_nowhere_else(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    secret = "bridge-secret-0123456789abcdef"
    with bridge_serving(triage(), token=secret) as bridge:
        add_credentialed(tmp_path, bridge.url, secret)
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": WHATSAPP}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)

    assert account_of(listing)["status"] == "current"
    assert {auth for _, _, auth in bridge.requests} == {f"Bearer {secret}"}
    everything: dict[str, str | bytes] = {**channels, **storage_files(gate.db)}
    for name, content in everything.items():
        text = content if isinstance(content, str) else content.decode("utf-8", "replace")
        assert secret not in text, name


def test_a_bridge_on_another_host_cannot_be_added_without_credentials(tmp_path: Path) -> None:
    added = operator(
        tmp_path / "glovebox.db",
        *("account", "add", "chat", "--kind", WHATSAPP, "--source", "https://bridge.example.test"),
    )

    assert added.returncode == 1
    assert "--credentials" in added.stderr


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fault", "status"), [("unavailable", "stale"), ("forbidden", "blocked"), ("garbage", "stale")]
)
async def test_an_unreachable_bridge_is_stale_or_blocked_and_never_an_empty_result(
    start_gate: GateStarter, fault: str, status: str
) -> None:
    with bridge_serving(triage()) as bridge:
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": WHATSAPP}) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                bridge.fault = fault
                down = await call(client, LIST_TOOL)
                counted = await call(client, COUNT_TOOL)
            channels = {"down": json.dumps(down), "log": gate.log.read_text(errors="replace")}

    for result in (down, counted):
        assert result["error"] == "source_unavailable"
        entry = account_of(result)
        assert (entry["status"], entry["last_sync"]) == (status, FIRST_SYNC)
    assert down["items"] == [] and counted["count"] == "0"
    assert_no_corpus(channels)


@pytest.mark.anyio
async def test_no_corpus_string_reaches_any_channel_from_a_hostile_bridge(
    start_gate: GateStarter,
) -> None:
    with bridge_serving(hostile_bridge_document()) as bridge:
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": WHATSAPP}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            bridge.fault = "unavailable"  # the bridge's own error text, in status line and body
            async with agent_client(gate) as client:
                outage = await call(client, LIST_TOOL)
    files = storage_files(gate.db)

    assert len(served(listing)) == len(CORPUS)
    channels["outage"] = json.dumps(outage)
    channels["log"] = gate.log.read_text(errors="replace")
    assert_no_corpus(channels)
    assert_no_corpus(files)


# --- the bridge's store directory ------------------------------------------------------------


HISTORY_SCHEMA = """
create table chats (jid text primary key, name text, last_message_time timestamp);
create table messages (
    id text, chat_jid text, sender text, content text, timestamp timestamp,
    is_from_me boolean, media_type text, filename text, url text, media_key blob,
    file_sha256 blob, file_enc_sha256 blob, file_length integer,
    primary key (id, chat_jid)
);
"""
SESSION_SCHEMA = "create table whatsmeow_device (jid text primary key, registration_id integer);"


class BridgeStore:
    """A bridge's store directory with fictional content, written the way the bridge writes it."""

    def __init__(self, directory: Path) -> None:
        directory.mkdir()
        self.path = directory
        self.history = directory / "messages.db"
        self.session = directory / "whatsapp.db"
        with self._open(self.history) as database:
            database.executescript(HISTORY_SCHEMA)
        with self._open(self.session) as database:
            database.executescript(SESSION_SCHEMA)
            database.execute("insert into whatsmeow_device values ('15550100:1@s.whatsapp.net', 7)")

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection:
        database = sqlite3.connect(path, isolation_level=None)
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
        """`when` is the text the bridge's driver writes for a Go time, offset included."""
        with self._open(self.history) as database:
            database.execute("insert or ignore into chats values (?, ?, ?)", (chat, name, when))
            database.execute(
                "insert into messages (id, chat_jid, sender, content, timestamp, is_from_me,"
                " media_type, filename, url) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (message_id, chat, sender, text, when, int(sent_by_me), media, filename, filename),
            )

    def damage(self, message_id: str, column: str, value: object) -> None:
        """Overwrite one column of a message, the way a damaged or foreign row looks."""
        with self._open(self.history) as database:
            database.execute(f"update messages set {column} = ? where id = ?", (value, message_id))

    def unpair(self) -> None:
        """What a logout does: the session loses its device."""
        with self._open(self.session) as database:
            database.execute("delete from whatsmeow_device")

    def rows(self) -> list[tuple[Any, ...]]:
        """Every message row, to show that reading changed none of them."""
        with self._open(self.history) as database:
            return database.execute("select * from messages order by rowid").fetchall()


@pytest.fixture
def store(tmp_path: Path) -> BridgeStore:
    return BridgeStore(tmp_path / "store")


def populate(store: BridgeStore) -> None:
    store.receive("m1", "4915550101", "2026-01-05 18:00:00+00:00", chat=BOB_CHAT)
    store.receive("m2", "4915550101", "2026-01-05 19:05:30.123456789+01:00", chat=BOB_CHAT)
    store.receive("m3", "4915550102", "2026-01-06 07:10:00+00:00", chat=CAROL_CHAT)
    store.receive("m4", "4915550101", "2026-01-07 20:00:00+00:00", chat=GROUP_CHAT, media="image")
    store.receive("m5", "4915550101", "2025-11-01 18:00:00+00:00")  # before the window


@pytest.mark.anyio
async def test_the_bridge_store_is_served_as_messenger_items(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    populate(store)
    store.receive("own", "15550100", "2026-01-06 08:00:00+00:00", sent_by_me=True)
    store.receive("status", "4915550103", "2026-01-06 09:00:00+00:00", chat="status@broadcast")
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")
            threads = await call(client, GROUP_TOOL, group_by="thread_handle")
            senders = await call(client, GROUP_TOOL, group_by="sender_handle")

    items = served(listing)
    # The offset is applied: 19:05+01:00 is 18:05Z. Own messages, status updates and the
    # message from before the window are not items.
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


@pytest.mark.anyio
async def test_a_newly_received_message_appears_and_nothing_is_changed_in_the_store(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    populate(store)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            before = await call(client, COUNT_TOOL)
            store.receive("new", "4915550101", "2026-01-10 11:58:00+00:00", text="Just arrived")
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
async def test_a_gate_restart_over_the_store_keeps_the_last_sync(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    populate(store)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            first = await call(client, LIST_TOOL)
    store.unpair()
    with start_gate(
        accounts={"chat": store.path}, kinds={"chat": WHATSAPP}, now="2026-01-10T12:30:00Z"
    ) as gate:
        async with agent_client(gate) as client:
            down = await call(client, COUNT_TOOL)

    assert account_of(first)["status"] == "current"
    assert account_of(down)["status"] == "blocked"
    assert account_of(down)["last_sync"] == FIRST_SYNC


@pytest.mark.anyio
async def test_a_lost_or_missing_session_is_blocked_and_never_an_empty_result(
    start_gate: GateStarter, store: BridgeStore, tmp_path: Path
) -> None:
    populate(store)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            current = account_of(await call(client, COUNT_TOOL))
            # A logout leaves the history, which is still readable, but no paired device.
            store.unpair()
            unpaired = await call(client, LIST_TOOL)
            store.session.rename(tmp_path / "moved.db")
            no_session = await call(client, COUNT_TOOL)
            store.history.chmod(0o000)
            (tmp_path / "moved.db").rename(store.session)
            denied = await call(client, COUNT_TOOL)
            store.history.chmod(0o600)

    assert current["status"] == "current"
    for down in (unpaired, no_session, denied):
        assert down["error"] == "source_unavailable"
        assert account_of(down)["status"] == "blocked"
        assert account_of(down)["last_sync"] == current["last_sync"]
    assert unpaired["items"] == []


@pytest.mark.anyio
async def test_a_missing_store_is_blocked(start_gate: GateStarter, tmp_path: Path) -> None:
    with start_gate(accounts={"chat": tmp_path / "no-store"}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            result = await call(client, LIST_TOOL)

    assert result["error"] == "source_unavailable"
    assert account_of(result)["status"] == "blocked"


@pytest.mark.anyio
async def test_a_store_that_cannot_be_understood_is_stale_with_fixed_text(
    start_gate: GateStarter, store: BridgeStore, tmp_path: Path
) -> None:
    populate(store)
    session_without_devices = tmp_path / "other"
    other = BridgeStore(session_without_devices)
    with sqlite3.connect(other.session) as database:
        database.execute("drop table whatsmeow_device")  # a layout the gate does not know
    garbage = tmp_path / "garbage"
    garbage.mkdir()
    (garbage / "whatsapp.db").write_bytes(CORPUS["injection"].encode() * 100)
    (garbage / "messages.db").write_bytes(CORPUS["injection"].encode() * 100)
    accounts = {"changed": session_without_devices, "garbage": garbage}
    with start_gate(accounts=accounts, kinds=dict.fromkeys(accounts, WHATSAPP)) as gate:
        async with agent_client(gate) as client:
            result = await call(client, LIST_TOOL)

    assert result["error"] == "source_unavailable"
    assert {entry["status"] for entry in result["accounts"]} == {"stale"}
    assert_no_corpus({"result": json.dumps(result), "log": gate.log.read_text(errors="replace")})


@pytest.mark.anyio
async def test_a_store_that_has_gone_quiet_is_stale_until_something_arrives(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    """The files stay readable when the bridge loses its connection, so silence is not `current`."""
    store.receive("m1", "4915550101", "2026-01-09 12:00:00+00:00")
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
            store.receive("mine", "15550100", "2026-01-12 19:00:00+00:00", sent_by_me=True)
            after = await call(client, LIST_TOOL)

    assert account_of(first)["status"] == "current"
    assert quiet["error"] == "source_unavailable" and quiet["items"] == []
    assert account_of(quiet)["status"] == "stale"
    assert account_of(quiet)["last_sync"] == FIRST_SYNC
    assert account_of(after)["status"] == "current"


@pytest.mark.anyio
async def test_a_row_dated_in_the_future_does_not_keep_a_silent_store_alive(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    store.receive("old", "4915550101", "2026-01-02 12:00:00+00:00")
    store.receive("ahead", "4915550101", "2026-02-20 12:00:00+00:00")
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            result = await call(client, LIST_TOOL)

    assert result["items"] == [] and account_of(result)["status"] == "stale"


@pytest.mark.anyio
async def test_the_silence_limit_is_set_by_the_operator_and_zero_turns_it_off(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    store.receive("m1", "4915550101", "2026-01-09 12:00:00+00:00")
    accounts, kinds = {"chat": store.path}, {"chat": WHATSAPP}
    later = "2026-01-12T20:00:00Z"  # 80 hours after the message
    statuses = []
    for hours in ("96", "48", "0"):
        with start_gate(
            accounts=accounts, kinds=kinds, now=later, extra_env={QUIET_VAR: hours}
        ) as gate:
            async with agent_client(gate) as client:
                statuses.append(account_of(await call(client, COUNT_TOOL))["status"])

    assert statuses == ["current", "stale", "current"]


@pytest.mark.parametrize("value", ["-1", "soon", "1.5"])
def test_a_bad_silence_limit_stops_the_service_from_starting(tmp_path: Path, value: str) -> None:
    started = subprocess.run(
        [sys.executable, "-m", "glovebox"],
        env={
            **clean_environment(tmp_path / "glovebox.db"),
            "GLOVEBOX_PORT": str(free_port()),
            QUIET_VAR: value,
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert started.returncode == 1
    assert QUIET_VAR in started.stderr
    assert value not in started.stderr


@pytest.mark.anyio
async def test_a_bridge_is_not_judged_by_the_age_of_its_messages(start_gate: GateStarter) -> None:
    with bridge_serving(triage()) as bridge:
        with start_gate(
            accounts={"chat": bridge.url}, kinds={"chat": WHATSAPP}, now="2026-11-22T12:00:00Z"
        ) as gate:
            async with agent_client(gate) as client:
                result = await call(client, COUNT_TOOL)

    assert account_of(result)["status"] == "current"


@pytest.mark.anyio
async def test_a_hostile_store_leaks_no_corpus_string_to_any_channel(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    for index, text in enumerate(CORPUS.values()):
        when = f"2026-01-08 08:{index:02d}:00+00:00"
        store.receive(
            f"id-{text}",
            f"+{text}",
            when,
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
async def test_no_message_text_is_stored_by_the_gate(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    store.receive("m1", "4915550101", "2026-01-05 18:00:00+00:00", text="Quokka-7731-verbatim")
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
    kept = b"".join(storage_files(gate.db).values()) + gate.log.read_bytes()

    assert b"Quokka-7731" not in kept
    assert b"4915550101" not in kept


# --- how the store is opened and read ------------------------------------------------------


def test_the_store_connections_cannot_write(store: BridgeStore) -> None:
    populate(store)
    before = store.history.read_bytes(), store.session.read_bytes()
    statements = [
        "update messages set content = 'x'",
        "insert into chats (jid) values ('x')",
        "delete from messages",
        "create table scratch (a)",
        "drop table messages",
        "attach database ':memory:' as other",
        "pragma journal_mode = delete",
        "pragma writable_schema = on",
    ]
    for path in (store.history, store.session):
        with chatdb.open_read_only(path) as database:
            for statement in statements:
                with pytest.raises(sqlite3.DatabaseError):
                    database.execute(statement)

    assert (store.history.read_bytes(), store.session.read_bytes()) == before


def test_the_reader_selects_no_name_file_or_media_column() -> None:
    selected = whatsappdb.WHATSAPP_MCP.messages_query + whatsappdb.WHATSAPP_MCP.activity_query
    for column in ("name", "filename", "url", "media_key", "file_sha256", "file_length"):
        assert column not in selected


NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SINCE = datetime(2025, 12, 11, 12, 0, tzinfo=UTC)


def test_the_whole_first_and_last_minute_of_the_window_are_read(store: BridgeStore) -> None:
    store.receive("first", "4915550101", "2025-12-11 12:00:59+00:00")
    store.receive("before", "4915550101", "2025-12-11 11:59:59+00:00")
    store.receive("last", "4915550101", "2026-01-10 12:00:59+00:00")
    store.receive("after", "4915550101", "2026-01-10 12:01:00+00:00")
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert sorted(message.id for message in found.messages) == ["first", "last"]
    assert found.skipped == 0


UNREADABLE = [
    ("timestamp", None),
    ("timestamp", ""),
    ("timestamp", "yesterday"),
    ("timestamp", "2026-13-45 18:00:00+00:00"),
    ("timestamp", 1767636000),  # a number where the bridge writes text
    ("timestamp", "2026-01-06"),  # no time, no offset
    ("timestamp", "2026-01-06 trailing garbage"),
    ("chat_jid", None),
    ("chat_jid", ""),
    ("sender", None),
    ("is_from_me", None),  # whether it was received cannot be told
    ("is_from_me", "x"),
    ("is_from_me", 2),
]


@pytest.mark.anyio
@pytest.mark.parametrize(("column", "value"), UNREADABLE)
async def test_a_received_row_the_gate_cannot_read_makes_the_account_incomplete(
    start_gate: GateStarter, store: BridgeStore, column: str, value: object
) -> None:
    """A row whose place in the window cannot be told is not silently dropped."""
    populate(store)
    store.receive("bad", "4915550101", "2026-01-06 08:00:00+00:00")
    store.damage("bad", column, value)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert len(served(listing)) == 4  # the readable rows are still served
    assert account_of(listing)["status"] == "incomplete"


@pytest.mark.anyio
async def test_rows_provably_outside_the_window_or_not_received_do_not_make_it_incomplete(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    populate(store)
    store.receive("old-no-sender", "", "2025-12-10 18:00:00+00:00")  # a day before the window
    store.receive("far-no-chat", "4915550101", "2025-01-01 18:00:00+00:00")
    store.damage("far-no-chat", "chat_jid", None)
    store.receive("status", "", "2026-01-06 09:00:00+00:00", chat="status@broadcast")
    # The operator's own messages are no items, and one whose time cannot be read is no longer
    # left out silently: it may have answered an item (tests/test_answered.py).
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert len(served(listing)) == 4
    assert account_of(listing)["status"] == "current"


@pytest.mark.parametrize("when", ["2026-01-05 18:00:00", "2026-01-05 not a time"])
def test_a_message_with_a_time_that_cannot_be_understood_is_skipped_and_counted(
    store: BridgeStore, when: str
) -> None:
    store.receive("bad", "4915550101", when)
    store.receive("good", "4915550101", "2026-01-05 18:00:00+00:00")
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert [message.id for message in found.messages] == ["good"]
    assert found.skipped == 1


def test_a_message_without_a_sender_is_skipped_only_inside_the_window(store: BridgeStore) -> None:
    store.receive("inside", "", "2026-01-05 18:00:00+00:00")
    store.receive("just-before", "", "2025-12-10 18:00:00+00:00")  # within the SQL bounds
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert found.messages == [] and found.skipped == 1


def test_more_messages_than_the_cap_are_reported_as_missing(
    store: BridgeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whatsappdb, "MAX_MESSAGES", 3)
    for index in range(8):
        store.receive(f"m{index}", "4915550101", f"2026-01-05 18:0{index}:00+00:00")
    found = whatsappdb.read_messages(store.path, SINCE, now=NOW, max_silence=None)

    assert [message.id for message in found.messages] == ["m7", "m6", "m5"]
    assert found.skipped == 5


# --- the acceptance script -----------------------------------------------------------------


@pytest.mark.anyio
async def test_the_acceptance_script_prints_permitted_fields_and_the_status(
    start_gate: GateStarter, store: BridgeStore
) -> None:
    store.receive("m1", BOB, "2026-01-05 18:00:00+00:00", text="Quokka-7731-verbatim")
    store.receive("alive", CAROL, "2026-01-10 11:00:00+00:00", sent_by_me=True)
    with start_gate(accounts={"chat": store.path}, kinds={"chat": WHATSAPP}) as gate:
        current = await anyio.to_thread.run_sync(run_check, gate)
        store.unpair()
        blocked = await anyio.to_thread.run_sync(run_check, gate)

    assert current.returncode == 0, current.stderr
    shown = json.loads(current.stdout)
    assert shown["accounts"][0]["status"] == "current"
    assert [item["received"] for item in shown["items"]] == ["2026-01-05T18:00Z"]
    assert "Quokka" not in current.stdout and BOB not in current.stdout
    assert blocked.returncode == 1
    assert json.loads(blocked.stdout)["accounts"][0]["status"] == "blocked"
