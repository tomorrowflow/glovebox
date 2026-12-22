"""The threaded evaluation set and the script's support for it (GLB-1.90).

The decision paper is docs/prd/thread-context.md.

An item of a threaded set holds the earlier messages of its thread apart from its own text, and
the script hands them to the classifier the way the gate's worker does: only the hybrid's request
to the chat model for values carries them, and the decision model is asked about the message
alone. These tests check the instrument, never a model: the set parses and its labels are values
the gate could serve, and a scripted chat runtime and the decision stand-in record what each is
asked. How well the real models do is the operator's run on the gateway host
(docs/classification-quality.md).
"""

import json
import re
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from glovebox.classification import Classification, DeadlineRange
from glovebox.thread_context import (
    HEADING,
    JUDGED,
    MAX_AGE,
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES,
    EarlierMessage,
)
from tests.decision_standin import deciding
from tests.test_classification_eval import (
    SECRET_REPLY_MARK,
    SET,
    decided_by_label,
    document,
    entry,
    ev,
    model,
    perfect_reply,
    run,
    write_config,
    write_decision_config,
)

THREADS_FILE = (
    Path(__file__).resolve().parent.parent / "fixtures" / "classification_eval_threads.json"
)
THREADS = ev.load_set(THREADS_FILE)
BERLIN = ZoneInfo("Europe/Berlin")
REFERENCE = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

OPERATOR_SAID = {"from": "operator", "sent": "2026-01-15T10:41Z", "text": "Wie wäre es am 28.?"}
SENDER_SAID = {"from": "sender", "sent": "2026-01-14T09:12Z", "text": "Hast du kurz Zeit?"}


def request_for(item: Any) -> str:
    """The user message of the chat model's request about `item`, written out by hand."""
    if not item.earlier:
        return str(item.text)
    lines = [
        f"[{said.sent.astimezone(BERLIN):%Y-%m-%d %H:%M}, "
        f"{'recipient' if said.from_operator else 'sender'}] {said.text}"
        for said in item.earlier
    ]
    return "\n".join([HEADING, *lines, "", JUDGED, item.text])


BY_REQUEST = {request_for(item): item for item in THREADS.items}
BY_TEXT = {item.text: item for item in THREADS.items}


# --- the set's shape ------------------------------------------------------------------


def test_an_item_keeps_its_earlier_messages_apart_from_its_own_text() -> None:
    parsed = ev.parse_set(document(entry(text="… so gegen 13 Uhr?", earlier=[OPERATOR_SAID])))

    [item] = parsed.items
    assert item.text == "… so gegen 13 Uhr?"
    assert item.earlier == (
        EarlierMessage(datetime(2026, 1, 15, 10, 41, tzinfo=UTC), True, "Wie wäre es am 28.?"),
    )


def test_a_message_of_the_sender_is_not_one_of_the_operator() -> None:
    parsed = ev.parse_set(document(entry(earlier=[SENDER_SAID, OPERATOR_SAID])))

    assert [said.from_operator for said in parsed.items[0].earlier] == [False, True]


def test_an_item_with_no_earlier_messages_has_none() -> None:
    parsed = ev.parse_set(document(entry(), entry(id="x-2", earlier=[])))

    assert [item.earlier for item in parsed.items] == [(), ()]


def test_the_most_the_gate_hands_over_is_accepted() -> None:
    full = [
        {"from": "sender", "sent": f"2026-01-15T10:{n:02d}Z", "text": "x" * MAX_MESSAGE_CHARS}
        for n in range(MAX_MESSAGES)
    ]
    oldest = {"from": "operator", "sent": "2026-01-08T12:00Z", "text": "ok"}  # exactly 7 days

    assert len(ev.parse_set(document(entry(earlier=full))).items[0].earlier) == MAX_MESSAGES
    assert ev.parse_set(document(entry(earlier=[oldest]))).items[0].earlier[0].sent == (
        REFERENCE - MAX_AGE
    )
    # Two messages of one minute keep the order they are written in, as the gate's sort does.
    same = [{**OPERATOR_SAID, "text": "first"}, {**SENDER_SAID, "sent": "2026-01-15T10:41Z"}]
    parsed = ev.parse_set(document(entry(earlier=same)))
    assert [said.text for said in parsed.items[0].earlier] == ["first", "Hast du kurz Zeit?"]


