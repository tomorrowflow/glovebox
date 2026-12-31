"""The refresh an arrival makes is the refresh a read makes (GLB-5.03).

In process, over the real store and the real `MailboxRefresh`, with a source that is a function:
what an arrival stores and wakes, and when it leaves the work to a read that has just made it.
"""

import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from glovebox.access import Access, Account
from glovebox.classification import QuarantinedClassifier, Reference, Topic
from glovebox.classifier_config import ClassifierConfig, parse_classifier_config
from glovebox.query import Filters
from glovebox.refresh import MailboxRefresh
from glovebox.sources import SourceError, SourceItem, SourceMailbox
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
        # A backend that answers: items wait as `pending` for the worker, as they do in the gate.
        classifier = QuarantinedClassifier(
            _Answers(), self.config.topics, self.config.deadline_range
        )
        self.refresh = MailboxRefresh(
            self.store, self.config, lambda _name: classifier, self._fetch, self._wake
        )

    def _fetch(self, account: Account, now: datetime) -> SourceMailbox:
        self.reads += 1
        if self.broken:
            raise SourceError
        return SourceMailbox(
            "alice",
            [
                SourceItem(name, "bob", "t1", NOW, "unknown", False, text=f"text of {name}")
                for name in self.messages
            ],
        )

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
