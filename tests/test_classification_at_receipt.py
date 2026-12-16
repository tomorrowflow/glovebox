"""A classification does not depend on when it ran (GLB-1.86).

The range a deadline must fall in and the span in which an appointment request may propose times
are counted from the moment the item was received, so a backlog, a restart or a full
re-classification stores what the classification made at receipt would have. What has passed by
the time of a read is judged by that read, which is a different question and is tested apart.

In process, through the background worker with a clock the test moves, and the scripted answer
of a backend; nothing here says anything about a model's quality.
"""

import json
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from glovebox.access import Access
from glovebox.background import BackgroundClassifier
from glovebox.classification import (
    PENDING,
    DeadlineRange,
    QuarantinedClassifier,
    Reference,
    Topic,
)
from glovebox.classifier_config import parse_classifier_config
from glovebox.query import Filters
from glovebox.sources import SourceItem, SourceMailbox
from glovebox.store import Store
from tests.test_classifier import GOOD, TOPICS

RECEIVED = datetime(2026, 12, 14, 13, 36, tzinfo=UTC)
CLASSIFIED_LATE = [timedelta(hours=3), timedelta(days=1), timedelta(days=3)]
APPOINTMENT = {
    **GOOD,
    "deadline": "unknown",
    "item_kind": "appointment_request",
    "proposed_times": ["2026-12-15T10:00:00+01:00", "2026-12-16T10:00:00+01:00"],
}
DEADLINE = {**GOOD, "deadline": "2026-11-24T09:00:00+01:00"}  # 20 days before the receipt
TOPIC = Topic("billing", "Invoices and payments", "Money owed or paid.")
STORED_FIELDS = ("deadline", "proposed_times", "urgency", "classification_status")


class Answers:
    def __init__(self, answer: Mapping[str, object]) -> None:
        self._raw = json.dumps(answer)

    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
        return self._raw


def classify_when(tmp_path: Path, answer: Mapping[str, object], clock: datetime) -> dict[str, Any]:
    """The stored fields of one item received at RECEIVED, classified when the clock shows
    `clock`, read at the receipt so that nothing has passed for the read."""
    store = Store(tmp_path / "glovebox.db")
    access = Access(tmp_path / "glovebox.db")
    account = access.add_account("fixture", "fixture_mail", "unused")
    config = parse_classifier_config({"topics": TOPICS, "inference": {"backend": "stub"}})
    classifier = QuarantinedClassifier(Answers(answer), config.topics, config.deadline_range)
    item = SourceItem("m1", "bob", "t1", RECEIVED, "unread", False, text="body")
    source = SourceMailbox("alice", [item])
    prepared = store.prepare_mailbox(account.handle, source, clock)
    store.commit_mailbox("fixture_mail", prepared, config.digest("fixture"), clock, PENDING)
    worker = BackgroundClassifier(
        store,
        access,
        lambda: clock,
        lambda _name: classifier,
        config,
        lambda _account, _now: source,
        threading.Lock(),
        retry=timedelta(seconds=0.05),
    )

    def stored() -> dict[str, Any]:
        [row] = store.list_items([account.handle], RECEIVED, Filters(), "received_asc", 10, 0)
        return row

    worker.start()
    try:
        until = time.monotonic() + 15
        while stored()["classification_status"] == "pending":
            assert time.monotonic() < until, "the item was never classified"
            time.sleep(0.02)
        return stored()
    finally:
        worker.stop()


@pytest.mark.parametrize("later", CLASSIFIED_LATE)
def test_proposed_times_classified_late_are_stored_as_at_receipt(
    tmp_path: Path, later: timedelta
) -> None:
    on_time = classify_when(tmp_path / "on_time", APPOINTMENT, RECEIVED)
    late = classify_when(tmp_path / "late", APPOINTMENT, RECEIVED + later)

    assert {name: late[name] for name in STORED_FIELDS} == {
        name: on_time[name] for name in STORED_FIELDS
    }
    assert late["proposed_times"] == ["2026-12-15T09:00Z", "2026-12-16T09:00Z"]
    assert late["classification_status"] == "classified"


@pytest.mark.parametrize("later", [*CLASSIFIED_LATE, timedelta(days=15)])
def test_a_deadline_classified_late_is_stored_as_at_receipt(
    tmp_path: Path, later: timedelta
) -> None:
    on_time = classify_when(tmp_path / "on_time", DEADLINE, RECEIVED)
    late = classify_when(tmp_path / "late", DEADLINE, RECEIVED + later)

    assert {name: late[name] for name in STORED_FIELDS} == {
        name: on_time[name] for name in STORED_FIELDS
    }
    assert late["deadline"] == "2026-11-24T08:00Z"
    assert late["classification_status"] == "classified"


@pytest.mark.parametrize(
    ("proposed", "valid"),
    [
        (RECEIVED - timedelta(minutes=1), False),
        (RECEIVED, True),
        (RECEIVED + timedelta(days=90), True),
        (RECEIVED + timedelta(days=90, minutes=1), False),
    ],
)
def test_proposed_times_may_lie_from_the_receipt_to_ninety_days_after_it(
    proposed: datetime, valid: bool
) -> None:
    answer = {**APPOINTMENT, "proposed_times": [proposed.isoformat()]}
    classifier = QuarantinedClassifier(Answers(answer), [TOPIC], DeadlineRange())

    result = classifier.classify("body", received=RECEIVED)

    assert result.proposed_times == (
        (proposed.strftime("%Y-%m-%dT%H:%MZ"),) if valid else "unknown"
    )


def test_a_proposal_that_has_passed_by_the_read_is_not_served_though_it_is_stored(
    tmp_path: Path,
) -> None:
    late = RECEIVED + timedelta(days=3)
    classify_when(tmp_path, APPOINTMENT, late)
    store = Store(tmp_path / "glovebox.db")
    [account] = Access(tmp_path / "glovebox.db").accounts()

    def served_times(now: datetime) -> Any:
        [row] = store.list_items([account.handle], now, Filters(), "received_asc", 10, 0)
        return row["proposed_times"]

    assert served_times(RECEIVED) == ["2026-12-15T09:00Z", "2026-12-16T09:00Z"]
    assert served_times(RECEIVED + timedelta(days=1, hours=1)) == ["2026-12-16T09:00Z"]
    assert served_times(late) == []
