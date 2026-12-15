"""`glovebox classification stats`: where the `unknown` values come from (GLB-1.64).

The operator runs it on the gate host. These tests run a gate on the scripted stub classifier
over two fictional accounts, so that every classification status and every cause of an unknown
field occurs, and read the command's output as the operator does. The command prints counts
and the operator's own account names, nothing else.
"""

import re
import sqlite3
from contextlib import AbstractContextManager, closing
from pathlib import Path

import anyio
import pytest

from tests.client import agent_client
from tests.conftest import GateStarter, RunningGate, operator
from tests.test_classifier import APPOINTMENT, GOOD, INVOICE, PRICELESS, Setup, mailbox, message
from tests.test_gate import write_fixture
from tests.test_messenger import OPERATOR, conversation, messenger, say

STATUSES = ("classified", "partial", "invalid", "unavailable", "pending")
CAUSES = ("pending", "failed", "chat_unknown", "validation_failure", "unrecorded")
FIELDS = (
    "topic",
    "reply_needed",
    "action_requested",
    "deadline",
    "item_kind",
    "urgency",
    "amount",
    "currency",
    "proposed_times",
)
ACCOUNT_LABEL = "Work mail"
SYNCED = "2026-01-10T12:00Z"  # the pinned `NOW` of `tests/conftest.py`, to the minute


def tables(output: str) -> dict[str, list[dict[str, str]]]:
    """The command's two tables, `statuses` and `causes` (the one with a `field` column), as
    rows keyed by their header line."""
    result = {}
    for block in output.strip().split("\n\n"):
        header, *rows = [line.split("\t") for line in block.splitlines()]
        result["causes" if "field" in header else "statuses"] = [
            dict(zip(header, row, strict=True)) for row in rows
        ]
    return result


def counts(row: dict[str, str], columns: tuple[str, ...]) -> tuple[int, ...]:
    return tuple(int(row[column]) for column in columns)


def fixture_gate(start_gate: GateStarter, tmp_path: Path) -> AbstractContextManager[RunningGate]:
    """A gate with a mail account holding one item for each status (the pending one is the
    oldest, which the worker reaches last, and is held up for good), a messenger account with
    one classified item, and an account that nobody has read."""
    setup = Setup(tmp_path)
    appointment = {**APPOINTMENT, "urgency": "bogus", "proposed_times": ["nonsense"]}
    setup.rule("marker-slow", GOOD, delay=600)
    setup.rule("marker-failed", unavailable=True)
    setup.rule("marker-prose", "I think this one is urgent")
    setup.rule("marker-partial", appointment)
    setup.rule("marker-ok", {**GOOD, "urgency": "unknown", "deadline": "unknown"})
    setup.rule("Text s1", {**INVOICE, **PRICELESS, "reply_needed": "unknown"})
    work = write_fixture(
        tmp_path / "work.json",
        mailbox(
            message("slow", "marker-slow", 1),
            message("failed", "marker-failed", 2),
            message("prose", "marker-prose", 3),
            message("partial", "marker-partial", 4),
            message("ok", "marker-ok", 5),
        ),
    )
    chat = write_fixture(
        tmp_path / "chat.json",
        messenger(
            conversation(
                "dm", [OPERATOR, "+15550103"], say("s1", "+15550103", "2026-01-05T18:00:00Z")
            )
        ),
    )
    return start_gate(
        accounts={"work": work, "chat": chat, "idle": tmp_path / "idle.json"},
        kinds={"chat": "fixture_messenger"},
        tokens={"default": ["work", "chat"]},
        extra_env=setup.env(),
    )


async def until_one_is_pending(gate: RunningGate) -> str:
    """Read once, so that the gate stores the items, then wait until the worker has been
    through all but the held-up one, and return the command's output."""
    async with agent_client(gate) as client:
        await client.call_tool("list_items", {})
    for _ in range(400):
        stats = operator(gate.db, "classification", "stats")
        assert stats.returncode == 0, stats.stderr
        statuses = tables(stats.stdout)["statuses"]
        if sum(int(row["pending"]) for row in statuses) == 1 and any(
            int(row["classified"]) for row in statuses
        ):
            return stats.stdout
        await anyio.sleep(0.05)
    raise AssertionError(f"the classifier did not get through the items:\n{stats.stdout}")


