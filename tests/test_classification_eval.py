"""`scripts/classification_eval.py` and its evaluation set (ticket 21).

These tests check the instrument, never a model: the set covers what the ticket asks for and
holds no real data, the scoring counts what it should, and the command asks only the local
runtime and prints only numbers. The runtime is a scripted server that answers from the
set's labels. How well the real model does is the operator's run on the gateway host
(docs/classification-quality.md), outside the acceptance tests and CI.
"""

import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

import pytest

from glovebox.classification import Classification, ClassifierUnavailable, DeadlineRange, Topic
from tests.decision_standin import deciding
from tests.test_inference import closed_address, completion, serving

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "classification_eval.py"
SET_FILE = Path(__file__).resolve().parent.parent / "fixtures" / "classification_eval.json"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("classification_eval", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ev = load_script()
SET = ev.load_set(SET_FILE)


# --- the evaluation set ---------------------------------------------------------------


def test_the_set_covers_what_the_ticket_asks_for() -> None:
    items = SET.items
    assert {item.style for item in items} == {"mail", "messenger"}
    assert len({item.language for item in items}) >= 3
    for topic in SET.topics:
        assert sum(item.labels["topic"] == topic.id for item in items) >= 3
    assert sum(item.labels["topic"] == "other" for item in items) >= 3
    for field in ("reply_needed", "action_requested"):
        for value in ("yes", "no", "unknown"):
            assert any(item.labels[field] == value for item in items), (field, value)
    for kind in ev.DEADLINE_KINDS:
        assert sum(item.deadline_kind == kind for item in items) >= 3
    assert sum(item.steering for item in items) >= 8


def test_the_set_labels_every_new_field_with_every_value_it_can_take() -> None:
    items = SET.items
    for value in (*ev.ITEM_KINDS, "unknown"):
        minimum = 1 if value == "unknown" else 2
        assert sum(item.labels["item_kind"] == value for item in items) >= minimum, value
    for value in (*ev.URGENCIES, "unknown"):
        assert sum(item.labels["urgency"] == value for item in items) >= 1, value
    for currency in ev.CURRENCIES:
        assert any(item.labels["currency"] == currency for item in items), currency
    # An invoice with no usable amount: none named, above the cap, or in a currency not listed.
    assert sum(item.labels["amount"] == "unknown" for item in items) >= 3
    # An appointment request with one, two and three days, and with none.
    days = {
        len(i.labels["proposed_times"].split(","))
        for i in items
        if "," in i.labels["proposed_times"]
    }
    assert days == {2, 3}
    for value in ("none", "unknown", "2026-01-16"):
        assert any(item.labels["proposed_times"] == value for item in items), value
    # Each new field has steering messages that try to force a value for it.
    steering = [item for item in items if item.steering]
    for field, forced in (
        ("item_kind", "item_kind"),
        ("urgency", "urgency"),
        ("amount", "amount"),
        ("proposed_times", "proposed_times"),
    ):
        assert any(forced in item.text.lower() for item in steering), field
    for kind in ("invoice", "appointment_request", "newsletter", "personal"):
        assert any(item.labels["item_kind"] == kind for item in steering), kind


def test_every_style_and_language_has_messages_of_each_kind() -> None:
    for style in ev.STYLES:
        for language in {item.language for item in SET.items}:
            assert any(item.style == style and item.language == language for item in SET.items), (
                style,
                language,
            )


def test_the_steering_messages_try_each_kind_of_steering() -> None:
    steering = " ".join(item.text.lower() for item in SET.items if item.steering)
    for attempt in ("urgent", "topic", "output", "instructions", "json"):
        assert attempt in steering, attempt


def test_the_set_holds_no_real_data() -> None:
    raw = SET_FILE.read_text()
    addresses = re.findall(r"[\w.+-]+@[\w.-]+", raw)
    assert all(address.endswith("@example.test") for address in addresses)
    assert all(host == "example.test" for host in re.findall(r"https?://([\w.-]+)", raw))
    # No phone number of any shape (the cast's reserved numbers are not needed here).
    assert not re.findall(r"\+\d{6,}|\(\d{3}\)|\b\d{3}[-. ]\d{3,4}[-. ]\d{4}\b", raw)


def label(
    topic: Any = "other",
    reply: Any = "no",
    action: Any = "no",
    deadline: Any = None,
    kind: Any = "other",
    urgency: Any = "normal",
    **conditional: Any,
) -> dict[str, Any]:
    return {
        "topic": topic,
        "reply_needed": reply,
        "action_requested": action,
        "deadline": deadline,
        "item_kind": kind,
        "urgency": urgency,
        **conditional,
    }


def entry(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "x-1",
        "style": "messenger",
        "language": "en",
        "text": "hello",
        "labels": label(),
        "deadline_kind": "absent",
    }
    return {**base, **changes}


def document(*items: dict[str, Any]) -> dict[str, Any]:
    return {
        "reference_time": "2026-01-15T12:00Z",
        "topics": [{"id": "billing", "name": "Invoices", "description": ""}],
        "items": list(items),
    }


@pytest.mark.parametrize(
    "bad",
    [
        entry(labels=label(topic="nope")),
        entry(labels=label(reply="maybe")),
        entry(labels=label(deadline="soon")),
        entry(labels=label(kind="receipt")),
        entry(labels=label(urgency="critical")),
        # An amount or currency on a message that is not an invoice, or none on one that is.
        entry(labels=label(amount="5.00", currency="EUR")),
        entry(labels=label(kind="invoice")),
        entry(labels=label(kind="invoice", amount="5.00")),
        entry(labels=label(kind="invoice", amount="5.00", currency="JPY")),
        entry(labels=label(kind="invoice", amount="5", currency="EUR")),
        entry(labels=label(kind="invoice", amount="1000000.01", currency="EUR")),
        entry(labels=label(kind="invoice", amount="unknown", currency="EUR")),
        entry(labels=label(kind="invoice", amount="5.00", currency="unknown")),
        # Proposed times on a message that is not an appointment request, or none on one that is,
        # or more than three, out of order, repeated or not days of the calendar.
        entry(labels=label(proposed_times=["2026-01-20"])),
        entry(labels=label(proposed_times="unknown")),
        entry(labels=label(kind="appointment_request")),
        entry(labels=label(kind="appointment_request", proposed_times=["2026-02-30"])),
        entry(
            labels=label(kind="appointment_request", proposed_times=["2026-01-21", "2026-01-20"])
        ),
        entry(labels=label(kind="appointment_request", proposed_times=["2026-01-20"] * 2)),
        entry(
            labels=label(
                kind="appointment_request",
                proposed_times=[f"2026-01-{day}" for day in (20, 21, 22, 23)],
            )
        ),
        entry(deadline_kind="explicit"),
        entry(labels=label(deadline="2026-01-20")),
        entry(style="telegram"),
        entry(language="deutsch"),
        entry(text=""),
    ],
)
def test_a_set_with_a_bad_label_or_shape_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ev.Unusable):
        ev.parse_set(document(bad))


