"""The quarantined classifier's seam and the validation of what it proposes (ADR 0002).

The classifier is a plain function of three inputs: one item's text, the operator's topic
list and a reference time (the moment the item was received and the operator's time zone,
both made by the gate, so that a relative date in the text has something to count from), and,
for a backend that takes it, the earlier messages of the item's thread (`thread_context.py`). It
has no tool, no credential and no other item's handle to use, and what it returns is
untrusted text. This module is the only place that text is read: it is parsed,
and each of the semantic fields is checked on its own against its closed vocabulary or
bounds. A field that fails becomes `unknown`; the raw output is dropped as soon as
it has been checked and is neither logged nor kept.
"""

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Final, Literal, Protocol, get_args, runtime_checkable
from zoneinfo import ZoneInfo

from glovebox.calendars import look_ahead
from glovebox.fields import ClassificationStatus, Currency, ItemKind, Urgency
from glovebox.formats import (
    AMOUNT_MAX,
    MAX_PROPOSED_TIMES,
    MINUTE_FORMAT,
    RESERVED_TOPICS,
    TOPIC_UNKNOWN,
    WINDOW_DAYS,
    minute,
)
from glovebox.thread_context import EarlierMessage

logger = logging.getLogger(__name__)

MAX_OUTPUT_CHARS = 2048
# A deadline can lie this far ahead of the classification unless the operator sets a range.
DEFAULT_DEADLINE_DAYS_AHEAD = 365

UNKNOWN: Final = "unknown"
# The fields every item has, then the ones that exist only for an invoice (`amount`,
# `currency`) or an appointment request (`proposed_times`), in the order the gate stores them.
CORE_FIELDS: Final = (
    "topic",
    "reply_needed",
    "action_requested",
    "deadline",
    "item_kind",
    "urgency",
)
SEMANTIC_FIELDS: Final = (*CORE_FIELDS, "amount", "currency", "proposed_times")
# Proposed times as classified: minutes soonest first (possibly none), or `unknown`.
Times = tuple[str, ...] | Literal["unknown"]
YES_NO = ("yes", "no")
ITEM_KINDS = tuple(kind for kind in get_args(ItemKind) if kind != "unknown")
URGENCIES = tuple(level for level in get_args(Urgency) if level != "unknown")
CURRENCIES = tuple(code for code in get_args(Currency) if code != "unknown")
# ASCII digits only, up to two places; a sign, an exponent or a separator is not an amount.
AMOUNT_SHAPE = re.compile(r"[0-9]{1,7}(\.[0-9]{1,2})?")
# ISO 8601 with an explicit offset, ASCII digits only; seconds and a fraction are dropped.
DEADLINE_SHAPE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-9]{2})"
)
# A proposed time that names a time of day and no day, as the model is asked to write it.
TIME_OF_DAY_SHAPE = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
# An appointment request with a time this close to its receipt is at least `high` urgency.
URGENT_WITHIN: Final = timedelta(hours=48)


@dataclass(frozen=True)
class Topic:
    """One configured topic. Only the ID ever leaves the gate; the name and description
    brief the classifier."""

    id: str
    name: str = field(repr=False)
    description: str = field(repr=False)


class ClassifierUnavailable(Exception):
    """The classifier cannot answer right now. It carries no detail on purpose."""


class ClassifierRefused(ClassifierUnavailable):
    """The classifier will not take this item's text, and asking again with the same text and
    configuration changes nothing: the model answered a client error that does not say to try
    later (it is too long for the model even after it was cut to the length the model measured,
    or the request is refused some other way)."""


DEFAULT_ZONE: Final = ZoneInfo("Europe/Berlin")


@dataclass(frozen=True)
class Reference:
    """What a relative date in an item's text ("tomorrow", "by Friday") is counted from: the
    moment the item was received, and the operator's time zone, in which the date is read."""

    received: datetime  # UTC, truncated to the minute
    zone: ZoneInfo


