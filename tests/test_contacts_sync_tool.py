"""The tool `get_contacts_sync` (GLB-4.02, `docs/prd/contacts-sync.md`, "Notices, and what the
operator can see"): the state of the Contacts sync as counts and fixed words, through real MCP
calls to a running gate.

The sync runs in this process over a `FakeBook` against the gate's own database, as the operator's
command does on the gate host, and the tool is read as an agent reads it (ADR 0006). Nothing here
touches Contacts.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from glovebox.access import CONTACTS_SYNC_OPERATION, OPERATIONS, Access
from glovebox.output import ContactsSyncOutput
from glovebox.sync_record import STATES, SyncRun
from glovebox.tool import SPECS
from tests.client import ALL_TOOLS, CONTACTS_SYNC_TOOL, COUNT_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate, operator
from tests.fake_book import FakeBook
from tests.hostile import (
    CORPUS,
    assert_no_corpus,
    hostile_calls,
    hostile_mail_fixture,
    observe_gate,
)
from tests.reconcile_world import World
from tests.schema import closed_schema_problems
from tests.sync_world import Scene, cast, numbered
from tests.test_contacts_sync import hostile_book
from tests.test_gate import write_fixture

# The gate's clock in the tests is `tests.conftest.NOW`.
GATE_NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
MAIL: dict[str, object] = {"account": "alice@example.test", "messages": []}
# What a gate that no run has written to says, and the same payload as a refusal carries it.
NO_RUN = {
    "error": "none",
    "state": "never",
    "last_complete_run": None,
    "held_since": None,
    "held_removals": "0",
    "held_renames": "0",
    "waiting_candidates": "0",
}
FIXED_ERROR = {**NO_RUN, "error": "invalid_arguments"}


def scene_for(gate: RunningGate, tmp_path: Path) -> Scene:
    """The sync's scene over the gate's own database."""
    scene = Scene(World(gate.db, Access(gate.db)), tmp_path / "sidecar.json")
    scene.write_config()
    return scene


def ago(minutes: float) -> datetime:
    return GATE_NOW - timedelta(minutes=minutes)


async def sync_state(gate: RunningGate, token: str | None = None) -> dict[str, Any]:
    async with agent_client(gate, token=token) as client:
        result = await client.call_tool(CONTACTS_SYNC_TOOL, {})
    served: dict[str, Any] | None = result.structured_content
    assert served is not None
    return served


def held_batch(scene: Scene, count: int = 6) -> FakeBook:
    scene.labeled_from_contacts(count)
    return FakeBook(*cast())


@pytest.fixture
def mail(tmp_path: Path) -> Path:
    return write_fixture(tmp_path / "mail.json", MAIL)


@pytest.mark.anyio
async def test_before_any_run_the_state_is_never(start_gate: GateStarter, mail: Path) -> None:
    with start_gate(mail_fixture=mail) as gate:
        state = await sync_state(gate)

    assert state == NO_RUN


@pytest.mark.anyio
async def test_the_tool_serves_the_record_of_the_last_run_as_counts(
    start_gate: GateStarter, mail: Path, tmp_path: Path
) -> None:
    with start_gate(mail_fixture=mail) as gate:
        scene = scene_for(gate, tmp_path)
        book = held_batch(scene)
        scene.sync(book, now=ago(40))
        scene.sync(book, now=ago(30))
        held = await sync_state(gate)
        scene.world.access.remove_contact_label(numbered(6)[0])
        scene.world.access.remove_contact_label(numbered(6)[1])
        scene.sync(book, now=ago(20))  # 4 are due now, and within the threshold
        after = await sync_state(gate)

    assert held == {
        "error": "none",
        "state": "held",
        "last_complete_run": "2026-01-10T11:30Z",
        "held_since": "2026-01-10T11:30Z",
        "held_removals": "6",
        "held_renames": "0",
        "waiting_candidates": "0",
    }
    assert after["state"] == "ok" and after["held_removals"] == "0"
    assert after["held_since"] is None and after["last_complete_run"] == "2026-01-10T11:40Z"


@pytest.mark.anyio
async def test_stopped_is_derived_from_the_clock_of_the_gate(
    start_gate: GateStarter, mail: Path, tmp_path: Path
) -> None:
    with start_gate(mail_fixture=mail) as gate:
        scene = scene_for(gate, tmp_path)
        scene.sync(FakeBook(*cast()), now=ago(46), scheduled=True)
        late = await sync_state(gate)
    with start_gate(mail_fixture=mail, now="2026-01-10T11:15Z") as earlier:
        on_time = await sync_state(earlier)  # the same record, 15 minutes after the run

    assert late["state"] == "stopped" and on_time["state"] == "ok"
    assert on_time["last_complete_run"] == "2026-01-10T11:14Z"


@pytest.mark.anyio
async def test_a_run_by_hand_never_makes_the_tool_say_stopped(
    start_gate: GateStarter, mail: Path, tmp_path: Path
) -> None:
    with start_gate(mail_fixture=mail) as gate:
        scene = scene_for(gate, tmp_path)
        scene.sync(FakeBook(*cast()), now=ago(60 * 30))

        state = await sync_state(gate)

    assert state["state"] == "ok"


@pytest.mark.anyio
@pytest.mark.parametrize("state", [state for state in STATES if state != "stopped"])
async def test_every_state_a_run_writes_is_served(
    start_gate: GateStarter, mail: Path, tmp_path: Path, state: str
) -> None:
    with start_gate(mail_fixture=mail) as gate:
        if state != "never":
            Access(gate.db).record_failed_sync(SyncRun(ago(5), False, state))
        served = await sync_state(gate)

    assert served["state"] == state


def test_the_states_of_the_record_are_the_states_of_the_tool() -> None:
    declared = ContactsSyncOutput.model_json_schema()["properties"]["state"]["enum"]

    assert declared == list(STATES)


@pytest.mark.anyio
async def test_a_token_without_the_operation_is_refused_as_an_unknown_tool(
    start_gate: GateStarter, mail: Path
) -> None:
    with start_gate(mail_fixture=mail) as gate:
        limited = operator(
            gate.db,
            "token",
            "issue",
            "--account",
            "fixture",
            "--operation",
            "count_items",
            "--label",
            "counter",
        ).stdout.strip()
        only = operator(
            gate.db,
            "token",
            "issue",
            "--account",
            "fixture",
            "--operation",
            CONTACTS_SYNC_OPERATION,
            "--label",
            "notifier",
        ).stdout.strip()
        async with agent_client(gate, token=limited) as client:
            listed = [tool.name for tool in (await client.list_tools()).tools]
            refused = await client.call_tool(CONTACTS_SYNC_TOOL, {})
            nonexistent = await client.call_tool("no_such_tool", {})
        async with agent_client(gate, token=only) as client:
            notifier = [tool.name for tool in (await client.list_tools()).tools]
            denied = await client.call_tool(COUNT_TOOL, {})
            served = await client.call_tool(CONTACTS_SYNC_TOOL, {})

    assert listed == [COUNT_TOOL] and notifier == [CONTACTS_SYNC_TOOL]
    assert refused.is_error is True and refused.structured_content == {"error": "unknown_tool"}
    assert refused.model_dump_json() == nonexistent.model_dump_json()
    assert denied.structured_content == {"error": "unknown_tool"} and denied.is_error
    assert served.structured_content == NO_RUN


@pytest.mark.anyio
async def test_a_token_issued_with_no_operation_named_gets_the_tool(
    start_gate: GateStarter, mail: Path
) -> None:
    with start_gate(mail_fixture=mail) as gate:
        async with agent_client(gate) as client:
            listed = [tool.name for tool in (await client.list_tools()).tools]
        record = operator(gate.db, "token", "list").stdout

    assert listed == ALL_TOOLS and CONTACTS_SYNC_TOOL in listed
    assert OPERATIONS[-1] == CONTACTS_SYNC_OPERATION and CONTACTS_SYNC_OPERATION in record


@pytest.mark.anyio
async def test_an_argument_is_refused_with_the_fixed_error_and_echoed_nowhere(
    start_gate: GateStarter, mail: Path
) -> None:
    with start_gate(mail_fixture=mail) as gate:
        async with agent_client(gate) as client:
            results = [
                await client.call_tool(CONTACTS_SYNC_TOOL, {"state": text})
                for text in CORPUS.values()
            ]

    for result in results:
        assert result.is_error is True and result.structured_content == FIXED_ERROR
    assert_no_corpus({str(index): r.model_dump_json() for index, r in enumerate(results)})


def test_the_tool_is_read_only_closed_and_takes_nothing() -> None:
    definition = SPECS[CONTACTS_SYNC_TOOL].definition

    assert definition.annotations is not None and definition.annotations.read_only_hint is True
    assert closed_schema_problems(definition.output_schema or {}) == []
    assert closed_schema_problems(definition.input_schema) == []
    assert definition.input_schema.get("properties", {}) == {}
    assert len(definition.description or "") <= 1200


def test_the_hostile_calls_cover_the_new_tool() -> None:
    covered = {tool for tool, _ in hostile_calls().values()}

    assert CONTACTS_SYNC_TOOL in covered


@pytest.mark.anyio
async def test_no_channel_of_the_gate_holds_a_name_of_a_hostile_card(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(tmp_path / "hostile.json", hostile_mail_fixture())
    with start_gate(mail_fixture=fixture) as gate:
        scene = scene_for(gate, tmp_path)
        for text in CORPUS.values():
            scene.world.label("+4915550101", "Somebody Else", "contacts")
            book = hostile_book(text)
            scene.sync(book, now=ago(40))
            scene.sync(book, now=ago(30))
        channels = await observe_gate(gate)
        served = await sync_state(gate)

    assert served["state"] in STATES
    assert_no_corpus(channels)
    observed = json.loads(channels[f"call-{CONTACTS_SYNC_TOOL}"])
    assert observed["structuredContent"]["error"] == "none"
    assert CONTACTS_SYNC_TOOL in channels["tools"]
