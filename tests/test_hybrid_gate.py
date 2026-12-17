"""The decision model and the hybrid behind the gate (ADR 0002, ticket GLB-1.46).

Through MCP tool calls from a real client, with the decision stand-in and the canned chat
stand-in of the inference tests behind the gate's `inference` configuration. The log is read
for what the gate printed: the backend that failed, and none of the item's text.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.client import agent_client
from tests.conftest import GateStarter
from tests.decision_standin import deciding
from tests.hostile import CORPUS, assert_no_corpus
from tests.test_classifier import (
    GOOD,
    GOOD_SERVED,
    UNKNOWN_FIELDS,
    list_items,
    mailbox,
    message,
    served,
)
from tests.test_gate import write_fixture
from tests.test_hybrid import ASKING, QUIET
from tests.test_inference import Operator, closed_address, seed_state, standin

BODY = "HYBRIDBODY-body about a trip"
TEXT = f"Subject m1\n\n{BODY}"
CLASSIFIED = {**GOOD_SERVED, "status": "classified"}
DEADLINE = "2026-01-15T16:00Z"


def decision_section(url: str, model: str = "tev1:4b") -> dict[str, object]:
    return {"url": url, "model": model}


async def serve_one(
    start_gate: GateStarter, tmp_path: Path, operator: Operator, db: str = "g.db"
) -> tuple[dict[str, Any], str]:
    """Start a gate with one account of one message, list the item and stop the gate. Returns
    the served fields and the gate's log."""
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", BODY, 1)))
    with start_gate(db, mail_fixture=fixture, extra_env=operator.env()) as gate:
        async with agent_client(gate) as client:
            [item] = await list_items(client)
    return served(item), gate.log.read_text()


@pytest.mark.anyio
async def test_the_decision_model_decides_and_the_chat_model_gives_the_deadline(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    chat_state = seed_state(tmp_path / "state", json.dumps(GOOD), json.dumps(GOOD))
    with deciding(ASKING) as decision, standin("inference-local", chat_state) as chat:
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url), "local": {}}
        operator.local = chat.url

        fields, _ = await serve_one(start_gate, tmp_path, operator)

    assert fields == {
        **CLASSIFIED,
        "reply_needed": "yes",
        "action_requested": "no",
        "deadline": DEADLINE,
        "urgency": "normal",
    }
    assert decision.states() == [TEXT]
    assert chat.texts() == [TEXT]


@pytest.mark.anyio
async def test_a_chat_model_that_answers_unknown_for_urgency_keeps_the_decision_models(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    unknown = {**GOOD, "urgency": "unknown"}
    chat_state = seed_state(tmp_path / "state", json.dumps(unknown), json.dumps(unknown))
    with deciding(ASKING) as decision, standin("inference-local", chat_state) as chat:
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url), "local": {}}
        operator.local = chat.url

        fields, _ = await serve_one(start_gate, tmp_path, operator)

    assert fields == {**CLASSIFIED, "reply_needed": "yes", "deadline": DEADLINE, "urgency": "low"}
    assert chat.texts() == [TEXT]


@pytest.mark.anyio
async def test_the_decision_model_alone_classifies_with_no_chat_model_at_all(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with deciding(QUIET) as decision:
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url)}

        fields, _ = await serve_one(start_gate, tmp_path, operator)

    assert fields == {
        **UNKNOWN_FIELDS,
        "topic": "billing",
        "reply_needed": "no",
        "action_requested": "no",
        "item_kind": "notification",
        "urgency": "low",
        "status": "classified",
    }
    assert decision.states() == [TEXT]


@pytest.mark.anyio
async def test_a_decision_model_that_is_down_leaves_the_item_unavailable_and_the_log_clean(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    chat_state = seed_state(tmp_path / "state", json.dumps(GOOD), json.dumps(GOOD))
    with standin("inference-local", chat_state) as chat:
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(closed_address()), "local": {}}
        operator.local = chat.url

        fields, log = await serve_one(start_gate, tmp_path, operator)

    assert fields == {**UNKNOWN_FIELDS, "status": "unavailable"}
    assert chat.seen == []  # there is nothing to extract from an item nothing decided about
    assert "decision inference failed" in log
    assert BODY not in log
    assert_no_corpus({"log": log})


@pytest.mark.anyio
async def test_a_decision_reply_with_no_answers_leaves_the_item_unavailable_and_asks_no_chat_model(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    chat_state = seed_state(tmp_path / "state", json.dumps(GOOD), json.dumps(GOOD))
    with deciding({}) as decision, standin("inference-local", chat_state) as chat:
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url), "local": {}}
        operator.local = chat.url

        fields, log = await serve_one(start_gate, tmp_path, operator)

    assert len(decision.seen) == 1
    assert fields == {**UNKNOWN_FIELDS, "status": "unavailable"}
    assert chat.seen == []
    assert BODY not in log


