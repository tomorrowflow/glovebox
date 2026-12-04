"""Acceptance tests of the background classifier: a read never waits for the model (ADR 0002).

The classifier is the scripted stub, which can be made as slow as a model with a rule's
`delay`. Everything is observed through tool calls from a real client; the stub's own record
tells which texts it was asked about, and in what order.
"""

import json
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import pytest

from glovebox.access import Access
from glovebox.background import BackgroundClassifier
from glovebox.classification import PENDING, ClassifierUnavailable, QuarantinedClassifier, Topic
from glovebox.classifier_config import parse_classifier_config
from glovebox.query import Filters
from glovebox.sources import SourceItem, SourceMailbox
from glovebox.store import Store
from tests.client import COUNT_TOOL, agent_client, until_classified
from tests.conftest import GateStarter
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

SLOW = 2.0  # seconds one item takes, as a model would
SERVED_PENDING = {**UNKNOWN_FIELDS, "status": "pending"}  # what a read serves for such an item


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
    assert [served(item) for item in first] == [SERVED_PENDING] * 3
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
    assert [served(item) for item in first] == [SERVED_PENDING] * 3
    assert [item["topic"] for item in later] == ["legal"] * 3
    assert setup.calls()[-1]["topics"] == ["billing", "travel", "legal"]


class Flaky:
    """A model that cannot answer until `down` is cleared."""

    def __init__(self) -> None:
        self.down = True
        self.calls = 0

    def classify(self, text: str, topics: Sequence[Topic]) -> str:
        self.calls += 1
        if self.down:
            raise ClassifierUnavailable
        return json.dumps(GOOD)


def test_items_the_classifier_could_not_answer_are_asked_again_after_the_retry_wait(
    tmp_path: Path,
) -> None:
    """In process, so that the retry wait can be short: it is not a setting of the service."""
    now = datetime(2026, 1, 10, 12, tzinfo=UTC)
    store = Store(tmp_path / "glovebox.db")
    access = Access(tmp_path / "glovebox.db")
    account = access.add_account("fixture", "fixture_mail", "unused")
    config = parse_classifier_config({"topics": TOPICS, "inference": {"backend": "stub"}})
    flaky = Flaky()
    classifier = QuarantinedClassifier(flaky, config.topics, config.deadline_range)
    item = SourceItem(
        "m1", "bob", "t1", datetime(2026, 1, 5, 9, tzinfo=UTC), "unread", False, text="body"
    )
    source = SourceMailbox("alice", [item])
    prepared = store.prepare_mailbox(account.handle, source, now)
    store.commit_mailbox("fixture_mail", prepared, config.digest("fixture"), now, PENDING)
    worker = BackgroundClassifier(
        store,
        access,
        lambda: now,
        lambda _name: classifier,
        config,
        lambda _account, _now: source,
        threading.Lock(),
        retry=timedelta(seconds=0.05),
    )

    def status() -> str:
        [stored] = store.list_items([account.handle], now, Filters(), "received_asc", 10, 0)
        return str(stored["classification_status"])

    def wait_for(wanted: str) -> None:
        deadline = time.monotonic() + 15
        while status() != wanted:
            assert time.monotonic() < deadline, f"the item never became {wanted}"
            time.sleep(0.02)

    worker.start()
    try:
        wait_for("unavailable")
        # Asked again, not left as it was.
        while flaky.calls < 3:
            time.sleep(0.02)
        flaky.down = False
        wait_for("classified")
    finally:
        worker.stop()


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


@pytest.mark.anyio
async def test_the_newest_waiting_item_of_all_accounts_comes_first_even_when_it_arrives_mid_pass(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD, delay=0.7)
    mail_a = write_fixture(
        tmp_path / "a.json",
        mailbox(
            message("a1", "body-a1", 1), message("a3", "body-a3", 3), message("a5", "body-a5", 5)
        ),
    )
    mail_b = write_fixture(
        tmp_path / "b.json",
        mailbox(
            message("b2", "body-b2", 2), message("b4", "body-b4", 4), message("b6", "body-b6", 6)
        ),
    )

    with start_gate(accounts={"a": mail_a, "b": mail_b}, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await list_now(client)
            while not setup.calls():
                await anyio.sleep(0.05)
            # b7 is newer than everything that waits, in the account that is not drained first.
            write_fixture(
                mail_b,
                mailbox(
                    message("b2", "body-b2", 2),
                    message("b4", "body-b4", 4),
                    message("b6", "body-b6", 6),
                    message("b7", "body-b7", 7),
                ),
            )
            await list_now(client)
            await until_classified(client)

    # b6 was in flight when b7 came; then the newest of both accounts, one after another.
    assert [recorded["text_sha256"] for recorded in setup.calls()] == [
        digest(text_of(label, f"body-{label}"))
        for label in ("b6", "b7", "a5", "b4", "a3", "b2", "a1")
    ]


@pytest.mark.anyio
async def test_an_item_edited_while_another_is_classified_is_classified_with_its_new_text_next(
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
                    message("m2", "body-two-edited", 2),
                    message("m3", "body-three", 3),
                ),
            )
            await list_now(client)
            await until_classified(client)
            items = await list_now(client)

    # The old text of m2 is never asked about, and the new one is before m1, which is older.
    assert [recorded["text_sha256"] for recorded in setup.calls()] == [
        digest(text_of("m3", "body-three")),
        digest(text_of("m2", "body-two-edited")),
        digest(text_of("m1", "body-one")),
    ]
    assert [served(item) for item in items] == [{**GOOD_SERVED, "status": "classified"}] * 3


@pytest.mark.anyio
async def test_an_item_edited_while_it_is_classified_is_asked_again_with_its_new_text(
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
            # m3 is the item in flight: its answer is for a text that is no longer there.
            write_fixture(
                fixture,
                mailbox(
                    message("m1", "body-one", 1),
                    message("m2", "body-two", 2),
                    message("m3", "body-three-edited", 3),
                ),
            )
            await list_now(client)
            await until_classified(client)
            items = await list_now(client)

    assert [recorded["text_sha256"] for recorded in setup.calls()] == [
        digest(text_of("m3", "body-three")),
        digest(text_of("m3", "body-three-edited")),
        digest(text_of("m2", "body-two")),
        digest(text_of("m1", "body-one")),
    ]
    assert [served(item) for item in items] == [{**GOOD_SERVED, "status": "classified"}] * 3
