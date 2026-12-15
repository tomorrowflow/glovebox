"""Tests of the Signal bridge (ADR 0003, 0004, 0005), alone and behind a running gate.

The bridge runs for real: its supervisor starts a stand-in for `signal-cli` (`tests/
fake_signal_cli.py`), which prints the JSON-RPC notifications a test appends and records
everything the bridge writes to its input; its HTTP server answers real requests; the gate
reads it as a `signal` account. What a real signal-cli prints and a real Signal account does is
checked by the operator (docs/signal.md). One fault at a time.
"""

import io
import json
import sqlite3
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from glovebox import signal_bridge
from glovebox.formats import SKIPPED_CAP, SKIPPED_CAPPED
from glovebox.signal_bridge import Bridge, Event, History, parse_envelope, private_directory
from glovebox.sources import MAX_DOCUMENT_BYTES, MAX_TEXT_CHARS, parse_conversations
from tests.client import COUNT_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter, operator
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_queries import call, call_at_once
from tests.test_signal import CAROL, DAVE, SIGNAL, served

ACCOUNT = "+15550100"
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


def sync(destination: dict[str, object], sent: int = 1, **data: object) -> dict[str, object]:
    """What a linked device is told of a message the operator sent from another device."""
    return envelope(
        ACCOUNT,
        sent,
        syncMessage={"sentMessage": {"timestamp": sent, "message": "mine", **destination, **data}},
    )


def test_a_message_the_operator_sent_elsewhere_is_a_sent_event_with_its_text() -> None:
    direct = parse_envelope(sync({"destinationNumber": DAVE}, sent=7))
    uuid = parse_envelope(sync({"destinationUuid": "u-9"}, sent=8))
    group = parse_envelope(sync({"groupInfo": {"groupId": "g1"}}, sent=9))
    media = parse_envelope(
        sync({"destinationNumber": DAVE}, sent=10, message=None, attachments=[{}])
    )

    # Where and when it was written: the conversation, named as an incoming message names it, and
    # the timestamp the operator's own device gave it; and the text, for the classifier.
    assert direct == Event("sent", f"dm:{DAVE}|7", f"dm:{DAVE}", text="mine", sent_at=7)
    assert uuid == Event("sent", "dm:u-9|8", "dm:u-9", text="mine", sent_at=8)
    assert group == Event("sent", "group:g1|9", "group:g1", text="mine", sent_at=9)
    assert media == Event("sent", f"dm:{DAVE}|10", f"dm:{DAVE}", sent_at=10)


def test_the_text_of_the_operators_sent_message_is_cut_and_nothing_else_is_read() -> None:
    long = parse_envelope(sync({"destinationNumber": DAVE}, message="x" * 20_000))
    odd = parse_envelope(sync({"destinationNumber": DAVE}, message=5, attachments=[{}]))
    quoted = parse_envelope(
        sync(
            {"destinationNumber": DAVE},
            quote={"text": "quoted words"},
            previews=[{"title": "preview words"}],
        )
    )

    assert long is not None and len(long.text) == MAX_TEXT_CHARS
    assert odd is not None and odd.text == ""
    assert quoted is not None and quoted.text == "mine"


def test_a_disappearing_message_of_the_operator_carries_its_lifetime() -> None:
    event = parse_envelope(sync({"destinationNumber": DAVE}, expiresInSeconds=60))

    assert event is not None and event.expires_in == timedelta(minutes=1)


@pytest.mark.parametrize(
    "params",
    [
        sync({"destinationNumber": DAVE}, message=None),  # nothing written
        sync({"destinationNumber": DAVE}, reaction={"emoji": "x"}),
        sync({"destinationNumber": DAVE}, message=None, remoteDelete={"timestamp": 3}),
        envelope(ACCOUNT, 4, syncMessage={"sentMessage": "not an object"}),
        envelope(ACCOUNT, 4, syncMessage={"readMessages": [{"sender": DAVE, "timestamp": 3}]}),
    ],
)
def test_what_is_not_a_message_the_operator_wrote_is_no_sent_event(params: object) -> None:
    assert parse_envelope(params) is None


@pytest.mark.parametrize(
    "params",
    [
        sync({}),  # no conversation to put it in
        sync({"destinationNumber": 5}),
        sync({"destinationNumber": DAVE}, timestamp="when"),  # no time that can be read
        envelope(syncMessage={"sentMessage": {"message": "mine", "timestamp": 5}}),
    ],
)
def test_a_message_of_the_operator_that_cannot_be_placed_is_an_unreadable_event(
    params: object,
) -> None:
    assert parse_envelope(params) == Event("unreadable", "")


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


def millis(moment: datetime) -> int:
    """A Signal timestamp: milliseconds since the epoch."""
    return int(moment.timestamp() * 1000)


def sent(
    history: History, key: str, delivered: datetime, written: datetime | None = None, **fields: Any
) -> None:
    """The bridge is told at `delivered` of a message the operator wrote at `written` (by default
    just then)."""
    event = Event(
        "sent",
        key,
        fields.pop("conversation", "dm:x"),
        sent_at=millis(written or delivered),
        **fields,
    )
    history.apply(event, delivered)


def test_the_operators_messages_are_kept_with_their_text_for_the_same_time_as_others(
    history: History,
) -> None:
    sent(history, "a", NOW, conversation="dm:a", text="first words")
    sent(history, "c", NOW, conversation="dm:c", expires_in=timedelta(hours=1))
    # Delivered twice: the first delivery is kept, as for a received message.
    sent(history, "a", NOW + timedelta(minutes=10), conversation="dm:other", text="again")

    first = history.recent_sent(NOW + timedelta(minutes=30))
    sent(history, "b", NOW + timedelta(days=29), conversation="group:g")

    assert first == [
        ("a", "dm:a", int(NOW.timestamp()), "first words"),
        ("c", "dm:c", int(NOW.timestamp()), ""),
    ]
    assert [row[0] for row in history.recent_sent(NOW + timedelta(days=29, hours=1))] == ["b", "a"]
    assert [row[0] for row in history.recent_sent(NOW + timedelta(days=30, seconds=1))] == ["b"]
    assert history.recent_sent(NOW + timedelta(days=60)) == []
    assert history.recent(NOW) == []  # a message of the operator is never one of the received


def test_a_message_of_the_operator_is_dated_when_it_was_written_not_when_it_arrived(
    history: History,
) -> None:
    # Delivered an hour late (the phone was offline), it was written before what came in between.
    sent(history, "late", NOW + timedelta(hours=1), written=NOW - timedelta(hours=1))
    # A timestamp ahead of the bridge's own clock is not believed beyond the moment it arrived.
    sent(history, "ahead", NOW, written=NOW + timedelta(days=3))
    # One written before the window, however late it comes, is not kept.
    sent(history, "ancient", NOW, written=NOW - timedelta(days=31))
    # A disappearing message counts from when it was written.
    sent(history, "gone", NOW, written=NOW - timedelta(hours=2), expires_in=timedelta(hours=1))

    rows = history.recent_sent(NOW + timedelta(hours=1))

    assert [(key, when) for key, _, when, _ in rows] == [
        ("ahead", int(NOW.timestamp())),
        ("late", int((NOW - timedelta(hours=1)).timestamp())),
    ]


def test_a_message_of_the_operator_holds_no_sender_in_the_history_file(
    history: History, tmp_path: Path
) -> None:
    with closing(sqlite3.connect(tmp_path / "data" / "history.db")) as database:
        columns = {row[1] for row in database.execute("pragma table_info(sent)")}

    assert columns == {"key", "conversation", "sent", "expires", "text"}


