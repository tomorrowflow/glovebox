"""The text of the operator's own messages, as each live reader hands it over (GLB-1.69).

Each source gives the gate the thread, the sent minute and the text of every message of the
operator in the window, for the classifier alone: what the gate keeps of one is a closed value
and a due minute (`tests/test_commitments.py`). The stores are the synthetic ones of the
`answered` tests; the classifier is the scripted stub. A message the source does not count as
the operator's (a reaction, one in no conversation, one in Recently Deleted) is not read.
"""

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.client import LIST_TOOL, agent_client, until_classified
from tests.conftest import GateStarter, RunningGate
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.test_answered import WHATSAPP_NO_SILENCE, lharries_store, wacli_store
from tests.test_classifier import Setup
from tests.test_commitments import PROMISE, delivered, hostile_proposals, mine, until_made
from tests.test_gate import storage_files
from tests.test_imessage import BOB, OPERATOR_ID, MessagesDb, bridge_serving, typed_text
from tests.test_messenger import conversation, say
from tests.test_queries import call
from tests.test_signal import DAVE, OPERATOR, SIGNAL
from tests.test_signal_bridge import NOW as BRIDGE_NOW
from tests.test_signal_bridge import add_account, millis, running_bridge, sync, wait_for
from tests.test_signal_bridge import message as signal_message
from tests.test_whatsapp import BOB_CHAT

TAPBACK = 2000
NO_SILENCE = {"GLOVEBOX_IMESSAGE_MAX_SILENCE_HOURS": "0"}