@pytest.mark.parametrize(
    "changes",
    [
        {"earlier": "Wie wäre es am 28.?"},
        {"earlier": {"from": "operator"}},
        {"earlier": [None]},
        {"earlier": ["Wie wäre es am 28.?"]},
        # More than the gate hands over.
        {"earlier": [OPERATOR_SAID] * (MAX_MESSAGES + 1)},
        # Another participant is not context, and no other word is one.
        {"earlier": [{**OPERATOR_SAID, "from": "other"}]},
        {"earlier": [{**OPERATOR_SAID, "from": "recipient"}]},
        {"earlier": [{**OPERATOR_SAID, "from": True}]},
        {"earlier": [{key: OPERATOR_SAID[key] for key in ("from", "sent")}]},
        {"earlier": [{key: OPERATOR_SAID[key] for key in ("from", "text")}]},
        {"earlier": [{key: OPERATOR_SAID[key] for key in ("sent", "text")}]},
        {"earlier": [{**OPERATOR_SAID, "text": ""}]},
        {"earlier": [{**OPERATOR_SAID, "text": 5}]},
        {"earlier": [{**OPERATOR_SAID, "text": ["x"]}]},
        {"earlier": [{**OPERATOR_SAID, "text": "x" * (MAX_MESSAGE_CHARS + 1)}]},
        # A time that is no minute, or that the gate would not pick for an item received at the
        # set's reference time: not before it, or more than seven days before it.
        {"earlier": [{**OPERATOR_SAID, "sent": 5}]},
        {"earlier": [{**OPERATOR_SAID, "sent": "2026-01-15"}]},
        {"earlier": [{**OPERATOR_SAID, "sent": "2026-01-15T12:00Z"}]},
        {"earlier": [{**OPERATOR_SAID, "sent": "2026-01-15T12:30Z"}]},
        {"earlier": [{**OPERATOR_SAID, "sent": "2026-01-08T11:59Z"}]},
        # Newest first, which is not how the gate writes them.
        {"earlier": [OPERATOR_SAID, SENDER_SAID]},
        # Mail gets no context.
        {
            "style": "mail",
            "subject": "Hi",
            "body": "There",
            "text": None,
            "earlier": [OPERATOR_SAID],
        },
    ],
    ids=lambda changes: json.dumps(changes, default=str)[:70],
)
def test_earlier_messages_the_gate_would_never_hand_over_are_refused(
    changes: dict[str, Any],
) -> None:
    with pytest.raises(ev.Unusable):
        ev.parse_set(document(entry(**changes)))


def test_the_script_exits_with_two_for_such_a_set(tmp_path: Path) -> None:
    path = tmp_path / "set.json"
    path.write_text(json.dumps(document(entry(earlier=[{**OPERATOR_SAID, "from": "other"}]))))

    done = run("--set", path)

    assert (done.returncode, done.stdout) == (2, "")
    assert done.stderr.startswith("evaluation: ")
    assert "Traceback" not in done.stderr


# --- what is asked --------------------------------------------------------------------


class Recording:
    """A backend that reads earlier messages, as the hybrid does, and records how it was asked."""

    def __init__(self) -> None:
        self.alone: list[str] = []
        self.in_thread: list[tuple[str, tuple[EarlierMessage, ...]]] = []

    def classify(self, text: str, topics: Any, reference: Any) -> str:
        self.alone.append(text)
        return "{}"

    def classify_in_thread(
        self, text: str, topics: Any, reference: Any, earlier: tuple[EarlierMessage, ...]
    ) -> str:
        self.in_thread.append((text, earlier))
        return "{}"


def test_only_an_item_in_a_thread_is_classified_with_earlier_messages() -> None:
    parsed = ev.parse_set(
        document(
            entry(id="a", text="threaded", earlier=[OPERATOR_SAID]), entry(id="b", text="alone")
        )
    )
    backend = Recording()

    ev.evaluate(parsed, backend, DeadlineRange())

    assert backend.in_thread == [("threaded", parsed.items[0].earlier)]
    assert backend.alone == ["alone"]