def stored_sent_texts(path: Path) -> list[str]:
    """The text the history file holds of the operator's own messages, read without going
    through the bridge (and so without anything that prunes)."""
    with closing(sqlite3.connect(path)) as database:
        return [row[0] for row in database.execute("select text from sent where text != ''")]


def test_the_text_of_the_operators_messages_leaves_the_file_with_the_thirty_days(
    history: History, tmp_path: Path
) -> None:
    path = tmp_path / "data" / "history.db"
    sent(history, "old", NOW, text="month old words")
    sent(history, "fading", NOW, text="fading words", expires_in=timedelta(hours=1))
    assert sorted(stored_sent_texts(path)) == ["fading words", "month old words"]

    history.prune(NOW + timedelta(hours=2))
    assert stored_sent_texts(path) == ["month old words"]
    assert b"fading words" not in path.read_bytes()

    sent(history, "new", NOW + timedelta(days=20), text="newer words")
    assert sorted(stored_sent_texts(path)) == ["month old words", "newer words"]

    history.prune(NOW + timedelta(days=30, seconds=1))
    assert stored_sent_texts(path) == ["newer words"]
    assert b"month old words" not in path.read_bytes()

    history.prune(NOW + timedelta(days=51))
    assert stored_sent_texts(path) == []
    assert b"newer words" not in path.read_bytes()


def test_text_written_before_the_window_is_never_kept_however_late_it_arrives(
    history: History, tmp_path: Path
) -> None:
    sent(history, "ancient", NOW, written=NOW - timedelta(days=31), text="ancient words")

    assert stored_sent_texts(tmp_path / "data" / "history.db") == []
    assert b"ancient words" not in (tmp_path / "data" / "history.db").read_bytes()


def test_a_history_from_before_the_operators_text_was_kept_gains_the_column(
    tmp_path: Path,
) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    with closing(sqlite3.connect(path)) as database:
        database.execute(
            "create table sent (key text primary key, conversation text not null,"
            " sent integer not null, expires integer not null)"
        )
        database.execute(
            "insert into sent values ('a', 'dm:a', ?, ?)",
            (int(NOW.timestamp()), int((NOW + timedelta(days=30)).timestamp())),
        )
        database.commit()

    history = History(path)
    history.apply(Event("sent", "b", "dm:b", text="new words", sent_at=millis(NOW)), NOW)

    assert history.recent_sent(NOW) == [
        ("a", "dm:a", int(NOW.timestamp()), ""),
        ("b", "dm:b", int(NOW.timestamp()), "new words"),
    ]


def test_the_history_holds_gaps_where_the_bridge_was_not_listening(history: History) -> None:
    history.cover(NOW - timedelta(days=2), NOW - timedelta(days=1))
    history.cover(NOW - timedelta(hours=5), NOW)

    gaps = history.gaps(NOW)

    # Before it first listened, and while it was not; each gap runs on by the catch-up time in
    # which what queued while it was away arrives, dated then.
    assert gaps == [
        (NOW - timedelta(days=30), NOW - timedelta(days=2) + signal_bridge.CATCH_UP),
        (NOW - timedelta(days=1), NOW - timedelta(hours=5) + signal_bridge.CATCH_UP),
    ]


def test_a_bridge_that_has_never_listened_has_one_gap_over_the_whole_window(
    history: History,
) -> None:
    assert history.gaps(NOW) == [(NOW - timedelta(days=30), NOW)]


def test_coverage_that_touches_or_overlaps_is_one_span_and_old_coverage_expires(
    history: History,
) -> None:
    history.cover(NOW - timedelta(hours=3), NOW - timedelta(hours=2))
    history.cover(NOW - timedelta(hours=2), NOW - timedelta(hours=1))
    history.cover(NOW - timedelta(hours=1, minutes=30), NOW)

    assert history.gaps(NOW) == [
        (NOW - timedelta(days=30), NOW - timedelta(hours=3) + signal_bridge.CATCH_UP)
    ]
    assert history.gaps(NOW + timedelta(days=31))[0][0] == NOW + timedelta(days=1)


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


def fake_signal_cli(tmp_path: Path, state: Path) -> Path:
    """An executable `signal-cli` that runs the stand-in with `state` as its directory."""
    state.mkdir()
    wrapper = tmp_path / "signal-cli"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "{state}" "$@"\n')
    wrapper.chmod(0o755)
    return wrapper


def link_account(config: Path) -> None:
    """What signal-cli's own account list holds once the number is linked."""
    (config / "data").mkdir()
    (config / "data" / "accounts.json").write_text(
        json.dumps({"accounts": [{"number": ACCOUNT, "uuid": "u"}]})
    )


