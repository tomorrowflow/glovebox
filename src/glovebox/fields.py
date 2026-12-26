"""Closed value types shared by tool inputs and outputs.

No type here is a free string: each is a handle, a minute-precision timestamp, a count or a
page cursor, with a fixed length and an anchored pattern.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StringConstraints

from glovebox.formats import (
    AMOUNT_MAX_LENGTH,
    AMOUNT_PATTERN,
    COUNT_MAX_LENGTH,
    COUNT_PATTERN,
    CURSOR_LENGTH,
    CURSOR_PATTERN,
    HANDLE_LENGTH,
    HANDLE_PATTERN,
    LABEL_MAX_LENGTH,
    LABEL_PATTERN,
    MAX_PROPOSED_TIMES,
    MINUTE_FORMAT,
    MINUTE_LENGTH,
    MINUTE_PATTERN,
    SKIPPED_MAX_LENGTH,
    SKIPPED_PATTERN,
    TOPIC_ID_MAX_LENGTH,
    TOPIC_ID_PATTERN,
    is_label,
)


def _is_a_minute(value: str) -> str:
    datetime.strptime(value, MINUTE_FORMAT)
    return value


def _is_a_label(value: str) -> str:
    if not is_label(value):
        raise ValueError("not a label")
    return value


Handle = Annotated[
    str,
    StringConstraints(pattern=HANDLE_PATTERN, min_length=HANDLE_LENGTH, max_length=HANDLE_LENGTH),
]
# What the operator wrote for a contact or an account: no sender, organizer or participant
# ever writes one.
Label = Annotated[
    str,
    StringConstraints(pattern=LABEL_PATTERN, min_length=1, max_length=LABEL_MAX_LENGTH),
    AfterValidator(_is_a_label),
]
Minute = Annotated[
    str,
    StringConstraints(pattern=MINUTE_PATTERN, min_length=MINUTE_LENGTH, max_length=MINUTE_LENGTH),
    AfterValidator(_is_a_minute),
]
TopicId = Annotated[
    str, StringConstraints(pattern=TOPIC_ID_PATTERN, min_length=1, max_length=TOPIC_ID_MAX_LENGTH)
]
YesNoUnknown = Literal["yes", "no", "unknown"]
# The state of the Contacts sync, the closed list of `sync_record.STATES` (a test keeps them one).
ContactsSyncState = Literal[
    "stopped", "permission_lost", "blocked", "incomplete_read", "held", "ok", "never"
]
YesNo = Literal["yes", "no"]
# Whose commitment it is: `of_me` was asked of the account owner, `by_me` promised by them.
Direction = Literal["of_me", "by_me"]
# What the `answered` field and its filter mean, for the output schema and the input schema alike.
ANSWERED_TEXT = (
    "Whether the account owner wrote in the item's thread in a later minute than the item "
    "was received (in a group, any message of theirs counts): yes or no; unknown for a "
    "source that does not deliver the owner's own messages, and where it cannot vouch for "
    "having them all (yes only if a message shows it). Derived from where and when they "
    "wrote, never from what; unlike the semantic fields it is not a judgment."
)
# How far a classification got: every field valid, some valid, none valid, no answer, or not
# yet asked (the background classifier has not reached the item).
ClassificationStatus = Literal["classified", "partial", "invalid", "unavailable", "pending"]
ItemKind = Literal[
    "invoice", "appointment_request", "newsletter", "notification", "personal", "other", "unknown"
]
Urgency = Literal["high", "normal", "low", "unknown"]
# The currency of an invoice's amount: one of a closed list, or `unknown`.
Currency = Literal["EUR", "CHF", "USD", "GBP", "unknown"]
# An invoice's amount, or `unknown` when the classifier named none that could be validated.
Amount = (
    Annotated[
        str,
        StringConstraints(pattern=AMOUNT_PATTERN, min_length=4, max_length=AMOUNT_MAX_LENGTH),
    ]
    | Literal["unknown"]
)
# An appointment request's proposed start times (an empty list: none proposed), or `unknown`
# when the classifier's answer could not be validated.
ProposedTimes = Annotated[list[Minute], Field(max_length=MAX_PROPOSED_TIMES)] | Literal["unknown"]
# Whether a calendar event holds the operator's time. `busy`: it does. `tentative`: it may.
# `free`: it does not (cancelled, declined or marked as free time). `unknown`: the source said
# something outside this vocabulary, which is never taken to mean free.
BusyStatus = Literal["busy", "tentative", "free", "unknown"]
# A deadline is a minute timestamp, or `unknown`.
Deadline = Minute | Literal["unknown"]
# "0" to "1000", or "1000+" for anything above the cap.
Count = Annotated[
    str, StringConstraints(pattern=COUNT_PATTERN, min_length=1, max_length=COUNT_MAX_LENGTH)
]
# "0" to "10", or "10+" for anything above the cap.
SkippedCount = Annotated[
    str, StringConstraints(pattern=SKIPPED_PATTERN, min_length=1, max_length=SKIPPED_MAX_LENGTH)
]
Cursor = Annotated[
    str,
    StringConstraints(pattern=CURSOR_PATTERN, min_length=CURSOR_LENGTH, max_length=CURSOR_LENGTH),
]
