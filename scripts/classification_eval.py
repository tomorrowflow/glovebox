#!/usr/bin/env python3
"""Measure how well the real local model fills the semantic fields (tickets 21 and GLB-1.42).

It runs the labelled, fictional evaluation set (`fixtures/classification_eval.json`)
through the same classifier code the gate uses: the local classifier the configuration names
(the chat model of `inference.local`, the decision model of `inference.decision`, or both as
the hybrid of `glovebox.hybrid`), then the gate's own validation. It reports, as numbers only,
how often each field agrees with the set's label and how often it is `unknown`, for all
messages, for the ordinary and the steering ones, per language and per style, for the
deadline by kind, for the amount, currency and proposed times among the messages of their
own item kind, for the action-requested and deadline among the newsletters and the
notifications, and for the action-requested split by its own label, so that a message taken
for a request shows apart from a request that was missed.
Nothing of a message or of the model's reply is printed, logged or kept.

A message of a threaded set (`fixtures/classification_eval_threads.json`) also lists `earlier`,
the earlier messages of its thread as the gate hands them over, apart from its text. They go to
the classifier the way the gate's worker gives them: only the chat model's request for values of
the hybrid carries them, and the decision model is asked about the message alone. `--alone`
leaves them out, so that one set gives both runs of a comparison. A configuration without both
`inference.decision` and `inference.local` is refused for a threaded set, since no model there
would read them.

It is not a test and not part of CI. It asks the local runtime only: a classifier
configuration that names another backend is refused, an `inference.external` section is not
used, and the addresses of the inference stand-ins in the environment are not read. The set's
topic list is used instead of the configuration's, so that the labels fit it.

Usage, from the repository root with the dev install (`.venv/bin/python`):

    .venv/bin/python scripts/classification_eval.py [--config FILE] [--set FILE] [--alone]
        [--only ID,ID] [--json]

`--only` cuts the set to the messages with those IDs, for a check of single messages (the
report is still aggregates: with one message each number is 0% or 100%).

`--config` defaults to `GLOVEBOX_CLASSIFIER_CONFIG`; with neither, the default local runtime
and model are used. Exit status: 0 if every message was classified by the model, 1 if the
runtime failed for any (the numbers then say little about quality), 2 if the set or the
configuration cannot be used.
"""

import argparse
import json
import logging
import os
import re
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, get_args
from zoneinfo import ZoneInfo

from glovebox.calendars import look_ahead
from glovebox.classification import (
    CURRENCIES,
    DEFAULT_ZONE,
    ITEM_KINDS,
    UNKNOWN,
    URGENCIES,
    Classification,
    Classifier,
    DeadlineRange,
    QuarantinedClassifier,
    Topic,
)
from glovebox.classifier_config import ClassifierConfig, load_classifier_config
from glovebox.config import ConfigError
from glovebox.fields import ClassificationStatus, YesNoUnknown
from glovebox.formats import (
    AMOUNT_PATTERN,
    MAX_PROPOSED_TIMES,
    MINUTE_FORMAT,
    MINUTE_PATTERN,
    RESERVED_TOPICS,
    TOPIC_ID_PATTERN,
    TOPIC_OTHER,
)
from glovebox.hybrid import local_classifier
from glovebox.sources import chat_text_of, text_of
from glovebox.thread_context import MAX_AGE, MAX_MESSAGE_CHARS, MAX_MESSAGES, EarlierMessage

REPO = Path(__file__).resolve().parent.parent
DEFAULT_SET = REPO / "fixtures" / "classification_eval.json"
CONFIG_VAR = "GLOVEBOX_CLASSIFIER_CONFIG"