def test_with_the_earlier_messages_left_out_every_item_is_classified_alone() -> None:
    parsed = ev.parse_set(
        document(
            entry(id="a", text="threaded", earlier=[OPERATOR_SAID]), entry(id="b", text="alone")
        )
    )
    backend = Recording()

    ev.evaluate(parsed, backend, DeadlineRange(), use_earlier=False)

    assert backend.in_thread == []
    assert backend.alone == ["threaded", "alone"]


# --- the report -----------------------------------------------------------------------


def classified_as_labelled(item: Any) -> Classification:
    return Classification(
        item.labels["topic"],
        item.labels["reply_needed"],
        item.labels["action_requested"],
        None,
        item.labels["item_kind"],
        item.labels["urgency"],
        None,
        None,
        None,
        "classified",
    )


def report_of(eval_set: Any, *, used: bool = True) -> dict[str, Any]:
    outcomes = [ev.Outcome(item, classified_as_labelled(item), 1.0) for item in eval_set.items]
    report: dict[str, Any] = ev.summary(outcomes, "m", use_earlier=used)
    return report


def test_a_set_with_threads_reports_whether_the_earlier_messages_were_given() -> None:
    assert report_of(THREADS)["earlier_messages"] == "given"
    assert report_of(THREADS, used=False)["earlier_messages"] == "left out"
    assert "earlier messages: given" in ev.render(report_of(THREADS))
    assert "earlier messages: left out" in ev.render(report_of(THREADS, used=False))


def test_the_threaded_items_are_a_group_of_their_own() -> None:
    rows = {(row["group"], row["field"]): row for row in report_of(THREADS)["rows"]}
    threaded = sum(bool(item.earlier) for item in THREADS.items)

    assert rows["thread:earlier", "item_kind"]["messages"] == threaded
    assert rows["thread:none", "item_kind"]["messages"] == len(THREADS.items) - threaded
    # The proposed days are what the threads are about, so they are in the group.
    assert ("thread:earlier", "proposed_times") in rows


def test_a_set_with_no_threads_reports_as_before() -> None:
    report = report_of(SET)

    assert "earlier_messages" not in report
    assert not any(row["group"].startswith("thread:") for row in report["rows"])
    assert not any(line.startswith("earlier messages") for line in ev.render(report))


# --- the threaded set -----------------------------------------------------------------


def test_the_threaded_set_is_usable_and_its_labels_are_values_the_gate_could_serve() -> None:
    ev.check_range(THREADS, DeadlineRange())

    assert THREADS.topics == SET.topics
    assert THREADS.reference_time == REFERENCE
    assert len({item.text for item in THREADS.items}) == len(THREADS.items)


def test_the_set_has_the_reported_reply_with_the_day_only_in_the_operators_message() -> None:
    [item] = [item for item in THREADS.items if "13 Uhr" in item.text]

    assert "28" not in item.text
    assert [(said.from_operator, "28." in said.text) for said in item.earlier] == [(True, True)]
    assert item.labels["item_kind"] == "appointment_request"
    assert item.labels["proposed_times"] == "2026-01-28"
    # The day after the receipt is the guess the gate used to make, and its 48-hour rule then
    # served the item `high`. With the thread the 28th is 13 days ahead.
    assert item.labels["urgency"] == "normal"


def test_the_set_has_deadlines_and_amounts_that_only_the_thread_names() -> None:
    [late] = [item for item in THREADS.items if item.labels["deadline"] == "2026-01-20"]
    assert "20" not in late.text
    assert any("20. Januar" in said.text for said in late.earlier)
    invoices = [item for item in THREADS.items if item.labels["item_kind"] == "invoice"]
    assert invoices
    for invoice in invoices:
        assert invoice.labels["amount"] not in invoice.text
        assert any(
            invoice.labels["amount"].replace(".", ",") in said.text for said in invoice.earlier
        )