@dataclass(frozen=True)
class SentReference(Reference):
    """The same for a message of the operator: `received` is the moment it was sent. It adds
    no input, only the word the request uses for that moment."""


class Classifier(Protocol):
    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
        """The classifier's raw proposal for one item: text in, text out.

        Raises ClassifierUnavailable when it cannot answer.
        """
        ...


@runtime_checkable
class ContextClassifier(Protocol):
    """A backend that can read an item together with the earlier messages of its thread. Only
    such a backend is ever given them: any other asks about the item alone."""

    def classify_in_thread(
        self,
        text: str,
        topics: Sequence[Topic],
        reference: Reference,
        earlier: Sequence[EarlierMessage],
    ) -> str:
        """The backend's raw proposal for one item, `earlier` being context only: the item is
        the message to judge.

        Raises ClassifierUnavailable when it cannot answer.
        """
        ...


@runtime_checkable
class CommitmentClassifier(Protocol):
    """A backend that can also read the operator's own message for a promise."""

    def commitment(self, text: str, reference: Reference) -> str:
        """The backend's raw proposal for one outgoing message: text in, text out. The
        reference is the time the message was sent (`SentReference`).

        Raises ClassifierUnavailable when it cannot answer.
        """
        ...


@dataclass(frozen=True)
class Commitment:
    """What the classifier made of one message of the operator: whether it promises something
    (`yes`, `no` or `unknown`) and the minute the promise is due (None for `unknown`; only a
    `yes` has one). `refused` is the same mark as on a `Classification`."""

    commitment: str
    due: str | None
    status: ClassificationStatus
    refused: bool = False


COMMITMENT_UNAVAILABLE = Commitment(UNKNOWN, None, "unavailable")
COMMITMENT_REFUSED = replace(COMMITMENT_UNAVAILABLE, refused=True)
COMMITMENT_INVALID = Commitment(UNKNOWN, None, "invalid")


@dataclass(frozen=True)
class Classification:
    """The semantic fields as the gate serves them, and how the classification went.

    `amount` and `currency` exist only for an `invoice` and `proposed_times` only for an
    `appointment_request`; for any other item they are None, which is served as absent.
    `refused` marks an `unavailable` item the classifier will never take as it is: it is stored
    with the item, and the worker does not ask about it again for that text and configuration.
    `invalid_fields` names the fields whose proposal failed validation, which is why they are
    `unknown`: a field the model answered `unknown` is valid and is not among them. None is a
    classification stored before that was recorded.
    """

    topic: str
    reply_needed: str
    action_requested: str
    deadline: str | None  # a minute timestamp, or None for `unknown`
    item_kind: str
    urgency: str
    amount: str | None  # an invoice's amount with two places, or `unknown`
    currency: str | None  # an invoice's currency, or `unknown`
    proposed_times: Times | None  # minute timestamps soonest first, or `unknown`
    status: ClassificationStatus
    refused: bool = False
    invalid_fields: tuple[str, ...] | None = ()


def _without_answer(status: ClassificationStatus) -> Classification:
    return Classification(
        TOPIC_UNKNOWN, UNKNOWN, UNKNOWN, None, UNKNOWN, UNKNOWN, None, None, None, status
    )


UNAVAILABLE = _without_answer("unavailable")
REFUSED = replace(UNAVAILABLE, refused=True)
PENDING = _without_answer("pending")
INVALID = replace(_without_answer("invalid"), invalid_fields=CORE_FIELDS)


@dataclass(frozen=True)
class DeadlineRange:
    """The inclusive range a deadline must fall in. A bound that is not set is relative to
    the moment the item was received, or the message sent, never to the moment of classification."""

    start: datetime | None = None
    end: datetime | None = None

    def bounds(self, moment: datetime) -> tuple[datetime, datetime]:
        start = self.start or moment - timedelta(days=WINDOW_DAYS)
        end = self.end or moment + timedelta(days=DEFAULT_DEADLINE_DAYS_AHEAD)
        return start, end