@contextmanager
def running_bridge(
    tmp_path: Path, *, linked: bool = True, probe: str = "ok", wait_verified: bool = True
) -> Iterator[Running]:
    """The real bridge over the signal-cli stand-in, whose answer to the session probe is
    `probe` (see tests/fake_signal_cli.py); the probe runs every two seconds
    (so a good one is valid for six). It is handed over once the first probe has succeeded,
    unless `wait_verified` is off."""
    data = private_directory(tmp_path / "data")
    config = private_directory(data / "signal-cli")
    fake = tmp_path / "fake"
    wrapper = fake_signal_cli(tmp_path, fake)
    (fake / "probe").write_text(probe)
    if linked:
        link_account(config)
    clock = Clock()
    history = History(data / "history.db")
    bridge = Bridge(ACCOUNT, config, history, clock, probe_interval=timedelta(seconds=2))
    stop = threading.Event()
    command = signal_bridge.signal_cli_command(str(wrapper), config, ACCOUNT)
    threads = [
        threading.Thread(target=signal_bridge.supervise, args=(bridge, command, stop)),
        threading.Thread(target=signal_bridge.housekeeping, args=(bridge, stop, 0.1)),
    ]
    for thread in threads:
        thread.start()
    server = signal_bridge.make_server(bridge, TOKEN, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        wait_for(lambda: bridge.running, "signal-cli to start")
        if probe == "ok" and wait_verified:
            wait_for(bridge.verified, "the session probe to succeed")
        yield Running(f"http://127.0.0.1:{server.server_port}", fake, data, bridge, history, clock)
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
        for thread in threads:
            thread.join(timeout=10)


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
async def test_the_bridge_writes_signal_cli_only_the_read_only_session_probe(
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
        wait_for(lambda: (bridge.fake / "stdin.log").read_text().count("\n") >= 2, "two probes")
        argv = json.loads((bridge.fake / "argv.json").read_text())
        written = (bridge.fake / "stdin.log").read_text().rpartition("\n")[0]  # whole lines only
        requests = [json.loads(line) for line in written.splitlines()]

    # No message, receipt, reaction or deletion went to signal-cli's input, however often the
    # gate read: every line is the `listDevices` query and nothing else.
    assert {(request["jsonrpc"], request["method"]) for request in requests} == {
        ("2.0", "listDevices")
    }
    assert all(set(request) == {"jsonrpc", "method", "id"} for request in requests)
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
async def test_a_hostile_message_text_reaches_no_channel_of_the_gate(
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
                # A revoked session fails every probe from here on, so the loss holds until
                # the end of the test instead of lasting until the next good probe.
                (bridge.fake / "probe").write_text("auth")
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
async def test_a_revoked_session_that_prints_nothing_is_blocked_not_current(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """The probe, not stderr, tells a revoked device from a quiet account."""
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                quiet = await call(client, LIST_TOOL)
                (bridge.fake / "probe").write_text("auth")  # nothing on stderr
                wait_for(lambda: bridge.bridge.lost, "the probe to find the loss")
                revoked = await call(client, LIST_TOOL)

    assert quiet["error"] == "none" and quiet["items"] == []
    assert account_of(quiet)["status"] == "current"
    assert revoked["error"] == "source_unavailable" and revoked["items"] == []
    entry = account_of(revoked)
    assert (entry["status"], entry["last_sync"]) == ("blocked", "2026-01-10T12:00Z")
    assert not (bridge.fake / "err.txt").exists()


def test_a_probe_that_fails_without_saying_why_is_stale_and_never_current(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        assert bridge.get()[0] == 200
        (bridge.fake / "probe").write_text("offline")
        wait_for(lambda: not bridge.bridge.verified(), "the last good probe to age out")
        outage = bridge.get()
        (bridge.fake / "probe").write_text("ok")
        wait_for(lambda: bridge.get()[0] == 200, "the probe to succeed again")

    assert outage == (503, b"")
    assert not bridge.bridge.lost


def test_a_signal_cli_that_never_answers_the_probe_is_not_served(tmp_path: Path) -> None:
    with running_bridge(tmp_path, probe="silent") as bridge:
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        wait_for(lambda: (bridge.fake / "stdin.log").exists(), "the first probe")

        assert bridge.get() == (503, b"")


def test_a_lost_session_is_current_again_once_a_probe_succeeds(tmp_path: Path) -> None:
    with running_bridge(tmp_path, probe="auth") as bridge:
        wait_for(lambda: bridge.bridge.lost, "the probe to find the loss")
        lost = bridge.get()
        (bridge.fake / "probe").write_text("ok")
        wait_for(lambda: bridge.get()[0] == 200, "the relinked session to be probed")

    assert lost == (403, b"")


def probed_bridge(
    tmp_path: Path, history: History | None = None, clock: Clock | None = None
) -> Bridge:
    """A linked, running bridge with no signal-cli behind it, whose probe answers a test feeds
    to `ingest` itself."""
    config = private_directory(private_directory(tmp_path / "data") / "signal-cli")
    link_account(config)
    history = history or History(tmp_path / "data" / "history.db")
    bridge = Bridge(ACCOUNT, config, history, clock or Clock())
    bridge.running = True
    return bridge


def answer_probe(bridge: Bridge, **answer: object) -> None:
    probe = json.loads(bridge.new_probe())
    bridge.ingest(json.dumps({"jsonrpc": "2.0", "id": probe["id"], **answer}))


@pytest.mark.parametrize(
    "failure",
    [
        {"error": {"code": -32603, "message": "Connection refused"}},
        {"error": "not even an object"},
        {"result": {"not": "a list"}},
        {"result": None},
        {},
    ],
)
def test_a_failed_probe_ends_the_earlier_success_until_a_new_good_one(
    tmp_path: Path, failure: dict[str, object]
) -> None:
    bridge = probed_bridge(tmp_path)
    answer_probe(bridge, result=[])
    served = bridge.answer()[0]

    answer_probe(bridge, **failure)
    failed = bridge.answer()
    answer_probe(bridge, result=[])
    recovered = bridge.answer()[0]

    # Stale (503), not a document served on the strength of the success before it.
    assert (served, failed, recovered) == (200, (503, b""), 200)
    assert not bridge.lost


def test_a_probe_that_says_the_session_is_gone_still_blocks(tmp_path: Path) -> None:
    bridge = probed_bridge(tmp_path)
    answer_probe(bridge, result=[])

    answer_probe(bridge, error={"code": -32603, "message": "AuthorizationFailedException"})

    assert bridge.lost and not bridge.verified()
    assert bridge.answer() == (403, b"")


def test_a_failed_probe_does_not_lift_a_loss_that_was_already_found(tmp_path: Path) -> None:
    bridge = probed_bridge(tmp_path)
    answer_probe(bridge, error={"message": "AuthorizationFailedException"})

    answer_probe(bridge, error={"message": "Connection refused"})

    assert bridge.lost and bridge.answer() == (403, b"")


def test_an_answer_that_matches_no_outstanding_probe_changes_nothing(tmp_path: Path) -> None:
    bridge = probed_bridge(tmp_path)
    answer_probe(bridge, result=[])
    bridge.new_probe()  # the next probe is out and unanswered

    bridge.ingest(json.dumps({"jsonrpc": "2.0", "id": "probe-99", "error": {"message": "x"}}))

    assert bridge.verified() and bridge.answer()[0] == 200


def test_a_line_that_looks_like_a_loss_blocks_only_until_a_probe_succeeds(tmp_path: Path) -> None:
    bridge = probed_bridge(tmp_path)

    signal_bridge.watch_stderr(io.StringIO(f"unregistered {CORPUS['injection']}\n"), bridge)
    blocked = bridge.lost
    answer_probe(bridge, result=[])

    assert blocked
    assert not bridge.lost and bridge.verified()


def test_the_housekeeping_goes_on_after_a_pass_that_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    config = private_directory(private_directory(tmp_path / "data") / "signal-cli")
    path = tmp_path / "data" / "history.db"
    history = History(path)
    bridge = Bridge(ACCOUNT, config, history, clock)
    add(history, "a", NOW, text="expired words")
    clock.now = NOW + timedelta(days=31)
    real_prune = history.prune
    failures: list[str] = []

    def failing_once(now: datetime) -> None:
        if not failures:
            failures.append("disk full")
            raise sqlite3.OperationalError("disk full")
        real_prune(now)

    monkeypatch.setattr(history, "prune", failing_once)
    with housekeeping_running(bridge):
        wait_for(lambda: stored_texts(path) == [], "a later pass to drop the expired text")

    assert failures == ["disk full"]


# --- no text outlives its time on disk -----------------------------------------------------------


def stored_texts(path: Path) -> list[str]:
    """What the history file holds, read without going through the bridge (and so without
    anything that prunes)."""
    with closing(sqlite3.connect(path)) as database:
        return [row[0] for row in database.execute("select text from messages")]


@contextmanager
def housekeeping_running(bridge: Bridge) -> Iterator[None]:
    stop = threading.Event()
    thread = threading.Thread(target=signal_bridge.housekeeping, args=(bridge, stop, 0.05))
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=10)


def test_expired_text_leaves_the_file_with_no_message_and_no_read(tmp_path: Path) -> None:
    """The bridge is never linked, so it refuses every read, and nothing arrives: only the
    housekeeping can remove the text."""
    clock = Clock()
    config = private_directory(private_directory(tmp_path / "data") / "signal-cli")
    path = tmp_path / "data" / "history.db"
    history = History(path)
    bridge = Bridge(ACCOUNT, config, history, clock)
    add(history, "a", NOW, text="month words")
    add(history, "b", NOW, text="fading words", expires_in=timedelta(hours=1))
    assert len(stored_texts(path)) == 2

    with housekeeping_running(bridge):
        clock.now = NOW + timedelta(hours=2)
        wait_for(lambda: stored_texts(path) == ["month words"], "the disappearing text to go")
        assert b"fading words" not in path.read_bytes()
        clock.now = NOW + timedelta(days=31)
        wait_for(lambda: stored_texts(path) == [], "the month-old text to go")

    assert bridge.answer() == (403, b"")
    assert b"month words" not in path.read_bytes()


def test_a_restart_after_a_long_stop_clears_what_expired_while_it_was_down(tmp_path: Path) -> None:
    config = private_directory(private_directory(tmp_path / "data") / "signal-cli")
    path = tmp_path / "data" / "history.db"
    add(History(path), "a", NOW, text="left behind")
    assert stored_texts(path) == ["left behind"]

    later = Clock()
    later.now = NOW + timedelta(days=45)
    restarted = Bridge(ACCOUNT, config, History(path), later)
    with housekeeping_running(restarted):
        wait_for(lambda: stored_texts(path) == [], "the startup prune")

    assert b"left behind" not in path.read_bytes()


def test_expired_outgoing_text_leaves_the_file_with_no_message_and_no_read(tmp_path: Path) -> None:
    """The bridge is never linked, so it refuses every read, and nothing arrives: only the
    housekeeping can remove the text of the operator's own messages."""
    clock = Clock()
    config = private_directory(private_directory(tmp_path / "data") / "signal-cli")
    path = tmp_path / "data" / "history.db"
    history = History(path)
    bridge = Bridge(ACCOUNT, config, history, clock)
    sent(history, "a", NOW, text="month words")
    sent(history, "b", NOW, text="fading words", expires_in=timedelta(hours=1))
    assert len(stored_sent_texts(path)) == 2

    with housekeeping_running(bridge):
        clock.now = NOW + timedelta(hours=2)
        wait_for(lambda: stored_sent_texts(path) == ["month words"], "the disappearing text to go")
        assert b"fading words" not in path.read_bytes()
        clock.now = NOW + timedelta(days=31)
        wait_for(lambda: stored_sent_texts(path) == [], "the month-old text to go")

    assert bridge.answer() == (403, b"")
    assert b"month words" not in path.read_bytes()


def served_outgoing(body: bytes) -> list[dict[str, Any]]:
    """The messages of the operator in a document the bridge answered, oldest first."""
    document = json.loads(body)
    return [
        message
        for conversation in document["conversations"]
        for message in conversation["messages"]
        if message.get("from_me")
    ]


def test_the_bridge_serves_the_text_of_the_operators_messages_on_their_entries(
    tmp_path: Path,
) -> None:
    written = millis(NOW - timedelta(minutes=5))
    with running_bridge(tmp_path) as bridge:
        for offset, text in enumerate(("I will send it", "And call you", "I will send it", None)):
            bridge.receive(
                sync(
                    {"destinationNumber": DAVE},
                    written + offset,
                    message=text,
                    attachments=[{}] if text is None else [],
                )
            )
        wait_for(lambda: len(bridge.history.recent_sent(NOW)) == 4, "the messages of the operator")
        status, body = bridge.get()

    assert status == 200
    # One per conversation, minute and text: a repeated line is one message, and a message with
    # no text is only where and when, as before.
    assert sorted(message.get("text", "") for message in served_outgoing(body)) == [
        "",
        "And call you",
        "I will send it",
    ]
    assert all("from" not in message for message in served_outgoing(body))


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

    # No messages, and the document still says that it delivers the operator's own: but it has
    # not been listening for longer than it takes to start, so it vouches for none of the window.
    assert status == 200 and json.loads(body) == {
        "account": ACCOUNT,
        "outgoing_included": True,
        "outgoing_gaps": [{"from": "2025-12-11T12:00:00Z", "to": "2026-01-10T12:00:00Z"}],
        "conversations": [],
    }


def test_the_window_moves_with_the_clock(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        bridge.clock.now = NOW + timedelta(days=31)
        _, body = bridge.get()

    assert json.loads(body)["conversations"] == []


# --- a message the bridge cannot keep -----------------------------------------------------------


def failing_once(history: History, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make the history's next write fail, as a locked or full disk does, and only that one."""
    failures: list[str] = []
    real_apply = history.apply

    def apply(event: Event, now: datetime) -> None:
        if not failures:
            failures.append("locked")
            raise sqlite3.OperationalError("database is locked")
        real_apply(event, now)

    monkeypatch.setattr(history, "apply", apply)
    return failures


def missing_messages(body: bytes) -> int:
    """How many missing-message placeholders the document carries, which the gate counts as
    missing."""
    messages = [m for c in json.loads(body)["conversations"] for m in c["messages"]]
    return messages.count(signal_bridge.MISSING_MESSAGE)


def test_a_failed_history_write_costs_that_message_only_and_is_reported_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    bridge = probed_bridge(tmp_path, history)
    failures = failing_once(history, monkeypatch)
    answer_probe(bridge, result=[])

    bridge.ingest(notification(message(DAVE, 1, "lost words")))
    bridge.ingest(notification(message(DAVE, 2, "kept words")))
    status, body = bridge.answer()

    assert failures == ["locked"] and status == 200
    assert stored_texts(tmp_path / "data" / "history.db") == ["kept words"]
    assert missing_messages(body) == 1  # the gate reads this as `incomplete`


def test_a_message_that_could_not_be_kept_is_reported_for_as_long_as_it_would_have_been(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    clock = Clock()
    bridge = probed_bridge(tmp_path, history, clock)
    failing_once(history, monkeypatch)
    answer_probe(bridge, result=[])
    bridge.ingest(notification(message(DAVE, 1, "lost words")))
    assert missing_messages(bridge.answer()[1]) == 1

    clock.now = NOW + timedelta(days=31)
    answer_probe(bridge, result=[])

    assert json.loads(bridge.answer()[1])["conversations"] == []


# --- where the operator's messages cannot be vouched for ----------------------------------------


class Ticking(Clock):
    """A clock that has moved on a little every time it is read, as a real one has."""

    def __call__(self) -> datetime:
        reading = self.now
        self.now += timedelta(seconds=0.7)
        return reading


def gaps_of(body: bytes) -> list[tuple[str, str]]:
    return [(gap["from"], gap["to"]) for gap in json.loads(body)["outgoing_gaps"]]


def test_a_bridge_that_is_listening_has_no_gap_at_the_end_whatever_the_clock_does_in_between(
    tmp_path: Path,
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    clock = Ticking()
    bridge = probed_bridge(tmp_path, history, clock)
    answer_probe(bridge, result=[])
    history.cover(NOW - timedelta(hours=3), NOW)
    for _ in range(3):
        bridge.heartbeat()

    status, body = bridge.answer()

    # Only the time before it was first listening: nothing after the last note, however many
    # fractions of a second the clock has gone on since, or `no` would never be said.
    assert status == 200 and len(gaps_of(body)) == 1
    assert gaps_of(body)[0][1] < "2026-01-10T09:30:00Z"


def test_a_message_of_the_operator_that_cannot_be_placed_is_lost_and_puts_the_window_in_doubt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    bridge = probed_bridge(tmp_path, clock=clock)
    answer_probe(bridge, result=[])
    bridge.heartbeat()

    bridge.ingest(notification(sync({}, 5, message="secret words")))  # to nobody it can name
    status, body = bridge.answer()

    assert status == 200 and missing_messages(body) == 1
    assert gaps_of(body)[-1] == ("2025-12-11T12:00:00Z", "2026-01-10T12:00:00Z")
    logged = capsys.readouterr().err
    assert "could not place" in logged and "secret words" not in logged


def test_a_message_that_was_lost_is_remembered_across_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    bridge = probed_bridge(tmp_path, history)
    failing_once(history, monkeypatch)
    bridge.ingest(notification(message(DAVE, 1, "lost words")))
    monkeypatch.undo()

    restarted = Bridge(
        ACCOUNT,
        tmp_path / "data" / "signal-cli",
        History(tmp_path / "data" / "history.db"),
        Clock(),
    )
    restarted.running = True
    answer_probe(restarted, result=[])
    status, body = restarted.answer()

    assert status == 200 and gaps_of(body)[-1][1] == "2026-01-10T12:00:00Z"


def test_the_history_summary_is_counts_and_times_and_holds_no_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    history = History(private_directory(tmp_path / "data") / "history.db")
    add(history, "in-1", now - timedelta(days=3), text="received secret", conversation="dm:+1555")
    sent(history, "out-1", now - timedelta(days=2), text="sent secret", conversation="dm:+1555")
    history.cover(now - timedelta(days=1), now - timedelta(hours=1))
    history.note_miss(now - timedelta(hours=5))

    printed = signal_bridge.history_summary(tmp_path / "data" / "history.db", now)

    assert printed[:4] == [
        f"received messages kept: 1, from {_minute_of(now - timedelta(days=3))}"
        f" to {_minute_of(now - timedelta(days=3))}",
        f"sent messages kept: 1, from {_minute_of(now - timedelta(days=2))}"
        f" to {_minute_of(now - timedelta(days=2))}",
        f"lost messages: 1, from {_minute_of(now - timedelta(hours=5))}"
        f" to {_minute_of(now - timedelta(hours=5))}",
        "coverage spans: 1, listening 1380 minutes of the window's 43200",
    ]
    # Before it listened, since it last did, and the start of the window to the newest loss.
    assert "gaps the document names: 3" in printed
    assert printed[-1] == (
        f"  gap from the start of the window to {_minute_of(now - timedelta(hours=5))}"
        " (the newest loss)"
    )
    assert signal_bridge.main(["--data-dir", str(tmp_path / "data"), "stats"]) == 0
    shown = capsys.readouterr().out
    assert "received messages kept: 1" in shown
    assert not any(word in shown + "\n".join(printed) for word in ("secret", "+1555", "dm:"))


def _minute_of(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:00Z")


def test_the_bridge_counts_what_signal_cli_tells_it_by_kind_and_stats_prints_counts_only(
    tmp_path: Path,
) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    bridge = Bridge(ACCOUNT, tmp_path / "data" / "signal-cli", History(path), Clock())
    syncs: list[dict[str, object]] = [
        sync({"destinationNumber": DAVE}, sent=2, message="sent secret"),
        sync({"destinationNumber": DAVE}, sent=3, reaction={"emoji": "x"}),
        sync({"destinationNumber": DAVE}, sent=4, message=None),
        sync({}, sent=5),  # claims to be a message of the operator and cannot be placed
        envelope(ACCOUNT, 6, syncMessage={"readMessages": [{"sender": DAVE, "timestamp": 1}]}),
        envelope(DAVE, 7, receiptMessage={"type": "DELIVERY"}),
        envelope(DAVE, 8, typingMessage={"action": "STARTED"}),
    ]

    for params in [message(DAVE, 1, "received secret"), *syncs]:
        bridge.ingest(notification(params))
    printed = signal_bridge.history_summary(path, NOW)

    newest = _minute_of(NOW)
    assert [line for line in printed if line.startswith("heard")] == [
        f"heard, messages, edits and deletions from others: 1, newest {newest}",
        f"heard, the operator's messages kept: 1, newest {newest}",
        f"heard, the operator's messages not kept: 3, newest {newest}",
        "heard, the operator's messages heard but not stored: 0",
        f"heard, other syncs from the operator's devices: 1, newest {newest}",
        f"heard, anything else: 2, newest {newest}",
        "heard, notifications that could not be counted: 0",
    ]
    assert not any(word in "\n".join(printed) for word in ("secret", "+1555", "dm:"))


def heard_counts(printed: list[str]) -> dict[str, str]:
    """The `heard` lines of a summary, as the number after each label."""
    return {
        line.partition(": ")[0].removeprefix("heard, "): line.partition(": ")[2].split(",")[0]
        for line in printed
        if line.startswith("heard, ")
    }


def test_a_sent_sync_that_could_not_be_stored_is_counted_apart_and_ingestion_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    history = History(path)
    bridge = Bridge(ACCOUNT, tmp_path / "data" / "signal-cli", history, Clock())
    failures = failing_once(history, monkeypatch)

    bridge.ingest(notification(sync({"destinationNumber": DAVE}, sent=1, message="lost words")))
    bridge.ingest(notification(message(DAVE, 2, "kept words")))
    printed = signal_bridge.history_summary(path, NOW)

    assert failures == ["locked"]
    assert stored_texts(path) == ["kept words"]  # the next notification was read and kept
    counts = heard_counts(printed)
    # The sync arrived, so the phone does reach the bridge; it is told apart from one that never
    # came, and the summary says that the counts cannot show where the messages stop.
    assert counts["the operator's messages heard but not stored"] == "1"
    assert counts["the operator's messages kept"] == "0"
    assert counts["messages, edits and deletions from others"] == "1"
    # The check is inconclusive up to the last of them, and only up to it.
    assert f"heard: incomplete up to {_minute_of(NOW)}" in "\n".join(printed)


def test_a_sent_sync_that_could_not_be_read_is_counted_as_arrived_and_not_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    bridge = Bridge(ACCOUNT, tmp_path / "data" / "signal-cli", History(path), Clock())
    real_parse = signal_bridge.parse_envelope
    failures: list[str] = []

    def parse(params: object) -> Event | None:
        if not failures:
            failures.append("shape")
            raise ValueError("a shape nobody foresaw")
        return real_parse(params)

    monkeypatch.setattr(signal_bridge, "parse_envelope", parse)

    bridge.ingest(notification(sync({"destinationNumber": DAVE}, sent=1, message="lost words")))
    bridge.ingest(notification(message(DAVE, 2, "kept words")))
    counts = heard_counts(signal_bridge.history_summary(path, NOW))

    assert failures == ["shape"] and stored_texts(path) == ["kept words"]
    assert counts["the operator's messages heard but not stored"] == "1"
    assert counts["the operator's messages not kept"] == "0"


def test_a_count_that_could_not_be_written_is_made_up_by_the_next_and_the_summary_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    history = History(path)
    bridge = Bridge(ACCOUNT, tmp_path / "data" / "signal-cli", history, Clock())
    real_note = history.note_heard
    failures: list[str] = []

    def note_heard(kind: str, now: datetime, count: int = 1) -> None:
        if not failures:
            failures.append("locked")
            raise sqlite3.OperationalError("database is locked")
        real_note(kind, now, count)

    monkeypatch.setattr(history, "note_heard", note_heard)

    written = millis(NOW)
    bridge.ingest(
        notification(sync({"destinationNumber": DAVE}, sent=written, message="kept words"))
    )
    bridge.ingest(notification(message(DAVE, 2, "also kept")))
    printed = signal_bridge.history_summary(path, NOW)

    assert failures == ["locked"]
    # No message was lost for it: both were kept, though the first was not counted.
    assert stored_texts(path) == ["also kept"]
    assert [text for *_, text in history.recent_sent(NOW)] == ["kept words"]
    counts = heard_counts(printed)
    assert counts["notifications that could not be counted"] == "1"
    assert counts["messages, edits and deletions from others"] == "1"
    assert counts["the operator's messages kept"] == "0"  # the count that failed is not guessed
    assert f"heard: incomplete up to {_minute_of(NOW)}" in "\n".join(printed)
    # Where no later count makes it up, the bridge's stderr is the only trace, and holds no text.
    assert capsys.readouterr().err == "signal bridge: could not count a notification\n"


def test_what_the_bridge_heard_is_counted_for_the_window_only(tmp_path: Path) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    history = History(path)
    history.note_heard("received", NOW - timedelta(days=31))
    history.note_heard("received", NOW - timedelta(days=2))
    history.prune(NOW)

    printed = signal_bridge.history_summary(path, NOW)

    newest = _minute_of(NOW - timedelta(days=2))
    assert f"heard, messages, edits and deletions from others: 1, newest {newest}" in printed


def test_a_history_from_before_the_bridge_counted_what_it_heard_says_so(tmp_path: Path) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    History(path)
    with closing(sqlite3.connect(path)) as database, database:
        database.execute("drop table heard")

    printed = signal_bridge.history_summary(path, NOW)

    assert "heard: not counted before the bridge was last restarted" in printed
    assert not any(line.startswith("heard, ") for line in printed)


@pytest.mark.parametrize(
    ("start", "end", "spans", "minutes"),
    [
        (timedelta(days=-45), timedelta(hours=-1), 1, 43140),  # crosses the start of the window
        (timedelta(days=-50), timedelta(days=-40), 0, 0),  # before it
        (timedelta(hours=-2), timedelta(hours=3), 1, 120),  # runs on past now
    ],
    ids=["crossing the start", "before the window", "past now"],
)
def test_the_history_summary_counts_only_the_part_of_a_span_inside_the_window(
    tmp_path: Path, start: timedelta, end: timedelta, spans: int, minutes: int
) -> None:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    history = History(private_directory(tmp_path / "data") / "history.db")
    history.cover(now + start, now + end)

    printed = signal_bridge.history_summary(tmp_path / "data" / "history.db", now)

    # The window is 30 days, 43,200 minutes, and no span can make more of it than that.
    assert f"coverage spans: {spans}, listening {minutes} minutes of the window's 43200" in printed


def test_the_history_summary_of_a_directory_with_no_history_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = signal_bridge.main(["--data-dir", str(tmp_path / "data"), "stats"])

    assert status == 1 and "no readable history" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()


def test_a_message_of_the_operator_that_did_not_fit_the_document_puts_what_came_before_in_doubt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    clock = Clock()
    bridge = probed_bridge(tmp_path, history, clock)
    answer_probe(bridge, result=[])
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    sent(history, "old", NOW - timedelta(hours=2), conversation="dm:a", text="x" * 300)
    history.apply(Event("add", "k", "dm:a", DAVE, "hello"), NOW - timedelta(hours=1))
    monkeypatch.setattr(signal_bridge, "DOCUMENT_BUDGET", 110)  # room for the received one
    everything = len(bridge.answer()[1])
    # One byte short of all of it: the message of the operator goes, and the note of it fits.
    monkeypatch.setattr(signal_bridge, "MAX_DOCUMENT_BYTES", everything - 1)

    status, body = bridge.answer()

    assert status == 200 and len(body) <= everything - 1
    assert parse_conversations(json.loads(body)).outgoing == []
    assert missing_messages(body) == 1
    assert (
        "2025-12-11T12:00:00Z",
        "2026-01-10T10:00:00Z",
    ) in gaps_of(body)


def test_an_answer_that_the_received_messages_alone_fill_says_nothing_of_the_operators(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    for index in range(3):
        add(history, f"in-{index}", NOW - timedelta(hours=2, minutes=index), text="hello")
    status, alone = bridge.answer()
    assert status == 200
    # The limit is exactly what that answer weighs: no byte to spare for the note that a message
    # of the operator's was left out, so the answer must not claim to deliver them at all.
    monkeypatch.setattr(signal_bridge, "MAX_DOCUMENT_BYTES", len(alone))
    assert parse_conversations(json.loads(alone)).outgoing == []
    sent(history, "out", NOW - timedelta(hours=1), conversation="dm:x", text="I will send it")

    status, body = bridge.answer()

    assert status == 200 and len(body) <= len(alone)
    assert served_ids(body) == (served_ids(alone)[0], [])
    mailbox = parse_conversations(json.loads(body))
    # None, not an empty list: the gate then has no message to call an item unanswered for.
    assert mailbox.outgoing is None
    assert len(mailbox.items) == 3


RETAINED_LOSSES = 200_000
MISSING_SHOWN = signal_bridge.MAX_MISSING_SHOWN
# Received messages of the longest text that nearly fill the budget of the received messages.
NEARLY_FULL = 185
# The gap from the start of the window to the newest retained loss (an hour before NOW).
LOSS_GAP = ("2025-12-11T12:00:00Z", "2026-01-10T11:00:00Z")
# The same for a loss at the bridge's clock, which is NOW.
LOSS_GAP_NOW = ("2025-12-11T12:00:00Z", "2026-01-10T12:00:00Z")


def retain_losses(data: Path, count: int) -> None:
    """`count` lost messages in the history file of the data directory, as a bridge that lost
    that many in 30 days holds them (a bridge that is started afterwards reads them back)."""
    when = int((NOW - timedelta(hours=1)).timestamp())
    with closing(sqlite3.connect(data / "history.db")) as database:
        database.executemany("insert into missed values (?)", [(when,)] * count)
        database.commit()


def fill_received(history: History, count: int) -> list[str]:
    """`count` received messages of the longest text, one conversation, as many as the received
    messages' budget holds with room to spare. Returns their ids."""
    for index in range(count):
        text = f"{index:04d}".ljust(MAX_TEXT_CHARS, "r")
        add(history, f"in-{index}", NOW - timedelta(hours=2, minutes=index), text=text)
    return [f"in-{index}" for index in range(count)]


def weigh_exactly(bridge: Bridge, history: History, target: int) -> None:
    """Add one small received message, in a conversation whose long name makes up the difference,
    so that the answer weighs exactly `target` bytes."""

    def add_padded(length: int) -> None:
        add(history, "pad", NOW - timedelta(days=1), text="p", conversation="dm:" + "p" * length)

    before = len(bridge.answer()[1])
    add_padded(1)
    unit = len(bridge.answer()[1]) - before - 1  # what the rest of that message weighs
    history.apply(Event("delete", "pad"), NOW)
    add_padded(target - before - unit)
    assert len(bridge.answer()[1]) == target


@pytest.mark.parametrize("slack", [0, 100], ids=["at the limit", "100 bytes under"])
@pytest.mark.parametrize("operator_wrote", [False, True], ids=["no outgoing", "outgoing"])
def test_a_snapshot_that_fitted_the_reader_with_the_old_markers_still_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_wrote: bool, slack: int
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    received = fill_received(history, NEARLY_FULL)
    retain_losses(tmp_path / "data", MISSING_SHOWN)
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])
    with monkeypatch.context() as before:
        before.setattr(signal_bridge, "MISSING_MESSAGE", {})  # how a lost message was marked
        weigh_exactly(bridge, history, MAX_DOCUMENT_BYTES - slack)  # wrappers and all
        old = bridge.answer()[1]
        old_incoming, old_gaps = sorted(served_ids(old)[0]), gaps_of(old)
    if operator_wrote:
        sent(history, "out", NOW - timedelta(hours=1), conversation="dm:x", text="I will do it")

    status, body = bridge.answer()

    # The old answer was `slack` bytes under the limit, and its 1000 markers weighed some 17,000
    # bytes less than the new ones: the new answer makes room for them in the markers, never in
    # the incoming items, and keeps every gap.
    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    assert sorted(served_ids(body)[0]) == old_incoming == sorted([*received, "pad"])
    assert gaps_of(body) == old_gaps and LOSS_GAP in gaps_of(body)
    assert missing_messages(body) > SKIPPED_CAP  # the gate serves any count above 10 as `10+`


def test_retained_losses_alone_leave_an_answer_the_reader_accepts(tmp_path: Path) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    retain_losses(tmp_path / "data", RETAINED_LOSSES)
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])

    status, body = bridge.answer()

    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    mailbox = parse_conversations(json.loads(body))
    # Losses are counted up to what the document may say, and the gap to the newest of them is
    # named whole, whatever the count.
    assert mailbox.skipped == MISSING_SHOWN
    assert LOSS_GAP in gaps_of(body)


@pytest.mark.parametrize("slack", [0, 1, 70], ids=["at the limit", "1 under", "70 under"])
@pytest.mark.parametrize("losses", [1, 5])
@pytest.mark.parametrize("operator_wrote", [False, True], ids=["no outgoing", "outgoing"])
def test_a_loss_at_the_reader_limit_is_still_reported_and_costs_no_incoming_item(
    tmp_path: Path, operator_wrote: bool, losses: int, slack: int
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    received = fill_received(history, NEARLY_FULL)
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])
    weigh_exactly(bridge, history, MAX_DOCUMENT_BYTES - slack)  # at most a placeholder to spare
    if operator_wrote:
        sent(history, "out", NOW - timedelta(hours=1), conversation="dm:x", text="I will do it")
    for index in range(losses):  # and now messages are lost
        bridge.ingest(notification(sync({}, 5 + index)))

    status, body = bridge.answer()

    # Hardly a byte is left for a placeholder or the gap of the loss, and the incoming items win
    # the last bytes; the loss is still said, and the answer is still one the reader accepts.
    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    assert sorted(served_ids(body)[0]) == sorted([*received, "pad"])
    # Reported as incomplete, not necessarily counted whole (the note of an omitted message of
    # the operator's counts as one): what is said of the number is that it is not 0 and not more
    # than there is. The gap to the newest loss is named, whatever else is not.
    assert 0 < parse_conversations(json.loads(body)).skipped <= losses + operator_wrote
    assert LOSS_GAP_NOW in gaps_of(body)


@pytest.mark.anyio
@pytest.mark.parametrize("operator_wrote", [False, True], ids=["no outgoing", "outgoing"])
async def test_the_gate_marks_a_bridge_with_one_loss_at_the_limit_incomplete_and_answers_no_no(
    start_gate: GateStarter, tmp_path: Path, operator_wrote: bool
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        received = fill_received(bridge.history, NEARLY_FULL)
        bridge.history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
        weigh_exactly(bridge.bridge, bridge.history, MAX_DOCUMENT_BYTES)
        if operator_wrote:  # in a conversation of its own: it answers no item
            sent(bridge.history, "out", NOW - timedelta(hours=1), conversation="dm:y", text="ok")
        bridge.receive(sync({}, 5))  # one lost message of the operator's
        wait_for(lambda: bridge.history.misses(bridge.clock.now) != [], "the loss")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call_at_once(client, LIST_TOOL)
                everything = await call_at_once(client, COUNT_TOOL)
                unknown = await call_at_once(client, COUNT_TOOL, answered="unknown")

    account = account_of(listing)
    assert account["status"] == "incomplete"
    allowed = ("1", "2") if operator_wrote else ("1",)  # the note of an omitted message counts
    assert account["skipped_items"] in allowed
    # Every incoming item, the padded one too, and the loss is a gap over all of them: none is
    # `no`.
    assert everything["count"] == str(len(received) + 1) == unknown["count"]


@pytest.mark.anyio
async def test_the_gate_reads_a_bridge_that_holds_200000_losses_as_incomplete_not_stale(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    History(private_directory(tmp_path / "data") / "history.db")
    retain_losses(tmp_path / "data", RETAINED_LOSSES)
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.receive(message(DAVE, 1, "hello"))
        wait_for(lambda: bridge.count() == 1, "a message")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)

    assert len(served(listing)) == 1
    # The gate itself serves a count above its cap as the cap, so naming 1000 says what naming
    # 200,000 would.
    account = account_of(listing)
    assert (account["status"], account["skipped_items"]) == ("incomplete", SKIPPED_CAPPED)


def test_losses_never_cost_a_received_message_its_place_in_the_answer(tmp_path: Path) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    received = fill_received(history, NEARLY_FULL)  # most of the received messages' budget
    retain_losses(tmp_path / "data", RETAINED_LOSSES)
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])

    status, body = bridge.answer()

    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    assert sorted(served_ids(body)[0]) == sorted(received)
    assert missing_messages(body) == MISSING_SHOWN
    assert parse_conversations(json.loads(body)).outgoing == []
    assert LOSS_GAP in gaps_of(body)


def test_losses_and_received_messages_dropped_for_the_budget_are_named_up_to_the_same_bound(
    tmp_path: Path,
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    received = fill_received(history, NEARLY_FULL + 20)  # more than the budget holds
    retain_losses(tmp_path / "data", RETAINED_LOSSES)
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])

    status, body = bridge.answer()

    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    kept = served_ids(body)[0]
    assert 0 < len(kept) < len(received)
    assert sorted(kept) == sorted(received[: len(kept)])  # the newest are kept
    assert missing_messages(body) == MISSING_SHOWN
    assert LOSS_GAP in gaps_of(body)


def test_at_the_reader_limit_the_losses_stay_bounded_and_the_operators_messages_make_way(
    tmp_path: Path,
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    received = fill_received(history, NEARLY_FULL)
    retain_losses(tmp_path / "data", RETAINED_LOSSES)
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])
    weigh_exactly(bridge, history, MAX_DOCUMENT_BYTES)
    sent(history, "out", NOW - timedelta(hours=1), conversation="dm:x", text="I will do it")

    status, body = bridge.answer()

    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    assert sorted(served_ids(body)[0]) == sorted([*received, "pad"])
    assert served_ids(body)[1] == []
    assert missing_messages(body) == MISSING_SHOWN


def test_with_no_room_for_the_note_the_answer_says_nothing_of_the_operators_messages(
    tmp_path: Path,
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    received = fill_received(history, NEARLY_FULL)
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])
    weigh_exactly(bridge, history, MAX_DOCUMENT_BYTES - 5)
    sent(history, "out", NOW - timedelta(hours=1), conversation="dm:x", text="I will do it")

    status, body = bridge.answer()

    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    assert parse_conversations(json.loads(body)).outgoing is None
    assert sorted(served_ids(body)[0]) == sorted([*received, "pad"])
    assert missing_messages(body) == 0


def test_lost_messages_make_room_for_the_note_of_an_omitted_one_not_the_other_way_round(
    tmp_path: Path,
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    received = fill_received(history, NEARLY_FULL)
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])
    for index in range(5):
        bridge.ingest(notification(sync({}, 5 + index)))
    weigh_exactly(bridge, history, MAX_DOCUMENT_BYTES - 5)
    sent(history, "out", NOW - timedelta(hours=1), conversation="dm:x", text="I will do it")

    status, body = bridge.answer()

    # The five markers weigh more than the five bytes there are, so the note of the omitted
    # message takes the place of one of them: the answer still names losses, still names the
    # gap to the newest of them, and keeps every incoming item.
    assert status == 200 and len(body) <= MAX_DOCUMENT_BYTES
    assert parse_conversations(json.loads(body)).outgoing == []
    assert sorted(served_ids(body)[0]) == sorted([*received, "pad"])
    assert missing_messages(body) == 5  # the note of the omitted message is one of the five
    assert LOSS_GAP_NOW in gaps_of(body)


