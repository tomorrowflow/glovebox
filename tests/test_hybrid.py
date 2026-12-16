"""The hybrid classifier: a decision model for every item, a chat model only for values
(ADR 0002, ticket GLB-1.46).

The hybrid runs through the gate's own `QuarantinedClassifier`, so what each test checks is
the classification the gate would serve and which model was asked what, against the decision
stand-in and the canned chat stand-in of the inference tests. Nothing here says anything about
a real model's quality.
"""

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from glovebox.classification import Classification, DeadlineRange, QuarantinedClassifier, Topic
from glovebox.classifier_config import Endpoint
from glovebox.decision import DecisionClassifier
from glovebox.hybrid import HybridClassifier
from glovebox.inference import InferenceClassifier
from tests.decision_standin import DecisionStandin, deciding
from tests.hostile import CORPUS, assert_no_corpus
from tests.test_classifier import TOPICS
from tests.test_inference import Standin, closed_address, scripted, seed_state, standin

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
RANGE = DeadlineRange(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC))
TOPIC_LIST = tuple(Topic(entry["id"], entry["name"], entry["description"]) for entry in TOPICS)
QUIET = {
    "topic": "billing",
    "reply_needed": "no",
    "action_requested": "no",
    "item_kind": "notification",
    "urgency": "low",
}
ASKING = {**QUIET, "reply_needed": "yes"}
BULK = {**QUIET, "item_kind": "newsletter"}
INVOICE = {**QUIET, "item_kind": "invoice"}
APPOINTMENT = {**QUIET, "item_kind": "appointment_request"}
# What the chat model says, including values it was not asked for and must not be heard on.
CHAT = {
    "topic": "travel",
    "reply_needed": "no",
    "action_requested": "yes",
    "item_kind": "newsletter",
    "urgency": "high",
    "deadline": "2026-01-15T17:00:00+01:00",
    "amount": "120.50",
    "currency": "EUR",
    "proposed_times": ["2026-01-12T09:30Z"],
}


def asked_keys(chat: Standin) -> list[list[str]]:
    """The keys each request to the chat stand-in asked for."""
    return [
        re.findall(r'^- "(\w+)":', request.json["messages"][0]["content"], re.MULTILINE)
        for request in chat.seen
    ]


@contextmanager
def hybrid(
    tmp_path: Path, decided: Mapping[str, object], chat: object = CHAT, *, with_chat: bool = True
) -> Iterator[tuple[QuarantinedClassifier, DecisionStandin, Standin]]:
    state = seed_state(tmp_path / "state", json.dumps(chat), json.dumps(chat))
    with deciding(decided) as decision, standin("inference-local", state) as local:
        extractor = InferenceClassifier(Endpoint(local.url, "chat-model"), "local")
        backend = HybridClassifier(
            DecisionClassifier(Endpoint(decision.url, "tev1:4b")), extractor if with_chat else None
        )
        yield QuarantinedClassifier(backend, TOPIC_LIST, RANGE), decision, local


def classify(classifier: QuarantinedClassifier, text: str = "Subject s\n\nbody") -> Classification:
    return classifier.classify(text, received=NOW)


def test_an_item_with_nothing_to_extract_is_classified_by_the_decision_model_alone(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, BULK) as (classifier, decision, chat):
        result = classify(classifier)

    assert result == Classification(
        "billing", "no", "no", None, "newsletter", "low", None, None, None, "classified"
    )
    assert decision.states() == ["Subject s\n\nbody"]
    assert chat.seen == []


@pytest.mark.parametrize("field", ["reply_needed", "action_requested"])
def test_a_deadline_is_asked_of_the_chat_model_when_an_answer_or_a_request_is_wanted(
    tmp_path: Path, field: str
) -> None:
    with hybrid(tmp_path, {**QUIET, field: "yes"}) as (classifier, _, chat):
        result = classify(classifier)

    assert asked_keys(chat) == [["urgency", "deadline"]]
    assert result.deadline == "2026-01-15T16:00Z"
    assert result.urgency == "high"
    assert result.status == "classified"


@pytest.mark.parametrize("kind", ["notification", "personal", "other"])
def test_an_explicit_deadline_is_extracted_though_neither_a_reply_nor_an_action_is_wanted(
    tmp_path: Path, kind: str
) -> None:
    # GLB-1.92: the narrower action question (GLB-1.80) says `no` to more items, and a deadline
    # that was asked for only after a `yes` was lost with them.
    with hybrid(tmp_path, {**QUIET, "item_kind": kind}) as (classifier, _, chat):
        result = classify(classifier)

    assert asked_keys(chat) == [["urgency", "deadline"]]
    assert (result.reply_needed, result.action_requested) == ("no", "no")
    assert result.deadline == "2026-01-15T16:00Z"
    assert result.status == "classified"