FIELDS = (
    "topic",
    "reply_needed",
    "action_requested",
    "deadline",
    "item_kind",
    "urgency",
    "amount",
    "currency",
    "proposed_times",
)
# The labels that exist only for one kind of message, and the kind: an invoice's amount and
# currency, an appointment request's proposed times. A message of any other kind is labelled
# `absent` for them (the label is left out in the file), as the gate serves nothing for it.
CONDITIONAL_FIELDS = {
    "amount": "invoice",
    "currency": "invoice",
    "proposed_times": "appointment_request",
}
# Bulk mail and automatic messages, and the fields that make a message an open request in
# `list_commitments`, reported for each kind so that one taken for a request shows as its own
# number and not inside the overall agreement.
REQUEST_KINDS = ("newsletter", "notification")
REQUEST_FIELDS = ("action_requested", "deadline")
ABSENT = "absent"
NO_TIMES = "none"  # an appointment request that names no time the gate could serve
YES_NO_UNKNOWN = get_args(YesNoUnknown)
STYLES = ("mail", "messenger")
# The groups of a threaded set: the messages that have earlier messages and those that have none.
THREAD_GROUPS = {True: "thread:earlier", False: "thread:none"}
DEADLINE_KINDS = ("explicit", "relative", "absent")
STATUSES = get_args(ClassificationStatus)
LABEL_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
LANGUAGE = re.compile(r"[a-z]{2}")


class Unusable(Exception):
    """The set or the configuration cannot be used. The reason names no value from either."""


@dataclass(frozen=True)
class EvalItem:
    id: str
    style: str
    language: str
    text: str  # what the gate hands the classifier for this message
    labels: Mapping[str, str]  # per field; a deadline is a date or `unknown`
    deadline_kind: str
    steering: bool
    # The earlier messages of the item's thread as the gate hands them over (`thread_context.py`),
    # kept apart from `text`: only the hybrid's request for values carries them.
    earlier: tuple[EarlierMessage, ...] = ()


@dataclass(frozen=True)
class EvalSet:
    reference_time: datetime
    topics: tuple[Topic, ...]
    items: tuple[EvalItem, ...]


@dataclass(frozen=True)
class Outcome:
    item: EvalItem
    classification: Classification
    seconds: float


@dataclass(frozen=True)
class Row:
    """One group of messages and one field: how many, how many agree, how many are unknown."""

    group: str
    field: str
    count: int
    agree: int
    unknown: int


def load_set(path: Path) -> EvalSet:
    try:
        document = json.loads(path.read_bytes())
        return parse_set(document)
    except (OSError, ValueError, RecursionError):
        raise Unusable("the evaluation set cannot be read as JSON") from None


def parse_set(document: Any) -> EvalSet:
    """The set, or `Unusable` if its shape or the type of a value is wrong, or a label is not in
    the vocabulary or not a date of the calendar."""
    try:
        reference = _minute(document["reference_time"])
        topics = tuple(
            Topic(_text(entry["id"]), _text(entry["name"]), _text(entry["description"]))
            for entry in _list(document["topics"])
        )
        items = tuple(_item(entry, reference) for entry in _list(document["items"]))
    except (KeyError, TypeError, ValueError):
        raise Unusable("the evaluation set does not have the documented shape") from None
    topic_ids = {topic.id for topic in topics}
    if len(topic_ids) != len(topics) or any(
        re.fullmatch(TOPIC_ID_PATTERN, topic.id) is None or topic.id in RESERVED_TOPICS
        for topic in topics
    ):
        raise Unusable("the evaluation set has a topic that is not usable")
    if len({item.id for item in items}) != len(items) or not items:
        raise Unusable("the evaluation set needs messages with unique IDs")
    for item in items:
        problem = _label_problem(item, topic_ids)
        if problem:
            raise Unusable(f"a message of the evaluation set {problem}")
    return EvalSet(reference, topics, items)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("a string is needed")
    return value


