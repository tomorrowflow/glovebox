"""Tests of the Signal bridge (ADR 0003, 0004, 0005), alone and behind a running gate.

The bridge runs for real: its supervisor starts a stand-in for `signal-cli` (`tests/
fake_signal_cli.py`), which prints the JSON-RPC notifications a test appends and records
everything the bridge writes to its input; its HTTP server answers real requests; the gate
reads it as a `signal` account. What a real signal-cli prints and a real Signal account does is
checked by the operator (docs/signal.md). One fault at a time.
"""

import json
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from glovebox import signal_bridge
from glovebox.signal_bridge import Bridge, Event, History, parse_envelope, private_directory
from tests.client import LIST_TOOL, agent_client
from tests.conftest import GateStarter, operator
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_queries import call

SIGNAL = "signal"
ACCOUNT = "+15550100"
DAVE = "+15550103"
CAROL = "+15550102"
TOKEN = "bridge-secret-0123456789abcdef"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
FAKE = Path(__file__).with_name("fake_signal_cli.py")


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def envelope(sender: str = DAVE, sent: int = 1, **content: object) -> dict[str, object]:
    return {"envelope": {"sourceNumber": sender, "timestamp": sent, **content}, "account": ACCOUNT}


def message(
    sender: str = DAVE,
    sent: int = 1,
    text: str | None = "hello",
    group: str | None = None,
    **extra: object,
) -> dict[str, object]:
    data: dict[str, object] = {"timestamp": sent, **extra}
    if text is not None:
        data["message"] = text
    if group is not None:
        data["groupInfo"] = {"groupId": group}
    return envelope(sender, sent, dataMessage=data)


def notification(params: dict[str, object]) -> str:
    return json.dumps({"jsonrpc": "2.0", "method": "receive", "params": params}) + "\n"