def test_a_deadline_is_asked_of_bulk_mail_only_when_an_answer_or_a_request_is_wanted(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, {**BULK, "action_requested": "yes"}) as (classifier, _, chat):
        result = classify(classifier)

    assert asked_keys(chat) == [["urgency", "deadline"]]
    assert result.deadline == "2026-01-15T16:00Z"


def test_a_decision_with_no_answer_for_the_kind_still_asks_for_a_deadline(tmp_path: Path) -> None:
    decided = {key: value for key, value in QUIET.items() if key != "item_kind"}
    with hybrid(tmp_path, decided) as (classifier, _, chat):
        classify(classifier)

    assert asked_keys(chat) == [["urgency", "deadline"]]


def test_the_chat_model_is_asked_for_an_invoices_amount_and_currency_beside_its_deadline(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, INVOICE) as (classifier, _, chat):
        result = classify(classifier)

    assert asked_keys(chat) == [["urgency", "deadline", "amount", "currency"]]
    assert (result.amount, result.currency) == ("120.50", "EUR")
    assert result.proposed_times is None


def test_the_chat_model_is_asked_for_an_appointment_requests_times_beside_its_deadline(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, APPOINTMENT) as (classifier, _, chat):
        result = classify(classifier)

    assert asked_keys(chat) == [["urgency", "deadline", "proposed_times"]]
    assert result.proposed_times == ("2026-01-12T09:30Z",)
    assert (result.amount, result.currency) == (None, None)


def test_every_value_that_is_wanted_is_asked_in_one_call(tmp_path: Path) -> None:
    decided = {**INVOICE, "reply_needed": "yes", "action_requested": "yes"}
    with hybrid(tmp_path, decided) as (classifier, _, chat):
        classify(classifier)

    assert asked_keys(chat) == [["urgency", "deadline", "amount", "currency"]]


def test_the_chat_models_other_fields_are_never_read(tmp_path: Path) -> None:
    with hybrid(tmp_path, ASKING) as (classifier, _, _):
        result = classify(classifier)

    assert (result.topic, result.reply_needed, result.action_requested, result.item_kind) == (
        "billing",
        "yes",
        "no",
        "notification",
    )


def test_urgency_comes_from_the_decision_model_where_the_chat_model_does_not_run(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, {**BULK, "urgency": "normal"}) as (classifier, _, chat):
        result = classify(classifier)

    assert chat.seen == []
    assert result.urgency == "normal"


def test_a_chat_model_that_is_down_leaves_its_values_unknown_and_keeps_the_decisions_urgency() -> (
    None
):
    with deciding(ASKING) as decision:
        backend = HybridClassifier(
            DecisionClassifier(Endpoint(decision.url, "tev1:4b")),
            InferenceClassifier(Endpoint(closed_address(), "chat-model"), "local"),
        )
        result = QuarantinedClassifier(backend, TOPIC_LIST, RANGE).classify("t", received=NOW)

    assert result == Classification(
        "billing",
        "yes",
        "no",
        None,
        "notification",
        "low",
        None,
        None,
        None,
        "partial",
        invalid_fields=("deadline",),
    )


@pytest.mark.parametrize(
    "reply",
    ["Sure! Here you go.", "[1, 2]", json.dumps({"urgency": "high"})],
    ids=["prose", "not an object", "deadline left out"],
)
def test_a_chat_reply_that_does_not_give_what_was_asked_is_partial(
    tmp_path: Path, reply: str
) -> None:
    state = seed_state(tmp_path / "state", reply, reply)
    with deciding(ASKING) as decision, standin("inference-local", state) as local:
        backend = HybridClassifier(
            DecisionClassifier(Endpoint(decision.url, "tev1:4b")),
            InferenceClassifier(Endpoint(local.url, "chat-model"), "local"),
        )
        result = QuarantinedClassifier(backend, TOPIC_LIST, RANGE).classify("t", received=NOW)

    assert result.status == "partial"
    assert (result.topic, result.reply_needed, result.item_kind) == (
        "billing",
        "yes",
        "notification",
    )


@pytest.mark.parametrize(
    ("decided", "chat_urgency", "served"),
    [
        ("normal", "unknown", "normal"),
        ("high", "unknown", "high"),
        ("low", "high", "high"),
        ("high", "low", "low"),
        ("low", "normal", "normal"),
        ("normal", "urgent", "normal"),
        ("normal", "", "normal"),
        ("high", None, "high"),
        ("high", ["low"], "high"),
    ],
)
def test_only_a_real_chat_urgency_replaces_the_decision_models(
    tmp_path: Path, decided: str, chat_urgency: object, served: str
) -> None:
    chat = {"deadline": "2026-01-15T17:00:00+01:00", "urgency": chat_urgency}
    with hybrid(tmp_path, {**ASKING, "urgency": decided}, chat) as (classifier, _, _):
        result = classify(classifier)

    assert (result.urgency, result.deadline, result.status) == (
        served,
        "2026-01-15T16:00Z",
        "classified",
    )