@pytest.mark.anyio
async def test_a_decision_model_none_of_whose_answers_is_an_option_leaves_the_item_unavailable(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    chat_state = seed_state(tmp_path / "state", json.dumps(GOOD), json.dumps(GOOD))
    with (
        deciding(dict.fromkeys(QUIET, "weather")) as decision,
        standin("inference-local", chat_state) as chat,
    ):
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url), "local": {}}
        operator.local = chat.url

        fields, _ = await serve_one(start_gate, tmp_path, operator)

    assert len(decision.seen) == 1
    assert fields == {**UNKNOWN_FIELDS, "status": "unavailable"}
    assert chat.seen == []


@pytest.mark.anyio
async def test_a_chat_model_that_is_down_leaves_the_decision_and_the_status_partial(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with deciding(ASKING) as decision:
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url), "local": {}}
        operator.local = closed_address()

        fields, log = await serve_one(start_gate, tmp_path, operator)

    assert fields["status"] == "partial"
    assert (fields["topic"], fields["reply_needed"]) == ("billing", "yes")
    assert (fields["deadline"], fields["urgency"]) == ("unknown", "low")
    assert "local inference failed" in log
    assert BODY not in log


@pytest.mark.anyio
async def test_a_changed_decision_model_makes_the_stored_classification_stale_and_nothing_else(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with deciding(QUIET) as decision:
        operator = Operator(tmp_path)
        for model in ("tev1:4b", "tev1:4b", "tev1:8b", "tev1:8b"):
            operator.inference = {"decision": decision_section(decision.url, model)}
            fields, _ = await serve_one(start_gate, tmp_path, operator)
            assert fields["status"] == "classified"

    # The first read and the one after the change asked the model; the restarts did not.
    assert [request["body"]["model"] for request in decision.seen] == ["tev1:4b", "tev1:8b"]


@pytest.mark.anyio
async def test_an_item_the_decision_model_rejects_for_good_is_asked_about_once_per_configuration(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """GLB-1.94: a `400` that says nothing about the length is permanent. The item is stored
    `unavailable`, not asked again by a later pass or after a restart, and eligible again only
    when the configuration changes (`profile` here). An item Ollama refuses as too long is still
    cut and classified, and one it answers is untouched."""
    rejected = "REJECTEDBODY"
    dense = "https://t.example/c?u=Zm9v&x=" * 500  # one token a character: over the 8192 once sent
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(message("m1", rejected, 1), message("m2", BODY, 2), message("m3", dense, 3)),
    )

    def refuse(state: str) -> tuple[int, bytes] | None:
        message_of_ollama = f"cannot parse state: {state[:60]} in questions[0]"
        return (
            (400, json.dumps({"error": message_of_ollama}).encode()) if rejected in state else None
        )

    async def run(operator: Operator) -> tuple[list[str], str]:
        with start_gate("g.db", mail_fixture=fixture, extra_env=operator.env()) as gate:
            async with agent_client(gate) as client:
                items = await list_items(client)
        return [served(item)["status"] for item in items], gate.log.read_text()

    with deciding(QUIET, context=8192, chars_per_token=1.0, refuse=refuse) as decision:

        def asked_about_rejected() -> int:
            return sum(rejected in state for state in decision.states())

        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url), "profile": "p1"}
        statuses, log = await run(operator)
        assert statuses == ["unavailable", "classified", "classified"]
        assert asked_about_rejected() == 1
        [line] = [line for line in log.splitlines() if "HTTP 400" in line]
        assert line.endswith("decision inference failed: HTTP 400: request not readable")
        assert rejected not in log and BODY not in log
        assert_no_corpus({"log": log})

        statuses, _ = await run(operator)  # the gate starts again
        assert statuses == ["unavailable", "classified", "classified"]
        assert asked_about_rejected() == 1

        operator.inference["profile"] = "p2"
        statuses, _ = await run(operator)
        assert statuses == ["unavailable", "classified", "classified"]
        assert asked_about_rejected() == 2


@pytest.mark.anyio
async def test_injected_text_reaches_the_decision_model_as_state_only(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    hostile = " ".join(CORPUS.values())
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", hostile, 1)))
    with deciding(QUIET) as decision:
        operator = Operator(tmp_path)
        operator.inference = {"decision": decision_section(decision.url)}
        with start_gate(mail_fixture=fixture, extra_env=operator.env()) as gate:
            async with agent_client(gate) as client:
                [item] = await list_items(client)

    [request] = decision.seen
    questions = json.dumps(request["body"]["questions"])
    assert request["body"]["state"] == f"Subject m1\n\n{hostile}"
    # The questions are the gate's own text, and carry nothing of the item.
    assert not any(part in questions for part in CORPUS.values())
    assert_no_corpus({"served": json.dumps(item), "log": gate.log.read_text()})
