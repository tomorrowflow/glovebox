"""Classification on arrival, not on read: a message arrives and is classified with no agent read
(GLB-5.03).

Each test starts a real gate over a stand-in for one source, lets the gate come up, puts a new
message in the source the way the source would, and then waits for the classifier to have
classified it without a single MCP call: no client is connected until the end, and what is
looked at before that is the stub classifier's record of what it was asked (below the seam, on
purpose) and the gate's database. The same stand-ins serve the reads of the other tests, so what
the gate does with each is the one thing tested here.
"""

import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import anyio
import pytest

from tests.client import COUNT_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate
from tests.imap_standin import READ_COMMANDS, ImapStandIn, Mail, imap_serving, mail
from tests.test_classifier import GOOD, Setup, call, digest
from tests.test_imap import ACCOUNT, add_account
from tests.test_imessage import BOB, MessagesDb
from tests.test_signal import DAVE, SIGNAL
from tests.test_signal_bridge import add_account as add_bridge_account
from tests.test_signal_bridge import message as signal_message
from tests.test_signal_bridge import running_bridge
from tests.test_wacli import BOB_CHAT, WacliStore

WHATSAPP = "whatsapp"
IMESSAGE = "imessage"
# Seconds a source may take to be noticed, refreshed and classified here: the watches look every
# second and wait a second for a burst to end, and a poll is every second.
PATIENCE = 40.0
POLL = {"GLOVEBOX_ARRIVAL_POLL_SECONDS": "1"}


def classified(db: Path) -> int:
    """How many stored items have a classification, read straight from the gate's database."""
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as database:
        row = database.execute(
            "select count(*) from items where classification_status = 'classified'"
        ).fetchone()
    return int(row[0])


def stored(db: Path) -> int:
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as database:
        return int(database.execute("select count(*) from items").fetchone()[0])


def until(condition: Callable[[], bool], what: str, timeout: float = PATIENCE) -> None:
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.05)


def asked(setup: Setup) -> set[str]:
    return {recorded["text_sha256"] for recorded in setup.calls()}


def arrives_classified(gate: RunningGate, setup: Setup, text: str, expected: int) -> None:
    """Wait for the item with this text to be classified, with no read to cause it."""
    until(lambda: digest(text) in asked(setup), f"the classifier to be asked about {text!r}")
    until(lambda: classified(gate.db) == expected, f"{expected} items classified")


async def one_read_afterwards(gate: RunningGate, expected: int) -> None:
    """Only now does an agent read: it finds every item classified already."""
    async with agent_client(gate) as client:
        pending = await call(client, COUNT_TOOL, classification_status="pending")
        every = await call(client, COUNT_TOOL)
    assert (pending["count"], every["count"]) == ("0", str(expected))


def no_read_was_made(gate: RunningGate) -> None:
    """The service's own log says what it served: no MCP request reached it before the end."""
    assert "/mcp" not in gate.log.read_text(errors="replace")


# --- Messages ------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_message_in_the_messages_database_is_classified_with_no_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("message", GOOD)
    messages = MessagesDb(tmp_path / "chat.db")
    messages.receive("g1", BOB, "2026-01-09T10:00:00Z", text="a message from before the start")

    with start_gate(
        accounts={"chat": messages.path},
        kinds={"chat": IMESSAGE},
        extra_env={**setup.env(), **POLL},
    ) as gate:
        # What came while nothing watched is caught up on at the start.
        arrives_classified(gate, setup, "a message from before the start", 1)
        rows = messages.rows()
        messages.receive("g2", BOB, "2026-01-10T11:58:00Z", text="a message that just arrived")
        arrives_classified(gate, setup, "a message that just arrived", 2)
        no_read_was_made(gate)
        assert messages.rows()[: len(rows)] == rows  # nothing of the database was changed
        await one_read_afterwards(gate, 2)
        # The check above could have failed: a read does show in the log.
        assert "/mcp" in gate.log.read_text(errors="replace")


# --- WhatsApp ------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_message_in_the_wacli_store_is_classified_with_no_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("message", GOOD)
    store = WacliStore(tmp_path / "wacli")
    store.receive("m1", "4915550101", "2026-01-09T10:00:00Z", chat=BOB_CHAT, text="an old message")

    with start_gate(
        accounts={"chat": store.path},
        kinds={"chat": WHATSAPP},
        extra_env={**setup.env(), **POLL},
    ) as gate:
        arrives_classified(gate, setup, "an old message", 1)
        store.receive(
            "m2",
            "4915550101",
            "2026-01-10T11:58:00Z",
            chat=BOB_CHAT,
            text="a message synced just now",
        )
        arrives_classified(gate, setup, "a message synced just now", 2)
        no_read_was_made(gate)
        await one_read_afterwards(gate, 2)


