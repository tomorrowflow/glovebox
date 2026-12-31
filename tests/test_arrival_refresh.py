"""The refresh an arrival makes is the refresh a read makes (GLB-5.03).

In process, over the real store and the real `MailboxRefresh`, with a source that is a function:
what an arrival stores and wakes, and when it leaves the work to a read that has just made it.
"""

import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from glovebox.access import Access, Account
from glovebox.classification import QuarantinedClassifier, Reference, Topic
from glovebox.classifier_config import ClassifierConfig, parse_classifier_config
from glovebox.query import Filters
from glovebox.refresh import MailboxRefresh
from glovebox.sources import ReadStatus, SourceError, SourceIncomplete, SourceItem, SourceMailbox
from glovebox.store import Store
from tests.test_classifier import TOPICS

NOW = datetime(2026, 12, 14, 13, 36, tzinfo=UTC)


class World:
    """A store with one account whose source holds the messages a test puts in `messages`."""

    def __init__(self, directory: Path) -> None:
        self.store = Store(directory / "glovebox.db")
        self.access = Access(directory / "glovebox.db")
        self.account: Account = self.access.add_account("chat", "fixture_messenger", "unused")
        self.config: ClassifierConfig = parse_classifier_config(
            {"topics": TOPICS, "inference": {"backend": "stub"}}
        )
        self.messages: list[str] = []
        self.reads = 0
        self.woken = 0
        self.broken = False
        self.partial = False  # the source fails part way and hands over what it had
        self.read_status: ReadStatus = "unknown"  # of every item, as the source holds them
        self.lock = threading.Lock()  # the gate's lock: a read holds it for its whole refresh
        self.moved = False  # the account has another source than the one that was read
        self.locked_while_reading: list[bool] = []
        self.while_reading: Callable[[], None] | None = None
        # A backend that answers: items wait as `pending` for the worker, as they do in the gate.
        classifier = QuarantinedClassifier(
            _Answers(), self.config.topics, self.config.deadline_range
        )
        self.refresh = MailboxRefresh(
            self.store,
            self.config,
            lambda _name: classifier,
            self._fetch,
            self._wake,
            self.lock,
            lambda _account: not self.moved,
        )

    def _fetch(self, account: Account, now: datetime) -> SourceMailbox:
        self.reads += 1
        self.locked_while_reading.append(self.lock.locked())
        # What the source holds when the read of it begins, whatever happens while it answers.
        holds, status = list(self.messages), self.read_status
        if self.while_reading is not None:
            self.while_reading()
        if self.broken:
            raise SourceError
        mailbox = SourceMailbox(
            "alice",
            [
                SourceItem(name, "bob", "t1", NOW, status, False, text=f"text of {name}")
                for name in holds
            ],
        )
        if self.partial:
            raise SourceIncomplete(mailbox)
        return mailbox

    def read_as_an_agent_does(self) -> bool:
        """A read of the account: the gate's lock held for the whole refresh."""
        with self.lock:
            return self.refresh.refresh([self.account], NOW)

    def _wake(self) -> None:
        self.woken += 1

    def stored(self) -> int:
        rows = self.store.list_items([self.account.handle], NOW, Filters(), "received_asc", 50, 0)
        return len(rows)


class _Answers:
    """A backend that is never asked here: a refresh only stores what waits for it."""

    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
        raise AssertionError("a refresh never classifies")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_an_arrival_stores_what_the_source_gave_and_wakes_the_worker(world: World) -> None:
    world.messages = ["m1", "m2"]

    failed = world.refresh.refresh_arrived(world.account, NOW, time.monotonic())

    assert failed is False
    assert (world.stored(), world.woken, world.reads) == (2, 1, 1)
    waiting = world.store.waiting_items(world.account.handle, world.config.digest("chat"))
    assert len(waiting) == 2


def test_an_arrival_after_a_read_refreshes_again_and_one_before_it_does_not(world: World) -> None:
    before_the_read = time.monotonic()
    time.sleep(0.01)
    world.messages = ["m1"]
    world.refresh.refresh([world.account], NOW)
    time.sleep(0.01)
    after_the_read = time.monotonic()

    # The read began after this arrival was noticed, so it has what the arrival came for.
    assert world.refresh.refresh_arrived(world.account, NOW, before_the_read) is False
    assert world.reads == 1
    # This one came after the read had begun: it may not be in what the read stored.
    world.messages = ["m1", "m2"]
    world.refresh.refresh_arrived(world.account, NOW, after_the_read)
    assert (world.reads, world.stored()) == (2, 2)


def test_a_read_that_failed_has_refreshed_nothing_so_the_arrival_is_not_left_to_it(
    world: World,
) -> None:
    signalled = time.monotonic()
    time.sleep(0.01)
    world.broken = True
    assert world.refresh.refresh([world.account], NOW) is True

    world.broken = False
    world.messages = ["m1"]
    assert world.refresh.refresh_arrived(world.account, NOW, signalled) is False
    assert (world.reads, world.stored()) == (2, 1)


def test_an_arrival_that_cannot_read_the_source_marks_the_account_unsynced(world: World) -> None:
    world.broken = True

    failed = world.refresh.refresh_arrived(world.account, NOW, time.monotonic())

    assert failed is True
    [state] = world.store.account_sync([world.account.handle])
    assert state["status"] == "stale"
    assert world.woken == 0