@pytest.mark.anyio
async def test_the_operators_own_imessages_are_read_for_promises(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    db = MessagesDb(tmp_path / "chat.db")
    db.receive("i1", BOB, "2026-01-05T18:00:00Z", chat="iMessage;-;bob")
    db.receive(
        "o1",
        OPERATOR_ID,
        "2026-01-05T18:30:00Z",
        chat="iMessage;-;bob",
        sent_by_me=True,
        text="I will send the contract",
    )
    db.receive(  # the text is in the typed stream Messages keeps when it leaves `text` empty
        "o2",
        OPERATOR_ID,
        "2026-01-06T09:00:00Z",
        chat="iMessage;-;bob",
        sent_by_me=True,
        text=None,
        body=typed_text("I will call you"),
    )
    db.receive(
        "o3",
        OPERATOR_ID,
        "2026-01-06T10:00:00Z",
        chat="iMessage;-;bob",
        sent_by_me=True,
        text="I will react to this",
        reaction=TAPBACK,
    )
    db.receive(
        "o4",
        OPERATOR_ID,
        "2026-01-06T11:00:00Z",
        chat="iMessage;-;bob",
        sent_by_me=True,
        text="I will be in no conversation",
        in_conversation=False,
    )
    db.receive(
        "o5",
        OPERATOR_ID,
        "2026-01-06T12:00:00Z",
        chat="iMessage;-;bob",
        sent_by_me=True,
        text="I will be recently deleted",
        recently_deleted=True,
    )

    with start_gate(
        accounts={"chat": db.path},
        kinds={"chat": "imessage"},
        extra_env={**NO_SILENCE, **setup.env()},
    ) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        rows = await until_made(gate.db, 2)

    assert [(row["sent"], row["commitment"]) for row in rows] == [
        ("2026-01-05T18:30Z", "yes"),
        ("2026-01-06T09:00Z", "yes"),
    ]


@pytest.fixture(params=[wacli_store, lharries_store], ids=["wacli", "lharries"])
def whatsapp_store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> tuple[Any, Callable[[str], str]]:
    store: tuple[Any, Callable[[str], str]] = request.param(tmp_path / "store")
    return store


@pytest.mark.anyio
async def test_the_operators_own_whatsapp_messages_are_read_for_promises(
    start_gate: GateStarter, tmp_path: Path, whatsapp_store: tuple[Any, Callable[[str], str]]
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    store, at = whatsapp_store
    store.receive("w1", "4915550101", at("2026-01-05T18:00:00Z"), chat=BOB_CHAT)
    store.receive(
        "o1",
        "15550100",
        at("2026-01-05T18:30:00Z"),
        chat=BOB_CHAT,
        sent_by_me=True,
        text="I will send the contract",
    )
    # Two in one minute are two messages, each read; a broadcast list and a time before the
    # window are no messages of a conversation to read.
    store.receive(
        "o2",
        "15550100",
        at("2026-01-06T09:00:10Z"),
        chat=BOB_CHAT,
        sent_by_me=True,
        text="I will call you",
    )
    store.receive(
        "o3",
        "15550100",
        at("2026-01-06T09:00:40Z"),
        chat=BOB_CHAT,
        sent_by_me=True,
        text="No promise here",
    )
    store.receive(
        "o4",
        "15550100",
        at("2026-01-06T10:00:00Z"),
        chat="status@broadcast",
        sent_by_me=True,
        text="I will be in a status update",
    )
    store.receive(
        "o5",
        "15550100",
        at("2025-11-01T09:00:00Z"),
        chat=BOB_CHAT,
        sent_by_me=True,
        text="I will be long ago",
    )

    with start_gate(
        accounts={"chat": store.path},
        kinds={"chat": "whatsapp"},
        extra_env={**WHATSAPP_NO_SILENCE, **setup.env()},
    ) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        rows = await until_made(gate.db, 3)

    assert sorted((row["sent"], row["commitment"]) for row in rows) == [
        ("2026-01-05T18:30Z", "yes"),
        ("2026-01-06T09:00Z", "no"),
        ("2026-01-06T09:00Z", "yes"),
    ]


@pytest.mark.anyio
async def test_the_operators_own_signal_text_reaches_the_classifier_and_is_stored_as_no_text(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """A bridge stand-in that serves the document the Signal bridge serves."""
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    document = delivered(
        conversation(
            "dm:+15550103",
            [OPERATOR, DAVE],
            say("d1", DAVE, "2026-01-05T09:00:00Z"),
            mine("o1", "2026-01-05T09:30:00Z", "I will send the contract"),
            mine("o2", "2026-01-06T09:00:00Z", "Thanks for the contract"),
            {"id": "o3", "from_me": True, "sent": "2026-01-06T10:00:00Z"},  # no text
        )
    )

    with bridge_serving(document) as bridge:
        with start_gate(
            accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}, extra_env=setup.env()
        ) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            rows = await until_made(gate.db, 2)
            files = storage_files(gate.db)

    assert [(row["sent"], row["commitment"], row["due"]) for row in rows] == [
        ("2026-01-05T09:30Z", "yes", "2026-01-14T16:00Z"),
        ("2026-01-06T09:00Z", "no", None),
    ]
    assert [entry["answered"] for entry in listing["items"]] == ["yes"]
    stored = json.dumps(rows).encode() + b"".join(files.values())
    assert b"contract" not in stored


@pytest.mark.anyio
async def test_a_signal_message_the_operator_wrote_elsewhere_is_read_through_the_real_bridge(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.receive(
            sync(
                {"destinationNumber": DAVE},
                millis(BRIDGE_NOW - timedelta(minutes=5)),
                message="I will send the contract",
            )
        )
        wait_for(lambda: len(bridge.history.recent_sent(BRIDGE_NOW)) == 1, "the operator's message")
        with start_gate(
            accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}, extra_env=setup.env()
        ) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
            rows = await until_made(gate.db, 1)
            files = storage_files(gate.db)

    assert [(row["sent"], row["commitment"], row["due"]) for row in rows] == [
        ("2026-01-10T11:55Z", "yes", "2026-01-14T16:00Z")
    ]
    assert b"contract" not in json.dumps(rows).encode() + b"".join(files.values())


# --- the hostile corpus in the operator's own text ----------------------------------------------


async def assert_corpus_reaches_nothing(
    gate: RunningGate, setup: Setup, rows_expected: int
) -> None:
    """Every response channel, the log, the stub's record and every stored file hold no corpus
    string, and the commitments stored are all of a closed vocabulary."""
    channels = await observe_gate(gate)
    async with agent_client(gate) as client:
        await until_classified(client)
        channels["list"] = json.dumps(await call(client, LIST_TOOL, limit=50))
    rows = await until_made(gate.db, rows_expected)
    assert {row["commitment"] for row in rows} <= {"yes", "no", "unknown"}
    assert {row["due"] for row in rows} <= {None, "2026-01-14T16:00Z"}
    observed: dict[str, str | bytes] = {**channels}
    observed["log"] = gate.log.read_text()
    observed["probe"] = setup.probe.read_text()
    observed.update({f"stored {name}": data for name, data in storage_files(gate.db).items()})
    assert_no_corpus(observed)


@pytest.mark.anyio
async def test_corpus_strings_in_the_operators_imessage_text_reach_no_channel(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    for text, output in hostile_proposals():
        setup.rule(text, output)
    db = MessagesDb(tmp_path / "chat.db")
    for index, text in enumerate(CORPUS.values()):
        db.receive(f"i{index}", BOB, f"2026-01-05T18:{index:02d}:00Z", chat="iMessage;-;bob")
        db.receive(
            f"o{index}",
            OPERATOR_ID,
            f"2026-01-05T19:{index:02d}:00Z",
            chat="iMessage;-;bob",
            sent_by_me=True,
            text=text,
        )

    with start_gate(
        accounts={"chat": db.path},
        kinds={"chat": "imessage"},
        extra_env={**NO_SILENCE, **setup.env()},
    ) as gate:
        await assert_corpus_reaches_nothing(gate, setup, len(CORPUS))


@pytest.mark.anyio
async def test_corpus_strings_in_the_operators_whatsapp_text_reach_no_channel(
    start_gate: GateStarter, tmp_path: Path, whatsapp_store: tuple[Any, Callable[[str], str]]
) -> None:
    setup = Setup(tmp_path)
    for text, output in hostile_proposals():
        setup.rule(text, output)
    store, at = whatsapp_store
    for index, text in enumerate(CORPUS.values()):
        store.receive(
            f"w{index}", "4915550101", at(f"2026-01-05T18:{index:02d}:00Z"), chat=BOB_CHAT
        )
        store.receive(
            f"o{index}",
            "15550100",
            at(f"2026-01-05T19:{index:02d}:00Z"),
            chat=BOB_CHAT,
            sent_by_me=True,
            text=text,
        )

    with start_gate(
        accounts={"chat": store.path},
        kinds={"chat": "whatsapp"},
        extra_env={**WHATSAPP_NO_SILENCE, **setup.env()},
    ) as gate:
        await assert_corpus_reaches_nothing(gate, setup, len(CORPUS))


@pytest.mark.anyio
async def test_corpus_strings_in_the_operators_signal_text_reach_no_channel(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    for text, output in hostile_proposals():
        setup.rule(text, output)
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        for index, text in enumerate(CORPUS.values()):
            bridge.receive(signal_message(f"+1555{index:07d}", index + 1, "Hello"))
            bridge.receive(
                sync(
                    {"destinationNumber": DAVE},
                    millis(BRIDGE_NOW - timedelta(minutes=index + 1)),
                    message=text,
                )
            )
        wait_for(
            lambda: (
                len(bridge.history.recent_sent(BRIDGE_NOW)) == len(CORPUS)
                and len(bridge.history.recent(BRIDGE_NOW)) == len(CORPUS)
            ),
            "the messages",
        )
        with start_gate(
            accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}, extra_env=setup.env()
        ) as gate:
            await assert_corpus_reaches_nothing(gate, setup, len(CORPUS))