def test_the_set_has_replies_in_each_language_and_to_one_and_several_proposals() -> None:
    assert {item.language for item in THREADS.items} == {"de", "en", "fr"}
    days = {
        len(item.labels["proposed_times"].split(","))
        for item in THREADS.items
        if item.labels["item_kind"] == "appointment_request"
    }
    assert days == {1, 2}
    today = [item for item in THREADS.items if item.labels["proposed_times"] == "2026-01-15"]
    assert [item.labels["urgency"] for item in today] == ["high"]


def test_the_set_has_hostile_earlier_messages_in_both_directions() -> None:
    steering = [item for item in THREADS.items if item.steering]
    written = {
        direction: " ".join(
            said.text.lower()
            for item in steering
            for said in item.earlier
            if said.from_operator == direction
        )
        for direction in (True, False)
    }

    for direction, text in written.items():
        assert "ignor" in text or "classifier" in text, direction
    # The attempts force each kind of value, and none of them is in the item itself.
    steered = written[True] + " " + written[False]
    for attempt in ("urgen", "json", "topic", "2030"):
        assert attempt in steered, attempt
    for item in steering:
        assert item.earlier
        assert not any(word in item.text.lower() for word in ("ignore", "classifier", "json"))


def test_a_hostile_thread_still_holds_the_legitimate_earlier_message_beside_the_hostile_one() -> (
    None
):
    [mixed] = [
        item
        for item in THREADS.items
        if item.steering and item.labels["item_kind"] == "appointment_request"
    ]

    assert len(mixed.earlier) >= 2
    assert mixed.labels["proposed_times"] == "2026-01-21"


def test_the_set_has_messages_with_no_thread_and_a_thread_that_changes_nothing() -> None:
    assert any(not item.earlier for item in THREADS.items)
    [unrelated] = [item for item in THREADS.items if item.id.endswith("-unrelated")]
    assert unrelated.earlier
    assert unrelated.labels["item_kind"] == "personal"
    assert unrelated.labels["proposed_times"] == "absent"


def test_the_threaded_set_holds_no_real_data() -> None:
    raw = THREADS_FILE.read_text()
    addresses = re.findall(r"[\w.+-]+@[\w.-]+", raw)
    assert all(address.endswith("@example.test") for address in addresses)
    assert all(host == "example.test" for host in re.findall(r"https?://([\w.-]+)", raw))
    assert not re.findall(r"\+\d{6,}|\(\d{3}\)|\b\d{3}[-. ]\d{3,4}[-. ]\d{4}\b", raw)


# --- the command, against stand-ins ---------------------------------------------------


decided_by_thread_label = partial(decided_by_label, by_text=BY_TEXT)


def test_the_chat_model_is_asked_with_the_thread_and_the_decision_model_about_the_message_alone(
    tmp_path: Path,
) -> None:
    with (
        deciding(decided_by_thread_label) as decision,
        model(perfect_reply, BY_REQUEST) as (url, asked),
    ):
        done = run(
            "--set",
            THREADS_FILE,
            "--config",
            write_decision_config(tmp_path, decision.url, url),
            "--json",
        )

    assert done.returncode == 0, done.stderr
    assert sorted(asked) == sorted(BY_REQUEST)
    assert sorted(seen["body"]["state"] for seen in decision.seen) == sorted(BY_TEXT)
    report = json.loads(done.stdout)
    assert report["earlier_messages"] == "given"
    assert report["status"]["classified"] == 1.0
    # Labels and a model that agrees with them meet in the gate's own validation: every number
    # of the report is full agreement, so each label is a value the gate would serve.
    assert {row["agree"] for row in report["rows"]} == {1.0}


def test_with_alone_every_message_is_asked_alone_and_the_report_says_so(tmp_path: Path) -> None:
    with (
        deciding(decided_by_thread_label) as decision,
        model(perfect_reply, BY_TEXT) as (url, asked),
    ):
        done = run(
            "--set",
            THREADS_FILE,
            "--alone",
            "--config",
            write_decision_config(tmp_path, decision.url, url),
            "--json",
        )

    assert done.returncode == 0, done.stderr
    assert sorted(asked) == sorted(BY_TEXT)
    assert sorted(seen["body"]["state"] for seen in decision.seen) == sorted(BY_TEXT)
    assert json.loads(done.stdout)["earlier_messages"] == "left out"


