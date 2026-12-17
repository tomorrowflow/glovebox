"""Acceptance tests of the background classifier: a read never waits for the model (ADR 0002).

The classifier is the scripted stub, which can be made as slow as a model with a rule's
`delay`. Everything is observed through tool calls from a real client; the stub's own record
tells which texts it was asked about, and in what order.
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType

import anyio
import pytest

from glovebox.access import Access
from glovebox.background import BackgroundClassifier
from glovebox.classification import (
    PENDING,
    REFUSED,
    UNAVAILABLE,
    ClassifierRefused,
    ClassifierUnavailable,
    QuarantinedClassifier,
    Reference,
    Topic,
)
from glovebox.classifier_config import ClassifierConfig, parse_classifier_config
from glovebox.query import Filters
from glovebox.sources import SourceItem, SourceMailbox, SourceOutgoing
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

    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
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


class Oversized:
    """A backend that refuses the text "huge" for good, however often it is asked, and cannot
    answer for "down", and counts how often each was asked, about an item and about a message
    of the operator alike."""

    def __init__(self) -> None:
        self.calls = {"huge": 0, "down": 0}

    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
        return self._ask(text)

    def commitment(self, text: str, reference: Reference) -> str:
        return self._ask(text)

    def _ask(self, text: str) -> str:
        self.calls[text] += 1
        raise ClassifierRefused if text == "huge" else ClassifierUnavailable


RECEIVED = datetime(2026, 1, 5, 9, tzinfo=UTC)
# What the source holds: a text the model refuses for good and one it merely cannot answer, whose
# retries show that passes are running; as incoming items, or as messages of the operator.
HELD = {
    "item": SourceMailbox(
        "alice",
        [
            SourceItem("m1", "bob", "t1", RECEIVED, "unread", False, text="huge"),
            SourceItem("m2", "bob", "t2", RECEIVED, "unread", False, text="down"),
        ],
    ),
    "message": SourceMailbox(
        "alice",
        [],
        outgoing=[
            SourceOutgoing("t1", RECEIVED, text="huge"),
            SourceOutgoing("t2", RECEIVED, text="down"),
        ],
    ),
}


def wait_for(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 15
    while not condition():
        assert time.monotonic() < deadline, f"never: {what}"
        time.sleep(0.01)


def test_a_refused_item_is_settled_for_the_text_fetch_and_waits_again_under_another_digest(
    tmp_path: Path,
) -> None:
    """What the store says to the worker and to a source that skips the text of settled items:
    an item the classifier could not answer waits and needs its text, one it refused for good
    does neither, and a stored refusal belongs to the configuration digest it was made under."""
    now = datetime(2026, 1, 10, 12, tzinfo=UTC)
    store = Store(tmp_path / "glovebox.db")
    account = Access(tmp_path / "glovebox.db").add_account("fixture", "fixture_mail", "unused")
    prepared = store.prepare_mailbox(account.handle, HELD["item"], now)
    store.commit_mailbox("fixture_mail", prepared, "d1", now, PENDING)
    by_text = {prepared_item.item.text: prepared_item for prepared_item in prepared.items}
    huge, down = by_text["huge"], by_text["down"]
    store.store_classification(huge, "d1", REFUSED)
    store.store_classification(down, "d1", UNAVAILABLE)

    def waiting(digest: str) -> set[str]:
        return {w.item_handle for w in store.waiting_items(account.handle, digest)}

    assert waiting("d1") == {down.item_handle}
    assert store.known_items(account.handle, ["m1", "m2"], "d1", answered=True) == {"m1"}
    assert waiting("d2") == {huge.item_handle, down.item_handle}
    assert store.known_items(account.handle, ["m1", "m2"], "d2", answered=True) == set()

    # A read that finds the same text keeps the refusal; one that finds another text drops it.
    store.commit_mailbox("fixture_mail", prepared, "d1", now, PENDING)
    assert waiting("d1") == {down.item_handle}
    changed = SourceMailbox(
        "alice", [SourceItem("m1", "bob", "t1", RECEIVED, "unread", False, text="huger")]
    )
    store.commit_mailbox(
        "fixture_mail", store.prepare_mailbox(account.handle, changed, now), "d1", now, PENDING
    )
    assert huge.item_handle in waiting("d1")


@pytest.mark.parametrize("held", HELD)
def test_what_the_model_refused_is_not_asked_again_by_any_pass_restart_or_day_but_by_a_new_profile(
    held: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """In process, to shorten the retry wait and to move the clock. Each worker is one start of
    the service: it keeps nothing of the one before but the database."""
    moment = [datetime(2026, 1, 10, 12, tzinfo=UTC)]
    source = HELD[held]
    store = Store(tmp_path / "glovebox.db")
    access = Access(tmp_path / "glovebox.db")
    account = access.add_account("fixture", "fixture_mail", "unused")
    backend = Oversized()

    def started(profile: str) -> tuple[BackgroundClassifier, ClassifierConfig]:
        config = parse_classifier_config(
            {"topics": TOPICS, "inference": {"backend": "stub", "profile": profile}}
        )
        classifier = QuarantinedClassifier(backend, config.topics, config.deadline_range)
        worker = BackgroundClassifier(
            store,
            access,
            lambda: moment[0],
            lambda _name: classifier,
            config,
            lambda _account, _now: source,
            threading.Lock(),
            retry=timedelta(seconds=0.02),
        )
        return worker, config

    worker, config = started("stub-1")
    prepared = store.prepare_mailbox(account.handle, source, moment[0])
    store.commit_mailbox(
        "fixture_mail",
        prepared,
        config.digest("fixture"),
        moment[0],
        PENDING,
        commitment_digest=config.commitment_digest("fixture"),
    )
    caplog.set_level(logging.WARNING)
    worker.start()
    try:
        wait_for(lambda: backend.calls["down"] >= 5, "five passes that ask about the other text")
        worker.wake()  # a read left items waiting
        wait_for(lambda: backend.calls["down"] >= 8, "more passes")
        assert backend.calls["huge"] == 1
        # Logged once, with no text.
        refusals = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
        assert len(refusals) == 1 and "huge" not in refusals[0]
    finally:
        worker.stop()

    # The service starts again a day later: the same text under the same configuration is left.
    moment[0] += timedelta(days=1, minutes=1)
    asked = backend.calls["down"]
    worker, _ = started("stub-1")
    worker.start()
    try:
        wait_for(lambda: backend.calls["down"] >= asked + 5, "passes of the restarted service")
        assert backend.calls["huge"] == 1
    finally:
        worker.stop()

    # A new profile is a new configuration: the text is asked about once more.
    worker, _ = started("stub-2")
    worker.start()
    try:
        wait_for(
            lambda: backend.calls["huge"] == 2, "the text is asked about under the new profile"
        )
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


class Held:
    """A model that keeps an item whose text starts with `hold` until it is let go, and
    records every text it is asked about."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.inside = threading.Event()  # the model has the held item
        self.let_go = threading.Event()

    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
        self.asked.append(text)
        if text.startswith("hold"):
            self.inside.set()
            self.let_go.wait(15)
        return json.dumps(GOOD)


