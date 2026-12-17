"""Acceptance tests of `by_me` commitments (ADR 0001, 0002 and its addendum, 0006, GLB-1.69).

The text of the operator's own messages reaches the classifier and goes no further: what rests
is a closed value (`yes`, `no`, `unknown`) and a due minute. `list_commitments` serves only the
open ones (`tests/test_list_commitments.py`), so the tests that look at everything that was made
read the database file and say so; what must never cross the gate is checked through every tool
and every stored file. The classifier is the scripted stub, which records what it is asked and
can be made as slow as a model.
"""

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import anyio
import pytest

from glovebox.access import Access
from tests.client import LIST_TOOL, agent_client, until_classified
from tests.conftest import GateStarter, RunningGate, operator
from tests.hostile import CORPUS, assert_no_corpus, hostile_messenger_fixture, observe_gate
from tests.test_classifier import Setup, digest
from tests.test_gate import storage_files, write_fixture
from tests.test_messenger import OPERATOR, conversation, messenger, publish, say
from tests.test_queries import call

DAVE = "+15550103"
MESSENGER = "fixture_messenger"
PROMISE = {"commitment": "yes", "due": "2026-01-14T17:00:00+01:00"}


def mine(label: str, sent: str, text: str) -> dict[str, object]:
    """One message of the operator, with its text, as a source that delivers them says it."""
    return {"id": label, "from_me": True, "sent": sent, "text": text}


def delivered(*conversations: dict[str, object]) -> dict[str, object]:
    """A messenger document that says it delivers the operator's own messages."""
    return {**messenger(*conversations), "outgoing_included": True}


def stored(db: Path) -> list[dict[str, Any]]:
    """Every stored commitment, oldest first. What is kept of a message of the operator."""
    with closing(sqlite3.connect(db)) as database:
        database.row_factory = sqlite3.Row
        try:
            rows = database.execute("select * from commitments order by sent").fetchall()
        except sqlite3.OperationalError:
            return []
    return [dict(row) for row in rows]


async def until_made(db: Path, count: int, timeout: float = 20) -> list[dict[str, Any]]:
    """Wait until `count` commitments are stored and none waits for the classifier."""
    deadline = anyio.current_time() + timeout
    while True:
        rows = stored(db)
        if len(rows) == count and all(row["status"] != "pending" for row in rows):
            return rows
        assert anyio.current_time() < deadline, f"commitments never reached {count}: {rows}"
        await anyio.sleep(0.05)