def served_ids(body: bytes) -> tuple[list[str], list[str]]:
    """The ids of the received messages and of the operator's own in an answer, as listed."""
    messages = [
        m
        for c in json.loads(body)["conversations"]
        for m in c["messages"]
        if m != signal_bridge.MISSING_MESSAGE
    ]
    return (
        [m["id"] for m in messages if not m.get("from_me")],
        [m["id"] for m in messages if m.get("from_me")],
    )


@pytest.mark.parametrize("distinct", [False, True], ids=["one conversation", "a conversation each"])
def test_a_burst_of_the_operators_text_does_not_displace_a_received_message(
    tmp_path: Path, distinct: bool
) -> None:
    def where(kind: str, index: int) -> str:
        """The conversation of a message: one for all, or one each with a long ID, so that the
        wrappers around the messages weigh as much as the messages' own budget leaves room for."""
        return f"group:{kind}{index:04d}".ljust(4000, "g") if distinct else "dm:x"

    history = History(private_directory(tmp_path / "data") / "history.db")
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])
    history.cover(NOW - timedelta(days=2), NOW + timedelta(hours=1))
    # Received messages that fill most of the budget, as long as one can be.
    for index in range(185):
        text = f"{index:04d}".ljust(MAX_TEXT_CHARS, "r")
        when = NOW - timedelta(hours=2, minutes=index)
        add(history, f"in-{index}", when, text=text, conversation=where("in", index))
    alone_status, alone = bridge.answer()
    assert alone_status == 200 and missing_messages(alone) == 0
    assert len(alone) <= MAX_DOCUMENT_BYTES  # the gate can read it

    # Then a burst of the operator's own long messages, newer than all of them: together with
    # the received ones they weigh more than the gate accepts.
    for index in range(100):
        text = f"{index:04d}".ljust(MAX_TEXT_CHARS, "o")
        when = NOW - timedelta(minutes=index + 1)
        sent(history, f"out-{index}", when, text=text, conversation=where("out", index))
    status, burst = bridge.answer()

    assert status == 200
    # What was received is served as before, whatever the operator wrote meanwhile.
    assert served_ids(burst)[0] == served_ids(alone)[0]
    # The whole answer, wrappers and envelope included, is one the gate accepts, and some of
    # what the operator wrote is in it.
    kept = served_ids(burst)[1]
    assert 0 < len(kept) < 100
    assert len(alone) > signal_bridge.DOCUMENT_BUDGET * 0.9
    assert len(burst) <= MAX_DOCUMENT_BYTES
    # As many as fit: the room left is less than one more message of the operator would take.
    assert MAX_DOCUMENT_BYTES - len(burst) < MAX_TEXT_CHARS
    # The rest is not silently dropped: one missing message makes the account incomplete, and
    # nothing before the newest one left out is vouched for.
    assert missing_messages(burst) == 1
    newest_left_out = NOW - timedelta(minutes=len(kept) + 1)
    assert (
        "2025-12-11T12:00:00Z",
        newest_left_out.strftime("%Y-%m-%dT%H:%M:00Z"),
    ) in gaps_of(burst)


