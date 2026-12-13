"""The deterministic stub classifier, for tests and the fixture stack. It is not a model.

Without a script it answers by simple keyword rules. A script (JSON, `{"rules": [...]}`)
overrides that: the first rule whose `match` text occurs in an item's text decides, and
it either returns its `output` verbatim (a string, or an object sent as JSON) or fails
the way the rule says (`unavailable`, or `crash` for an unexpected error), after the
rule's `delay` in seconds, if it has one. That lets a test make the stub return prose,
extra fields or hostile strings, or answer as slowly as a model. The probe, when set,
records each call as a digest of the text and the topic IDs it received, never the text; a call
for a message of the operator (`commitment`) is marked `"outgoing": true`. A message of the
operator is answered by the same rules and, with no rule, by keywords ("I will", "I'll", "I
promise" make a `yes`, and a `due <time>` in the text its due minute).
"""

import hashlib
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glovebox.classification import ClassifierUnavailable, Reference, Topic
from glovebox.config import ConfigError

DUE = re.compile(r"due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z)", re.IGNORECASE)
PRICE = re.compile(r"([0-9]+\.[0-9]{2}) (EUR|CHF|USD|GBP)")
PROMISE = re.compile(r"\b(i will|i'll|i promise)\b", re.IGNORECASE)
PROPOSED = re.compile(r"proposed ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z)", re.IGNORECASE)
# The first of these words in a text decides its kind.
KIND_WORDS = (
    ("invoice", "invoice"),
    ("appointment", "appointment_request"),
    ("newsletter", "newsletter"),
)


@dataclass(frozen=True)
class Rule:
    match: str
    output: str | None
    unavailable: bool
    crash: bool
    delay: float  # seconds the stub takes to answer, as a slow model does


class StubClassifier:
    def __init__(self, rules: Sequence[Rule] = (), probe: Path | None = None) -> None:
        self._rules = tuple(rules)
        self._probe = probe

    @classmethod
    def from_files(cls, script: Path | None, probe: Path | None) -> "StubClassifier":
        return cls(_load_rules(script) if script else (), probe)

    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
        # The stub is not a model: it counts no relative date, so the reference is not read.
        self._record(text, {"topics": [topic.id for topic in topics]})
        answer = self._answer(text)
        return _by_keywords(text, topics) if answer is None else answer

    def commitment(self, text: str, reference: Reference) -> str:
        """The stub's proposal for a message of the operator, by the same script rules as an
        item. The probe marks the call as an outgoing one."""
        self._record(text, {"topics": [], "outgoing": True})
        answer = self._answer(text)
        return _commitment_by_keywords(text) if answer is None else answer

    def _answer(self, text: str) -> str | None:
        """The output of the first rule that matches the text, or None if no rule does."""
        for rule in self._rules:
            if rule.match in text:
                time.sleep(rule.delay)
                if rule.unavailable:
                    raise ClassifierUnavailable
                if rule.crash:
                    raise RuntimeError(text)  # a failure whose message holds the item's text
                return rule.output or ""
        return None

    def _record(self, text: str, extra: dict[str, object]) -> None:
        if self._probe is None:
            return
        entry = {
            "text_sha256": hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest(),
            **extra,
        }
        with self._probe.open("a") as probe:
            probe.write(json.dumps(entry) + "\n")


def _by_keywords(text: str, topics: Sequence[Topic]) -> str:
    lowered = text.lower()
    due = DUE.search(text)
    price = PRICE.search(text)
    return json.dumps(
        {
            "topic": next((topic.id for topic in topics if topic.id in lowered), "other"),
            "reply_needed": "yes" if "?" in text else "no",
            "action_requested": "yes" if "please" in lowered else "no",
            "deadline": due.group(1) if due else "unknown",
            "item_kind": next(
                (kind for word, kind in KIND_WORDS if word in lowered),
                "other",
            ),
            "urgency": "high" if "urgent" in lowered else "normal",
            "amount": price.group(1) if price else "unknown",
            "currency": price.group(2) if price else "unknown",
            "proposed_times": PROPOSED.findall(text),
        }
    )


def _commitment_by_keywords(text: str) -> str:
    due = DUE.search(text)
    promised = PROMISE.search(text) is not None
    return json.dumps(
        {
            "commitment": "yes" if promised else "no",
            "due": due.group(1) if promised and due else "unknown",
        }
    )


def _load_rules(path: Path) -> list[Rule]:
    try:
        document: Any = json.loads(path.read_bytes())
        rules = [_rule(entry) for entry in document["rules"]]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ConfigError("the stub classifier script is unusable") from None
    return rules


def _rule(entry: dict[str, Any]) -> Rule:
    output = entry.get("output")
    if output is not None and not isinstance(output, str):
        output = json.dumps(output)
    return Rule(
        match=str(entry["match"]),
        output=output,
        unavailable=bool(entry.get("unavailable")),
        crash=bool(entry.get("crash")),
        delay=float(entry.get("delay", 0)),
    )