class QuarantinedClassifier:
    """Runs the classifier for one item at a time and releases only validated fields.

    Each item is its own quarantine: whatever one item's classification does, including
    failing in any way, changes nothing about another's.
    """

    def __init__(
        self,
        backend: Classifier | None,
        topics: Sequence[Topic],
        deadline_range: DeadlineRange,
        zone: ZoneInfo = DEFAULT_ZONE,
    ) -> None:
        self._backend = backend
        self._topics = tuple(topics)
        self._range = deadline_range
        self._zone = zone

    @property
    def answers(self) -> bool:
        """Whether there is a backend to ask. Without one every item is `unavailable`, and
        no one needs to be asked to know it."""
        return self._backend is not None

    @property
    def takes_context(self) -> bool:
        """Whether the backend reads the earlier messages of an item's thread. Where it does
        not, no one need pick them."""
        return isinstance(self._backend, ContextClassifier)

    def classify(
        self, text: str, *, received: datetime, earlier: Sequence[EarlierMessage] = ()
    ) -> Classification:
        """The classification of one item received at `received`. The ranges of a deadline and
        of proposed times are counted from the receipt, so the answer does not depend on when
        this ran; what has passed by the time of a read is the read's to judge. `earlier` is
        the context of the item's thread, handed to a backend that takes it and dropped for
        any other."""
        backend = self._backend
        if backend is None:
            return UNAVAILABLE
        reference = Reference(received, self._zone)
        try:
            if earlier and isinstance(backend, ContextClassifier):
                raw = backend.classify_in_thread(text, self._topics, reference, earlier)
            else:
                raw = backend.classify(text, self._topics, reference)
        except ClassifierRefused:
            logger.warning("classifier refused the item")
            return REFUSED
        except ClassifierUnavailable:
            logger.warning("classifier unavailable")
            return UNAVAILABLE
        except Exception as error:
            # Only the type is logged: an exception message may hold the item's text.
            logger.warning("classifier failed: %s", type(error).__name__)
            return UNAVAILABLE
        return validate(
            raw,
            {topic.id for topic in self._topics},
            *self._range.bounds(received),
            look_ahead(received),
            reference,
        )

    def classify_outgoing(self, text: str, *, sent: datetime) -> Commitment:
        """The commitment of one message of the operator, sent at `sent`. The text is the
        operator's own, but the output is no more trusted than an item's."""
        backend = self._backend
        if not isinstance(backend, CommitmentClassifier):
            return COMMITMENT_UNAVAILABLE
        try:
            raw = backend.commitment(text, SentReference(sent, self._zone))
        except ClassifierRefused:
            logger.warning("classifier refused the message")
            return COMMITMENT_REFUSED
        except ClassifierUnavailable:
            logger.warning("classifier unavailable")
            return COMMITMENT_UNAVAILABLE
        except Exception as error:
            logger.warning("classifier failed: %s", type(error).__name__)
            return COMMITMENT_UNAVAILABLE
        return validate_commitment(raw, *self._range.bounds(sent))


def validate_commitment(raw: object, earliest: datetime, latest: datetime) -> Commitment:
    """Check a raw proposal for a message of the operator. The output holds nothing of `raw`
    itself: a constant of this module or a parsed minute. A proposal that is no object, or whose
    `commitment` is not `yes`, `no` or `unknown`, is `invalid` and all `unknown`. The due minute
    is read only for a `yes`; one that is not valid leaves a `partial` commitment."""
    proposal = _parse(raw)
    commitment = None if proposal is None else _yes_no(proposal.get("commitment"))
    if proposal is None or commitment is None:
        return COMMITMENT_INVALID
    if commitment != "yes":
        return Commitment(commitment, None, "classified")
    due_valid, due = _deadline(proposal.get("due"), earliest, latest)
    return Commitment(commitment, due, "classified" if due_valid else "partial")