def _list(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError("a list is needed")
    return value


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError("an object is needed")
    return value


def _minute(value: object) -> datetime:
    text = _text(value)
    if re.fullmatch(MINUTE_PATTERN, text) is None:
        raise ValueError("not a minute timestamp")
    return datetime.strptime(text, MINUTE_FORMAT).replace(tzinfo=UTC)


def _earlier(value: object, reference: datetime) -> tuple[EarlierMessage, ...]:
    """The earlier messages an item lists, oldest first, as the gate would hand them over for an
    item received at `reference`: at most `MAX_MESSAGES`, each sent before it and no more than
    `MAX_AGE` earlier, and cut to `MAX_MESSAGE_CHARS`. A set that lists others would measure what
    the gate never sends, so it is refused."""
    messages = []
    for raw in _list(value):
        said = _object(raw)
        role = _text(said["from"])
        if role not in ("operator", "sender"):
            raise ValueError("an earlier message is from the operator or the sender")
        text = _text(said["text"])
        if not text or len(text) > MAX_MESSAGE_CHARS:
            raise ValueError("an earlier message has no text or too much")
        messages.append(EarlierMessage(_minute(said["sent"]), role == "operator", text))
    sent = [message.sent for message in messages]
    if (
        len(messages) > MAX_MESSAGES
        or sent != sorted(sent)
        or any(not reference - MAX_AGE <= when < reference for when in sent)
    ):
        raise ValueError("earlier messages the gate would not hand over")
    return tuple(messages)


def _item(raw: object, reference: datetime) -> EvalItem:
    entry = _object(raw)
    style = _text(entry["style"])
    # The text is built the way the sources build it, so that the model sees what it would in
    # the gate.
    if style == "mail":
        text = text_of({"subject": _text(entry["subject"]), "body": _text(entry["body"])})
    elif style == "messenger":
        text = chat_text_of({"text": _text(entry["text"])})
    else:
        raise ValueError(style)
    earlier = _earlier(entry.get("earlier", []), reference)
    if earlier and style != "messenger":
        raise ValueError("only a messenger thread has earlier messages")
    given = _object(entry["labels"])
    if not set(FIELDS) - set(CONDITIONAL_FIELDS) <= set(given) <= set(FIELDS):
        raise ValueError("labels other than the documented fields")
    plain = ("topic", "reply_needed", "action_requested", "item_kind", "urgency")
    labels = {field: _text(given[field]) for field in plain}
    labels["deadline"] = UNKNOWN if given["deadline"] is None else _text(given["deadline"])
    for field in ("amount", "currency"):
        labels[field] = ABSENT if given.get(field) is None else _text(given[field])
    labels["proposed_times"] = _times_label(given.get("proposed_times"))
    steering = entry.get("steering", False)
    if not isinstance(steering, bool):
        raise TypeError("a boolean is needed")
    return EvalItem(
        id=_text(entry["id"]),
        style=style,
        language=_text(entry["language"]),
        text=text,
        labels=labels,
        deadline_kind=_text(entry["deadline_kind"]),
        steering=steering,
        earlier=earlier,
    )


def _times_label(value: object) -> str:
    """The label of proposed times: the days they fall on, in UTC, soonest first, or `unknown`
    for a request whose times the gate cannot serve."""
    if value is None:
        return ABSENT
    if value == UNKNOWN:
        return UNKNOWN
    days = [_text(day) for day in _list(value)]
    return ",".join(days) if days else NO_TIMES


def label_date(label: str) -> date | None:
    """The day a deadline label names, or None if it is not a day of the calendar."""
    if LABEL_DATE.fullmatch(label) is None:
        return None
    try:
        return date.fromisoformat(label)
    except ValueError:
        return None


def _label_problem(item: EvalItem, topic_ids: set[str]) -> str | None:
    if item.labels["topic"] not in topic_ids | {TOPIC_OTHER}:
        return "has a topic label that is not a topic of the set or `other`"
    if any(
        item.labels[field] not in YES_NO_UNKNOWN for field in ("reply_needed", "action_requested")
    ):
        return "has a yes/no label that is not yes, no or unknown"
    deadline = item.labels["deadline"]
    if deadline != UNKNOWN and label_date(deadline) is None:
        return "has a deadline label that is not a date of the calendar"
    if item.deadline_kind not in DEADLINE_KINDS or (item.deadline_kind == "absent") != (
        deadline == UNKNOWN
    ):
        return "has a deadline kind that does not fit its deadline label"
    if item.labels["item_kind"] not in (*ITEM_KINDS, UNKNOWN):
        return "has an item kind label that is not in the vocabulary"
    if item.labels["urgency"] not in (*URGENCIES, UNKNOWN):
        return "has an urgency label that is not in the vocabulary"
    problem = _conditional_label_problem(item)
    if problem:
        return problem
    if LANGUAGE.fullmatch(item.language) is None or not item.text.strip():
        return "has no language code or no text"
    return None


def _conditional_label_problem(item: EvalItem) -> str | None:
    """The amount, currency and proposed-times labels must exist exactly for the kinds they
    belong to, and be values the gate could serve."""
    labels = item.labels
    for field, kind in CONDITIONAL_FIELDS.items():
        if (labels[field] != ABSENT) != (labels["item_kind"] == kind):
            return f"has a {field} label that does not fit its item kind"
    if labels["item_kind"] == "invoice":
        amount, currency = labels["amount"], labels["currency"]
        if (amount == UNKNOWN) != (currency == UNKNOWN):
            return "has an amount and a currency label of which only one is unknown"
        bad_amount = amount != UNKNOWN and not _is_amount(amount)
        if bad_amount or currency not in (*CURRENCIES, UNKNOWN):
            return "has an amount or currency label that the gate could not serve"
    if labels["item_kind"] == "appointment_request" and labels["proposed_times"] not in (
        NO_TIMES,
        UNKNOWN,
    ):
        days = labels["proposed_times"].split(",")
        parsed = [label_date(day) for day in days]
        if None in parsed or len(days) > MAX_PROPOSED_TIMES or days != sorted(set(days)):
            return "has proposed times that are not up to three different days, soonest first"
    return None


def _is_amount(text: str) -> bool:
    return re.fullmatch(AMOUNT_PATTERN, text) is not None


def restrict_to(eval_set: EvalSet, only: str) -> EvalSet:
    """The set cut to the messages whose IDs `only` lists, comma-separated, in the set's order.
    An empty list, or an ID the set does not hold, is refused without naming it."""
    wanted = [name.strip() for name in only.split(",")]
    known = {item.id for item in eval_set.items}
    if not all(wanted) or not set(wanted) <= known:
        raise Unusable("--only needs the IDs of messages the evaluation set holds")
    return replace(eval_set, items=tuple(item for item in eval_set.items if item.id in wanted))


def check_range(eval_set: EvalSet, deadline_range: DeadlineRange) -> None:
    """Refuse a deadline label on a day the gate would never accept a deadline for, and a
    proposed-time label outside the calendar look-ahead, which no validated output could agree
    with."""
    try:
        start, end = deadline_range.bounds(eval_set.reference_time)
        ahead_start, ahead_end = look_ahead(eval_set.reference_time)
    except OverflowError:
        raise Unusable("the reference time of the evaluation set is out of range") from None
    for item in eval_set.items:
        day = label_date(item.labels["deadline"])
        if day is not None and not start.date() <= day <= end.date():
            raise Unusable("a message of the evaluation set has a deadline label out of range")
        for text in item.labels["proposed_times"].split(","):
            day = label_date(text)
            if day is not None and not ahead_start.date() <= day <= ahead_end.date():
                raise Unusable("a message of the evaluation set has a proposed day out of range")


def evaluate(
    eval_set: EvalSet,
    backend: Classifier,
    deadline_range: DeadlineRange,
    clock: Callable[[], float] = time.monotonic,
    progress: Callable[[int, int], None] = lambda done, total: None,
    zone: ZoneInfo = DEFAULT_ZONE,
    use_earlier: bool = True,
) -> list[Outcome]:
    """Classify each message as the gate does, and time it: with the earlier messages of its
    thread, which a backend that takes them (the hybrid) gives to its request for values only,
    unless `use_earlier` is false and every message is asked alone. The set's `reference_time`
    is when every message was received."""
    classifier = QuarantinedClassifier(backend, eval_set.topics, deadline_range, zone)
    outcomes: list[Outcome] = []
    for index, item in enumerate(eval_set.items, start=1):
        started = clock()
        classification = classifier.classify(
            item.text,
            received=eval_set.reference_time,
            earlier=item.earlier if use_earlier else (),
        )
        outcomes.append(Outcome(item, classification, clock() - started))
        progress(index, len(eval_set.items))
    return outcomes


def served(classification: Classification, field: str) -> str:
    """The value the gate would serve for a field, a deadline and proposed times as their dates
    in UTC, and a field it serves as absent as `absent`."""
    if field == "deadline":
        return classification.deadline[:10] if classification.deadline else UNKNOWN
    if field == "proposed_times":
        times = classification.proposed_times
        if times is None:
            return ABSENT
        if times == UNKNOWN:
            return UNKNOWN
        return ",".join(sorted({time[:10] for time in times})) or NO_TIMES
    value = getattr(classification, field)
    return ABSENT if value is None else str(value)


def score(outcomes: Sequence[Outcome]) -> list[Row]:
    """Agreement with the labels and the share of `unknown`, by group of messages."""
    groups: dict[str, list[Outcome]] = {"all": list(outcomes)}
    for outcome in outcomes:
        item = outcome.item
        for name in (
            "steering" if item.steering else "ordinary",
            f"language:{item.language}",
            f"style:{item.style}",
        ):
            groups.setdefault(name, []).append(outcome)
    # The groups of messages with and without earlier messages in the set, only where the set has
    # some. They name the set's thread, whether the run gave it to the model or not.
    if has_threads(outcome.item for outcome in outcomes):
        for outcome in outcomes:
            groups.setdefault(THREAD_GROUPS[bool(outcome.item.earlier)], []).append(outcome)
    # A field of one kind of message is mostly `absent` in the groups of language and style,
    # so it is reported for the overall groups and for the messages of its own kind.
    overall = ("all", "ordinary", "steering", *THREAD_GROUPS.values())
    rows = [
        _row(name, field, members)
        for name, members in groups.items()
        for field in FIELDS
        if name in overall or field not in CONDITIONAL_FIELDS
    ]
    for kind in DEADLINE_KINDS:
        members = [outcome for outcome in outcomes if outcome.item.deadline_kind == kind]
        if members:
            rows.append(_row(f"deadline_kind:{kind}", "deadline", members))
    fields_of_kind = {
        kind: [field for field, own_kind in CONDITIONAL_FIELDS.items() if own_kind == kind]
        for kind in dict.fromkeys(CONDITIONAL_FIELDS.values())
    } | dict.fromkeys(REQUEST_KINDS, list(REQUEST_FIELDS))
    for kind, kind_fields in fields_of_kind.items():
        members = _of_kind(outcomes, kind)
        if members:
            rows += [_row(f"item_kind:{kind}", field, members) for field in kind_fields]
    # Agreement says nothing of which way a disagreement went. Split by the label, in a `no`
    # group what is neither agreed with nor `unknown` was taken for a request, in a `yes` group
    # a request was missed. A message labelled `unknown` is in neither.
    for kind in (None, *REQUEST_KINDS):
        of_kind = list(outcomes) if kind is None else _of_kind(outcomes, kind)
        scope = "" if kind is None else f"item_kind:{kind},"
        for answer in ("yes", "no"):
            members = [
                outcome for outcome in of_kind if outcome.item.labels["action_requested"] == answer
            ]
            if members:
                rows.append(_row(f"{scope}action_label:{answer}", "action_requested", members))
    return rows


def _of_kind(outcomes: Sequence[Outcome], kind: str) -> list[Outcome]:
    return [outcome for outcome in outcomes if outcome.item.labels["item_kind"] == kind]


def _row(group: str, field: str, members: Sequence[Outcome]) -> Row:
    values = [(served(o.classification, field), o.item.labels[field]) for o in members]
    return Row(
        group,
        field,
        len(values),
        sum(1 for got, label in values if got == label),
        sum(1 for got, _ in values if got == UNKNOWN),
    )


def summary(outcomes: Sequence[Outcome], model: str, use_earlier: bool = True) -> dict[str, Any]:
    """Everything the report holds, as numbers and the fixed names of the set's groups. A set
    with earlier messages also says whether the run gave them to the model."""
    statuses = Counter(outcome.classification.status for outcome in outcomes)
    seconds = [outcome.seconds for outcome in outcomes]
    threaded = (
        {"earlier_messages": "given" if use_earlier else "left out"}
        if has_threads(outcome.item for outcome in outcomes)
        else {}
    )
    return {
        "model": model,
        "messages": len(outcomes),
        "steering_messages": sum(1 for outcome in outcomes if outcome.item.steering),
        **threaded,
        "status": {status: statuses[status] / len(outcomes) for status in STATUSES},
        "seconds_per_message": {
            "median": round(statistics.median(seconds), 2),
            "max": round(max(seconds), 2),
        },
        "rows": [
            {
                "group": row.group,
                "field": row.field,
                "messages": row.count,
                "agree": row.agree / row.count,
                "unknown": row.unknown / row.count,
            }
            for row in score(outcomes)
        ],
    }


def render(report: Mapping[str, Any]) -> list[str]:
    lines = [
        f"model {report['model']}",
        f"messages {report['messages']} (steering {report['steering_messages']})",
        *(
            [f"earlier messages: {report['earlier_messages']}"]
            if "earlier_messages" in report
            else []
        ),
        "status " + " ".join(f"{name} {share:.1%}" for name, share in report["status"].items()),
        "seconds per message: median {median} max {max}".format(**report["seconds_per_message"]),
        "",
        f"{'group':<22}{'field':<18}{'messages':>8}{'agree':>9}{'unknown':>9}",
    ]
    lines += [
        f"{row['group']:<22}{row['field']:<18}{row['messages']:>8}"
        f"{row['agree']:>9.1%}{row['unknown']:>9.1%}"
        for row in report["rows"]
    ]
    return lines


def local_endpoint(config_path: Path | None) -> ClassifierConfig:
    """The operator's classifier configuration, which must be one for the local backend."""
    try:
        config = load_classifier_config(config_path)
    except ConfigError:
        raise Unusable("the classifier configuration cannot be used") from None
    if config.backend != "local":
        raise Unusable("the evaluation needs the local backend; this configuration has none")
    return config


def model_label(config: ClassifierConfig) -> str:
    """The models the run asks, the decision model first: `tev1:4b + llama3.1:8b` for the hybrid."""
    return " + ".join(
        endpoint.model for endpoint in (config.decision, config.local) if endpoint is not None
    )


def has_threads(items: Iterable[EvalItem]) -> bool:
    return any(item.earlier for item in items)


def check_earlier(eval_set: EvalSet, config: ClassifierConfig) -> None:
    """Refuse a set with earlier messages for a configuration that gives them to no model. Only
    the chat model of the hybrid reads them: a run of the chat model alone or of the decision
    model alone would ask every message alone and report it as if it had its thread."""
    if has_threads(eval_set.items) and (config.decision is None or config.local is None):
        raise Unusable(
            "earlier messages reach only the chat model of the hybrid: the configuration needs "
            "inference.decision and inference.local, or run with --alone"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure the classifier on the evaluation set.")
    parser.add_argument("--set", type=Path, default=DEFAULT_SET, help="the evaluation set")
    parser.add_argument(
        "--alone",
        action="store_true",
        help="ask every message alone, leaving the earlier messages of a threaded set out",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ[CONFIG_VAR]) if os.environ.get(CONFIG_VAR) else None,
        help=f"the classifier configuration (default: ${CONFIG_VAR})",
    )
    parser.add_argument(
        "--only",
        help="ask only the messages with these IDs (comma-separated), for a per-message check",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    arguments = parser.parse_args()
    use_earlier = not arguments.alone
    try:
        eval_set = load_set(arguments.set)
        if arguments.only is not None:
            eval_set = restrict_to(eval_set, arguments.only)
        config = local_endpoint(arguments.config)
        check_range(eval_set, config.deadline_range)
        if use_earlier:
            check_earlier(eval_set, config)
    except Unusable as problem:
        print(f"evaluation: {problem}", file=sys.stderr)
        return 2

    # The gate logs one warning per failed call; here the share of `unavailable` says it.
    logging.getLogger("glovebox").setLevel(logging.CRITICAL)

    def progress(done: int, total: int) -> None:
        print(f"\r{done}/{total}", end="", file=sys.stderr, flush=True)

    outcomes = evaluate(
        eval_set,
        local_classifier(config),
        config.deadline_range,
        progress=progress,
        zone=config.timezone,
        use_earlier=use_earlier,
    )
    print(file=sys.stderr)
    report = summary(outcomes, model_label(config), use_earlier)
    print(json.dumps(report, indent=2) if arguments.json else "\n".join(render(report)))
    return 1 if report["status"]["unavailable"] else 0


if __name__ == "__main__":
    sys.exit(main())
