"""Acceptance tests of the read-only Signal source as the gate sees it (ADR 0003, 0004, 0006).

Everything goes through MCP tool calls from a real client against a running gate. A `signal`
account reads the Signal bridge over HTTP: here the real Signal stand-in seeded from the
fixture cast, and the recording bridge of the iMessage tests, which logs every request so that
"the gate calls no operation that changes anything" is a fact about requests. The bridge
itself, with a stand-in for signal-cli behind it, is tested in `tests/test_signal_bridge.py`.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.client import ACCOUNTS_TOOL, ALL_TOOLS, COUNT_TOOL, GROUP_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter, operator
from tests.hostile import CORPUS, assert_no_corpus, hostile_messenger_fixture, observe_gate
from tests.test_failures import account_of
from tests.test_gate import storage_files, write_fixture
from tests.test_imessage import (
    FIRST_SYNC,
    add_credentialed,
    bridge_serving,
    hostile_bridge_document,
)
from tests.test_messenger import conversation, messenger, say
from tests.test_queries import call
from tests.test_standins import run_seed, serve

SIGNAL = "signal"
OPERATOR = "+15550100"
DAVE = "+15550103"
CAROL = "+15550102"


def chats() -> dict[str, object]:
    """What the bridge serves: no read state, as Signal has none to give."""
    return messenger(
        conversation(
            "dm:+15550103",
            [OPERATOR, DAVE],
            say("a1", DAVE, "2026-01-05T18:00:00Z"),
            say("a2", DAVE, "2026-01-05T18:05:30Z"),
            say("old", DAVE, "2025-11-01T18:00:00Z"),
        ),
        conversation(
            "group:club",
            [OPERATOR, DAVE, CAROL],
            say("c1", CAROL, "2026-01-07T20:00:00Z", media=[{}]),
            group=True,
        ),
        account=OPERATOR,
    )


def served(structured: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = structured["items"]
    return items


@pytest.mark.anyio
async def test_the_signal_stand_in_is_served_as_messenger_items(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    state = tmp_path / "seed"
    assert run_seed(state).returncode == 0
    cast = json.loads((state / "signal.json").read_text())
    with serve("signal", state) as url:
        with start_gate(accounts={"chat": url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            log = gate.log.read_text(errors="replace")

    (item,) = served(listing)
    assert item["source_kind"] == SIGNAL
    assert item["received"] == "2026-01-05T18:00Z"
    assert item["read_status"] == "unknown"
    account = account_of(listing)
    assert (account["status"], account["source_kind"]) == ("current", SIGNAL)
    chat = cast["conversations"][0]
    values = [cast["account"], chat["id"], *chat["participants"], chat["messages"][0]["text"]]
    everything: dict[str, str | bytes] = {"listing": json.dumps(listing), "log": log}
    everything.update(storage_files(gate.db))
    for name, content in everything.items():
        text = content if isinstance(content, str) else content.decode("utf-8", "replace")
        assert not any(value in text for value in values), name


@pytest.mark.anyio
async def test_a_hostile_document_through_the_real_stand_in_leaks_no_corpus_string(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    state = tmp_path / "seed"
    assert run_seed(state).returncode == 0
    # Bodies, profile and group names, quotes, previews, reactions, filenames and content types.
    write_fixture(state / "signal.json", hostile_messenger_fixture())
    with serve("signal", state) as url:
        with start_gate(accounts={"chat": url}, kinds={"chat": SIGNAL}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            (state / "manifest.json").unlink()  # the stand-in is now unseeded and answers 503
            async with agent_client(gate) as client:
                outage = await call(client, LIST_TOOL)

    assert len(served(listing)) == len(CORPUS)
    assert account_of(listing)["status"] == "incomplete"
    assert outage["error"] == "source_unavailable" and outage["items"] == []
    assert account_of(outage)["status"] == "stale"
    channels["outage"] = json.dumps(outage)
    channels["log"] = gate.log.read_text(errors="replace")
    assert_no_corpus(channels)
    assert_no_corpus(storage_files(gate.db))


@pytest.mark.anyio
async def test_messages_are_mapped_to_the_messenger_item_fields(start_gate: GateStarter) -> None:
    with bridge_serving(chats()) as bridge:
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
                threads = await call(client, GROUP_TOOL, group_by="thread_handle")
                senders = await call(client, GROUP_TOOL, group_by="sender_handle")

    items = served(listing)
    # The message from before the window is neither ingested nor served.
    assert [item["received"] for item in items] == [
        "2026-01-05T18:00Z",
        "2026-01-05T18:05Z",
        "2026-01-07T20:00Z",
    ]
    assert {item["read_status"] for item in items} == {"unknown"}
    assert [item["has_attachments"] for item in items] == [False, False, True]
    assert {item["source_kind"] for item in items} == {SIGNAL}
    assert sorted(group["count"] for group in threads["groups"]) == ["1", "2"]
    assert sorted(group["count"] for group in senders["groups"]) == ["1", "2"]
    assert account_of(listing)["last_sync"] == FIRST_SYNC


@pytest.mark.anyio
async def test_an_account_reports_that_read_only_is_enforced_by_the_gateway(
    start_gate: GateStarter,
) -> None:
    with bridge_serving(chats()) as bridge:
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                accounts = await call(client, ACCOUNTS_TOOL)
                listing = await call(client, LIST_TOOL)

    for result in (accounts, listing):
        (entry,) = result["accounts"]
        assert entry["read_only_enforcement"] == "gateway"


@pytest.mark.anyio
async def test_the_gate_only_ever_reads_the_bridge_with_get(
    start_gate: GateStarter, classifier_off: dict[str, str]
) -> None:
    with bridge_serving(chats()) as bridge:
        with start_gate(
            accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}, extra_env=classifier_off
        ) as gate:
            async with agent_client(gate) as client:
                tools = (await client.list_tools()).tools
                await call(client, ACCOUNTS_TOOL)
                await call(client, LIST_TOOL)
                await call(client, COUNT_TOOL, read_status="unread")
                await call(client, GROUP_TOOL, group_by="source_kind")
                bridge.fault = "unavailable"
                await call(client, LIST_TOOL)
                bridge.fault = "forbidden"
                await call(client, LIST_TOOL)

    assert len(bridge.requests) == 5
    assert {(method, path) for method, path, _ in bridge.requests} == {("GET", "/")}
    # An agent has no operation to ask for a write: no tool is one.
    assert [tool.name for tool in tools] == ALL_TOOLS


@pytest.mark.anyio
async def test_the_gate_authenticates_to_the_bridge_and_the_secret_goes_nowhere_else(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    secret = "bridge-secret-0123456789abcdef"
    with bridge_serving(chats(), token=secret) as bridge:
        credentials = tmp_path / "bridge-token"
        credentials.write_text(secret)
        credentials.chmod(0o600)
        added = operator(
            tmp_path / "glovebox.db",
            *("account", "add", "chat", "--kind", SIGNAL, "--source", bridge.url),
            *("--credentials", str(credentials)),
        )
        assert added.returncode == 0, added.stderr
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)

    assert account_of(listing)["status"] == "current"
    assert {auth for _, _, auth in bridge.requests} == {f"Bearer {secret}"}
    everything: dict[str, str | bytes] = {**channels, **storage_files(gate.db)}
    for name, content in everything.items():
        text = content if isinstance(content, str) else content.decode("utf-8", "replace")
        assert secret not in text, name


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fault", "status"),
    [("unavailable", "stale"), ("garbage", "stale"), ("forbidden", "blocked")],
)
async def test_a_lost_session_or_an_unreachable_bridge_is_never_an_empty_result(
    start_gate: GateStarter, fault: str, status: str
) -> None:
    """The bridge answers 403 for a session that was lost or never linked, 503 while it cannot
    receive: `blocked` and `stale`, with the last sync kept."""
    with bridge_serving(chats()) as bridge:
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                before = await call(client, LIST_TOOL)
                bridge.fault = fault
                down = {
                    tool: await call(client, tool, **arguments)
                    for tool, arguments in (
                        (LIST_TOOL, {}),
                        (COUNT_TOOL, {}),
                        (GROUP_TOOL, {"group_by": "thread_handle"}),
                    )
                }
                bridge.fault = None
                after = await call(client, LIST_TOOL)

            for tool, result in down.items():
                assert result["error"] == "source_unavailable", tool
                entry = account_of(result)
                assert (entry["status"], entry["last_sync"]) == (status, FIRST_SYNC), tool
            assert down[COUNT_TOOL]["count"] == "0" and down[LIST_TOOL]["items"] == []
            assert after == before


@pytest.mark.anyio
@pytest.mark.parametrize("presented", [None, "wrong-secret-0123456789abcdef"])
async def test_a_bridge_that_refuses_the_gate_is_blocked_not_empty(
    start_gate: GateStarter, tmp_path: Path, presented: str | None
) -> None:
    with bridge_serving(chats(), token="bridge-secret-0123456789abcdef") as bridge:
        if presented is not None:
            added = add_credentialed(tmp_path, bridge.url, presented)
            assert added.is_file()
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                result = await call(client, LIST_TOOL)

    assert result["error"] == "source_unavailable" and result["items"] == []
    entry = account_of(result)
    assert (entry["status"], entry["last_sync"]) == ("blocked", None)


@pytest.mark.anyio
async def test_no_corpus_string_reaches_any_channel_from_a_hostile_bridge(
    start_gate: GateStarter,
) -> None:
    with bridge_serving(hostile_bridge_document()) as bridge:
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            # The bridge's own error text, in a status line, headers and body.
            bridge.fault = "unavailable"
            async with agent_client(gate) as client:
                outage = await call(client, LIST_TOOL)
            bridge.fault = "forbidden"
            async with agent_client(gate) as client:
                refused = await call(client, LIST_TOOL)
    files = storage_files(gate.db)

    assert len(served(listing)) == len(CORPUS)
    assert {item["read_status"] for item in served(listing)} == {"unknown"}
    assert outage["error"] == refused["error"] == "source_unavailable"
    channels["outage"] = json.dumps(outage)
    channels["refused"] = json.dumps(refused)
    channels["log"] = gate.log.read_text(errors="replace")
    assert_no_corpus(channels)
    assert_no_corpus(files)


@pytest.mark.parametrize(
    "source", ["http://192.0.2.7:9205", "https://bridge.example.test", "http://[2001:db8::7]:9205"]
)
def test_a_bridge_on_another_host_cannot_be_added_without_credentials(
    tmp_path: Path, source: str
) -> None:
    refused = operator(
        tmp_path / "glovebox.db", *("account", "add", "chat", "--kind", SIGNAL, "--source", source)
    )

    assert refused.returncode == 1
    assert "credentials" in refused.stderr
    assert operator(tmp_path / "glovebox.db", "account", "list").stdout == ""


@pytest.mark.parametrize("source", ["http://127.0.0.1:9205", "http://localhost:9205"])
def test_a_bridge_on_this_host_needs_no_credentials(tmp_path: Path, source: str) -> None:
    added = operator(
        tmp_path / "glovebox.db", *("account", "add", "chat", "--kind", SIGNAL, "--source", source)
    )

    assert added.returncode == 0, added.stderr


def test_the_source_is_the_bridge_and_never_a_file(tmp_path: Path) -> None:
    refused = operator(
        tmp_path / "glovebox.db",
        *("account", "add", "chat", "--kind", SIGNAL, "--source", str(tmp_path / "signal.json")),
    )

    assert refused.returncode == 1
    assert "bridge" in refused.stderr
    assert operator(tmp_path / "glovebox.db", "account", "list").stdout == ""