def validate(
    raw: object,
    topic_ids: set[str],
    earliest: datetime,
    latest: datetime,
    proposal_range: tuple[datetime, datetime],
    reference: Reference,
) -> Classification:
    """Check a raw proposal field by field. The output holds nothing of `raw` itself:
    every value in it is a constant of this module, a configured topic ID, a parsed
    minute or an amount rebuilt from digits.

    `earliest` and `latest` bound a deadline, `proposal_range` the times an appointment
    request proposes. An amount and its currency are checked only for an invoice and the
    proposed times only for an appointment request: for any other kind the model's
    values for them are not read, and the item has none. A proposed time written as a time of
    day alone is resolved against `reference`. An appointment request whose deadline or
    earliest proposed time, once valid, is within `URGENT_WITHIN` of the reference's receipt
    is `high` urgency whatever the model said.
    """
    proposal = _parse(raw)
    if proposal is None:
        return INVALID
    topic = _topic(proposal.get("topic"), topic_ids)
    reply_needed = _yes_no(proposal.get("reply_needed"))
    action_requested = _yes_no(proposal.get("action_requested"))
    deadline_valid, deadline = _deadline(proposal.get("deadline"), earliest, latest)
    item_kind = _choice(proposal.get("item_kind"), ITEM_KINDS)
    urgency = _choice(proposal.get("urgency"), URGENCIES)
    valid = {
        "topic": topic is not None,
        "reply_needed": reply_needed is not None,
        "action_requested": action_requested is not None,
        "deadline": deadline_valid,
        "item_kind": item_kind is not None,
    }
    amount = currency = proposed_times = None
    if item_kind == "invoice":
        amount_valid, amount, currency = _price(proposal.get("amount"), proposal.get("currency"))
        valid["amount"] = valid["currency"] = amount_valid
    elif item_kind == "appointment_request":
        times_valid, proposed_times = _times(
            proposal.get("proposed_times"), *proposal_range, reference
        )
        valid["proposed_times"] = times_valid
        if _is_near(deadline, proposed_times, reference.received):
            urgency = "high"
    valid["urgency"] = urgency is not None
    status: ClassificationStatus = (
        "classified" if all(valid.values()) else "partial" if any(valid.values()) else "invalid"
    )
    return Classification(
        topic=topic or TOPIC_UNKNOWN,
        reply_needed=reply_needed or UNKNOWN,
        action_requested=action_requested or UNKNOWN,
        deadline=deadline,
        item_kind=item_kind or UNKNOWN,
        urgency=urgency or UNKNOWN,
        amount=amount,
        currency=currency,
        proposed_times=proposed_times,
        status=status,
        invalid_fields=tuple(field for field in SEMANTIC_FIELDS if not valid.get(field, True)),
    )


def _parse(raw: object) -> dict[str, object] | None:
    """The proposal as an object, or None for prose, other JSON or anything oversized."""
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        return None
    try:
        proposal = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return proposal if isinstance(proposal, dict) else None


def _topic(value: object, topic_ids: set[str]) -> str | None:
    if isinstance(value, str) and (value in topic_ids or value in RESERVED_TOPICS):
        return value
    return None


def _yes_no(value: object) -> str | None:
    # `unknown` is a legitimate answer; it is simply what the field would be anyway.
    if isinstance(value, str) and (value in YES_NO or value == UNKNOWN):
        return value
    return None


def _choice(value: object, vocabulary: tuple[str, ...]) -> str | None:
    if isinstance(value, str) and (value in vocabulary or value == UNKNOWN):
        return value
    return None


def _deadline(value: object, earliest: datetime, latest: datetime) -> tuple[bool, str | None]:
    """Whether the proposal was valid, and the minute it names (None for `unknown`)."""
    if value == UNKNOWN:
        return True, None
    moment = _moment(value, earliest, latest)
    return moment is not None, moment