@pytest.mark.anyio
async def test_it_counts_every_status_per_account_and_every_cause_per_field(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with fixture_gate(start_gate, tmp_path) as gate:
        output = await until_one_is_pending(gate)

    shown = tables(output)
    statuses = {(row["account"], row["source"]): row for row in shown["statuses"]}
    assert {key: counts(row, STATUSES) for key, row in statuses.items()} == {
        ("chat", "fixture_messenger"): (1, 0, 0, 0, 0),
        ("idle", "fixture_mail"): (0, 0, 0, 0, 0),
        ("work", "fixture_mail"): (1, 1, 1, 1, 1),
    }
    assert {key: row["last_sync"] for key, row in statuses.items()} == {
        ("chat", "fixture_messenger"): SYNCED,
        ("idle", "fixture_mail"): "never",
        ("work", "fixture_mail"): SYNCED,
    }
    causes = {(row["account"], row["field"]): counts(row, CAUSES) for row in shown["causes"]}
    assert {account for account, _ in causes} == {"chat", "idle", "work"}
    assert {field for _, field in causes} == set(FIELDS)
    # pending, failed, chat_unknown, validation_failure, unrecorded
    assert {field: causes["work", field] for field in FIELDS} == {
        "topic": (1, 1, 0, 1, 0),
        "reply_needed": (1, 1, 0, 1, 0),
        "action_requested": (1, 1, 0, 1, 0),
        "deadline": (1, 1, 1, 1, 0),
        "item_kind": (1, 1, 0, 1, 0),
        "urgency": (1, 1, 1, 2, 0),
        "amount": (0, 0, 0, 0, 0),
        "currency": (0, 0, 0, 0, 0),
        "proposed_times": (0, 0, 0, 1, 0),
    }
    assert {field: causes["chat", field] for field in FIELDS} == {
        **dict.fromkeys(FIELDS, (0, 0, 0, 0, 0)),
        "reply_needed": (0, 0, 1, 0, 0),
        "amount": (0, 0, 1, 0, 0),
        "currency": (0, 0, 1, 0, 0),
    }
    assert {causes["idle", field] for field in FIELDS} == {(0, 0, 0, 0, 0)}


@pytest.mark.anyio
async def test_it_prints_counts_and_account_names_and_nothing_else(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with fixture_gate(start_gate, tmp_path) as gate:
        handles = [
            line.split("\t")[1] for line in operator(gate.db, "account", "list").stdout.splitlines()
        ]
        labeled = operator(gate.db, "account", "label", "work", ACCOUNT_LABEL)
        assert labeled.returncode == 0, labeled.stderr
        output = await until_one_is_pending(gate)
        stats = operator(gate.db, "classification", "stats")

    assert stats.stderr == ""
    for table in tables(output).values():
        for row in table:
            assert re.fullmatch(
                r"[0-9]+", "".join(v for k, v in row.items() if k in {*STATUSES, *CAUSES})
            )
    words = set(re.findall(r"[A-Za-z0-9_@.+:-]+", output))
    names = {
        "account",
        "source",
        "last_sync",
        "never",
        "field",
        SYNCED,
        "work",
        "chat",
        "idle",
        "fixture_mail",
        "fixture_messenger",
    }
    assert words <= names | set(STATUSES) | set(CAUSES) | set(FIELDS) | set(
        re.findall(r"[0-9]+", output)
    )
    assert set(re.findall(r"2026-[0-9T:Z-]+", output)) == {SYNCED}
    for forbidden in (*handles, ACCOUNT_LABEL, "bob@example.test", "+15550103", "marker"):
        assert forbidden not in output


@pytest.mark.anyio
async def test_a_classification_stored_before_causes_were_recorded_is_counted_as_unrecorded(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with fixture_gate(start_gate, tmp_path) as gate:
        await until_one_is_pending(gate)
    # Below the seam on purpose: the database as the version before the cause was recorded left
    # it, with no column for it at all.
    with closing(sqlite3.connect(gate.db)) as database, database:
        database.execute("alter table items drop column invalid_fields")
    stats = operator(gate.db, "classification", "stats")

    assert stats.returncode == 0, stats.stderr
    causes = {
        (row["account"], row["field"]): counts(row, CAUSES)
        for row in tables(stats.stdout)["causes"]
    }
    # The partial and the invalid item cannot say why their fields are unknown; the classified
    # one never has a validation failure, so its unknown fields are the model's own answers.
    assert causes["work", "urgency"] == (1, 1, 1, 0, 2)
    assert causes["work", "proposed_times"] == (0, 0, 0, 0, 1)
    assert causes["work", "topic"] == (1, 1, 0, 0, 1)