# --- Signal --------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_message_signal_cli_delivers_to_the_bridge_is_classified_with_no_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("message", GOOD)
    with running_bridge(tmp_path) as bridge:
        add_bridge_account(tmp_path, bridge.url)
        bridge.receive(signal_message(DAVE, 1, "a message from before the start"))
        until(lambda: bridge.count() == 1, "the first message")
        with start_gate(
            accounts={"chat": bridge.url},
            kinds={"chat": SIGNAL},
            extra_env={**setup.env(), **{"GLOVEBOX_ARRIVAL_POLL_SECONDS": "3600"}},
        ) as gate:
            arrives_classified(gate, setup, "a message from before the start", 1)
            began = time.monotonic()
            bridge.receive(signal_message(DAVE, 2, "a message signal-cli just delivered"))
            arrives_classified(gate, setup, "a message signal-cli just delivered", 2)
            # The poll is an hour: only the bridge's notice can have made the gate look.
            assert time.monotonic() - began < PATIENCE
            no_read_was_made(gate)
            await one_read_afterwards(gate, 2)


# --- mail ----------------------------------------------------------------------------------------


def a_mail(uid: int, body: str) -> Mail:
    return mail(uid, "Bob <bob@example.test>", "2026-01-09T10:00:00Z", subject="Hello", body=body)


@pytest.mark.anyio
async def test_mail_that_arrives_where_the_server_has_no_idle_is_found_by_the_poll(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD)
    with imap_serving([a_mail(1, "the first body")]) as standin:
        added = add_account(tmp_path, "imap", standin.url)
        assert added.returncode == 0, added.stderr
        with start_gate(
            accounts={ACCOUNT: standin.url},
            kinds={ACCOUNT: "imap"},
            extra_env={**setup.env(), **POLL},
        ) as gate:
            until(lambda: classified(gate.db) == 1, "the first mail to be classified")
            standin.deliver(a_mail(2, "the second body"))
            until(lambda: classified(gate.db) == 2, "the second mail to be classified")
            no_read_was_made(gate)
            await one_read_afterwards(gate, 2)
        assert "IDLE" not in standin.commands


@pytest.mark.anyio
async def test_mail_that_arrives_where_the_server_has_idle_is_found_at_once(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD)
    with imap_serving([a_mail(1, "the first body")]) as standin:
        standin.idle = True
        added = add_account(tmp_path, "imap", standin.url)
        assert added.returncode == 0, added.stderr
        with start_gate(
            accounts={ACCOUNT: standin.url},
            kinds={ACCOUNT: "imap"},
            # The poll is an hour: only IDLE can have told the gate.
            extra_env={**setup.env(), **{"GLOVEBOX_ARRIVAL_POLL_SECONDS": "3600"}},
        ) as gate:
            until(lambda: classified(gate.db) == 1, "the first mail to be classified")
            until(lambda: standin.commands.count("IDLE") >= 1, "the gate to be idling")
            standin.deliver(a_mail(2, "the second body"))
            until(lambda: classified(gate.db) == 2, "the second mail to be classified")
            no_read_was_made(gate)
            await one_read_afterwards(gate, 2)
    assert_only_reads(standin)


def assert_only_reads(standin: ImapStandIn) -> None:
    """ADR 0003: whatever the gate sent while it waited, it was a command a reader may send."""
    assert set(standin.commands) <= READ_COMMANDS, standin.commands


# --- reads stay non-blocking ----------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_read_during_the_classification_an_arrival_started_answers_at_once(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("slow", GOOD, delay=4.0)
    messages = MessagesDb(tmp_path / "chat.db")
    messages.receive("g0", BOB, "2026-01-09T10:00:00Z", text="a quiet start")

    with start_gate(
        accounts={"chat": messages.path},
        kinds={"chat": IMESSAGE},
        extra_env={**setup.env(), **POLL},
    ) as gate:
        until(lambda: stored(gate.db) == 1, "the first message to be stored")
        messages.receive("g1", BOB, "2026-01-10T11:58:00Z", text="a slow message")
        until(lambda: digest("a slow message") in asked(setup), "the classifier to have started")
        async with agent_client(gate) as client:
            began = anyio.current_time()
            counted = await call(client, COUNT_TOOL, classification_status="pending")
            elapsed = anyio.current_time() - began

    # The model is busy for four seconds with the item; the read does not wait for it.
    assert elapsed < 3.0
    assert int(counted["count"]) >= 1
