"""The models that read the operator's own messages for a promise (ADR 0002, GLB-1.69).

Through the gate's own `QuarantinedClassifier`, against the decision stand-in and the canned chat
stand-in of the inference tests: which model is asked what, with what text and what reference
time, and what the gate would store of the answer. Nothing here says anything about a real
model's quality.
"""

import dataclasses
import inspect
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from glovebox.classification import (
    ClassifierUnavailable,
    Commitment,
    CommitmentClassifier,
    DeadlineRange,
    QuarantinedClassifier,
    Reference,
    SentReference,
    Topic,
)
from glovebox.classifier_config import Endpoint
from glovebox.decision import DecisionClassifier
from glovebox.hybrid import HybridClassifier
from glovebox.inference import InferenceClassifier
from tests.decision_standin import DecisionStandin, deciding
from tests.test_inference import Standin, closed_address, seed_state, standin

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SENT = datetime(2026, 1, 9, 23, 30, tzinfo=UTC)  # already the next day in Berlin
RANGE = DeadlineRange(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC))
TEXT = "I will send you the contract tomorrow at 09:00"
PROMISE = {"commitment": "yes", "due": "2026-01-15T17:00:00+01:00"}
DUE = "2026-01-15T16:00Z"


def asked_keys(chat: Standin) -> list[list[str]]:
    """The keys each request to the chat stand-in asked for."""
    return [
        re.findall(r'^- "(\w+)":', request.json["messages"][0]["content"], re.MULTILINE)
        for request in chat.seen
    ]


def read(classifier: QuarantinedClassifier, text: str = TEXT) -> Commitment:
    return classifier.classify_outgoing(text, NOW, sent=SENT)


@contextmanager
def chat_alone(tmp_path: Path, reply: object) -> Iterator[tuple[QuarantinedClassifier, Standin]]:
    state = seed_state(tmp_path / "state", json.dumps(reply), json.dumps(reply))
    with standin("inference-local", state) as chat:
        backend = InferenceClassifier(Endpoint(chat.url, "chat-model"), "local")
        yield QuarantinedClassifier(backend, (), RANGE), chat


@contextmanager
def hybrid(
    tmp_path: Path,
    decided: Mapping[str, object],
    reply: object = PROMISE,
    *,
    with_chat: bool = True,
) -> Iterator[tuple[QuarantinedClassifier, DecisionStandin, Standin]]:
    state = seed_state(tmp_path / "state", json.dumps(reply), json.dumps(reply))
    with deciding(decided) as decision, standin("inference-local", state) as chat:
        extractor = InferenceClassifier(Endpoint(chat.url, "chat-model"), "local")
        backend = HybridClassifier(
            DecisionClassifier(Endpoint(decision.url, "tev1:4b")), extractor if with_chat else None
        )
        yield QuarantinedClassifier(backend, (), RANGE), decision, chat


def test_the_commitment_interface_has_no_other_input_and_a_failing_one_changes_nothing() -> None:
    assert list(inspect.signature(CommitmentClassifier.commitment).parameters) == [
        "self",
        "text",
        "reference",
    ]
    assert [field.name for field in dataclasses.fields(SentReference)] == ["received", "zone"]
    assert [field.name for field in dataclasses.fields(Commitment)] == [
        "commitment",
        "due",
        "status",
        "refused",
    ]
    seen: list[str] = []

    class Recording:
        def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
            raise AssertionError("an outgoing message is no item")

        def commitment(self, text: str, reference: Reference) -> str:
            seen.append(text)
            if text == "down":
                raise ClassifierUnavailable
            if text == "broken":
                raise ValueError(text)
            return json.dumps({"commitment": "no"})

    quarantine = QuarantinedClassifier(Recording(), (), RANGE)

    results = [read(quarantine, text) for text in ("down", "broken", "fine")]

    assert [result.status for result in results] == ["unavailable", "unavailable", "classified"]
    assert seen == ["down", "broken", "fine"]