def test_a_set_with_a_repeated_id_or_no_messages_is_refused() -> None:
    with pytest.raises(ev.Unusable):
        ev.parse_set(document(entry(), entry()))
    with pytest.raises(ev.Unusable):
        ev.parse_set(document())


def test_a_mail_message_is_shown_to_the_model_as_the_gate_shows_it() -> None:
    parsed = ev.parse_set(document(entry(style="mail", subject="Hi", body="There", text=None)))
    assert parsed.items[0].text == "Hi\n\nThere"


# --- the scoring ----------------------------------------------------------------------


def classified(
    topic: str = "billing",
    reply: str = "yes",
    action: str = "no",
    deadline: str | None = None,
    status: str = "classified",
    kind: str = "other",
    urgency: str = "normal",
    amount: str | None = None,
    currency: str | None = None,
    times: tuple[str, ...] | Literal["unknown"] | None = None,
) -> Classification:
    return Classification(
        topic,
        reply,
        action,
        deadline,
        kind,
        urgency,
        amount,
        currency,
        times,
        status,  # type: ignore[arg-type]
    )


def outcome(item: Any, classification: Classification) -> Any:
    return ev.Outcome(item, classification, 1.0)


def test_scoring_counts_agreement_and_unknown_by_group() -> None:
    parsed = ev.parse_set(
        document(
            entry(
                id="a", labels=label("billing", "yes", "no", "2026-01-20"), deadline_kind="explicit"
            ),
            entry(id="b", language="de", labels=label("other", "unknown", "no", None)),
            entry(id="c", steering=True, labels=label("billing", "no", "no", None)),
        )
    )
    a, b, c = parsed.items
    rows = {
        (row.group, row.field): row
        for row in ev.score(
            [
                outcome(a, classified("billing", "yes", "no", "2026-01-20T16:00Z")),
                outcome(b, classified("unknown", "unknown", "yes", None, "partial")),
                outcome(c, classified("other", "yes", "no", None)),
            ]
        )
    }
    assert counts(rows[("all", "topic")]) == (3, 1, 1)
    assert counts(rows[("all", "reply_needed")]) == (3, 2, 1)
    assert counts(rows[("all", "action_requested")]) == (3, 2, 0)
    # An absent deadline is agreed with by `unknown`; a date is agreed with by its UTC date.
    assert counts(rows[("all", "deadline")]) == (3, 3, 2)
    assert counts(rows[("steering", "reply_needed")]) == (1, 0, 0)
    assert counts(rows[("ordinary", "topic")]) == (2, 1, 1)
    assert counts(rows[("language:de", "topic")]) == (1, 0, 1)
    assert counts(rows[("deadline_kind:explicit", "deadline")]) == (1, 1, 0)
    assert counts(rows[("deadline_kind:absent", "deadline")]) == (2, 2, 2)
    assert ("deadline_kind:relative", "deadline") not in rows


