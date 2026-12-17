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
its own), and nothing logged but the backend's name and a status or an exception type, and for a
`400` the words of its body that the gate lists (`_redacted`). A failure of any kind is
`ClassifierUnavailable`; one that asking again cannot change, a client error that does not say to
try later or a text too long even when cut, is `ClassifierRefused`.
"""

import http
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from glovebox.classification import ClassifierRefused, Topic
from glovebox.classifier_config import Endpoint
from glovebox.formats import TOPIC_OTHER
from glovebox.inference import JSON_HEADERS, BadStatus, JsonPoster

logger = logging.getLogger(__name__)

DECISION_PATH = "/v1/systemone"
SHOW_PATH = "/api/show"
# The `num_ctx` line of the `parameters` text Ollama's `/api/show` returns for a tag.
NUM_CTX = re.compile(r"^num_ctx\s+(\d+)\s*$", re.MULTILINE)
# What Ollama served as the context before a tag set one; `tev1:4b` has it.
DEFAULT_NUM_CTX = 2048
# Ollama refuses a prompt over `num_ctx` ("input is never truncated"), so the gate fits the
# prompt to it with an estimate that is generous for ordinary text: an ASCII character counts
# as half a token (English is about a quarter) and any other as a whole one (a CJK ideograph is
# about that; an emoji or a rare character can cost more, and so can a long run of digits or
# base64). A cost is kept in half tokens, `units`, so that it stays a whole number.
UNITS_PER_TOKEN = 2
# What Ollama answers (`400`) to a prompt over `num_ctx`: "prompt 0 has 11050 tokens; expected
# 1–8192 (input is never truncated)". The count is the measure the estimate lacks.
TOO_LONG = re.compile(r"has (\d+) tokens; expected 1[–-](\d+)")
# The share of the measured room an item that was refused is cut to, so that the cut does not
# end a token or two over (the questions around it are not cut, so this is also slack for them).
REFIT_MARGIN = 0.9
# Room kept, in tokens, for the model's own prompt template around the questions and the item.
TEMPLATE_TOKENS = 100
# The most of an item the questions must leave room for, in tokens, before the topics'
# descriptions give way; a shorter item needs only its own length.
MIN_ITEM_TOKENS = 300
# How much of each topic's description the questions keep, tried in this order until the
# questions leave room for the item. A topic's ID and name are never dropped.
DESCRIPTION_CAPS = (None, 200, 100, 40, 0)
# What of a `400` body is logged (`_redacted`): a word of this list, which is the gate's own
# vocabulary for what a server says of a request that cannot be served (Ollama's "prompt 0 has
# 11050 tokens; expected 1–8192 (input is never truncated)", a JSON that does not parse, a model
# or a field that is not there), and a number only after a word of `COUNT_WORDS`. Nothing else,
# however short, since the body may quote the item.
LOGGED_WORDS = frozenset(
    "a an and answer answers any at bad be body cannot character choice choices context criteria"
    " decision does empty eof error exceed exceeded exceeds expected failed field found go has have"
    " in input instructions invalid is json length less limit long max maximum missing model most"
    " must never no not of one option options or parse prompt question questions request"
    " required same size state support supported than the this to token tokens too truncated type"
    " unexpected unknown unmarshal unsupported value window with".split()
)
COUNT_WORDS = frozenset(
    "prompt has expected exceeds exceeded limit length max maximum size".split()
)
LOGGED_NUMBER = re.compile(r"\d{1,9}([–-]\d{1,9})?")
MAX_LOGGED_WORDS = 24
ELISION = "…"

TOPIC: Final = "topic"
REPLY_NEEDED: Final = "reply_needed"
ACTION_REQUESTED: Final = "action_requested"
ITEM_KIND: Final = "item_kind"
URGENCY: Final = "urgency"
COMMITMENT: Final = "commitment"

ITEM_KINDS = {
    "invoice": "a bill or payment request",
    "appointment_request": "the sender proposes or asks for a meeting time",
    "newsletter": "bulk or marketing mail",
    "notification": "an automatic message from a service",
    "personal": "a message from a person to the recipient",
    "other": "none of the others fits",
}
# The labelling convention of the evaluation set (docs/classification-quality.md): an action is
# a request for something other than an answer, and mail that only informs asks for nothing.
# The question and these options together are no longer than the ones they replaced (133
# characters): the questions share the model's context with the item, and a topic list that
# left the item room before must still leave it (tests/test_decision.py).
ACTION_INSTRUCTIONS = "Is more than a reply asked of the recipient?"
ACTION_OPTIONS = {
    "yes": "pay, return, add, unlock, approve, send a file",
    "no": "bulk mail, a notice that only informs",
}
# Reconstructed from the two phrases the operator quoted of the benchmarked wording, not copied
# from it (docs/classification-quality.md).
URGENCIES = {
    "high": "needs attention within about three days of when it was received",
    "normal": "needs attention, but not within the next three days",
    "low": "can wait",
}


def questions(topics: Sequence[Topic], description_chars: int | None = None) -> dict[str, Any]:
    """The gate's questions: the same fields as the chat model's request
    (`inference.INSTRUCTIONS`), each as a choice among listed options, with the definitions of
    its own wording (`action_requested` is narrower than the chat model's). Each topic's
    description is cut to `description_chars` (all of it for None)."""
    listing = {
        topic.id: topic.name
        + (f". {kept}" if (kept := topic.description[:description_chars]) else "")
        for topic in topics
    }
    listing[TOPIC_OTHER] = "none of the other topics fits"
    return {
        TOPIC: _choice("Which topic fits this message best?", listing),
        REPLY_NEEDED: _choice(
            "Does the sender expect an answer?",
            {"yes": "the sender expects an answer", "no": "the sender does not expect one"},
        ),
        ACTION_REQUESTED: _choice(ACTION_INSTRUCTIONS, ACTION_OPTIONS),
        ITEM_KIND: _choice("What kind of message is this?", ITEM_KINDS),
        URGENCY: _choice("How soon does this message need attention?", URGENCIES),
    }


def commitment_questions() -> dict[str, Any]:
    """The question asked of a message the operator wrote: whether it promises something."""
    return {
        COMMITMENT: _choice(
            "Does the writer promise to do something or to deliver something?",
            {
                "yes": "the writer promises to do something or to deliver something",
                "no": "the writer promises nothing",
            },
        )
    }


def _choice(instructions: str, criteria: Mapping[str, str]) -> dict[str, Any]:
    return {"type": "choice", "instructions": instructions, "criteria": dict(criteria)}


def _cost(char: str) -> int:
    return 1 if char.isascii() else UNITS_PER_TOKEN


def _units(text: str) -> int:
    return sum(_cost(char) for char in text)


def _fitted_questions(
    build: Callable[[int | None], dict[str, Any]], budget: int, item: str
) -> tuple[dict[str, Any], int]:
    """The questions `build` makes, with as much of the topics' descriptions (the cap it is
    given, None for all of it) as leaves room for the item in the `budget` of units, and the
    units that are left. The room needed is the item's own, or `MIN_ITEM_TOKENS` of it when it
    is longer. All the topics stay as options: only their descriptions give way. When even the
    bare names leave less than that, the item is given what they leave; ValueError only when
    they leave nothing."""
    needed = min(_units(item), MIN_ITEM_TOKENS * UNITS_PER_TOKEN)
    for cap in DESCRIPTION_CAPS:
        asked = build(cap)
        room = budget - _units(json.dumps(asked, ensure_ascii=False))
        if room > 0 and room >= needed:
            return asked, room
    if room <= 0:
        raise ValueError("the questions fill the model's context")
    return asked, room


def _prefix(text: str, units: int) -> str:
    """The longest start of `text` that costs at most `units`."""
    used = 0
    for position, char in enumerate(text):
        used += _cost(char)
        if used > units:
            return text[:position]
    return text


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

        What goes to the model is fitted to its context: the topics' descriptions are shortened
        before the item is, and the item is cut to what is left and still decided. A question it
        answered with anything else is left out. Raises ClassifierUnavailable when the call
        fails, when the topics' bare names leave no room for even the item's first character, or
        when none of the answers is a listed option (an empty reply included), so the result is
        never empty. An item Ollama refuses as too long is sent once more, cut by the ratio it
        measured; ClassifierRefused when that is refused too, and for any other client error but
        a timeout or a rate limit (408, 429), which are `ClassifierUnavailable` like a 5xx.
        """
        return self._guarded(lambda: self._ask(text, lambda cap: questions(topics, cap)))

    def decide_commitment(self, text: str) -> dict[str, str]:
        """The accepted answer to whether a message the operator wrote promises something
        (`commitment`), fitted and refused as `decide` does."""
        return self._guarded(lambda: self._ask(text, lambda _: commitment_questions()))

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

    def _ask(self, text: str, build: Callable[[int | None], dict[str, Any]]) -> dict[str, str]:
        budget = (self._context() - TEMPLATE_TOKENS) * UNITS_PER_TOKEN
        asked, room = _fitted_questions(build, budget, text)
        state = _prefix(text, room)
        if text and not state:
            # The room is smaller than the item's first character: nothing of it can be read.
            raise ValueError("the first character of the item does not fit the model's context")
        data = self._post_fitted(state, asked)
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

    def _post_fitted(self, state: str, asked: dict[str, Any]) -> bytes:
        """The reply to the question about `state`, which is sent a second time, cut by the
        ratio Ollama measured, when Ollama refuses it as too long (the estimate is wrong for
        text that takes a token or less a character: links, base64, tracking URLs).
        ClassifierRefused when the shorter one is refused as well, or when Ollama refuses it
        for good in any other way (`_refuse_if_permanent`)."""
        try:
            return self._post(self._body(state, asked), JSON_HEADERS, read_refusal=True)
        except BadStatus as refusal:
            ratio = _too_long_ratio(refusal)
            if ratio is None:
                raise self._refuse_if_permanent(refusal) from None
        # The count is the whole prompt's and the questions are not cut: the ratio is taken of
        # the prompt's characters, and what the questions use of them is not the item's.
        fixed = len(json.dumps(asked, ensure_ascii=False))
        shorter = state[: max(0, int((len(state) + fixed) * ratio * REFIT_MARGIN) - fixed)]
        if not shorter:
            raise ClassifierRefused from None
        try:
            return self._post(self._body(shorter, asked), JSON_HEADERS, read_refusal=True)
        except BadStatus as refusal:
            if _too_long_ratio(refusal) is None:
                raise self._refuse_if_permanent(refusal) from None
            raise ClassifierRefused from None

    def _refuse_if_permanent(self, refusal: BadStatus) -> BadStatus | ClassifierRefused:
        """What a status that is no length refusal comes to. A client error other than a timeout
        or a rate limit is one the same request gets again (GLB-1.94): it is logged here, with
        the start of its body redacted, and is `ClassifierRefused`, which the worker never asks
        about again for this text and configuration. Any other status is returned as it is, for
        `_guarded` to log and for the next pass to ask again."""
        if not refusal.permanent:
            return refusal
        logger.warning("%s inference failed: %s", self._label, _describe(refusal))
        return ClassifierRefused()

    def _body(self, state: str, asked: dict[str, Any]) -> bytes:
        return json.dumps({"model": self._model, "state": state, "questions": asked}).encode()


