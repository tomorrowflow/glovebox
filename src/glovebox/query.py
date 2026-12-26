"""Tool inputs and page cursors.

Inputs are the same closed kinds as outputs: enums, handles, an operator's label, minute
timestamps, booleans, a bounded number and a cursor. There is no text or semantic query
parameter, and a label filter is matched by whole words against the operator's own labels only,
so nothing an agent sends can search what a sender wrote. The input models are both the
published input schemas and the rule every call is checked against.

A cursor is an offset plus a MAC over the caller, the query and that offset. It
reveals only a position, it cannot be forged, and it is invalid for any other token
identity or any other query.
"""

import base64
import hashlib
import hmac
import json
import struct
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from glovebox.fields import (
    ANSWERED_TEXT,
    BusyStatus,
    ClassificationStatus,
    Cursor,
    Direction,
    Handle,
    ItemKind,
    Label,
    Minute,
    TopicId,
    Urgency,
    YesNo,
    YesNoUnknown,
)
from glovebox.formats import CURSOR_LENGTH, LOOK_AHEAD_DAYS, MAX_ITEMS
from glovebox.sources import ReadStatus

SortOrder = Literal["received_desc", "received_asc", "unread_first", "attachments_first"]
EventSortOrder = Literal["start_asc", "start_desc"]
CommitmentSortOrder = Literal["due_asc", "due_desc"]
GroupBy = Literal[
    "sender_handle",
    "sender_label",
    "thread_handle",
    "read_status",
    "source_kind",
    "topic",
    "reply_needed",
    "action_requested",
    "deadline",
    "item_kind",
    "urgency",
    "classification_status",
    "answered",
]

OFFSET_BYTES = 4
MAC_BYTES = 16

# Per-field detail lives in the property descriptions: a client may cut a tool's own
# description (OpenClaw keeps 1,200 characters), and it keeps these.
SEMANTIC_TEXT = (
    "A judgment of a quarantined classifier: untrusted, `unknown` whenever the gate cannot "
    "validate one, and never an authorization for an action."
)
LIMIT_TEXT = f"Entries in one page, at most {MAX_ITEMS}."
CURSOR_TEXT = (
    "The next_cursor of the previous page, to get the next one. Opaque, and valid only for "
    "the same caller and query."
)
RANGE_FROM_TEXT = (
    "Start of the time range, a minute timestamp; leave it out for no lower bound. An event "
    "is in the range when it overlaps it: one that only touches it is not."
)
RANGE_TO_TEXT = (
    "End of the time range, a minute timestamp; leave it out for no upper bound. Events "
    f"outside the {LOOK_AHEAD_DAYS}-day look-ahead are not served, and one that runs past "
    "its end is cut there."
)


class AccountsInput(BaseModel):
    """Listing accounts takes no input."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Filters(BaseModel):
    """Every filter is optional; the ones given are combined with AND. Ranges are inclusive."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    read_status: ReadStatus | None = Field(default=None, description="Read status of the item.")
    received_from: Minute | None = Field(
        default=None,
        description="Earliest received time, a minute timestamp, inclusive.",
    )
    received_to: Minute | None = Field(
        default=None,
        description="Latest received time, a minute timestamp, inclusive.",
    )
    has_attachments: bool | None = Field(
        default=None, description="Whether the item has an attachment."
    )
    sender_handle: Handle | None = Field(default=None, description="Sender handle.")
    sender_label: Label | None = Field(
        default=None,
        description="Matches a sender's operator-written label (as served in "
        "`sender_label`) when every word of this value equals a whole word of that label, "
        "ignoring case; words are split at spaces and at `-_.'`. `Tobias` finds `Tobias Meier` "
        "and `Tobias Weiss`, `tobias meier` only the first, and `Tob` neither. A value no "
        "label matches finds nothing. Only operator labels are searched, never what a sender "
        "wrote.",
    )
    thread_handle: Handle | None = Field(
        default=None,
        description="Thread handle (for messenger items the conversation handle, direct or group).",
    )
    account_handle: Handle | None = Field(default=None, description="Account handle.")
    # The semantic fields. A topic ID that is not configured matches nothing; a deadline
    # range matches only items whose deadline is known.
    topic: TopicId | None = Field(
        default=None,
        description="Topic ID (see list_topics); one that is not configured matches nothing. "
        f"{SEMANTIC_TEXT}",
    )
    reply_needed: YesNoUnknown | None = Field(
        default=None, description=f"Whether a reply is needed. {SEMANTIC_TEXT}"
    )
    action_requested: YesNoUnknown | None = Field(
        default=None, description=f"Whether an action is requested. {SEMANTIC_TEXT}"
    )
    deadline_from: Minute | None = Field(
        default=None,
        description="Earliest deadline, a minute timestamp, inclusive; only items whose "
        f"deadline is known match. {SEMANTIC_TEXT}",
    )
    deadline_to: Minute | None = Field(
        default=None,
        description="Latest deadline, a minute timestamp, inclusive; only items whose "
        f"deadline is known match. {SEMANTIC_TEXT}",
    )
    item_kind: ItemKind | None = Field(
        default=None, description=f"What kind of item it is. {SEMANTIC_TEXT}"
    )
    urgency: Urgency | None = Field(
        default=None, description=f"How soon it needs attention. {SEMANTIC_TEXT}"
    )
    classification_status: ClassificationStatus | None = Field(
        default=None,
        description="How far the classification of the item got: every semantic field valid "
        "(classified), some (partial), none (invalid), no answer (unavailable) or not asked yet "
        "(pending).",
    )
    answered: YesNoUnknown | None = Field(default=None, description=ANSWERED_TEXT)

    def only_filters(self) -> "Filters":
        """These filters alone, without the sort, page size or cursor of a subclass."""
        return Filters(**{name: getattr(self, name) for name in Filters.model_fields})