def wait_for(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


# --- reading an envelope ---------------------------------------------------------------------


def test_a_direct_message_a_group_message_and_an_attachment_are_events() -> None:
    direct = parse_envelope(message(text="hi", sent=7))
    group = parse_envelope(message(text="hi all", group="g1", sent=8))
    media = parse_envelope(message(text=None, attachments=[{"id": "x"}], sent=9))
    sticker = parse_envelope(message(text=None, sticker={"packId": "p"}, sent=10))

    assert direct == Event("add", f"{DAVE}|7", f"dm:{DAVE}", DAVE, "hi")
    assert group == Event("add", f"{DAVE}|8", "group:g1", DAVE, "hi all")
    assert media is not None and media.has_media and media.text == ""
    assert sticker is not None and sticker.has_media


def test_a_sender_without_a_number_is_known_by_its_uuid() -> None:
    event = parse_envelope(
        {"envelope": {"sourceUuid": "u-1", "dataMessage": {"message": "x", "timestamp": 3}}}
    )

    assert event is not None and event.sender == "u-1"


def test_a_disappearing_message_carries_its_lifetime() -> None:
    event = parse_envelope(message(expiresInSeconds=3600))

    assert event is not None and event.expires_in == timedelta(hours=1)


@pytest.mark.parametrize(
    "params",
    [
        envelope(),
        message(reaction={"emoji": "x", "targetAuthor": ACCOUNT}, text=None),
        message(text=None),
        message(text=""),
        envelope(syncMessage={"sentMessage": {"message": "mine", "timestamp": 5}}),
        envelope(receiptMessage={"isRead": True}),
        envelope(typingMessage={"action": "STARTED"}),
        envelope(storyMessage={"textAttachment": {"text": "story"}}),
        envelope(callMessage={"offerMessage": {}}),
        {"envelope": {"dataMessage": {"message": "no sender", "timestamp": 1}}},
        {"envelope": "not an object"},
        {},
        "not an object",
        None,
    ],
)
def test_everything_that_is_not_a_message_from_someone_else_is_no_event(params: object) -> None:
    assert parse_envelope(params) is None


def test_an_edit_and_a_remote_delete_name_the_message_they_are_about() -> None:
    edit = parse_envelope(
        envelope(editMessage={"targetSentTimestamp": 4, "dataMessage": {"message": "fixed"}})
    )
    delete = parse_envelope(message(text=None, sent=6, remoteDelete={"timestamp": 4}))

    assert edit == Event("edit", f"{DAVE}|4", text="fixed")
    assert delete == Event("delete", f"{DAVE}|4")


def test_a_notification_wrapped_in_a_result_is_read_too() -> None:
    assert parse_envelope({"subscription": 0, "result": message(text="x")}) is not None


# --- the history -----------------------------------------------------------------------------


@pytest.fixture
def history(tmp_path: Path) -> History:
    return History(private_directory(tmp_path / "data") / "history.db")


def add(history: History, key: str, when: datetime, **fields: Any) -> None:
    event = Event(
        "add", key, fields.pop("conversation", "dm:x"), "x", fields.pop("text", "t"), **fields
    )
    history.apply(event, when)


def test_messages_are_kept_for_thirty_days_and_not_longer(history: History) -> None:
    add(history, "a", NOW)
    add(history, "b", NOW + timedelta(days=29))

    assert [row[0] for row in history.recent(NOW + timedelta(days=29, hours=23))] == ["b", "a"]
    assert [row[0] for row in history.recent(NOW + timedelta(days=30, seconds=1))] == ["b"]
    assert history.recent(NOW + timedelta(days=60)) == []


def test_a_disappearing_message_is_dropped_when_it_expires(history: History) -> None:
    add(history, "a", NOW, expires_in=timedelta(hours=1))
    add(history, "b", NOW, expires_in=timedelta(days=90))  # never longer than the window

    assert len(history.recent(NOW + timedelta(minutes=59))) == 2
    assert [row[0] for row in history.recent(NOW + timedelta(hours=2))] == ["b"]
    assert history.recent(NOW + timedelta(days=31)) == []


def test_a_message_that_arrives_twice_is_kept_once_with_its_first_time(history: History) -> None:
    add(history, "a", NOW, text="first")
    add(history, "a", NOW + timedelta(hours=1), text="again")

    ((_, _, _, received, _, text),) = history.recent(NOW + timedelta(hours=2))
    assert (received, text) == (int(NOW.timestamp()), "first")


def test_an_edit_replaces_the_text_and_a_delete_removes_the_message(
    history: History, tmp_path: Path
) -> None:
    add(history, "a", NOW, text="first words")
    add(history, "b", NOW, text="secret words")
    history.apply(Event("edit", "a", text="second words"), NOW)
    history.apply(Event("delete", "b"), NOW)

    assert [(row[0], row[5]) for row in history.recent(NOW)] == [("a", "second words")]
    # Deleted and replaced text is overwritten in the file, not left in a free page.
    content = (tmp_path / "data" / "history.db").read_bytes()
    assert b"secret words" not in content and b"first words" not in content


def test_the_history_is_closed_to_everyone_but_the_bridge_user(tmp_path: Path) -> None:
    data = private_directory(tmp_path / "nested" / "data")
    History(data / "history.db")

    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    assert stat.S_IMODE((data / "history.db").stat().st_mode) == 0o600


def test_a_data_directory_open_to_others_is_refused(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o755)

    with pytest.raises(SystemExit):
        private_directory(data)


# --- the bridge behind a gate ---------------------------------------------------------------


@dataclass
class Running:
    url: str
    fake: Path  # the directory the signal-cli stand-in reads and writes
    data: Path
    bridge: Bridge
    history: History
    clock: Clock

    def receive(self, params: dict[str, object]) -> None:
        with (self.fake / "out.jsonl").open("a") as out:
            out.write(notification(params))

    def stderr(self, text: str) -> None:
        with (self.fake / "err.txt").open("a") as err:
            err.write(text + "\n")

    def count(self) -> int:
        return len(self.history.recent(self.clock.now))

    def get(
        self, token: str | None = TOKEN, method: str = "GET", path: str = "/"
    ) -> tuple[int, bytes]:
        request = urllib.request.Request(self.url + path, method=method)
        if token is not None:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()


@contextmanager
def running_bridge(tmp_path: Path, *, linked: bool = True) -> Iterator[Running]:
    data = private_directory(tmp_path / "data")
    config = private_directory(data / "signal-cli")
    fake = tmp_path / "fake"
    fake.mkdir()
    if linked:
        (config / "data").mkdir()
        (config / "data" / "accounts.json").write_text(
            json.dumps({"accounts": [{"number": ACCOUNT, "uuid": "u"}]})
        )
    wrapper = tmp_path / "signal-cli"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "{fake}" "$@"\n')
    wrapper.chmod(0o755)
    clock = Clock()
    history = History(data / "history.db")
    bridge = Bridge(ACCOUNT, config, history, clock)
    stop = threading.Event()
    command = signal_bridge.signal_cli_command(str(wrapper), config, ACCOUNT)
    supervisor = threading.Thread(target=signal_bridge.supervise, args=(bridge, command, stop))
    supervisor.start()
    server = signal_bridge.make_server(bridge, TOKEN, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        wait_for(lambda: bridge.running, "signal-cli to start")
        yield Running(f"http://127.0.0.1:{server.server_port}", fake, data, bridge, history, clock)
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
        supervisor.join(timeout=10)


def add_account(tmp_path: Path, url: str) -> None:
    credentials = tmp_path / "bridge-token"
    credentials.write_text(TOKEN)
    credentials.chmod(0o600)
    added = operator(
        tmp_path / "glovebox.db",
        *("account", "add", "chat", "--kind", SIGNAL, "--source", url),
        *("--credentials", str(credentials)),
    )
    assert added.returncode == 0, added.stderr


def served(structured: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = structured["items"]
    return items


@pytest.mark.anyio
async def test_received_messages_are_served_live_and_a_new_one_shows_up(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.clock.now = NOW - timedelta(hours=1)
        bridge.receive(message(DAVE, 1, "first"))
        bridge.receive(message(CAROL, 2, "in the club", group="club", attachments=[{"id": "a"}]))
        wait_for(lambda: bridge.count() == 2, "two messages")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                first = await call(client, LIST_TOOL, sort="received_asc")
                bridge.clock.now = NOW - timedelta(minutes=4, seconds=20)
                bridge.receive(message(DAVE, 3, "third"))
                wait_for(lambda: bridge.count() == 3, "a third message")
                second = await call(client, LIST_TOOL, sort="received_asc")

    assert len(served(first)) == 2 and len(served(second)) == 3
    assert sorted(item["has_attachments"] for item in served(first)) == [False, True]
    assert {item["read_status"] for item in served(second)} == {"unknown"}
    assert {item["source_kind"] for item in served(second)} == {SIGNAL}
    assert [item["received"] for item in served(second)][-1] == "2026-01-10T11:55Z"
    assert account_of(second)["status"] == "current"
    assert account_of(second)["read_only_enforcement"] == "gateway"
    # The bridge's own times are what is served, not the sender's timestamp (1, 2, 3 ms).
    assert {item["received"] for item in served(first)} == {"2026-01-10T11:00Z"}


@pytest.mark.anyio
async def test_the_bridge_sends_signal_cli_nothing_and_reads_it_only_as_a_receiver(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                await call(client, LIST_TOOL, read_status="unread")
        argv = json.loads((bridge.fake / "argv.json").read_text())

    # No request, receipt or reaction went to signal-cli's input, however often the gate read.
    assert not (bridge.fake / "stdin.log").exists()
    assert argv[argv.index("jsonRpc") + 1 :] == ["--ignore-attachments", "--ignore-stories"]
    assert not any("receipt" in argument for argument in argv)


@pytest.mark.anyio
async def test_a_hostile_envelope_leaks_no_corpus_string_through_bridge_and_gate(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        for index, text in enumerate(CORPUS.values()):
            data = {
                "timestamp": 100 + index,
                "message": "plain text",
                "groupInfo": {"groupId": f"g{index}", "groupName": text},
                "attachments": [{"filename": text, "contentType": text, "id": text}],
                "quote": {"id": 1, "author": text, "text": text},
                "previews": [{"url": f"https://evil.test/{text}", "title": text}],
                "mentions": [{"name": text}],
            }
            bridge.receive(
                envelope(
                    f"+1555{index:07d}",
                    100 + index,
                    sourceName=text,
                    sourceUuid=text,
                    dataMessage=data,
                )
            )
            bridge.receive(message(DAVE, 200 + index, "x", reaction={"emoji": text}))
            bridge.receive(envelope(typingMessage={"action": text}))
        wait_for(lambda: bridge.count() == len(CORPUS), "the hostile messages")
        status, body = bridge.get()
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            channels["log"] = gate.log.read_text(errors="replace")

    assert status == 200
    # What the bridge hands the gate holds the sender, the group, the text and nothing else.
    assert_no_corpus({"document": body.decode()})
    assert len(served(listing)) == len(CORPUS)
    assert_no_corpus(channels)
    assert_no_corpus(storage_files(gate.db))


@pytest.mark.anyio
async def test_corpus_text_reaches_only_the_classifier_and_no_channel_of_the_gate(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        for index, text in enumerate(CORPUS.values()):
            bridge.receive(message(DAVE, index + 1, text))
        wait_for(lambda: bridge.count() == len(CORPUS), "the messages")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            channels["log"] = gate.log.read_text(errors="replace")

    assert len(served(listing)) == len(CORPUS)
    assert_no_corpus(channels)
    assert_no_corpus(storage_files(gate.db))


@pytest.mark.anyio
async def test_a_lost_session_is_blocked_with_the_last_sync_kept_and_leaks_nothing(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                before = await call(client, LIST_TOOL)
                bridge.stderr(f"AuthorizationFailedException: {CORPUS['injection']}")
                wait_for(lambda: bridge.bridge.lost, "the loss to be noticed")
                lost = await call(client, LIST_TOOL)
            channels = {"lost": json.dumps(lost), "log": gate.log.read_text(errors="replace")}
        status, body = bridge.get()

    assert account_of(before)["status"] == "current" and len(served(before)) == 1
    assert lost["error"] == "source_unavailable" and lost["items"] == []
    entry = account_of(lost)
    assert (entry["status"], entry["last_sync"]) == ("blocked", "2026-01-10T12:00Z")
    # The bridge's answer says nothing of what signal-cli said.
    assert (status, body) == (403, b"")
    assert_no_corpus(channels)


@pytest.mark.anyio
async def test_a_device_that_was_never_linked_is_blocked_not_empty(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path, linked=False) as bridge:
        add_account(tmp_path, bridge.url)
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                result = await call(client, LIST_TOOL)

    assert result["error"] == "source_unavailable" and result["items"] == []
    entry = account_of(result)
    assert (entry["status"], entry["last_sync"]) == ("blocked", None)


@pytest.mark.anyio
async def test_signal_cli_that_has_stopped_is_stale_and_the_history_survives_it(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                (bridge.fake / "exit").write_text("1")
                wait_for(lambda: not bridge.bridge.running, "signal-cli to stop")
                stale = await call(client, LIST_TOOL)

    assert stale["error"] == "source_unavailable" and stale["items"] == []
    entry = account_of(stale)
    assert (entry["status"], entry["last_sync"]) == ("stale", "2026-01-10T12:00Z")
    assert bridge.count() == 1


@pytest.mark.anyio
async def test_messages_beyond_the_document_budget_make_the_account_incomplete(
    start_gate: GateStarter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signal_bridge, "DOCUMENT_BUDGET", 400)
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        for index in range(6):
            bridge.receive(message(DAVE, index + 1, "x" * 50))
        wait_for(lambda: bridge.count() == 6, "six messages")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                result = await call(client, LIST_TOOL)

    assert 0 < len(served(result)) < 6
    assert account_of(result)["status"] == "incomplete"


# --- the bridge's own HTTP side ------------------------------------------------------------------


def test_the_bridge_answers_only_an_authenticated_get_of_the_root(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        ok = bridge.get()
        refused = [bridge.get(token) for token in (None, "wrong")]
        elsewhere = bridge.get(path="/history")
        writes = [bridge.get(method=method) for method in ("POST", "PUT", "DELETE", "PATCH")]

    assert ok[0] == 200 and json.loads(ok[1])["account"] == ACCOUNT
    assert refused == [(401, b""), (401, b"")]
    assert elsewhere == (404, b"")
    assert writes == [(405, b"")] * 4
    # Nothing a client does changes the history.
    assert bridge.count() == 1


def test_an_empty_history_is_an_empty_document_not_an_error(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        status, body = bridge.get()

    assert status == 200 and json.loads(body) == {"account": ACCOUNT, "conversations": []}


def test_the_window_moves_with_the_clock(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        bridge.clock.now = NOW + timedelta(days=31)
        _, body = bridge.get()

    assert json.loads(body)["conversations"] == []


# --- the command line ----------------------------------------------------------------------------


def test_pairing_runs_signal_cli_link_in_the_bridge_data_directory(tmp_path: Path) -> None:
    fake = tmp_path / "fake"
    fake.mkdir()
    wrapper = tmp_path / "signal-cli"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "{fake}" "$@"\n')
    wrapper.chmod(0o755)
    data = tmp_path / "data"

    code = signal_bridge.main(
        ["--data-dir", str(data), "--signal-cli", str(wrapper), "link", "--device-name", "Box"]
    )

    assert code == 0
    assert json.loads((fake / "argv.json").read_text()) == [
        "--config",
        str(data / "signal-cli"),
        "link",
        "-n",
        "Box",
    ]
    assert stat.S_IMODE(data.stat().st_mode) == 0o700


def test_the_bridge_serves_only_this_host_and_needs_a_closed_token_file(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(0o600)
    base = ["--data-dir", str(tmp_path / "data"), "serve", "--account", ACCOUNT]

    elsewhere = signal_bridge.main([*base, "--token-file", str(token), "--host", "0.0.0.0"])
    token.chmod(0o644)
    open_file = signal_bridge.main([*base, "--token-file", str(token)])
    missing = signal_bridge.main([*base, "--token-file", str(tmp_path / "none")])

    assert (elsewhere, open_file, missing) == (2, 2, 2)