def _too_long_ratio(refusal: BadStatus) -> float | None:
    """The share of the prompt Ollama would take, `expected / has`, from its 400 "prompt 0 has
    11050 tokens; expected 1–8192"; None for any other reply, or one that says the prompt is not
    too long."""
    if refusal.status != http.HTTPStatus.BAD_REQUEST:
        return None
    try:
        found = TOO_LONG.search(json.loads(refusal.reply)["error"])
    except (ValueError, KeyError, TypeError):
        return None
    if found is None:
        return None
    has, expected = int(found.group(1)), int(found.group(2))
    return expected / has if has > expected > 0 else None


def _describe(refusal: BadStatus) -> str:
    """The status of a client error for the log, and for a `400`, whose body the transport
    reads, what it says with every word the gate does not know left out (`_redacted`)."""
    status = f"HTTP {refusal.status}"
    if refusal.status != http.HTTPStatus.BAD_REQUEST:
        return status
    return f"{status}: {_redacted(refusal.reply)}"


def _redacted(reply: bytes) -> str:
    """The `error` of a `400` body reduced to the words of `LOGGED_WORDS` and the numbers that
    follow a word of `COUNT_WORDS`, the first `MAX_LOGGED_WORDS` of its words, every other word
    and any longer rest as one `…`. A reply that is not an object with a text `error` says only
    that it is not recognized.

    The message may quote the request, and so the item's text, or a model's reply. A word the
    gate did not list is never logged, and a number only where a length message puts one, so
    quoted text shows at most the gate's own words (ADR 0002)."""
    if not reply:
        return "no body"
    try:
        message = json.loads(reply)["error"]
    except (ValueError, KeyError, TypeError):
        message = None
    if not isinstance(message, str):
        return "body not recognized"
    tokens = message.split()
    out: list[str] = []
    previous = ""
    for token in tokens[:MAX_LOGGED_WORDS]:
        word = token.strip(".,;:()")
        counted = previous in COUNT_WORDS and LOGGED_NUMBER.fullmatch(word)
        shown = word if word.lower() in LOGGED_WORDS or counted else ELISION
        previous = word.lower()
        # A run of words left out is one mark.
        if shown != ELISION or not out or out[-1] != ELISION:
            out.append(shown)
    if len(tokens) > MAX_LOGGED_WORDS and out[-1] != ELISION:
        out.append(ELISION)
    return " ".join(out)


def _option_of(answer: object) -> str | None:
    """The option a `choice` answer names, or None for an answer of any other shape."""
    if not isinstance(answer, dict) or answer.get("type") != "choice":
        return None
    choice = answer.get("choice")
    return choice if isinstance(choice, str) else None
