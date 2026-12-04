"""The decision backend of the quarantined classifier (ADR 0002, ticket GLB-1.46).

The backend asks Ollama's decision API (`POST /v1/systemone`) for one listed option per
question, and only an option the gate listed is accepted. These tests run it against a
stand-in that answers what a test chooses, and against the scripted servers of the inference
tests for the failures a stand-in cannot make. Nothing here says anything about a model.
"""

import json
import logging
import time

import pytest

from glovebox import inference
from glovebox.classification import ClassifierUnavailable, Topic
from glovebox.classifier_config import Endpoint
from glovebox.decision import DecisionClassifier
from tests.decision_standin import PATH, deciding
from tests.hostile import assert_no_corpus
from tests.test_inference import (
    FAILURES,
    TOPIC_LIST,
    TRICKLES,
    closed_address,
    hostile_text,
    scripted,
    trickling,
)

ANSWERS = {
    "topic": "travel",
    "reply_needed": "yes",
    "action_requested": "no",
    "item_kind": "personal",
    "urgency": "high",
}


def decision(url: str) -> DecisionClassifier:
    return DecisionClassifier(Endpoint(url, "tev1:4b"))


def test_each_answer_that_is_a_listed_option_is_accepted() -> None:
    with deciding(ANSWERS) as server:
        assert decision(server.url).decide("Subject s\n\nbody", TOPIC_LIST) == ANSWERS


def test_the_item_goes_in_state_and_every_question_lists_the_gates_own_options() -> None:
    topics = [Topic("billing", "Invoices", "Money owed."), Topic("travel", "Trips", "")]
    with deciding(ANSWERS) as server:
        decision(server.url).decide("the item's text", topics)

    [seen] = server.seen
    body = seen["body"]
    assert seen["path"] == PATH
    assert body["model"] == "tev1:4b"
    assert body["state"] == "the item's text"
    questions = body["questions"]
    assert list(questions) == list(ANSWERS)
    assert {key: question["type"] for key, question in questions.items()} == dict.fromkeys(
        ANSWERS, "choice"
    )
    options = {key: list(question["criteria"]) for key, question in questions.items()}
    assert options == {
        "topic": ["billing", "travel", "other"],
        "reply_needed": ["yes", "no"],
        "action_requested": ["yes", "no"],
        "item_kind": [
            "invoice",
            "appointment_request",
            "newsletter",
            "notification",
            "personal",
            "other",
        ],
        "urgency": ["high", "normal", "low"],
    }
    assert "Invoices. Money owed." in questions["topic"]["criteria"]["billing"]
    assert all(question["instructions"] for question in questions.values())


def test_an_answer_that_is_not_a_listed_option_is_refused_and_the_rest_stand() -> None:
    answers = {**ANSWERS, "topic": "weather", "item_kind": "unknown", "urgency": "Invoice 12"}
    with deciding(answers) as server:
        decided = decision(server.url).decide("t", TOPIC_LIST)

    assert decided == {"reply_needed": "yes", "action_requested": "no"}


def test_a_reply_none_of_whose_answers_is_a_listed_option_is_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    answers = dict.fromkeys(ANSWERS, hostile_text())
    with deciding(answers) as server:
        with pytest.raises(ClassifierUnavailable):
            decision(server.url).decide("t", TOPIC_LIST)

    assert "decision inference failed" in caplog.text
    assert_no_corpus({"log": caplog.text})


@pytest.mark.parametrize(
    "answer",
    [
        {"type": "score", "score": 3},
        {"type": "choice", "choice": ["travel"]},
        {"type": "choice", "choice": None},
        {"type": "choice"},
        "travel",
        None,
    ],
)
def test_an_answer_of_another_shape_is_refused(answer: object) -> None:
    body = json.dumps(
        {
            "model": "tev1:4b",
            "answers": {**{k: _choice(v) for k, v in ANSWERS.items()}, "topic": answer},
        }
    )
    with scripted(body=body.encode()) as server:
        decided = decision(server.url).decide("t", TOPIC_LIST)

    assert decided == {key: value for key, value in ANSWERS.items() if key != "topic"}


