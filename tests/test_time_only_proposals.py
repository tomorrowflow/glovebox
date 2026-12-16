"""A proposed time with no date, and the urgency of a near appointment request (GLB-1.85).

"So gegen 13 Uhr" names a time of day and no day. The chat model is told to answer such a time as
`HH:MM`, and the gate resolves it against the moment the item was received, in the operator's
zone, to the next occurrence after it; a time that names a day ("tomorrow around 1 pm") comes
back from the model as a full date-time, as every relative date does. After validation, an
appointment request whose earliest time is within 48 hours of receipt is at least `high`.

Through the hybrid of `test_hybrid.py` (the decision stand-in and the canned chat stand-in, the
chat model answering what a test chooses), and once through the gate. Nothing here says
anything about a real model's quality.
"""

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from glovebox.classification import DEFAULT_ZONE, Classification, QuarantinedClassifier
from glovebox.classifier_config import Endpoint
from glovebox.decision import DecisionClassifier
from glovebox.hybrid import HybridClassifier
from glovebox.inference import InferenceClassifier
from tests.client import agent_client
from tests.conftest import GateStarter
from tests.decision_standin import deciding
from tests.test_classifier import list_items, mailbox, served
from tests.test_gate import write_fixture
from tests.test_hybrid import APPOINTMENT, ASKING, RANGE, TOPIC_LIST
from tests.test_inference import Operator, seed_state, standin

# The message of the production report: 14:31 in Berlin on Monday 2026-12-14.
RECEIVED = datetime(2026, 12, 14, 13, 31, tzinfo=UTC)
TEXT = "Subject s\n\nDas wäre dann so gegen 13 Uhr?"


def chat_says(**values: object) -> dict[str, object]:
    # An appointment request is asked for a deadline too (GLB-1.92): the message names none.
    return {"urgency": "normal", "deadline": "unknown", **values}


@contextmanager
def classifier_for(
    tmp_path: Path,
    decided: Mapping[str, object],
    chat: Mapping[str, object],
    zone: ZoneInfo = DEFAULT_ZONE,
) -> Iterator[QuarantinedClassifier]:
    state = seed_state(tmp_path / "state", json.dumps(chat), json.dumps(chat))
    with deciding(decided) as decision, standin("inference-local", state) as local:
        backend = HybridClassifier(
            DecisionClassifier(Endpoint(decision.url, "tev1:4b")),
            InferenceClassifier(Endpoint(local.url, "chat-model"), "local"),
        )
        yield QuarantinedClassifier(backend, TOPIC_LIST, RANGE, zone)


def classify(
    tmp_path: Path,
    chat: Mapping[str, object],
    *,
    text: str = TEXT,
    received: datetime = RECEIVED,
    decided: Mapping[str, object] = APPOINTMENT,
    zone: ZoneInfo = DEFAULT_ZONE,
) -> Classification:
    with classifier_for(tmp_path, decided, chat, zone) as classifier:
        return classifier.classify(text, received=received)


# --- a time with no date resolves against the receipt ----------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "Das wäre dann so gegen 13 Uhr?",
        "Wir treffen uns um 13.",
        "Does it work at 1 pm?",
        "How about around 1 pm?",
    ],
)
def test_a_time_of_day_that_has_passed_today_is_the_next_days(tmp_path: Path, body: str) -> None:
    """The model answers `13:00` for each of these. 14:31 in Berlin: 13:00 has passed, so the
    next one is tomorrow's, 12:00 UTC."""
    result = classify(tmp_path, chat_says(proposed_times=["13:00"]), text=f"Subject s\n\n{body}")

    assert result.proposed_times == ("2026-12-15T12:00Z",)
    assert result.status == "classified"
    assert result.invalid_fields == ()


def test_a_time_of_day_still_to_come_today_is_today(tmp_path: Path) -> None:
    received = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)  # 10:00 in Berlin

    result = classify(tmp_path, chat_says(proposed_times=["13:00"]), received=received)

    assert result.proposed_times == ("2026-12-14T12:00Z",)


def test_a_time_of_day_equal_to_the_receipt_minute_is_the_next_days(tmp_path: Path) -> None:
    result = classify(tmp_path, chat_says(proposed_times=["14:31"]))

    assert result.proposed_times == ("2026-12-15T13:31Z",)


def test_the_day_is_the_one_of_the_operators_zone(tmp_path: Path) -> None:
    """13:31 UTC is 08:31 in New York: 13:00 there is still to come today, at 18:00 UTC."""
    result = classify(
        tmp_path, chat_says(proposed_times=["13:00"]), zone=ZoneInfo("America/New_York")
    )

    assert result.proposed_times == ("2026-12-14T18:00Z",)