class ListInput(Filters):
    sort: SortOrder = Field(default="received_desc", description="Fixed sort order.")
    limit: int = Field(default=MAX_ITEMS, ge=1, le=MAX_ITEMS, description=LIMIT_TEXT)
    cursor: Cursor | None = Field(default=None, description=CURSOR_TEXT)


class CountInput(Filters):
    pass


class CommitmentFilters(BaseModel):
    """The filters of `list_commitments`, all optional and combined with AND. A due range is
    inclusive."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_handle: Handle | None = Field(default=None, description="Account handle.")
    direction: Direction | None = Field(
        default=None,
        description="`of_me`: asked of the account owner by an incoming item; `by_me`: promised "
        "by the account owner in a message of their own.",
    )
    overdue: YesNo | None = Field(
        default=None, description="Whether the due minute has passed: yes or no."
    )
    due_from: Minute | None = Field(
        default=None, description="Earliest due time, a minute timestamp, inclusive."
    )
    due_to: Minute | None = Field(
        default=None, description="Latest due time, a minute timestamp, inclusive."
    )


class CommitmentsInput(CommitmentFilters):
    sort: CommitmentSortOrder = Field(
        default="due_asc", description="Fixed sort order: due soonest first, or due latest first."
    )
    limit: int = Field(default=MAX_ITEMS, ge=1, le=MAX_ITEMS, description=LIMIT_TEXT)
    cursor: Cursor | None = Field(default=None, description=CURSOR_TEXT)

    def only_filters(self) -> CommitmentFilters:
        return _restricted(self, CommitmentFilters)


class RangeFilters(BaseModel):
    """The filters of the calendar tools, all optional. A range is a time range in which an
    event overlaps; without one the whole look-ahead is meant. A range that does not end after
    it starts selects nothing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    range_from: Minute | None = Field(default=None, description=RANGE_FROM_TEXT)
    range_to: Minute | None = Field(default=None, description=RANGE_TO_TEXT)
    account_handle: Handle | None = Field(
        default=None, description="Account handle of one calendar account."
    )


class EventFilters(RangeFilters):
    busy_status: BusyStatus | None = Field(
        default=None,
        description="Busy status of the event: busy, tentative or unknown hold time, free "
        "does not (cancelled, declined or marked as free). A status the source gave that "
        "the gate does not know is unknown.",
    )
    all_day: bool | None = Field(default=None, description="Whether the event is all-day.")


class RangeInput(RangeFilters):
    """The input of the availability and overlap tools: a range and a page."""

    limit: int = Field(default=MAX_ITEMS, ge=1, le=MAX_ITEMS, description=LIMIT_TEXT)
    cursor: Cursor | None = Field(default=None, description=CURSOR_TEXT)

    def only_filters(self) -> RangeFilters:
        return _restricted(self, RangeFilters)


class EventsInput(EventFilters):
    sort: EventSortOrder = Field(default="start_asc", description="Fixed sort order.")
    limit: int = Field(default=MAX_ITEMS, ge=1, le=MAX_ITEMS, description=LIMIT_TEXT)
    cursor: Cursor | None = Field(default=None, description=CURSOR_TEXT)

    def only_filters(self) -> EventFilters:
        return _restricted(self, EventFilters)


def _restricted[M: BaseModel](request: BaseModel, filters: type[M]) -> M:
    """The filter fields of `request` alone, without its sort, page size or cursor."""
    return filters(**{name: getattr(request, name) for name in filters.model_fields})


class TopicsInput(BaseModel):
    """`list_topics` takes no arguments."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ContactsSyncInput(BaseModel):
    """`get_contacts_sync` takes no arguments."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class GroupInput(Filters):
    group_by: GroupBy = Field(description="What to count the matching items by. Largest first.")
    limit: int = Field(default=MAX_ITEMS, ge=1, le=MAX_ITEMS, description=LIMIT_TEXT)
    cursor: Cursor | None = Field(default=None, description=CURSOR_TEXT)


def query_digest(tool: str, filters: BaseModel, selector: str) -> bytes:
    """What a cursor is bound to: the tool, the filters and the sort order or grouping.

    The page size is left out on purpose: a client may change it between pages.
    """
    document = json.dumps(
        [tool, selector, filters.model_dump(mode="json")], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(document.encode()).digest()


def _mac(key: bytes, principal: str, digest: bytes, offset: bytes) -> bytes:
    material = b"\0".join((principal.encode(), digest, offset))
    return hmac.new(key, material, hashlib.sha256).digest()[:MAC_BYTES]


def _spell(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def encode_cursor(key: bytes, principal: str, digest: bytes, offset: int) -> str:
    packed = struct.pack(">I", offset)
    return _spell(packed + _mac(key, principal, digest, packed))


def decode_cursor(key: bytes, principal: str, digest: bytes, cursor: str) -> int | None:
    """The offset a cursor stands for, or None if it is not valid for this caller and query."""
    if len(cursor) != CURSOR_LENGTH:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor + "=")
    except ValueError:
        return None
    packed, mac = raw[:OFFSET_BYTES], raw[OFFSET_BYTES:]
    if not hmac.compare_digest(mac, _mac(key, principal, digest, packed)):
        return None
    # A cursor has one spelling: the last character carries two bits that decoding drops.
    if _spell(raw) != cursor:
        return None
    offset: int = struct.unpack(">I", packed)[0]
    return offset