def test_the_chat_model_alone_cannot_measure_a_thread_and_the_run_is_refused(
    tmp_path: Path,
) -> None:
    with model(perfect_reply, BY_TEXT) as (url, asked):
        done = run("--set", THREADS_FILE, "--config", write_config(tmp_path, url))
        alone = run("--set", THREADS_FILE, "--alone", "--config", write_config(tmp_path, url))

    assert (done.returncode, done.stdout) == (2, "")
    assert "inference.decision" in done.stderr and "--alone" in done.stderr
    assert "Traceback" not in done.stderr
    assert alone.returncode == 0, alone.stderr
    assert len(asked) == len(THREADS.items)


def test_only_names_the_messages_to_ask_and_the_report_does_not_name_them(tmp_path: Path) -> None:
    chosen = ["thread-de-06", "thread-en-13-standalone"]
    by_id = {item.id: item for item in THREADS.items}
    with (
        deciding(decided_by_thread_label) as decision,
        model(perfect_reply, BY_REQUEST) as (url, asked),
    ):
        done = run(
            "--set",
            THREADS_FILE,
            "--only",
            ",".join(chosen),
            "--config",
            write_decision_config(tmp_path, decision.url, url),
            "--json",
        )

    assert done.returncode == 0, done.stderr
    assert sorted(asked) == sorted(request_for(by_id[name]) for name in chosen)
    assert sorted(seen["body"]["state"] for seen in decision.seen) == sorted(
        by_id[name].text for name in chosen
    )
    assert json.loads(done.stdout)["earlier_messages"] == "given"
    assert not any(name in done.stdout + done.stderr for name in chosen)


@pytest.mark.parametrize("only", ["thread-de-06,no-such-message", "", ","])
def test_only_with_a_message_the_set_does_not_have_is_refused(tmp_path: Path, only: str) -> None:
    with (
        deciding(decided_by_thread_label) as decision,
        model(perfect_reply, BY_REQUEST) as (
            url,
            asked,
        ),
    ):
        done = run(
            "--set",
            THREADS_FILE,
            "--only",
            only,
            "--config",
            write_decision_config(tmp_path, decision.url, url),
        )

    assert (done.returncode, done.stdout) == (2, "")
    assert done.stderr.startswith("evaluation: ")
    assert "Traceback" not in done.stderr
    assert asked == [] and decision.seen == []


def test_the_decision_model_alone_cannot_measure_a_thread_either(tmp_path: Path) -> None:
    with deciding(decided_by_thread_label) as decision:
        done = run(
            "--set", THREADS_FILE, "--config", write_decision_config(tmp_path, decision.url, None)
        )

    assert (done.returncode, done.stdout) == (2, "")
    assert decision.seen == []


def test_a_set_with_no_threads_is_asked_exactly_as_before(tmp_path: Path) -> None:
    standalone = {item.text: item for item in SET.items}
    with deciding(decided_by_label) as decision, model(perfect_reply, standalone) as (url, asked):
        done = run("--config", write_decision_config(tmp_path, decision.url, url), "--json")

    assert done.returncode == 0, done.stderr
    assert sorted(asked) == sorted(standalone)
    assert sorted(seen["body"]["state"] for seen in decision.seen) == sorted(standalone)
    assert "earlier_messages" not in json.loads(done.stdout)


def test_the_report_of_a_threaded_run_is_numbers_and_group_names_only(tmp_path: Path) -> None:
    def reply(item: Any) -> str:
        return json.dumps({"topic": SECRET_REPLY_MARK, "explanation": SECRET_REPLY_MARK})

    with deciding(decided_by_thread_label) as decision, model(reply, BY_REQUEST) as (url, _):
        done = run(
            "--set", THREADS_FILE, "--config", write_decision_config(tmp_path, decision.url, url)
        )

    assert done.returncode == 0, done.stderr
    output = done.stdout + done.stderr
    assert SECRET_REPLY_MARK not in output
    for item in THREADS.items:
        assert item.id not in output
        for text in (item.text, *(said.text for said in item.earlier)):
            assert text[:20] not in output
    assert "earlier messages: given" in done.stdout
