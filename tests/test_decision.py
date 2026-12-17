"""The decision backend of the quarantined classifier (ADR 0002, ticket GLB-1.46).

The backend asks Ollama's decision API (`POST /v1/systemone`) for one listed option per
question, and only an option the gate listed is accepted. These tests run it against a
stand-in that answers what a test chooses, and against the scripted servers of the inference
tests for the failures a stand-in cannot make. Nothing here says anything about a model.
"""

import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any

import pytest

from glovebox import inference
from glovebox.classification import ClassifierRefused, ClassifierUnavailable, Topic
from glovebox.classifier_config import Endpoint
from glovebox.decision import DecisionClassifier, questions
from tests.decision_standin import PATH, DecisionStandin, deciding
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


def test_the_action_question_names_what_is_asked_and_what_is_not() -> None:
    """The labelling convention of `docs/classification-quality.md` as the model reads it: a
    request is for something other than an answer, and mail that only informs asks for nothing
    (GLB-1.80: such mail was counted as a request, and so as an open `of_me` commitment)."""
    asked = questions(TOPIC_LIST)["action_requested"]

    assert "more than a reply" in asked["instructions"]
    for asked_for in ("pay", "return", "add", "unlock", "approve", "send a file"):
        assert asked_for in asked["criteria"]["yes"]
    no = asked["criteria"]["no"]
    for left_out in ("bulk mail", "notice that only informs"):
        assert left_out in no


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


LONG_ITEM = "Subject long\n\n" + "A sentence of an item that goes on and on. " * 400  # 17,000 chars