@pytest.mark.anyio
async def test_a_promise_in_an_outgoing_message_is_stored_as_a_commitment_with_its_due_minute(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will send", PROMISE)
    document = delivered(
        conversation(
            "dm-dave",
            [OPERATOR, DAVE],
            say("d1", DAVE, "2026-01-05T09:00:00Z"),
            mine("r1", "2026-01-05T09:30:00Z", "I will send the contract on Wednesday"),
        )
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
        rows = await until_made(gate.db, 1)

    (item,) = listing["items"]
    assert [
        (row["thread_handle"], row["sent"], row["commitment"], row["due"], row["status"])
        for row in rows
    ] == [(item["thread_handle"], "2026-01-05T09:30Z", "yes", "2026-01-14T16:00Z", "classified")]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("I will answer in prose, not JSON", ("unknown", None, "invalid")),
        ('["yes"]', ("unknown", None, "invalid")),
        ({"commitment": "maybe", "due": "2026-01-14T16:00:00+00:00"}, ("unknown", None, "invalid")),
        ({"commitment": True, "due": "2026-01-14T16:00:00+00:00"}, ("unknown", None, "invalid")),
        ({"commitment": "yes", "due": "tomorrow"}, ("yes", None, "partial")),
        ({"commitment": "yes", "due": "2026-01-14T16:00:00"}, ("yes", None, "partial")),
        ({"commitment": "yes", "due": "2027-06-01T10:00:00+00:00"}, ("yes", None, "partial")),
        ({"commitment": "yes", "due": 20260114}, ("yes", None, "partial")),
        ({"commitment": "yes"}, ("yes", None, "partial")),
        ({"commitment": "yes", "due": "unknown"}, ("yes", None, "classified")),
        ({"commitment": "no", "due": "2026-01-14T16:00:00+00:00"}, ("no", None, "classified")),
        ({"commitment": "unknown"}, ("unknown", None, "classified")),
        (
            {"commitment": "yes", "due": "2026-01-14T16:00:07+00:00", "why": "x"},
            ("yes", "2026-01-14T16:00Z", "classified"),
        ),
        ("x" * 3000, ("unknown", None, "invalid")),
    ],
    ids=[
        "prose",
        "a list",
        "a value outside the vocabulary",
        "a boolean",
        "a due that is no time",
        "a due with no offset",
        "a due beyond the range",
        "a due that is a number",
        "a yes with no due",
        "a due of unknown",
        "a no with a due, which is not read",
        "unknown",
        "an extra key, which is not read",
        "an oversized reply",
    ],
)
async def test_a_malformed_proposal_for_an_outgoing_message_leaves_its_values_unknown(
    start_gate: GateStarter,
    tmp_path: Path,
    output: object,
    expected: tuple[str, str | None, str],
) -> None:
    setup = Setup(tmp_path)
    setup.rule("PROMISE-MARKER", output)
    document = delivered(
        conversation(
            "dm-dave",
            [OPERATOR, DAVE],
            mine("r1", "2026-01-05T09:30:00Z", "PROMISE-MARKER I will do it"),
        )
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        (row,) = await until_made(gate.db, 1)

    assert (row["commitment"], row["due"], row["status"]) == expected


# --- order and pace -------------------------------------------------------------------------


SLOW = 1.0  # seconds one message takes, as a model would


def asked(setup: Setup) -> list[tuple[str, str]]:
    """What the stub was asked, in order: `in` or `out` and the digest of the text."""
    return [
        ("out" if call_.get("outgoing") else "in", call_["text_sha256"]) for call_ in setup.calls()
    ]


def spoken(label: str) -> str:
    return f"Text {label}"


def promising(label: str) -> str:
    return f"I will do {label}"


async def until_asked(setup: Setup, count: int, timeout: float = 20) -> None:
    deadline = anyio.current_time() + timeout
    while len(setup.calls()) < count:
        assert anyio.current_time() < deadline, f"the stub was asked {len(setup.calls())} times"
        await anyio.sleep(0.02)


@pytest.mark.anyio
async def test_incoming_items_are_classified_before_any_outgoing_message(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    document = delivered(
        conversation(
            "dm-dave",
            [OPERATOR, DAVE],
            mine("o1", "2026-01-05T09:00:00Z", promising("one")),
            say("d1", DAVE, "2026-01-05T09:30:00Z"),
            mine("o2", "2026-01-06T09:00:00Z", promising("two")),
            say("d2", DAVE, "2026-01-06T09:30:00Z"),
        )
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        await until_made(gate.db, 2)

    # Every item first, newest first, then the messages of the operator, newest first, though
    # the messages are older than the items.
    assert asked(setup) == [
        ("in", digest(spoken("d2"))),
        ("in", digest(spoken("d1"))),
        ("out", digest(promising("two"))),
        ("out", digest(promising("one"))),
    ]


@pytest.mark.anyio
async def test_an_item_that_arrives_during_the_backlog_is_classified_before_the_next_message(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will do", PROMISE, delay=SLOW)
    own = [
        mine(f"o{n}", f"2026-01-0{n}T09:00:00Z", promising(f"task {n}")) for n in (1, 2, 3)
    ]  # three messages, the newest first to be read
    document = delivered(conversation("dm-dave", [OPERATOR, DAVE], *own))
    source = tmp_path / "messenger.json"
    source.write_text(json.dumps(document))

    with start_gate(
        accounts={"chat": source}, kinds={"chat": MESSENGER}, extra_env=setup.env()
    ) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await until_asked(setup, 1)  # the first message is with the model
            arrived = conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                *own,
                say("d1", DAVE, "2026-01-07T09:00:00Z"),
            )
            source.write_text(json.dumps(delivered(arrived)))
            await call(client, LIST_TOOL)  # a read, which stores the new item and wakes the worker
        await until_made(gate.db, 3)

    assert asked(setup) == [
        ("out", digest(promising("task 3"))),
        ("in", digest(spoken("d1"))),
        ("out", digest(promising("task 2"))),
        ("out", digest(promising("task 1"))),
    ]


@pytest.mark.anyio
async def test_reads_answer_at_once_while_the_backlog_of_messages_is_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will do", PROMISE, delay=SLOW)
    document = delivered(
        conversation(
            "dm-dave",
            [OPERATOR, DAVE],
            say("d1", DAVE, "2026-01-05T09:30:00Z"),
            *[mine(f"o{n}", f"2026-01-0{n}T09:00:00Z", promising(f"task {n}")) for n in (1, 2, 3)],
        )
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await until_asked(setup, 2)  # the item, then the first message, which takes SLOW
            started = time.monotonic()
            reads = [await call(client, LIST_TOOL) for _ in range(5)]
            elapsed = time.monotonic() - started
        waiting = [row["status"] for row in stored(gate.db)]
        await until_made(gate.db, 3)

    # Five reads in less time than one message takes, none of them showing a commitment,
    # while the others were still waiting.
    assert elapsed < SLOW
    assert [len(read["items"]) for read in reads] == [1] * 5
    assert waiting.count("pending") >= 2


@pytest.mark.anyio
async def test_the_window_is_read_once_and_a_restart_asks_about_no_message_twice(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    own = [mine(f"o{n}", f"2026-01-0{n}T09:00:00Z", promising(f"task {n}")) for n in (3, 4, 5)]
    too_old = mine("old", "2025-12-05T09:00:00Z", promising("an old one"))  # 36 days before
    source = tmp_path / "messenger.json"
    source.write_text(json.dumps(delivered(conversation("dm", [OPERATOR, DAVE], *own, too_old))))
    gate_options: dict[str, Any] = {
        "accounts": {"chat": source},
        "kinds": {"chat": MESSENGER},
        "extra_env": setup.env(),
    }

    with start_gate(**gate_options) as gate:
        async with agent_client(gate) as client:
            for _ in range(3):  # reads after the first ask about nothing more
                await call(client, LIST_TOOL)
                await anyio.sleep(0.1)
        await until_made(gate.db, 3)
    # The service restarts and the operator has since written one more, older than the rest:
    # it is the only one that is read.
    source.write_text(
        json.dumps(
            delivered(
                conversation(
                    "dm",
                    [OPERATOR, DAVE],
                    *own,
                    too_old,
                    mine("o2", "2026-01-02T09:00:00Z", promising("task 2")),
                )
            )
        )
    )
    with start_gate(**gate_options) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        await until_made(gate.db, 4)

    asked_of_me = [digest for kind, digest in asked(setup) if kind == "out"]
    assert sorted(asked_of_me) == sorted(digest(promising(f"task {n}")) for n in (2, 3, 4, 5))


@pytest.mark.anyio
async def test_the_log_counts_the_messages_read_and_the_seconds_for_the_operator_to_record(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will do", PROMISE, delay=0.1)
    own = [mine(f"o{n}", f"2026-01-0{n}T09:00:00Z", promising(f"task {n}")) for n in (3, 4, 5)]
    document = delivered(conversation("dm", [OPERATOR, DAVE], *own))

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        await until_made(gate.db, 3)
        deadline = anyio.current_time() + 20
        while not (
            found := re.search(r"outgoing messages read: 3 in ([0-9.]+) seconds", log(gate))
        ):
            assert anyio.current_time() < deadline, log(gate)
            await anyio.sleep(0.05)

    assert float(found.group(1)) >= 0.3  # three messages at 0.1 seconds each
    assert "task" not in log(gate)  # counts and seconds, never a word of a message


def log(gate: RunningGate) -> str:
    return gate.log.read_text()


@pytest.mark.anyio
async def test_a_message_the_classifier_could_not_answer_is_asked_about_again_later(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will do", unavailable=True)
    document = delivered(
        conversation("dm", [OPERATOR, DAVE], mine("o1", "2026-01-05T09:00:00Z", promising("it")))
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        (row,) = await until_made(gate.db, 1)

    assert (row["commitment"], row["due"], row["status"]) == ("unknown", None, "unavailable")


# --- what is stored ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_text_of_an_outgoing_message_rests_in_no_file_and_no_log(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    words = "I will tell nobody the words that must not rest anywhere"
    setup.rule(words, PROMISE)
    document = delivered(
        conversation(
            "dm-dave",
            [OPERATOR, DAVE],
            say("d1", DAVE, "2026-01-05T09:00:00Z"),
            mine("r1", "2026-01-05T09:30:41Z", words),
        )
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            channels = {"list": json.dumps(await call(client, LIST_TOOL))}
        await until_made(gate.db, 1)
        files = storage_files(gate.db)
        with closing(sqlite3.connect(gate.db)) as database:
            columns = [row[1] for row in database.execute("pragma table_info(commitments)")]

    assert columns == [
        "account_handle",
        "message_digest",
        "thread_handle",
        "sent",
        "commitment",
        "due",
        "status",
        "config_digest",
        "refused",
    ]
    observed = {name: text.encode() for name, text in channels.items()}
    observed.update({"log": gate.log.read_bytes(), **files})
    for name, content in observed.items():
        assert b"words that must not rest" not in content, name


@pytest.mark.anyio
async def test_a_message_with_no_text_makes_no_commitment(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    document = delivered(
        conversation(
            "dm-dave",
            [OPERATOR, DAVE],
            {"id": "photo", "from_me": True, "sent": "2026-01-05T09:30:00Z", "media": [{}]},
            mine("r1", "2026-01-05T09:40:00Z", promising("it")),
        )
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        rows = await until_made(gate.db, 1)

    assert [row["sent"] for row in rows] == ["2026-01-05T09:40Z"]


@pytest.mark.anyio
async def test_commitments_follow_the_messages_they_were_made_of(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    kept = mine("keep", "2026-01-05T09:00:00Z", promising("keep"))
    gone = mine("gone", "2026-01-06T09:00:00Z", promising("gone"))
    source = tmp_path / "messenger.json"
    source.write_text(json.dumps(delivered(conversation("dm", [OPERATOR, DAVE], kept, gone))))

    with start_gate(
        accounts={"chat": source}, kinds={"chat": MESSENGER}, extra_env=setup.env()
    ) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        both = await until_made(gate.db, 2)
        # The operator deletes one message upstream: its commitment goes with it.
        source.write_text(json.dumps(delivered(conversation("dm", [OPERATOR, DAVE], kept))))
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        one = await until_made(gate.db, 1)
        # The source stops saying it delivers the operator's messages: none is left.
        source.write_text(json.dumps(messenger(conversation("dm", [OPERATOR, DAVE], kept))))
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        none = stored(gate.db)

    assert [row["sent"] for row in both] == ["2026-01-05T09:00Z", "2026-01-06T09:00Z"]
    assert [row["sent"] for row in one] == ["2026-01-05T09:00Z"]
    assert none == []
    assert len(asked(setup)) == 2  # the one that stayed was not asked about again


@pytest.mark.anyio
async def test_removing_an_account_or_repointing_it_drops_its_commitments(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    other = tmp_path / "other.json"
    other.write_text(json.dumps(delivered(conversation("dm", [OPERATOR, DAVE]))))
    document = delivered(
        conversation("dm", [OPERATOR, DAVE], mine("o1", "2026-01-05T09:00:00Z", promising("it")))
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        await until_made(gate.db, 1)
        Access(gate.db).set_source("chat", str(other))
        repointed = stored(gate.db)
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        await until_made(gate.db, 0)
        Access(gate.db).set_source("chat", str(tmp_path / "messenger.json"))
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        await until_made(gate.db, 1)
        assert operator(gate.db, "account", "remove", "chat").returncode == 0
        removed = stored(gate.db)

    assert (repointed, removed) == ([], [])


@pytest.mark.anyio
async def test_commitments_expire_with_the_window(start_gate: GateStarter, tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    source = tmp_path / "messenger.json"
    source.write_text(
        json.dumps(
            delivered(
                conversation(
                    "dm", [OPERATOR, DAVE], mine("o1", "2026-01-05T09:00:00Z", promising("it"))
                )
            )
        )
    )

    with start_gate(
        accounts={"chat": source}, kinds={"chat": MESSENGER}, extra_env=setup.env()
    ) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        await until_made(gate.db, 1)
    # Thirty-one days later the gate reads the same source again: what it stored has aged out.
    with start_gate(
        accounts={"chat": source},
        kinds={"chat": MESSENGER},
        extra_env=setup.env(),
        now="2026-02-10T09:45:00Z",
    ) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        later = stored(gate.db)

    assert later == []


# --- the hostile corpus -----------------------------------------------------------------------


def hostile_proposals() -> list[tuple[str, object]]:
    """For each corpus string, the raw output a steered classifier might return for a message of
    the operator whose text holds it: prose, JSON with the string in both values, in the due
    beside a yes, and valid values beside extra keys that carry it."""
    proposals: list[tuple[str, object]] = []
    for index, text in enumerate(CORPUS.values()):
        shape = index % 5
        if shape == 0:
            output: object = text
        elif shape == 1:
            output = {"commitment": text, "due": text}
        elif shape == 2:
            output = {"commitment": "yes", "due": text, "explanation": text}
        elif shape == 3:
            output = {**PROMISE, "summary": text, "commitment_text": text}
        else:
            output = [text, {"commitment": text}]
        proposals.append((text, output))
    return proposals


@pytest.mark.anyio
async def test_corpus_strings_in_outgoing_text_and_in_classifier_output_reach_no_channel(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    for text, output in hostile_proposals():
        setup.rule(text, output)
    source = write_fixture(tmp_path / "hostile.json", hostile_messenger_fixture())

    with start_gate(
        accounts={"chat": source}, kinds={"chat": MESSENGER}, extra_env=setup.env()
    ) as gate:
        channels = await observe_gate(gate)
        async with agent_client(gate) as client:
            await until_classified(client)
            items = await call(client, LIST_TOOL, limit=50)
            channels["list"] = json.dumps(items)
        rows = await until_made(gate.db, len(CORPUS))

    assert len(rows) == len(CORPUS)  # a message of the operator for each string, none an item
    assert {row["commitment"] for row in rows} <= {"yes", "no", "unknown"}
    assert {row["status"] for row in rows} <= {"classified", "partial", "invalid"}
    assert {row["due"] for row in rows} <= {None, "2026-01-14T16:00Z"}
    assert all(re.fullmatch(r"[a-z2-7]{24}", row["thread_handle"]) for row in rows)
    observed: dict[str, str | bytes] = {**channels}
    observed["log"] = gate.log.read_text()
    observed["probe"] = setup.probe.read_text()
    observed.update({f"stored {name}": data for name, data in storage_files(gate.db).items()})
    assert_no_corpus(observed)
    assert len([entry for entry in setup.calls() if entry.get("outgoing")]) == len(CORPUS)