# --- the source is read with no lock held ---------------------------------------------------


def test_an_arrival_reads_the_source_without_the_lock_and_stores_under_it(world: World) -> None:
    world.messages = ["m1"]

    world.refresh.refresh_arrived(world.account, NOW, time.monotonic())

    assert world.locked_while_reading == [False]
    assert world.stored() == 1 and not world.lock.locked()


def test_a_read_of_the_gate_is_not_held_up_by_a_source_an_arrival_is_reading(world: World) -> None:
    world.messages = ["m1"]
    reading, may_answer = threading.Event(), threading.Event()
    answered: list[bool] = []

    def slow() -> None:
        if not reading.is_set():
            reading.set()
            may_answer.wait(10)

    world.while_reading = slow
    arrival = threading.Thread(
        target=lambda: answered.append(
            world.refresh.refresh_arrived(world.account, NOW, time.monotonic())
        )
    )
    arrival.start()
    assert reading.wait(5)
    try:
        # Any other call that needs the lock goes through while the source is slow.
        assert world.lock.acquire(timeout=1)
        world.lock.release()
    finally:
        may_answer.set()
        arrival.join(timeout=5)

    assert answered == [False] and world.stored() == 1


def test_what_an_arrival_read_is_dropped_if_a_read_began_after_it_and_has_more(
    world: World,
) -> None:
    world.messages = ["m1"]
    reading, may_answer = threading.Event(), threading.Event()
    seen_by_the_arrival = []

    def slow() -> None:
        # Only the arrival's own read waits; the read that comes in the middle does not.
        if not reading.is_set():
            reading.set()
            may_answer.wait(10)
            seen_by_the_arrival.append(True)

    world.while_reading = slow
    arrival = threading.Thread(
        target=lambda: world.refresh.refresh_arrived(world.account, NOW, time.monotonic())
    )
    arrival.start()
    assert reading.wait(5)
    world.messages = ["m1", "m2"]  # arrives after the arrival's read began
    assert world.read_as_an_agent_does() is False
    may_answer.set()
    arrival.join(timeout=5)

    # The older snapshot of the arrival would have replaced the window and dropped `m2`.
    assert seen_by_the_arrival == [True]
    assert world.stored() == 2


def test_an_arrival_that_failed_while_a_newer_read_succeeded_does_not_mark_the_account_stale(
    world: World,
) -> None:
    world.messages = ["m1"]
    reading, may_answer = threading.Event(), threading.Event()

    def slow_and_broken() -> None:
        if not reading.is_set():
            reading.set()
            may_answer.wait(10)
            world.broken = True  # the arrival's read fails, as the read after it does not

    world.while_reading = slow_and_broken
    outcome: list[bool] = []
    arrival = threading.Thread(
        target=lambda: outcome.append(
            world.refresh.refresh_arrived(world.account, NOW, time.monotonic())
        )
    )
    arrival.start()
    assert reading.wait(5)
    assert world.read_as_an_agent_does() is False
    may_answer.set()
    arrival.join(timeout=5)
    world.broken = False

    assert outcome == [False]
    [state] = world.store.account_sync([world.account.handle])
    assert state["status"] == "current"


def test_what_a_source_gave_before_it_failed_is_kept_by_an_arrival_and_the_worker_woken(
    world: World,
) -> None:
    world.messages = ["m1", "m2"]
    world.partial = True

    failed = world.refresh.refresh_arrived(world.account, NOW, time.monotonic())

    assert failed is True  # the account is unsynced: the next try continues
    assert (world.stored(), world.woken) == (2, 1)


def test_what_a_failing_source_gave_an_arrival_is_not_kept_over_a_newer_complete_read(
    world: World,
) -> None:
    world.messages = ["m1"]
    world.read_status = "unread"  # as the source held `m1` when the arrival began reading
    reading, may_answer = threading.Event(), threading.Event()

    def slow_and_partial() -> None:
        if not reading.is_set():
            reading.set()
            may_answer.wait(10)
            world.partial = True  # the arrival's read is the one that fails part way

    world.while_reading = slow_and_partial
    arrival = threading.Thread(
        target=lambda: world.refresh.refresh_arrived(world.account, NOW, time.monotonic())
    )
    arrival.start()
    assert reading.wait(5)
    world.read_status = "read"  # the operator read `m1` meanwhile, and a read saw it so
    assert world.read_as_an_agent_does() is False  # complete, and newer than the arrival's read
    may_answer.set()
    arrival.join(timeout=5)
    world.partial = False

    # What the read stored stands: the older partial snapshot did not put `unread` back.
    [row] = world.store.list_items([world.account.handle], NOW, Filters(), "received_asc", 50, 0)
    assert row["read_status"] == "read"
    [state] = world.store.account_sync([world.account.handle])
    assert state["status"] == "current"


def test_what_an_arrival_read_of_an_account_that_has_moved_on_is_not_stored(world: World) -> None:
    world.messages = ["m1"]

    def moved_meanwhile() -> None:
        world.moved = True

    world.while_reading = moved_meanwhile
    failed = world.refresh.refresh_arrived(world.account, NOW, time.monotonic())

    assert failed is False
    assert world.stored() == 0 and world.woken == 0