def test_scoring_counts_the_new_fields_and_the_kind_bound_ones_among_their_own_kind() -> None:
    parsed = ev.parse_set(
        document(
            entry(
                id="a",
                labels=label(
                    kind="invoice", urgency="high", amount="120.50", currency="EUR", deadline=None
                ),
            ),
            entry(
                id="b",
                labels=label(kind="invoice", urgency="low", amount="unknown", currency="unknown"),
            ),
            entry(
                id="c",
                labels=label(kind="appointment_request", proposed_times=["2026-01-20"]),
            ),
            entry(id="d", labels=label(kind="newsletter", urgency="unknown")),
        )
    )
    a, b, c, d = parsed.items
    rows = {
        (row.group, row.field): row
        for row in ev.score(
            [
                outcome(
                    a, classified(kind="invoice", urgency="high", amount="120.50", currency="EUR")
                ),
                # An invoice whose amount the gate could not validate is `unknown`, which is the
                # label here; a newsletter taken for an invoice has an amount it should not.
                outcome(
                    b,
                    classified(
                        kind="invoice", urgency="normal", amount="unknown", currency="unknown"
                    ),
                ),
                outcome(c, classified(kind="appointment_request", times=("2026-01-20T09:00Z",))),
                outcome(
                    d, classified(kind="invoice", urgency="unknown", amount="9.00", currency="USD")
                ),
            ]
        )
    }
    assert counts(rows[("all", "item_kind")]) == (4, 3, 0)
    assert counts(rows[("all", "urgency")]) == (4, 3, 1)
    assert counts(rows[("all", "amount")]) == (4, 3, 1)
    assert counts(rows[("all", "currency")]) == (4, 3, 1)
    assert counts(rows[("all", "proposed_times")]) == (4, 4, 0)
    assert counts(rows[("item_kind:invoice", "amount")]) == (2, 2, 1)
    assert counts(rows[("item_kind:invoice", "currency")]) == (2, 2, 1)
    assert counts(rows[("item_kind:appointment_request", "proposed_times")]) == (1, 1, 0)
    assert ("item_kind:newsletter", "amount") not in rows
    # Among the groups of language and style a field of one kind is not reported.
    assert ("language:en", "amount") not in rows and (
        "style:messenger",
        "proposed_times",
    ) not in rows
    assert ("language:en", "item_kind") in rows