def refused_by_ollama(server_url: str, state: str) -> tuple[int, str]:
    """The status and the error message of a decision request sent to the stand-in as it is."""
    request = urllib.request.Request(
        server_url + PATH,
        json.dumps({"model": "tev1:4b", "state": state, "questions": {}}).encode(),
        {"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as raised:
        urllib.request.urlopen(request)
    return raised.value.code, json.loads(raised.value.read())["error"]


def test_the_stand_in_refuses_a_prompt_over_its_context_as_ollama_does() -> None:
    with deciding(ANSWERS, context=2048) as server:
        status, error = refused_by_ollama(server.url, LONG_ITEM)

    assert status == 400
    assert error == "prompt 0 has 5739 tokens; expected 1–2048 (input is never truncated)"


# One token a character, as links, base64 and tracking URLs come close to: the gate's estimate
# (two ASCII characters a token) lets this much through and Ollama refuses it.
DENSE = 1.0
DENSE_ITEM = "Subject links\n\n" + "https://t.example/c?u=Zm9v&x=" * 500  # 14,000 chars


def test_an_item_ollama_refuses_as_too_long_is_cut_by_the_measured_ratio_and_sent_once_more(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    item = "SECRETITEM " + DENSE_ITEM
    with deciding(ANSWERS, context=8192, chars_per_token=DENSE) as server:
        assert decision(server.url).decide(item, TOPIC_LIST) == ANSWERS

    first, second = server.states()
    assert item.startswith(first) and first.startswith(second) and 0 < len(second) < len(first)
    # The first call was refused as too long and is not logged as a failure.
    assert "SECRETITEM" not in caplog.text and "HTTP 400" not in caplog.text


def test_the_retry_keeps_the_start_of_the_item_and_most_of_what_fits() -> None:
    with deciding(ANSWERS, context=8192, chars_per_token=DENSE) as server:
        decision(server.url).decide(DENSE_ITEM, TOPIC_LIST)

    _, second = server.states()
    # The room is the context less the questions: the cut must keep a good share of it.
    assert len(second) > 8192 // 2


def test_the_questions_are_part_of_the_measured_prompt_and_the_retry_leaves_room_for_them() -> None:
    # Questions that take a good part of the context (the estimate leaves them their room, and
    # a dense item the rest): cutting only the item's share of the ratio would leave it over.
    topics = described_topics(30, 100)
    with deciding(ANSWERS, context=8192, chars_per_token=DENSE) as server:
        decision(server.url).decide(DENSE_ITEM, topics)

    first, second = server.states()
    assert 0 < len(second) < len(first)
    assert len(json.dumps(sent_questions(server))) > 2500


def logged_refusals(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The diagnostic lines of the decision backend about a call that was refused."""
    return [r.getMessage() for r in caplog.records if "inference failed: HTTP" in r.getMessage()]


LENGTH_LINE = "decision inference failed: HTTP 400: context length"


def test_questions_that_alone_take_more_than_the_measured_room_leave_the_item_refused(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    message = "prompt 0 has 100000 tokens; expected 1–100 (input is never truncated)"
    with scripted(400, json.dumps({"error": message}).encode()) as server:
        with pytest.raises(ClassifierRefused):
            decision(server.url).decide("SECRETITEM " + DENSE_ITEM, TOPIC_LIST)

    # Not a cut from the end of the item, and no second call without room for it.
    assert server.hits == ["POST", "POST"]
    assert logged_refusals(caplog) == [LENGTH_LINE]
    assert "SECRETITEM" not in caplog.text and "100000" not in caplog.text


@pytest.mark.parametrize(
    "message",
    [
        "prompt 0 has 11050 tokens; expected 1–8192 (input is never truncated)",
        "prompt has 11050 tokens; expected 1-8192 (input is never truncated)",
    ],
)
def test_an_item_that_still_does_not_fit_is_refused_after_one_more_try_with_one_fixed_line(
    message: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with scripted(400, json.dumps({"error": message}).encode()) as server:
        with pytest.raises(ClassifierRefused) as raised:
            decision(server.url).decide("SECRETITEM " + DENSE_ITEM, TOPIC_LIST)

    # The question about the context, the call, and the one more try with a shorter state.
    assert server.hits == ["POST", "POST", "POST"]
    # One line for the refusal, not one per try, and none of the message's numbers. (The stand-in
    # refuses the question about the context too, which is logged as it always is.)
    assert logged_refusals(caplog) == [LENGTH_LINE]
    assert "11050" not in caplog.text and "8192" not in caplog.text
    assert_no_corpus({"log": caplog.text, "exception": repr(raised.value)})


def test_a_refit_that_ollama_answers_with_a_server_error_is_not_refused_for_good(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The cut is sent once more, and a failure worth asking again stays one."""
    caplog.set_level(logging.DEBUG)
    with deciding(
        ANSWERS,
        context=8192,
        chars_per_token=DENSE,
        refuse=lambda state: (500, b"") if len(state) < 14_000 else None,
    ) as server:
        with pytest.raises(ClassifierUnavailable) as raised:
            decision(server.url).decide(DENSE_ITEM, TOPIC_LIST)

    assert not isinstance(raised.value, ClassifierRefused)
    assert len(server.seen) == 2
    assert "decision inference failed: HTTP 500" in caplog.text


def test_a_refit_that_ollama_refuses_some_other_way_is_refused_for_good_with_one_fixed_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    echo = error_body("invalid character in state SECRETITEM 7731905524")
    with deciding(
        ANSWERS,
        context=8192,
        chars_per_token=DENSE,
        refuse=lambda state: (400, echo) if len(state) < 14_000 else None,
    ) as server:
        with pytest.raises(ClassifierRefused):
            decision(server.url).decide("SECRETITEM " + DENSE_ITEM, TOPIC_LIST)

    assert len(server.seen) == 2
    assert logged_refusals(caplog) == ["decision inference failed: HTTP 400: request not readable"]
    assert "SECRETITEM" not in caplog.text and "7731905524" not in caplog.text


def error_body(message: str) -> bytes:
    return json.dumps({"error": message}).encode()


@pytest.mark.parametrize(
    ("body", "category"),
    [
        (error_body("prompt 0 has 100 tokens; expected 1–8192"), "context length"),
        (error_body("the input exceeds the context window"), "context length"),
        (
            error_body("invalid character 'x' looking for beginning of value"),
            "request not readable",
        ),
        (error_body("json: cannot unmarshal string into Go value"), "request not readable"),
        (error_body("model 'tev1' not found"), "model not found"),
        (error_body("state is required"), "field missing or empty"),
        (error_body("questions must not be empty"), "field missing or empty"),
        (error_body("this model does not support decisions"), "not supported"),
        (error_body("the model failed"), "error not recognized"),
        (b"not json", "body not recognized"),
        (json.dumps({"detail": "x"}).encode(), "body not recognized"),
        (json.dumps({"error": ["a"]}).encode(), "body not recognized"),
        (b"", "no body"),
    ],
)
def test_a_400_that_is_not_recoverable_is_refused_for_good_with_one_fixed_line(
    body: bytes, category: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Asking again changes nothing: the same text under the same model gets the same refusal
    (ADR 0002). One line names a category the gate wrote itself, and the call is not repeated."""
    caplog.set_level(logging.DEBUG)
    with scripted(400, body) as server:
        with pytest.raises(ClassifierRefused):
            decision(server.url).decide("t", TOPIC_LIST)

    assert server.hits == ["POST", "POST"]  # the context, then the decision: no second try
    assert logged_refusals(caplog) == [f"decision inference failed: HTTP 400: {category}"]


@pytest.mark.parametrize(
    "echo",
    [
        # Words of the gate's own vocabulary around a synthetic secret: nothing of it may reach
        # the log, whichever category it makes.
        "invalid character in state: the code is 482913 and the key is sk-test-7731905524",
        "model not found, the input has 7731905524 tokens expected 1-482913 near 'SECRETITEM'",
        "state is required: SECRETITEM said the password is 7731905524",
        "prompt 0 has 7731905524 tokens; expected 1–482913 (SECRETITEM is never truncated)",
    ],
)
def test_what_a_400_echoes_of_the_request_never_reaches_the_log(
    echo: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with scripted(400, error_body(echo)) as server:
        with pytest.raises(ClassifierRefused) as raised:
            decision(server.url).decide("SECRETITEM 7731905524", TOPIC_LIST)

    [line] = logged_refusals(caplog)
    assert line in {
        f"decision inference failed: HTTP 400: {category}"
        for category in (
            "context length",
            "request not readable",
            "model not found",
            "field missing or empty",
        )
    }
    for secret in ("7731905524", "482913", "sk-test", "SECRETITEM", "password"):
        assert secret not in caplog.text and secret not in repr(raised.value)


def test_a_400_that_quotes_the_whole_request_is_not_recognized_and_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The transport keeps the start of a body, and a start that is not JSON is the fallback."""
    caplog.set_level(logging.DEBUG)
    echoed = json.dumps({"error": "bad request: " + hostile_text() * 20})
    with scripted(400, echoed.encode()) as server:
        with pytest.raises(ClassifierRefused) as raised:
            decision(server.url).decide("SECRETITEM " + hostile_text(), TOPIC_LIST)

    assert logged_refusals(caplog) == ["decision inference failed: HTTP 400: body not recognized"]
    assert_no_corpus({"log": caplog.text, "exception": repr(raised.value)})


@pytest.mark.parametrize("status", [401, 403, 404, 405, 413, 422, 451])
def test_any_other_client_error_is_refused_for_good_too(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with scripted(status, error_body("SECRETITEM " + hostile_text())) as server:
        with pytest.raises(ClassifierRefused):
            decision(server.url).decide("t", TOPIC_LIST)

    assert server.hits == ["POST", "POST"]
    assert f"HTTP {status}" in caplog.text
    assert_no_corpus({"log": caplog.text})


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_a_timeout_a_rate_limit_and_a_server_error_stay_worth_asking_again(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with scripted(status, error_body("busy")) as server:
        with pytest.raises(ClassifierUnavailable) as raised:
            decision(server.url).decide("t", TOPIC_LIST)

    assert not isinstance(raised.value, ClassifierRefused)
    assert f"decision inference failed: HTTP {status}" in caplog.text


def test_a_call_that_times_out_stays_worth_asking_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inference, "TIMEOUT_SECONDS", 0.2)
    with scripted(body=json.dumps({"answers": {}}).encode(), delay=1.0) as server:
        with pytest.raises(ClassifierUnavailable) as raised:
            decision(server.url).decide("t", TOPIC_LIST)

    assert not isinstance(raised.value, ClassifierRefused)


def test_the_commitment_question_is_refused_for_good_the_same_way() -> None:
    with scripted(400, error_body("the model failed")) as server:
        with pytest.raises(ClassifierRefused):
            decision(server.url).decide_commitment("I will send it tomorrow.")

    assert server.hits == ["POST", "POST"]


@pytest.mark.parametrize("context", [2048, 8192])
def test_an_item_longer_than_the_models_context_is_cut_and_still_classified(
    context: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    item = "SECRETITEM " + LONG_ITEM
    with deciding(ANSWERS, context=context) as server:
        assert decision(server.url).decide(item, TOPIC_LIST) == ANSWERS

    [state] = server.states()
    assert 0 < len(state) < len(item) and item.startswith(state)
    assert "SECRETITEM" not in caplog.text


def test_an_item_that_fits_the_models_context_is_sent_whole() -> None:
    with deciding(ANSWERS, context=8192) as server:
        decision(server.url).decide("Subject s\n\nbody", TOPIC_LIST)

    assert server.states() == ["Subject s\n\nbody"]


def test_the_context_is_read_once_per_configuration_from_the_tags_num_ctx() -> None:
    with deciding(ANSWERS, context=2048) as server:
        backend = decision(server.url)
        backend.decide(LONG_ITEM, TOPIC_LIST)
        backend.decide(LONG_ITEM, TOPIC_LIST)

    assert server.shown == [{"model": "tev1:4b"}]
    assert len({len(state) for state in server.states()}) == 1


def test_a_larger_num_ctx_keeps_more_of_the_item() -> None:
    with deciding(ANSWERS, context=2048) as small, deciding(ANSWERS, context=8192) as large:
        decision(small.url).decide(LONG_ITEM, TOPIC_LIST)
        decision(large.url).decide(LONG_ITEM, TOPIC_LIST)

    assert len(small.states()[0]) < len(large.states()[0])


def described_topics(count: int, description_chars: int = 500, name: str = "Topic") -> list[Topic]:
    """`count` topics, each with a description of the longest length the configuration allows."""
    words = "A description of what belongs under this topic. " * 12
    return [
        Topic(f"topic{number}", f"{name} {number}", words[:description_chars])
        for number in range(count)
    ]


def sent_questions(server: DecisionStandin) -> dict[str, Any]:
    questions: dict[str, Any] = server.seen[0]["body"]["questions"]
    return questions


# The answers to a question about `described_topics`, whose IDs are not `ANSWERS`' topic.
TOPIC0 = {**ANSWERS, "topic": "topic0"}
# ASCII characters per token at which the stand-in is as strict as the gate's own estimate.
STRICT = 2
# A cut item that had the preferred room keeps at least this many characters (the 300 tokens
# are 600 half tokens and 600 ASCII characters; the questions of a test leave less than that).
MIN_KEPT = 400


@pytest.mark.parametrize("context", [2048, 8192])
def test_long_topic_descriptions_are_shortened_so_that_a_short_item_is_still_decided(
    context: int,
) -> None:
    topics = described_topics(8)
    with deciding(TOPIC0, context=context, chars_per_token=STRICT) as server:
        assert decision(server.url).decide("Subject s\n\nbody", topics) == TOPIC0

    assert server.states() == ["Subject s\n\nbody"]
    # Every choice the operator configured is still offered, with what was kept of its text.
    assert list(sent_questions(server)["topic"]["criteria"]) == [topic.id for topic in topics] + [
        "other"
    ]


def test_topic_descriptions_that_fit_the_context_are_sent_whole() -> None:
    topics = described_topics(8)
    with deciding(TOPIC0, context=8192, chars_per_token=STRICT) as server:
        decision(server.url).decide("Subject s\n\nbody", topics)

    criteria = sent_questions(server)["topic"]["criteria"]
    assert criteria["topic3"] == f"Topic 3. {topics[3].description}"


def test_a_small_context_keeps_less_of_each_description_and_still_the_start_of_each() -> None:
    topics = described_topics(8)
    with deciding(TOPIC0, context=2048, chars_per_token=STRICT) as server:
        decision(server.url).decide("Subject s\n\nbody", topics)

    criteria = sent_questions(server)["topic"]["criteria"]
    assert len(criteria["topic3"]) < len(f"Topic 3. {topics[3].description}")
    assert criteria["topic3"].startswith("Topic 3")


def test_a_short_item_leaves_the_descriptions_more_room_than_a_long_one() -> None:
    topics = described_topics(10)
    kept = {}
    for name, item in (("short", "Subject s\n\nbody"), ("long", LONG_ITEM)):
        with deciding(TOPIC0, context=2048, chars_per_token=STRICT) as server:
            decision(server.url).decide(item, topics)
        kept[name] = len(sent_questions(server)["topic"]["criteria"]["topic3"])

    assert kept["short"] > kept["long"] > len("Topic 3")


@pytest.mark.parametrize("context", [2048, 8192])
@pytest.mark.parametrize("topic_count", [1, 8, 32])
def test_a_long_item_is_cut_to_what_the_questions_leave_and_still_decided(
    context: int, topic_count: int
) -> None:
    topics = described_topics(topic_count)
    item = LONG_ITEM + LONG_ITEM
    with deciding(TOPIC0, context=context, chars_per_token=STRICT) as server:
        assert decision(server.url).decide(item, topics) == TOPIC0

    [state] = server.states()
    assert MIN_KEPT < len(state) < len(item) and item.startswith(state)


@pytest.mark.parametrize("context", [2048, 8192])
def test_text_that_takes_a_token_a_character_is_cut_to_fit_as_well(context: int) -> None:
    item = "日本語のメッセージ" * 2000
    with deciding(ANSWERS, context=context) as server:
        assert decision(server.url).decide(item, TOPIC_LIST) == ANSWERS

    [state] = server.states()
    assert MIN_KEPT < len(state) < len(item) and item.startswith(state)


def test_topics_in_a_script_that_takes_a_token_a_character_fit_the_context_too() -> None:
    topics = [Topic(f"topic{number}", "請求書と支払い", "日本語の説明" * 80) for number in range(8)]
    with deciding(TOPIC0, context=2048) as server:
        assert decision(server.url).decide("Subject s\n\nbody", topics) == TOPIC0

    assert server.states() == ["Subject s\n\nbody"]


def one_unit_of_room() -> tuple[list[Topic], int]:
    """Topics, and a context whose room for the item after their bare names is one half token,
    which holds an ASCII character and not a CJK one."""

    def units(text: str) -> int:
        return sum(1 if char.isascii() else 2 for char in text)

    topics = list(TOPIC_LIST)
    if units(json.dumps(questions(topics, 0), ensure_ascii=False)) % 2 == 0:
        topics[-1] = Topic(topics[-1].id, topics[-1].name + "!", topics[-1].description)
    bare = units(json.dumps(questions(topics, 0), ensure_ascii=False))
    return topics, (bare + 1) // 2 + 100


def test_a_character_that_costs_more_than_the_room_left_is_not_sent_as_an_empty_item() -> None:
    topics, context = one_unit_of_room()
    with deciding(ANSWERS, context=context) as server:
        with pytest.raises(ClassifierUnavailable):
            decision(server.url).decide("日本語" * 100, topics)

    assert server.seen == []


def test_the_one_half_token_that_is_left_holds_an_ascii_character() -> None:
    topics, context = one_unit_of_room()
    with deciding(ANSWERS, context=context) as server:
        assert decision(server.url).decide("Subject s\n\nbody", topics) == ANSWERS

    assert server.states() == ["S"]


def test_names_that_leave_less_than_the_preferred_room_still_get_the_item_that_fits() -> None:
    # 32 topics with names of about 60 characters leave about 100 tokens of 2048 once every
    # description is gone: less than the 300 the item is given when it can be, more than none.
    topics = described_topics(32, description_chars=0, name="N" * 60)
    item = LONG_ITEM
    with deciding(TOPIC0, context=2048, chars_per_token=STRICT) as server:
        assert decision(server.url).decide(item, topics) == TOPIC0

    [state] = server.states()
    assert 0 < len(state) < MIN_KEPT and item.startswith(state)


def test_a_short_item_fits_whole_in_what_the_names_leave() -> None:
    topics = described_topics(32, description_chars=0, name="N" * 60)
    with deciding(TOPIC0, context=2048, chars_per_token=STRICT) as server:
        assert decision(server.url).decide("Subject s\n\nbody", topics) == TOPIC0

    assert server.states() == ["Subject s\n\nbody"]


def test_the_action_question_costs_no_more_than_the_one_it_replaced() -> None:
    # Every topic list that left the item room before must still leave it, so the action
    # question and its two options may not be longer than the original's.
    original_characters = 133
    asked = questions(TOPIC_LIST)["action_requested"]

    spent = len(asked["instructions"]) + sum(len(text) for text in asked["criteria"].values())
    assert spent <= original_characters


def test_topic_names_of_65_character_stems_still_leave_the_room_the_original_question_left() -> (
    None
):
    # 32 topics with names of a 65-character stem and no descriptions leave 48 half-token units of
    # 2048 tokens with the original question, so 48 characters of the item; the question may
    # not take any of that, or a topic list that classified before stops before dispatch.
    topics = described_topics(32, description_chars=0, name="N" * 65)
    item = "x" * 48
    with deciding(TOPIC0, context=2048, chars_per_token=STRICT) as server:
        assert decision(server.url).decide(item, topics) == TOPIC0

    assert server.states() == [item]
    assert list(sent_questions(server)["topic"]["criteria"]) == [*(t.id for t in topics), "other"]


def test_topic_names_that_alone_fill_the_context_leave_the_item_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    topics = described_topics(32, description_chars=0, name="SECRETNAME" * 9)
    with deciding(ANSWERS, context=2048, chars_per_token=STRICT) as server:
        with pytest.raises(ClassifierUnavailable):
            decision(server.url).decide("Subject s\n\nbody", topics)

    assert server.seen == []
    assert "SECRETNAME" not in caplog.text


def test_questions_that_fill_the_context_leave_the_item_unavailable_and_nothing_is_sent() -> None:
    with deciding(ANSWERS, context=400) as server:
        with pytest.raises(ClassifierUnavailable):
            decision(server.url).decide("Subject s\n\nbody", TOPIC_LIST)

    assert server.seen == []


def test_a_tag_with_no_num_ctx_is_taken_for_the_smallest_context() -> None:
    with deciding(ANSWERS, context=None) as server:
        backend = decision(server.url)
        assert backend.decide(LONG_ITEM, TOPIC_LIST) == ANSWERS
        backend.decide(LONG_ITEM, TOPIC_LIST)

    assert len(server.shown) == 1

    with deciding(ANSWERS, context=2048) as sized:
        decision(sized.url).decide(LONG_ITEM, TOPIC_LIST)
    assert server.states() == sized.states() * 2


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

    # The question about the context and the decision call, and neither is followed.
    assert redirecting.hits == ["POST", "POST"]
    assert target.seen == [] and target.shown == []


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