def _moment(
    value: object, earliest: datetime, latest: datetime, reference: Reference | None = None
) -> str | None:
    """The minute a proposed timestamp names, if it is well formed and inside the range. With a
    `reference`, a time of day alone (`13:00`) names its next occurrence after the receipt."""
    if not isinstance(value, str):
        return None
    if reference is not None and (clock := TIME_OF_DAY_SHAPE.fullmatch(value)):
        parsed = _next_occurrence(time(int(clock[1]), int(clock[2])), reference)
    elif DEADLINE_SHAPE.fullmatch(value):
        try:
            parsed = datetime.fromisoformat(value).astimezone(UTC).replace(second=0, microsecond=0)
        except (ValueError, OverflowError):
            return None
    else:
        return None
    if not earliest.replace(second=0, microsecond=0) <= parsed <= latest:
        return None
    return minute(parsed)


def _next_occurrence(clock: time, reference: Reference) -> datetime:
    """The first moment after the receipt at which the clock of the reference's zone shows
    `clock`, in UTC. A day on which the clocks skip that time has none, and the next day's is
    taken; on a day it is shown twice (the clocks going back) both count."""
    day = reference.received.astimezone(reference.zone).date()
    while True:
        local = datetime.combine(day, clock, reference.zone)
        moments = sorted(local.replace(fold=fold).astimezone(UTC) for fold in (0, 1))
        for moment in moments:
            if moment.astimezone(reference.zone).time() == clock and moment > reference.received:
                return moment
        day += timedelta(days=1)


def _is_near(deadline: str | None, proposed_times: Times | None, received: datetime) -> bool:
    """Whether the deadline or any proposed time (minutes, as validated) is no earlier than the
    receipt and no later than `URGENT_WITHIN` after it."""
    minutes = [*proposed_times] if isinstance(proposed_times, tuple) else []
    if deadline is not None:
        minutes.append(deadline)
    moments = (datetime.strptime(value, MINUTE_FORMAT).replace(tzinfo=UTC) for value in minutes)
    return any(received <= moment <= received + URGENT_WITHIN for moment in moments)


def _times(
    value: object, earliest: datetime, latest: datetime, reference: Reference
) -> tuple[bool, Times]:
    """Whether the proposal was valid, and its minutes, soonest first. An empty list is a
    valid answer (no time is proposed); a proposal that is not valid is `unknown` as a whole,
    never in part, as is one that says so. An entry that is a time of day alone is resolved
    against the reference."""
    if value == UNKNOWN:
        return True, UNKNOWN
    if not isinstance(value, list) or len(value) > MAX_PROPOSED_TIMES:
        return False, UNKNOWN
    moments = [_moment(entry, earliest, latest, reference) for entry in value]
    if None in moments:
        return False, UNKNOWN
    return True, tuple(sorted({moment for moment in moments if moment is not None}))


def _price(amount: object, currency: object) -> tuple[bool, str, str]:
    """Whether the proposal was valid, and the amount and currency to serve. The two stand
    or fall together: a figure without its currency, or the reverse, is not an amount."""
    figure = UNKNOWN if amount == UNKNOWN else _amount(amount)
    code = currency if isinstance(currency, str) and currency in (*CURRENCIES, UNKNOWN) else None
    if figure is None or code is None:
        return False, UNKNOWN, UNKNOWN
    if UNKNOWN in (figure, code):
        return True, UNKNOWN, UNKNOWN
    return True, figure, code


def _amount(value: object) -> str | None:
    """A number or numeric string of up to two places from 0 to AMOUNT_MAX, spelled with
    exactly two places."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    text = value if isinstance(value, str) else repr(value)
    if AMOUNT_SHAPE.fullmatch(text) is None:
        return None
    number = Decimal(text)
    return f"{number:.2f}" if number <= AMOUNT_MAX else None