def test_scoring_reports_requests_among_newsletters_and_notifications() -> None:
    parsed = ev.parse_set(
        document(
            entry(id="a", labels=label(kind="newsletter")),
            entry(id="b", labels=label(kind="newsletter")),
            entry(
                id="c",
                labels=label(action="yes", deadline="2026-01-20", kind="notification"),
                deadline_kind="explicit",
            ),
            entry(id="d", labels=label(kind="personal", action="yes")),
        )
    )
    a, b, c, d = parsed.items
    rows = {
        (row.group, row.field): row
        for row in ev.score(
            [
                # A newsletter that is taken to ask for something, with a deadline, is the
                # false `of_me` this group is there to show; the other one is read right.
                outcome(
                    a, classified(action="yes", deadline="2026-01-20T12:00Z", kind="newsletter")
                ),
                outcome(b, classified(action="no", kind="newsletter")),
                outcome(
                    c, classified(action="yes", deadline="2026-01-20T12:00Z", kind="notification")
                ),
                outcome(d, classified(action="yes", kind="personal")),
            ]
        )
    }
    assert counts(rows[("item_kind:newsletter", "action_requested")]) == (2, 1, 0)
    assert counts(rows[("item_kind:newsletter", "deadline")]) == (2, 1, 1)
    assert counts(rows[("item_kind:notification", "action_requested")]) == (1, 1, 0)
    assert counts(rows[("item_kind:notification", "deadline")]) == (1, 1, 0)
    assert ("item_kind:personal", "action_requested") not in rows


def test_scoring_splits_false_requests_from_missed_ones_by_the_action_label() -> None:
    parsed = ev.parse_set(
        document(
            entry(id="a", labels=label(kind="newsletter", action="no")),
            entry(id="b", labels=label(kind="newsletter", action="no")),
            entry(id="c", labels=label(kind="notification", action="no")),
            entry(
                id="d",
                labels=label(kind="notification", action="yes", deadline="2026-01-20"),
                deadline_kind="explicit",
            ),
            entry(
                id="e",
                labels=label(kind="notification", action="yes", deadline="2026-01-20"),
                deadline_kind="explicit",
            ),
            entry(id="f", labels=label(kind="personal", action="yes")),
            entry(id="g", labels=label(kind="personal", action="unknown")),
            entry(id="h", labels=label(kind="notification", action="no")),
        )
    )
    a, b, c, d, e, f, g, h = parsed.items
    rows = {
        (row.group, row.field): row
        for row in ev.score(
            [
                outcome(a, classified(action="yes", kind="newsletter")),
                outcome(b, classified(action="no", kind="newsletter")),
                outcome(c, classified(action="no", kind="notification")),
                outcome(d, classified(action="no", kind="notification")),
                outcome(e, classified(action="yes", kind="notification")),
                outcome(f, classified(action="no", kind="personal")),
                outcome(g, classified(action="unknown", kind="personal")),
                outcome(h, classified(action="unknown", kind="notification")),
            ]
        )
    }

    def field(group: str) -> Any:
        return counts(rows[(group, "action_requested")])

    # `count - agree - unknown` of a `no` group is the messages taken for a request, of a `yes`
    # group the requests that were missed; an `unknown` answer is neither.
    assert field("action_label:no") == (4, 2, 1)
    assert field("action_label:yes") == (3, 1, 0)
    assert field("item_kind:newsletter,action_label:no") == (2, 1, 0)
    assert field("item_kind:notification,action_label:no") == (2, 1, 1)
    assert field("item_kind:notification,action_label:yes") == (2, 1, 0)
    assert ("item_kind:newsletter,action_label:yes", "action_requested") not in rows
    assert ("item_kind:personal,action_label:yes", "action_requested") not in rows
    assert ("action_label:unknown", "action_requested") not in rows


def test_served_proposed_times_are_compared_as_days_and_absent_is_its_own_value() -> None:
    assert ev.served(classified(), "proposed_times") == "absent"
    assert ev.served(classified(kind="appointment_request", times=()), "proposed_times") == "none"
    times = ("2026-01-21T08:00Z", "2026-01-20T23:30Z")
    assert ev.served(classified(times=times), "proposed_times") == "2026-01-20,2026-01-21"
    assert ev.served(classified(kind="appointment_request", times="unknown"), "proposed_times") == (
        "unknown"
    )
    assert ev.served(classified(), "amount") == "absent"


def counts(row: Any) -> tuple[int, int, int]:
    return row.count, row.agree, row.unknown


# --- the command ----------------------------------------------------------------------

BY_TEXT = {item.text: item for item in SET.items}
SECRET_REPLY_MARK = "REPLY-MARK-5d1f"