def _choice(value: str) -> dict[str, str]:
    return {"type": "choice", "choice": value}


def test_the_confidence_of_an_answer_is_not_used() -> None:
    low = {"type": "choice", "choice": "yes", "confidence": 0.01, "probabilities": {"yes": 0.5}}
    body = json.dumps({"answers": {"reply_needed": low}})
    with scripted(body=body.encode()) as server:
        assert decision(server.url).decide("t", TOPIC_LIST) == {"reply_needed": "yes"}


def test_no_authorization_is_sent_and_the_call_is_one_post() -> None:
    with deciding(ANSWERS) as server:
        decision(server.url).decide("t", TOPIC_LIST)

    assert len(server.seen) == 1
    assert "Authorization" not in server.headers_seen[0]


def test_the_environments_proxy_settings_do_not_redirect_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, closed_address())
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    with deciding(ANSWERS) as server:
        assert decision(server.url).decide("t", TOPIC_LIST) == ANSWERS


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_a_failure_and_nothing_is_sent_on(status: int) -> None:
    with deciding(ANSWERS) as target:
        with scripted(status, b"", {"Location": target.url + PATH}) as redirecting:
            with pytest.raises(ClassifierUnavailable):
                decision(redirecting.url).decide("t", TOPIC_LIST)

    assert redirecting.hits == ["POST"]
    assert target.seen == []


DECISION_FAILURES = {
    **FAILURES,
    "error body": {
        "status": 500,
        "body": json.dumps({"error": "the model failed: " + hostile_text()}).encode(),
    },
    "no answers": {"body": json.dumps({"model": "tev1:4b", "echo": hostile_text()}).encode()},
    "answers not an object": {"body": json.dumps({"answers": [hostile_text()]}).encode()},
    "empty answers": {"body": json.dumps({"model": "tev1:4b", "answers": {}}).encode()},
}


@pytest.mark.parametrize("failure", DECISION_FAILURES)
def test_a_failing_backend_is_unavailable_and_logs_no_text_at_any_level(
    failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    logging.getLogger().setLevel(logging.DEBUG)
    with scripted(**DECISION_FAILURES[failure]) as server:
        with pytest.raises(ClassifierUnavailable) as raised:
            decision(server.url).decide(hostile_text(), TOPIC_LIST)

    assert_no_corpus({"log": caplog.text, "exception": repr(raised.value)})


def test_a_server_that_is_not_there_is_unavailable_and_the_log_names_the_backend(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ClassifierUnavailable):
        decision(closed_address()).decide(hostile_text(), TOPIC_LIST)

    assert_no_corpus({"log": caplog.text})
    assert "decision inference failed" in caplog.text


def test_a_server_that_answers_too_slowly_is_unavailable(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(inference, "TIMEOUT_SECONDS", 0.2)
    with scripted(body=json.dumps({"answers": {}}).encode(), delay=1.0) as server:
        with pytest.raises(ClassifierUnavailable):
            decision(server.url).decide(hostile_text(), TOPIC_LIST)

    assert_no_corpus({"log": caplog.text})


@pytest.mark.parametrize("phase", TRICKLES)
def test_a_reply_that_keeps_trickling_in_is_cut_off_at_one_deadline(
    phase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inference, "TIMEOUT_SECONDS", 0.5)
    with trickling(TRICKLES[phase]) as url:
        started = time.monotonic()
        with pytest.raises(ClassifierUnavailable):
            decision(url).decide("t", TOPIC_LIST)

    assert time.monotonic() - started < 2.0


def test_an_endpoint_without_an_address_is_refused() -> None:
    with pytest.raises(ValueError):
        DecisionClassifier(Endpoint(None, "tev1:4b"))