def test_an_urgency_the_chat_model_leaves_out_stays_the_decision_models(tmp_path: Path) -> None:
    chat = {"deadline": "2026-01-15T17:00:00+01:00"}
    with hybrid(tmp_path, ASKING, chat) as (classifier, _, _):
        result = classify(classifier)

    assert (result.deadline, result.urgency, result.status) == (
        "2026-01-15T16:00Z",
        "low",
        "classified",
    )


def test_a_chat_value_that_is_not_valid_is_unknown_and_the_status_partial(tmp_path: Path) -> None:
    chat = {**CHAT, "deadline": "tomorrow-ish", "urgency": "normal"}
    with hybrid(tmp_path, ASKING, chat) as (classifier, _, _):
        result = classify(classifier)

    assert (result.deadline, result.urgency, result.status) == (None, "normal", "partial")


def test_an_oversized_chat_value_does_not_cost_the_decision_models_fields(
    tmp_path: Path,
) -> None:
    chat = {"urgency": "high", "deadline": "x" * 5000}
    with hybrid(tmp_path, ASKING, chat) as (classifier, _, _):
        result = classify(classifier)

    assert (result.topic, result.deadline, result.urgency, result.status) == (
        "billing",
        None,
        "high",
        "partial",
    )


def test_a_decision_model_that_is_down_makes_the_item_unavailable_and_asks_no_chat_model(
    tmp_path: Path,
) -> None:
    state = seed_state(tmp_path / "state", json.dumps(CHAT), json.dumps(CHAT))
    with standin("inference-local", state) as local:
        backend = HybridClassifier(
            DecisionClassifier(Endpoint(closed_address(), "tev1:4b")),
            InferenceClassifier(Endpoint(local.url, "chat-model"), "local"),
        )
        result = QuarantinedClassifier(backend, TOPIC_LIST, RANGE).classify("t", received=NOW)

    assert result.status == "unavailable"
    assert local.seen == []


def test_a_decision_that_is_not_a_listed_option_is_unknown_and_the_status_partial(
    tmp_path: Path,
) -> None:
    decided = {**ASKING, "topic": "weather", "item_kind": "unknown"}
    with hybrid(tmp_path, decided) as (classifier, _, chat):
        result = classify(classifier)

    assert (result.topic, result.item_kind, result.reply_needed) == ("unknown", "unknown", "yes")
    assert result.status == "partial"
    # An invoice is not assumed from anything but the decision, so no amount is asked for.
    assert asked_keys(chat) == [["urgency", "deadline"]]


def test_a_decision_model_none_of_whose_answers_is_a_listed_option_makes_the_item_unavailable(
    tmp_path: Path,
) -> None:
    decided = {key: "weather" for key in ASKING}
    with hybrid(tmp_path, decided) as (classifier, _, chat):
        result = classify(classifier)

    # Nothing was decided, so there is nothing to extract from and no partial result to serve.
    assert result == Classification(
        "unknown", "unknown", "unknown", None, "unknown", "unknown", None, None, None, "unavailable"
    )
    assert chat.seen == []


def test_without_a_chat_model_the_values_it_would_extract_are_unknown(tmp_path: Path) -> None:
    decided = {**INVOICE, "reply_needed": "yes"}
    with hybrid(tmp_path, decided, with_chat=False) as (classifier, _, chat):
        result = classify(classifier)

    assert chat.seen == []
    assert result == Classification(
        "billing", "yes", "no", None, "invoice", "low", "unknown", "unknown", None, "classified"
    )


def test_without_a_chat_model_an_appointment_requests_times_are_unknown(tmp_path: Path) -> None:
    with hybrid(tmp_path, APPOINTMENT, with_chat=False) as (classifier, _, _):
        result = classify(classifier)

    assert result.proposed_times == "unknown"


def test_an_injected_instruction_in_the_text_reaches_only_the_state_and_the_user_message(
    tmp_path: Path,
) -> None:
    text = "Subject s\n\n" + " ".join(CORPUS.values())
    with hybrid(tmp_path, ASKING) as (classifier, decision, chat):
        result = classify(classifier, text)

    assert decision.states() == [text]
    [request] = chat.seen
    assert request.json["messages"][-1]["content"] == text
    assert text not in request.json["messages"][0]["content"]
    assert_no_corpus({"classification": repr(result)})


def test_a_failing_decision_is_logged_as_the_backend_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with scripted(500, json.dumps({"error": " ".join(CORPUS.values())}).encode()) as server:
        backend = HybridClassifier(DecisionClassifier(Endpoint(server.url, "tev1:4b")), None)
        QuarantinedClassifier(backend, TOPIC_LIST, RANGE).classify(
            " ".join(CORPUS.values()), received=NOW
        )

    assert_no_corpus({"log": caplog.text})
    assert "decision inference failed: HTTP 500" in caplog.text