def test_summer_time_is_the_offset_of_the_resolved_day(tmp_path: Path) -> None:
    received = datetime(2026, 7, 5, 22, 30, tzinfo=UTC)  # 00:30 on the 6th in Berlin

    result = classify(tmp_path, chat_says(proposed_times=["13:00"]), received=received)

    assert result.proposed_times == ("2026-07-06T11:00Z",)


def test_a_time_that_does_not_exist_on_the_day_resolves_to_the_next_that_does(
    tmp_path: Path,
) -> None:
    """02:30 does not exist in Berlin on 2027-03-28, the day the clocks go forward."""
    received = datetime(2027, 3, 27, 23, 30, tzinfo=UTC)  # 00:30 on the 28th in Berlin

    result = classify(tmp_path, chat_says(proposed_times=["02:30"]), received=received)

    assert result.proposed_times == ("2027-03-29T00:30Z",)


def test_a_time_shown_twice_on_the_day_the_clocks_go_back_is_the_first_one_after_receipt(
    tmp_path: Path,
) -> None:
    """02:30 is shown at 00:30 UTC (CEST) and at 01:30 UTC (CET) on 2026-10-25 in Berlin."""
    received = datetime(2026, 10, 25, 0, 45, tzinfo=UTC)  # 02:45 CEST

    result = classify(tmp_path, chat_says(proposed_times=["02:30"]), received=received)

    assert result.proposed_times == ("2026-10-25T01:30Z",)


@pytest.mark.parametrize(
    "value", ["13 Uhr", "1 pm", "24:00", "13:60", "13:00 Uhr", "٠١:٠٠", "T13:00"]
)
def test_a_time_of_day_that_is_not_hh_mm_is_unknown_for_that_field_only(
    tmp_path: Path, value: str
) -> None:
    result = classify(tmp_path, chat_says(proposed_times=[value]))

    assert result.proposed_times == "unknown"
    assert result.status == "partial"
    assert result.invalid_fields == ("proposed_times",)
    assert (result.topic, result.item_kind) == ("billing", "appointment_request")


def test_one_time_that_cannot_be_read_makes_the_whole_list_unknown(tmp_path: Path) -> None:
    result = classify(tmp_path, chat_says(proposed_times=["13:00", "um eins"]))

    assert result.proposed_times == "unknown"


# --- a time that names its day is kept as the model resolved it ------------------------------


@pytest.mark.parametrize(
    "body", ["Morgen gegen 13 Uhr?", "Can we say tomorrow around 1 pm?", "Dienstag um 13 Uhr."]
)
def test_a_named_day_stays_that_day_where_the_same_time_with_no_day_is_today(
    tmp_path: Path, body: str
) -> None:
    """Received at 10:00 in Berlin on Monday, 13:00 is still to come today. The model counts
    the named day from the reference time and answers a full date-time for tomorrow, which stays
    tomorrow. The control, the same time of day with no day, is today's."""
    received = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    text = f"Subject s\n\n{body}"

    named = classify(
        tmp_path,
        chat_says(proposed_times=["2026-12-15T13:00:00+01:00"]),
        text=text,
        received=received,
    )
    undated = classify(tmp_path, chat_says(proposed_times=["13:00"]), text=text, received=received)

    assert named.proposed_times == ("2026-12-15T12:00Z",)
    assert named.status == "classified"
    assert undated.proposed_times == ("2026-12-14T12:00Z",)


def test_dated_and_undated_times_are_sorted_together(tmp_path: Path) -> None:
    result = classify(
        tmp_path, chat_says(proposed_times=["2026-12-16T10:00:00+01:00", "13:00", "13:00"])
    )

    assert result.proposed_times == ("2026-12-15T12:00Z", "2026-12-16T09:00Z")


def test_the_prompt_asks_for_hh_mm_with_no_day_and_a_full_date_time_for_a_named_day(
    tmp_path: Path,
) -> None:
    state = seed_state(tmp_path / "state", "{}", "{}")
    with deciding(APPOINTMENT) as decision, standin("inference-local", state) as local:
        backend = HybridClassifier(
            DecisionClassifier(Endpoint(decision.url, "tev1:4b")),
            InferenceClassifier(Endpoint(local.url, "chat-model"), "local"),
        )
        QuarantinedClassifier(backend, TOPIC_LIST, RANGE).classify(TEXT, received=RECEIVED)

    [request] = local.seen
    system = str(request.json["messages"][0]["content"])
    [asked] = re.findall(r'^- "proposed_times": (.*?)(?=^- "|\Z)', system, re.M | re.S)
    definition = " ".join(asked.split())
    assert "HH:MM" in definition
    assert "no day at all" in definition
    assert 'says "tomorrow" or "Friday" names a day: give the full date-time' in definition


