"""Acceptance tests of the background classifier: a read never waits for the model (ADR 0002).

The classifier is the scripted stub, which can be made as slow as a model with a rule's
`delay`. Everything is observed through tool calls from a real client; the stub's own record
tells which texts it was asked about, and in what order.
"""

import subprocess
import sys
import time
from pathlib import Path

import anyio
import pytest

from tests.client import COUNT_TOOL, agent_client, until_classified
from tests.conftest import GateStarter, clean_environment, free_port
from tests.test_classifier import (
    GOOD,
    GOOD_SERVED,
    TOPICS,
    UNKNOWN_FIELDS,
    Setup,
    call,
    digest,
    list_now,
    mailbox,
    message,
    served,
    text_of,
)
from tests.test_gate import write_fixture

RETRY_VAR = "GLOVEBOX_CLASSIFY_RETRY_SECONDS"
SLOW = 2.0  # seconds one item takes, as a model would
PENDING = {**UNKNOWN_FIELDS, "status": "pending"}


def three_items(directory: Path) -> Path:
    return write_fixture(
        directory / "mail.json",
        mailbox(
            message("m1", "body-one", 1),
            message("m2", "body-two", 2),
            message("m3", "body-three", 3),
        ),
    )


@pytest.mark.anyio
async def test_a_read_during_a_slow_classification_answers_at_once_with_pending_items(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD, delay=SLOW)

    with start_gate(mail_fixture=three_items(tmp_path), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            started = time.monotonic()
            first = await list_now(client)
            pending = await call(client, COUNT_TOOL, classification_status="pending")
            elapsed = time.monotonic() - started
            await until_classified(client)
            later = await list_now(client)

    # Three items at SLOW each would take three times as long: no read waited for one.
    assert elapsed < SLOW
    assert [served(item) for item in first] == [PENDING] * 3
    assert (pending["error"], pending["count"]) == ("none", "3")
    # The sync status is the source's, and the source was read fine.
    assert [account["status"] for account in pending["accounts"]] == ["current"]
    assert [served(item) for item in later] == [{**GOOD_SERVED, "status": "classified"}] * 3
    assert [item["item_handle"] for item in later] == [item["item_handle"] for item in first]


@pytest.mark.anyio
async def test_the_newest_item_is_classified_first_and_one_at_a_time(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD)

    with start_gate(mail_fixture=three_items(tmp_path), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await list_now(client)
            await until_classified(client)

    assert [recorded["text_sha256"] for recorded in setup.calls()] == [
        digest(text_of(label, f"body-{number}"))
        for label, number in (("m3", "three"), ("m2", "two"), ("m1", "one"))
    ]


@pytest.mark.anyio
async def test_a_restart_in_the_middle_keeps_every_result_already_committed(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body-three", GOOD)
    setup.rule("body", GOOD, delay=600)  # the second item never finishes
    fixture = three_items(tmp_path)

    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await list_now(client)
            while (await call(client, COUNT_TOOL, classification_status="classified"))[
                "count"
            ] == "0":
                await anyio.sleep(0.05)

    setup.rules.clear()
    setup.rule("body", GOOD)
    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await until_classified(client)
            items = await list_now(client)

    assert [served(item) for item in items] == [{**GOOD_SERVED, "status": "classified"}] * 3
    asked = [recorded["text_sha256"] for recorded in setup.calls()]
    # The newest item was committed before the restart and never asked about again.
    assert asked.count(digest(text_of("m3", "body-three"))) == 1
    assert set(asked) == {
        digest(text_of(label, f"body-{word}"))
        for label, word in (("m1", "one"), ("m2", "two"), ("m3", "three"))
    }


@pytest.mark.anyio
async def test_a_new_topic_list_queues_every_item_again_without_a_read_waiting(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD)
    fixture = three_items(tmp_path)
    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await list_now(client)
            await until_classified(client)

    setup.topics = [*TOPICS, {"id": "legal", "name": "Contracts", "description": "Terms."}]
    setup.rules.clear()
    setup.rule("body", {**GOOD, "topic": "legal"}, delay=SLOW)
    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            started = time.monotonic()
            first = await list_now(client)
            elapsed = time.monotonic() - started
            await until_classified(client)
            later = await list_now(client)

    assert elapsed < SLOW
    # Not the answers of the old list, and not a wait: nothing is classified yet.
    assert [served(item) for item in first] == [PENDING] * 3
    assert [item["topic"] for item in later] == ["legal"] * 3
    assert setup.calls()[-1]["topics"] == ["billing", "travel", "legal"]


@pytest.mark.anyio
async def test_items_the_classifier_could_not_answer_are_asked_again_after_the_retry_wait(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body-one", unavailable=True)
    setup.rule("body", GOOD)
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "body-one", 1)))
    env = {**setup.env(), "GLOVEBOX_CLASSIFY_RETRY_SECONDS": "1"}

    with start_gate(mail_fixture=fixture, extra_env=env) as gate:
        async with agent_client(gate) as client:
            await list_now(client)
            await until_classified(client)
            [down] = await list_now(client)
            deadline = anyio.current_time() + 15
            while len(setup.calls()) < 3:
                assert anyio.current_time() < deadline, "the item was not asked about again"
                await anyio.sleep(0.1)
            [still_down] = await list_now(client)

    # Between the tries the item says what the classifier said, not that it is waiting.
    assert down["classification_status"] == still_down["classification_status"] == "unavailable"


@pytest.mark.anyio
async def test_with_the_classifier_off_the_first_read_already_says_unavailable(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    with start_gate(mail_fixture=three_items(tmp_path), extra_env=classifier_off) as gate:
        async with agent_client(gate) as client:
            items = await list_now(client)

    assert [served(item) for item in items] == [{**UNKNOWN_FIELDS, "status": "unavailable"}] * 3


@pytest.mark.anyio
async def test_mail_that_arrives_in_the_middle_of_a_pass_is_classified_next(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD, delay=1.0)
    fixture = three_items(tmp_path)

    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await list_now(client)
            while not setup.calls():
                await anyio.sleep(0.05)
            write_fixture(
                fixture,
                mailbox(
                    message("m1", "body-one", 1),
                    message("m2", "body-two", 2),
                    message("m3", "body-three", 3),
                    message("m4", "body-four", 4),
                ),
            )
            await list_now(client)  # the read that finds it
            await until_classified(client)

    # The item being classified when the mail came is finished, then the new one, then the rest.
    assert [recorded["text_sha256"] for recorded in setup.calls()] == [
        digest(text_of(label, f"body-{word}"))
        for label, word in (("m3", "three"), ("m4", "four"), ("m2", "two"), ("m1", "one"))
    ]


@pytest.mark.parametrize("value", ["0", "-1", "soon", "1.5", "86401", "99999999999999999999"])
def test_a_bad_retry_wait_stops_the_service_from_starting(tmp_path: Path, value: str) -> None:
    started = subprocess.run(
        [sys.executable, "-m", "glovebox"],
        env={
            **clean_environment(tmp_path / "glovebox.db"),
            "GLOVEBOX_PORT": str(free_port()),
            RETRY_VAR: value,
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert started.returncode == 1
    assert RETRY_VAR in started.stderr
    assert value not in started.stderr.replace("1 to 86400", "")  # the message's own range
