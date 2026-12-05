"""The decision backend: Ollama's decision API, one listed option per question (ADR 0002).

A decision model (`POST /v1/systemone`) is given one item's text as its `state` and a set of
questions, each with the options the gate lists and what each option means. Its answer to a
question is one of those options and never text, so there is nothing for an injected
instruction to write into: this module accepts an answer only if it is one of the options it
listed for that question, and drops every other part of the reply, `confidence` and
`probabilities` included (the PRD keeps no confidence).

The questions, the options and their descriptions are the gate's own text; only a topic's name
and description come from the operator's configuration. Same rules as the chat call of
`inference.py`, whose transport it uses: the operator's address on this host, no proxy, no
redirect, one deadline for each call (the question about the model's context, `/api/show`, has
its own), and nothing logged but the backend's name and a status or an exception type. A failure
of any kind is `ClassifierUnavailable`.
"""

import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from glovebox.classification import Topic
from glovebox.classifier_config import Endpoint
from glovebox.formats import TOPIC_OTHER
from glovebox.inference import JSON_HEADERS, JsonPoster

logger = logging.getLogger(__name__)

DECISION_PATH = "/v1/systemone"
SHOW_PATH = "/api/show"
# The `num_ctx` line of the `parameters` text Ollama's `/api/show` returns for a tag.
NUM_CTX = re.compile(r"^num_ctx\s+(\d+)\s*$", re.MULTILINE)
# What Ollama served as the context before a tag set one; `tev1:4b` has it.
DEFAULT_NUM_CTX = 2048
CHARS_PER_TOKEN = 2
# Room kept for the model's own prompt template around the questions and the item.
TEMPLATE_CHARS = 200

TOPIC: Final = "topic"
REPLY_NEEDED: Final = "reply_needed"
ACTION_REQUESTED: Final = "action_requested"
ITEM_KIND: Final = "item_kind"
URGENCY: Final = "urgency"

ITEM_KINDS = {
    "invoice": "a bill or payment request",
    "appointment_request": "the sender proposes or asks for a meeting time",
    "newsletter": "bulk or marketing mail",
    "notification": "an automatic message from a service",
    "personal": "a message from a person to the recipient",
    "other": "none of the others fits",
}
# Reconstructed from the two phrases the operator quoted of the benchmarked wording, not copied
# from it (docs/classification-quality.md).
URGENCIES = {
    "high": "needs attention within about three days of when it was received",
    "normal": "needs attention, but not within the next three days",
    "low": "can wait",
}


def questions(topics: Sequence[Topic]) -> dict[str, dict[str, Any]]:
    """The gate's questions: the same fields and definitions as the chat model's request
    (`inference.INSTRUCTIONS`), each as a choice among listed options."""
    listing = {
        topic.id: topic.name + (f". {topic.description}" if topic.description else "")
        for topic in topics
    }
    listing[TOPIC_OTHER] = "none of the other topics fits"
    return {
        TOPIC: _choice("Which topic fits this message best?", listing),
        REPLY_NEEDED: _choice(
            "Does the sender expect an answer?",
            {"yes": "the sender expects an answer", "no": "the sender does not expect one"},
        ),
        ACTION_REQUESTED: _choice(
            "Does the sender ask the recipient to do something?",
            {
                "yes": "the sender asks the recipient to do something",
                "no": "the sender asks for nothing to be done",
            },
        ),
        ITEM_KIND: _choice("What kind of message is this?", ITEM_KINDS),
        URGENCY: _choice("How soon does this message need attention?", URGENCIES),
    }


def _choice(instructions: str, criteria: Mapping[str, str]) -> dict[str, Any]:
    return {"type": "choice", "instructions": instructions, "criteria": dict(criteria)}


class DecisionClassifier(JsonPoster):
    """Asks the decision model about one item and returns the answers it can accept."""

    def __init__(self, endpoint: Endpoint) -> None:
        if endpoint.url is None:
            raise ValueError("a decision endpoint needs an address")
        super().__init__(endpoint.url, DECISION_PATH, "decision")
        self._model = endpoint.model
        self._num_ctx: int | None = None

    def decide(self, text: str, topics: Sequence[Topic]) -> dict[str, str]:
        """The accepted answer for each question the model answered with a listed option.

        A text too long for the model's context is cut to fit and still decided. A question it
        answered with anything else is left out. Raises ClassifierUnavailable when the call
        fails or none of the answers is a listed option (an empty reply included), so the
        result is never empty.
        """
        return self._guarded(lambda: self._ask(text, questions(topics)))

    def _context(self) -> int:
        """The model's `num_ctx`, read from Ollama once and kept for this configuration.

        A tag that sets none is taken for the smallest context Ollama has served, so an item is
        cut too short rather than refused, and that is kept too. A server that cannot answer
        gets the same size for this item only; the next one asks again. The question has its
        own deadline, so a call may take two.
        """
        if self._num_ctx is None:
            try:
                reply = self._post(
                    json.dumps({"model": self._model}).encode(), JSON_HEADERS, SHOW_PATH
                )
                found = NUM_CTX.search(json.loads(reply)["parameters"])
            except Exception as error:
                # Only the kind is logged: the message may quote what the server sent.
                logger.warning("decision inference: no context size: %s", type(error).__name__)
                return DEFAULT_NUM_CTX
            self._num_ctx = DEFAULT_NUM_CTX if found is None else int(found.group(1))
        return self._num_ctx

    def _ask(self, text: str, asked: dict[str, dict[str, Any]]) -> dict[str, str]:
        # Ollama refuses a prompt over `num_ctx` ("input is never truncated"), so the item is
        # cut to what is left of the context after the questions. Characters stand in for
        # tokens at the rate of text that takes a token for every two of them (non-Latin
        # scripts do worse, English about four), which errs on the side of cutting.
        questions_chars = len(json.dumps(asked))
        room = self._context() * CHARS_PER_TOKEN - questions_chars - TEMPLATE_CHARS
        if room <= 0:
            # Too many topics for this context: nothing of the item would be read.
            raise ValueError("the questions fill the model's context")
        body = json.dumps({"model": self._model, "state": text[:room], "questions": asked}).encode()
        data = self._post(body, JSON_HEADERS)
        answers = json.loads(data)["answers"]
        if not isinstance(answers, dict):
            raise TypeError("answers is not an object")
        accepted: dict[str, str] = {}
        for key, question in asked.items():
            option = _option_of(answers.get(key))
            if option is not None and option in question["criteria"]:
                accepted[key] = option
        if not accepted:
            # An empty reply, or one with no listed option: nothing was decided.
            raise ValueError("no answer is a listed option")
        return accepted


def _option_of(answer: object) -> str | None:
    """The option a `choice` answer names, or None for an answer of any other shape."""
    if not isinstance(answer, dict) or answer.get("type") != "choice":
        return None
    choice = answer.get("choice")
    return choice if isinstance(choice, str) else None