# --- a near appointment request is urgent ----------------------------------------------------


@pytest.mark.parametrize("model_urgency", ["normal", "low", "unknown"])
def test_a_time_of_day_makes_the_request_urgent(tmp_path: Path, model_urgency: str) -> None:
    """The production message: tomorrow 13:00 is 21 hours after receipt."""
    result = classify(tmp_path, chat_says(urgency=model_urgency, proposed_times=["13:00"]))

    assert result.urgency == "high"
    assert result.proposed_times == ("2026-12-15T12:00Z",)


def test_a_model_that_says_high_stays_high_for_a_far_request(tmp_path: Path) -> None:
    result = classify(
        tmp_path, chat_says(urgency="high", proposed_times=["2026-12-20T10:00:00+01:00"])
    )

    assert result.urgency == "high"


@pytest.mark.parametrize(
    ("proposed", "urgency"),
    [
        ("2026-12-16T14:31:00+01:00", "high"),  # exactly 48 hours after receipt
        ("2026-12-16T14:32:00+01:00", "normal"),
        ("2026-12-17T15:00:00+01:00", "normal"),  # three days out
    ],
)
def test_the_window_is_48_hours_from_receipt(tmp_path: Path, proposed: str, urgency: str) -> None:
    result = classify(tmp_path, chat_says(proposed_times=[proposed]))

    assert result.urgency == urgency


def test_the_earliest_of_several_times_decides(tmp_path: Path) -> None:
    result = classify(
        tmp_path,
        chat_says(proposed_times=["2026-12-20T10:00:00+01:00", "2026-12-15T10:00:00+01:00"]),
    )

    assert result.urgency == "high"


def test_a_near_deadline_of_an_appointment_request_makes_it_urgent(tmp_path: Path) -> None:
    decided = {**APPOINTMENT, "reply_needed": "yes"}
    chat = chat_says(deadline="2026-12-15T18:00:00+01:00", proposed_times=[])

    assert classify(tmp_path, chat, decided=decided).urgency == "high"


def test_a_near_time_of_another_kind_of_item_is_not_urgent(tmp_path: Path) -> None:
    decided = {**ASKING, "item_kind": "personal"}
    chat = chat_says(deadline="2026-12-15T18:00:00+01:00")

    result = classify(tmp_path, chat, decided=decided)

    assert result.deadline == "2026-12-15T17:00Z"
    assert result.urgency == "normal"


def test_a_request_with_no_time_keeps_the_models_urgency(tmp_path: Path) -> None:
    assert classify(tmp_path, chat_says(proposed_times=[])).urgency == "normal"
    assert classify(tmp_path, chat_says(proposed_times="unknown")).urgency == "normal"


def test_a_time_that_failed_validation_does_not_make_the_request_urgent(tmp_path: Path) -> None:
    result = classify(tmp_path, chat_says(proposed_times=["morgen 13 Uhr"]))

    assert result.proposed_times == "unknown"
    assert result.urgency == "normal"


def test_an_urgency_the_chat_model_did_not_give_is_made_high_and_is_not_invalid(
    tmp_path: Path,
) -> None:
    """The decision model's `low` stands where the chat model leaves urgency out; a near time
    raises it, and the field is valid."""
    result = classify(tmp_path, {"deadline": "unknown", "proposed_times": ["13:00"]})

    assert result.urgency == "high"
    assert result.invalid_fields == ()


# --- through the gate ------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_served_item_has_the_resolved_time_and_high_urgency(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    answer = json.dumps(
        {
            "topic": "billing",
            "reply_needed": "yes",
            "action_requested": "no",
            "deadline": "unknown",
            "item_kind": "appointment_request",
            "urgency": "normal",
            "proposed_times": ["13:00"],
        }
    )
    state = seed_state(tmp_path / "state", answer, answer)
    received = "2026-12-14T13:31:00Z"
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            {
                "id": "m1",
                "from": "bob@example.test",
                "received": received,
                "subject": "Subject m1",
                "body": "Das wäre dann so gegen 13 Uhr?",
            }
        ),
    )
    with standin("inference-local", state) as chat:
        operator = Operator(tmp_path)
        operator.local = chat.url
        with start_gate(
            mail_fixture=fixture, extra_env=operator.env(), now="2026-12-14T14:00:00Z"
        ) as gate:
            async with agent_client(gate) as client:
                [item] = await list_items(client)

    fields = served(item)
    assert fields["proposed_times"] == ["2026-12-15T12:00Z"]
    assert fields["urgency"] == "high"
    assert fields["status"] == "classified"