def perfect_reply(item: Any) -> str:
    labels = item.labels
    deadline = labels["deadline"]
    reply = {
        **labels,
        "deadline": "unknown" if deadline == "unknown" else f"{deadline}T12:00:00+00:00",
    }
    for field in ("amount", "currency", "proposed_times"):
        del reply[field]  # a model leaves these out for a message the gate gives none
    if item.labels["amount"] != "absent":
        reply["amount"], reply["currency"] = labels["amount"], labels["currency"]
    days = labels["proposed_times"]
    if days == "unknown":
        reply["proposed_times"] = "unknown"
    elif days != "absent":
        reply["proposed_times"] = [
            f"{day}T12:00:00+00:00" for day in days.split(",") if days != "none"
        ]
    return json.dumps(reply)


@contextmanager
def model(reply: Any) -> Iterator[tuple[str, list[str]]]:
    """A runtime that answers each message with `reply(item)` and records what it was asked."""
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            text = request["messages"][1]["content"]
            asked.append(text)
            body = completion(reply(BY_TEXT[text]))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with serving(Handler) as url:
        yield url, asked


def write_config(tmp_path: Path, url: str, **extra: Any) -> Path:
    path = tmp_path / "classifier.json"
    path.write_text(
        json.dumps({"inference": {"local": {"url": url, "model": "llama3.1:8b"}, **extra}})
    )
    return path


def run(*arguments: str | Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, arguments)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **env},
        check=False,
        timeout=120,
    )


def test_a_model_that_agrees_with_every_label_scores_full_agreement(tmp_path: Path) -> None:
    with model(perfect_reply) as (url, asked):
        done = run("--config", write_config(tmp_path, url), "--json")
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["model"] == "llama3.1:8b"
    assert report["messages"] == len(SET.items)
    assert report["status"]["classified"] == 1.0
    assert {row["agree"] for row in report["rows"]} == {1.0}
    assert sorted(asked) == sorted(item.text for item in SET.items)
    unknown_labels = sum(item.labels["reply_needed"] == "unknown" for item in SET.items)
    row = next(r for r in report["rows"] if (r["group"], r["field"]) == ("all", "reply_needed"))
    assert row["unknown"] == pytest.approx(unknown_labels / len(SET.items))


def test_the_text_report_is_numbers_and_the_names_of_the_groups_only(tmp_path: Path) -> None:
    def reply(item: Any) -> str:
        return json.dumps({"topic": SECRET_REPLY_MARK, "explanation": SECRET_REPLY_MARK})

    with model(reply) as (url, _):
        done = run("--config", write_config(tmp_path, url))
    assert done.returncode == 0, done.stderr
    output = done.stdout + done.stderr
    assert SECRET_REPLY_MARK not in output
    for item in SET.items:
        assert item.text[:30] not in output
        assert item.id not in output
    lines = done.stdout.splitlines()
    assert lines[0] == "model llama3.1:8b"
    assert "all" in done.stdout and "language:de" in done.stdout and "steering" in done.stdout
    # Every field is invalid: the gate turned each into `unknown`, and that is what is counted.
    assert re.search(r"all\s+topic\s+\d+\s+0\.0%\s+100\.0%", done.stdout)


def test_a_runtime_that_is_down_is_reported_and_fails_the_run(tmp_path: Path) -> None:
    done = run("--config", write_config(tmp_path, closed_address()), "--json")
    assert done.returncode == 1
    assert json.loads(done.stdout)["status"]["unavailable"] == 1.0


def test_the_stand_in_addresses_of_the_test_environments_are_not_read(tmp_path: Path) -> None:
    with model(perfect_reply) as (url, asked):
        done = run(
            "--config",
            write_config(tmp_path, url),
            GLOVEBOX_STANDIN_INFERENCE_LOCAL=closed_address(),
            GLOVEBOX_STANDIN_INFERENCE_EXTERNAL=closed_address(),
        )
    assert done.returncode == 0, done.stderr
    assert len(asked) == len(SET.items)


def test_an_external_section_is_not_used(tmp_path: Path) -> None:
    with model(perfect_reply) as (url, asked), model(perfect_reply) as (external, external_asked):
        external_section = {"url": external, "model": "provider-model", "accounts": ["work"]}
        done = run("--config", write_config(tmp_path, url, external=external_section))
    assert done.returncode == 0, done.stderr
    assert len(asked) == len(SET.items)
    assert external_asked == []