class CountedLock:
    """The lock the reads and the worker share, counting how often it is asked for with `with`
    (the test itself takes the lock under the name of `lock`)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.entered = 0

    def __enter__(self) -> bool:
        self.entered += 1
        return self.lock.__enter__()

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.lock.__exit__(kind, error, traceback)


def test_the_worker_never_chooses_the_next_item_from_a_read_that_is_only_half_stored(
    tmp_path: Path,
) -> None:
    """A read stores each of its accounts while it holds the lock the reads share. The worker
    comes back from the model between the two accounts of one read and must not pick the older
    item of the first before the second has stored a newer one. In process, to release the
    model at exactly that point."""
    now = datetime(2026, 1, 10, 12, tzinfo=UTC)
    database = tmp_path / "glovebox.db"
    store, access = Store(database), Access(database)
    config = parse_classifier_config({"topics": TOPICS, "inference": {"backend": "stub"}})
    held = Held()
    classifier = QuarantinedClassifier(held, config.topics, config.deadline_range)
    accounts = [access.add_account(name, "fixture_mail", "unused") for name in ("a", "b")]
    sources = {account.handle: SourceMailbox(account.name, []) for account in accounts}

    def item(upstream_id: str, hour: int, text: str) -> SourceItem:
        received = datetime(2026, 1, 5, hour, tzinfo=UTC)
        return SourceItem(upstream_id, "bob", "t", received, "unread", False, text=text)

    def store_read(account_index: int, *items: SourceItem) -> None:
        """What a read does for one account: fetch, store what has no classification as pending."""
        account = accounts[account_index]
        sources[account.handle] = SourceMailbox(
            account.name, [*sources[account.handle].items, *items]
        )
        prepared = store.prepare_mailbox(account.handle, sources[account.handle], now)
        store.commit_mailbox("fixture_mail", prepared, config.digest(account.name), now, PENDING)

    shared = CountedLock()
    worker = BackgroundClassifier(
        store,
        access,
        lambda: now,
        lambda _name: classifier,
        config,
        lambda account, _now: sources[account.handle],
        shared,
    )
    store_read(0, item("first", 1, "hold-first"))
    worker.start()
    try:
        assert held.inside.wait(15)  # the model has the only item there is
        with shared.lock:  # a read of both accounts begins
            store_read(0, item("older", 2, "older"))
            entered = shared.entered
            held.let_go.set()  # the model is back with the worker, between the two commits
            deadline = time.monotonic() + 15
            while shared.entered == entered:
                assert time.monotonic() < deadline, "the worker did not look for its next item"
                time.sleep(0.01)
            store_read(1, item("newer", 3, "newer"))
        deadline = time.monotonic() + 15
        while len(held.asked) < 3:
            assert time.monotonic() < deadline, "the items were not classified"
            time.sleep(0.02)
    finally:
        worker.stop()

    assert held.asked == ["hold-first", "newer", "older"]