def test_a_backend_that_cannot_read_messages_of_the_operator_leaves_them_unavailable() -> None:
    class ItemsOnly:
        def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
            raise AssertionError("an outgoing message is no item")

    assert read(QuarantinedClassifier(ItemsOnly(), (), RANGE)) == Commitment(
        "unknown", None, "unavailable"
    )


# --- the chat model alone -----------------------------------------------------------------------


def test_the_chat_model_alone_is_asked_for_the_commitment_and_its_due_time(tmp_path: Path) -> None:
    with chat_alone(tmp_path, PROMISE) as (classifier, chat):
        result = read(classifier)

    assert result == Commitment("yes", DUE, "classified")
    assert asked_keys(chat) == [["commitment", "due"]]
    assert chat.texts() == [TEXT]  # the message is the whole of the user turn


def test_the_chat_request_carries_the_time_the_message_was_sent_in_the_operators_zone(
    tmp_path: Path,
) -> None:
    with chat_alone(tmp_path, PROMISE) as (classifier, chat):
        read(classifier)

    [request] = chat.seen
    system = request.json["messages"][0]["content"]
    assert "sent at 2026-01-10T00:30:00+01:00 in the time zone Europe/Berlin." in system
    assert "received" not in system


# --- the decision model and the chat model --------------------------------------------------------


def test_the_decision_model_alone_decides_whether_a_message_promises_something(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, {"commitment": "no"}) as (classifier, decision, chat):
        result = read(classifier)

    assert result == Commitment("no", None, "classified")
    assert decision.states() == [TEXT]
    assert list(decision.seen[0]["body"]["questions"]) == ["commitment"]
    assert chat.seen == []  # nothing to write out for a message that promises nothing


def test_the_chat_model_is_asked_for_the_due_time_only_after_a_yes(tmp_path: Path) -> None:
    with hybrid(tmp_path, {"commitment": "yes"}) as (classifier, _, chat):
        result = read(classifier)

    assert result == Commitment("yes", DUE, "classified")
    assert asked_keys(chat) == [["due"]]
    assert chat.texts() == [TEXT]
    [request] = chat.seen
    assert "sent at 2026-01-10T00:30:00+01:00" in request.json["messages"][0]["content"]


def test_with_no_chat_model_a_yes_has_no_known_due_time(tmp_path: Path) -> None:
    with hybrid(tmp_path, {"commitment": "yes"}, with_chat=False) as (classifier, _, _):
        result = read(classifier)

    assert result == Commitment("yes", None, "classified")


def test_a_chat_model_that_cannot_answer_leaves_the_due_time_unknown(tmp_path: Path) -> None:
    with hybrid(tmp_path, {"commitment": "yes"}, reply="not json") as (classifier, _, _):
        result = read(classifier)

    assert result == Commitment("yes", None, "partial")


def test_the_chat_models_own_answer_to_the_commitment_is_not_heard_after_the_decision(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, {"commitment": "no"}, reply={**PROMISE, "commitment": "yes"}) as (
        classifier,
        _,
        _,
    ):
        result = read(classifier)

    assert result == Commitment("no", None, "classified")


def test_a_decision_model_that_is_down_leaves_the_message_unavailable(tmp_path: Path) -> None:
    decision = DecisionClassifier(Endpoint(closed_address(), "tev1:4b"))
    classifier = QuarantinedClassifier(HybridClassifier(decision, None), (), RANGE)

    assert read(classifier) == Commitment("unknown", None, "unavailable")


def test_a_decision_answer_that_is_not_a_listed_option_leaves_the_message_unavailable(
    tmp_path: Path,
) -> None:
    with hybrid(tmp_path, {"commitment": "perhaps"}) as (classifier, _, chat):
        result = read(classifier)

    assert result == Commitment("unknown", None, "unavailable")
    assert chat.seen == []


@pytest.mark.parametrize("text", ["", "Zero ​width ‮ evil \U0001f600 " * 200])
def test_any_text_is_fitted_to_the_decision_models_context(tmp_path: Path, text: str) -> None:
    with hybrid(tmp_path, {"commitment": "no"}) as (classifier, decision, _):
        result = read(classifier, text)

    assert result.status in ("classified", "unavailable")
    assert len(decision.seen) <= 1