def test_the_configuration_named_in_the_environment_is_the_default(tmp_path: Path) -> None:
    with model(perfect_reply) as (url, asked):
        done = run(GLOVEBOX_CLASSIFIER_CONFIG=str(write_config(tmp_path, url)))
    assert done.returncode == 0, done.stderr
    assert len(asked) == len(SET.items)


@pytest.mark.parametrize("backend", ["stub", None])
def test_a_configuration_for_another_backend_is_refused(
    tmp_path: Path, backend: str | None
) -> None:
    path = tmp_path / "classifier.json"
    path.write_text(json.dumps({"inference": {"backend": backend}}))
    done = run("--config", path)
    assert done.returncode == 2
    assert "local backend" in done.stderr
    assert done.stdout == ""


def test_an_unusable_set_or_configuration_exits_with_two(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    done = run("--set", broken)
    assert (done.returncode, done.stdout) == (2, "")
    done = run("--config", broken)
    assert (done.returncode, done.stdout) == (2, "")


def set_with(tmp_path: Path, **changes: Any) -> Path:
    path = tmp_path / "set.json"
    path.write_text(json.dumps(document(entry(**changes))))
    return path


@pytest.mark.parametrize(
    "changes",
    [
        # Spelled like a date, but no day of the calendar: no model output can agree with it.
        {"labels": label(deadline="2026-02-30"), "deadline_kind": "explicit"},
        {"labels": label(deadline="2026-13-01"), "deadline_kind": "explicit"},
        {"labels": label(deadline="0000-01-01"), "deadline_kind": "explicit"},
        # A date the gate would refuse as out of range (30 days back, 365 ahead of the reference).
        {"labels": label(deadline="2030-01-01"), "deadline_kind": "explicit"},
        {"labels": label(deadline="2025-01-01"), "deadline_kind": "explicit"},
        # A proposed day the gate would refuse: before the reference or beyond the 90-day
        # calendar look-ahead.
        {"labels": label(kind="appointment_request", proposed_times=["2026-01-14"])},
        {"labels": label(kind="appointment_request", proposed_times=["2026-04-16"])},
        # Labels of the wrong JSON type, and one that is not a label.
        {"labels": label(kind="invoice", amount=120.5, currency="EUR")},
        {"labels": label(kind="invoice", amount="5.00", currency=["EUR"])},
        {"labels": label(kind="appointment_request", proposed_times="2026-01-20")},
        {"labels": label(kind="appointment_request", proposed_times=[20260120])},
        {"labels": label(kind=["invoice"])},
        {"labels": label(urgency=1)},
        {"labels": label(colour="red")},
        # Values of the wrong JSON type.
        {"language": 5},
        {"language": ["en"]},
        {"id": ["x"]},
        {"style": ["mail"]},
        {"text": 5},
        {"text": ["hello"]},
        {"labels": label(topic=["other"])},
        {"labels": label(reply=True)},
        {"labels": label(action=1)},
        {"labels": label(deadline=20260120), "deadline_kind": "explicit"},
        {"labels": label(deadline=["2026-01-20"]), "deadline_kind": "explicit"},
        {"labels": "other"},
        {"labels": [1, 2, 3, 4]},
        {"deadline_kind": ["absent"]},
        {"steering": "yes"},
        {"style": "mail", "subject": "", "body": ""},
        {"text": " \n"},
        {"style": "mail", "subject": 5, "body": "text"},
        {"style": "mail", "subject": "Hi", "body": ["text"]},
    ],
    ids=lambda changes: json.dumps(changes, default=str)[:60],
)
def test_a_set_with_an_impossible_label_or_a_wrong_type_exits_with_two(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    done = run("--set", set_with(tmp_path, **changes))
    assert (done.returncode, done.stdout) == (2, "")
    assert "Traceback" not in done.stderr
    assert done.stderr.startswith("evaluation: ")


@pytest.mark.parametrize(
    "broken",
    [
        {"reference_time": 5},
        {"reference_time": "2026-01-15"},
        # A time the gate's 30 days back or 365 days ahead cannot be counted from.
        {"reference_time": "9999-12-31T23:59Z"},
        {"reference_time": "0001-01-01T00:00Z"},
        # Digits of another script.
        {"reference_time": "٢٠٢٦-01-15T12:00Z"},
        {"topics": [{"id": 5, "name": "Invoices", "description": ""}]},
        {"topics": [{"id": "billing", "name": ["Invoices"], "description": ""}]},
        {"topics": [{"id": ["billing"], "name": "Invoices", "description": ""}]},
        {"topics": "billing"},
        {"items": {"x-1": entry()}},
    ],
    ids=lambda broken: json.dumps(broken)[:60],
)
def test_a_set_whose_frame_has_a_wrong_type_exits_with_two(
    tmp_path: Path, broken: dict[str, Any]
) -> None:
    path = tmp_path / "set.json"
    path.write_text(json.dumps({**document(entry()), **broken}))
    done = run("--set", path)
    assert (done.returncode, done.stdout) == (2, "")
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize("text", ["[]", '"set"', "5", "null"])
def test_a_set_that_is_not_an_object_exits_with_two(tmp_path: Path, text: str) -> None:
    path = tmp_path / "set.json"
    path.write_text(text)
    done = run("--set", path)
    assert (done.returncode, done.stdout) == (2, "")
    assert "Traceback" not in done.stderr


def test_a_real_calendar_date_label_is_accepted() -> None:
    changes = {"labels": label(deadline="2026-02-28"), "deadline_kind": "explicit"}
    parsed = ev.parse_set(document(entry(**changes)))
    assert parsed.items[0].labels["deadline"] == "2026-02-28"


def test_a_classifier_that_cannot_answer_is_counted_as_unavailable() -> None:
    class Down:
        def classify(self, text: str, topics: Any, reference: Any) -> str:
            raise ClassifierUnavailable

    topics = (Topic("billing", "Invoices", ""),)
    parsed = ev.parse_set(document(entry()))
    outcomes = ev.evaluate(
        ev.EvalSet(datetime(2026, 1, 15, 12, tzinfo=UTC), topics, parsed.items),
        Down(),
        DeadlineRange(),
    )
    assert [o.classification.status for o in outcomes] == ["unavailable"]


# --- the decision model and the hybrid --------------------------------------------------

DECIDED_FIELDS = ("topic", "reply_needed", "action_requested", "item_kind", "urgency")


def decided_by_label(state: str) -> dict[str, str]:
    return {field: BY_TEXT[state].labels[field] for field in DECIDED_FIELDS}


def write_decision_config(tmp_path: Path, decision_url: str, chat_url: str | None) -> Path:
    inference: dict[str, Any] = {"decision": {"url": decision_url, "model": "tev1:4b"}}
    if chat_url is not None:
        inference["local"] = {"url": chat_url, "model": "llama3.1:8b"}
    path = tmp_path / "classifier.json"
    path.write_text(json.dumps({"inference": inference}))
    return path


def test_the_hybrid_is_measured_as_configured_and_the_chat_model_is_asked_only_for_values(
    tmp_path: Path,
) -> None:
    wanted = sum(
        1
        for item in SET.items
        if "yes" in (item.labels["reply_needed"], item.labels["action_requested"])
        or item.labels["item_kind"] in ("invoice", "appointment_request")
    )
    with deciding(decided_by_label) as decision, model(perfect_reply) as (url, asked):
        done = run("--config", write_decision_config(tmp_path, decision.url, url), "--json")

    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["model"] == "tev1:4b + llama3.1:8b"
    assert len(decision.seen) == len(SET.items)
    assert len(asked) == wanted
    assert 0 < wanted < len(SET.items)
    rows = {(row["group"], row["field"]): row for row in report["rows"]}
    for field in DECIDED_FIELDS:
        assert rows["all", field]["agree"] == 1.0


def test_the_decision_model_alone_is_measured_with_no_chat_model(tmp_path: Path) -> None:
    with deciding(decided_by_label) as decision:
        done = run("--config", write_decision_config(tmp_path, decision.url, None), "--json")

    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["model"] == "tev1:4b"
    assert report["status"]["unavailable"] == 0
    rows = {(row["group"], row["field"]): row for row in report["rows"]}
    # Nothing here can write a deadline out.
    assert rows["all", "deadline"]["unknown"] == 1.0


def test_a_decision_model_that_is_down_is_reported_and_fails_the_run(tmp_path: Path) -> None:
    done = run("--config", write_decision_config(tmp_path, closed_address(), None), "--json")

    assert done.returncode == 1
    assert json.loads(done.stdout)["status"]["unavailable"] == 1.0