def test_the_gaps_of_a_bridge_that_flaps_are_capped_with_the_older_ones_as_one(
    history: History,
) -> None:
    for number in range(signal_bridge.MAX_GAPS * 2):
        start = NOW - timedelta(days=20) + timedelta(hours=number)
        history.cover(start, start + timedelta(minutes=5))

    gaps = history.gaps(NOW)

    assert len(gaps) == signal_bridge.MAX_GAPS
    assert gaps[0][0] == NOW - timedelta(days=30)
    assert gaps[-1][1] == NOW


def test_a_history_from_before_messages_were_dated_by_when_they_were_written_is_converted(
    tmp_path: Path,
) -> None:
    path = private_directory(tmp_path / "data") / "history.db"
    with closing(sqlite3.connect(path)) as database:
        database.execute(
            "create table sent (key text primary key, conversation text not null,"
            " received integer not null, expires integer not null)"
        )
        database.execute("insert into sent values ('a', 'dm:a', ?, ?)", (int(NOW.timestamp()),) * 2)
        database.commit()

    history = History(path)

    assert [row[0] for row in history.recent_sent(NOW - timedelta(minutes=1))] == ["a"]


@pytest.mark.parametrize("line", ["[" * 200_000, "not json at all", "\x00\ud800 {", "123", "[]"])
def test_a_line_that_cannot_be_read_is_dropped_and_the_next_one_is_kept(
    tmp_path: Path, line: str
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    bridge = probed_bridge(tmp_path, history)

    bridge.ingest(line + "\n")
    bridge.ingest(notification(message(DAVE, 1, "kept words")))

    assert stored_texts(tmp_path / "data" / "history.db") == ["kept words"]


def test_a_text_the_history_cannot_store_is_a_missing_message_not_a_dead_reader(
    tmp_path: Path,
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    bridge = probed_bridge(tmp_path, history)
    answer_probe(bridge, result=[])

    bridge.ingest(notification(message(DAVE, 1, "lone surrogate \ud800")))
    bridge.ingest(notification(message(DAVE, 2, "kept words")))

    assert stored_texts(tmp_path / "data" / "history.db") == ["kept words"]
    assert missing_messages(bridge.answer()[1]) == 1


def test_a_dropped_notification_is_logged_by_its_error_type_and_never_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    history = History(private_directory(tmp_path / "data") / "history.db")
    bridge = probed_bridge(tmp_path, history)
    failing_once(history, monkeypatch)

    bridge.ingest(notification(message(DAVE, 1, "secret words")))

    logged = capsys.readouterr().err
    assert "OperationalError" in logged
    assert "secret words" not in logged and "locked" not in logged


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_reader_that_died_is_replaced_by_restarting_signal_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_ingest = Bridge.ingest
    deaths: list[str] = []

    def dying_once(self: Bridge, line: str) -> None:
        if not deaths:
            deaths.append("died")
            raise RuntimeError("the reader dies on this line")
        real_ingest(self, line)

    monkeypatch.setattr(Bridge, "ingest", dying_once)
    # The first run's reader dies on its first line (the probe's answer), so only a second run
    # of signal-cli, started by the supervisor, can verify the session.
    with running_bridge(tmp_path, wait_verified=False) as bridge:
        wait_for(lambda: bridge.bridge.verified(), "a restarted signal-cli to be probed")

    assert deaths == ["died"]


def test_an_absurd_disappearing_timer_is_a_message_not_a_crash() -> None:
    event = parse_envelope(message(expiresInSeconds=10**30))

    assert event is not None and event.expires_in == signal_bridge.WINDOW


@pytest.mark.anyio
async def test_the_reader_goes_on_after_a_failed_write_and_the_account_is_incomplete(
    start_gate: GateStarter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        failing_once(bridge.history, monkeypatch)
        bridge.clock.now = NOW - timedelta(hours=1)
        bridge.receive(message(DAVE, 1, "lost words"))
        bridge.receive(message(DAVE, 2, "kept words"))
        wait_for(lambda: bridge.count() == 1, "the message after the failed write")
        bridge.receive(message(CAROL, 3, "and a later one"))
        wait_for(lambda: bridge.count() == 2, "a message after that")
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)

    assert len(served(listing)) == 2
    assert account_of(listing)["status"] == "incomplete"


# --- the command line ----------------------------------------------------------------------------


def test_pairing_runs_signal_cli_link_in_the_bridge_data_directory(tmp_path: Path) -> None:
    fake = tmp_path / "fake"
    wrapper = fake_signal_cli(tmp_path, fake)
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
