"""The permitted-field schemas and the one output validator (ADR 0001).

Each output model is both the published output schema of a tool and the rule every
response of that tool is checked against, so what the tool declares is what it can
release. No field is a free string: each is an enum, a bool, a handle, an operator label
(a short string of a fixed pattern that only the operator writes), a count, a cursor or a
minute-precision timestamp, and every object is closed. `release` checks
the entire response and, if anything is off, returns the fixed error instead; nothing
of the failed response survives.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from mcp import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, model_validator

from glovebox.fields import (
    ANSWERED_TEXT,
    Amount,
    BusyStatus,
    ClassificationStatus,
    ContactsSyncState,
    Count,
    Currency,
    Cursor,
    Deadline,
    Direction,
    Handle,
    ItemKind,
    Label,
    Minute,
    ProposedTimes,
    SkippedCount,
    TopicId,
    Urgency,
    YesNo,
    YesNoUnknown,
)
from glovebox.formats import MAX_ACCOUNTS, MAX_ITEMS, MAX_TOPICS
from glovebox.sources import ReadOnlyEnforcement, ReadStatus, SourceKind, SyncStatus

ErrorCode = Literal[
    "none",
    "invalid_arguments",
    "invalid_cursor",
    "unknown_tool",
    "source_unavailable",
    "response_invalid",
    "internal_error",
]

# What a group is keyed by: a handle, an operator's label, a value of one of the enum fields,
# a topic ID or a deadline.
GroupKey = (
    Handle
    | Label
    | ReadStatus
    | SourceKind
    | TopicId
    | YesNoUnknown
    | ItemKind
    | Urgency
    | ClassificationStatus
    | Deadline
)


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    error: ErrorCode


# Operator-authored, so permitted (ADR 0001, addendum): written on the gate host by whoever runs
# the gate, never taken from a source or a message.
ACCOUNT_LABEL_TEXT = (
    "Operator-written label of the account, such as `Work mail`; null if it has none. Set on "
    "the gate host, never taken from a source."
)
SENDER_LABEL_TEXT = (
    "Operator-written label of the sender, such as `Ella`; null if this sender has none. Set "
    "on the gate host, never taken from the message."
)


class MailItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    item_handle: Handle
    account_handle: Handle
    account_label: Label | None = Field(description=ACCOUNT_LABEL_TEXT)
    source_kind: SourceKind
    sender_handle: Handle
    sender_label: Label | None = Field(description=SENDER_LABEL_TEXT)
    thread_handle: Handle = Field(
        description="Thread handle; for a messenger item the conversation handle, direct or group."
    )
    received: Minute
    read_status: ReadStatus
    has_attachments: bool
    # Semantic fields: judgments of the quarantined classifier, untrusted, never an
    # authorization for an action.
    topic: TopicId
    reply_needed: YesNoUnknown
    action_requested: YesNoUnknown
    deadline: Deadline
    item_kind: ItemKind = Field(
        description="What the item is: invoice, appointment_request, newsletter, notification, "
        "personal or other; unknown if the classifier's answer could not be validated."
    )
    urgency: Urgency = Field(
        description="How soon the item needs attention: high, normal or low; unknown if the "
        "classifier's answer could not be validated."
    )
    # Only an invoice has an amount and a currency, only an appointment request has proposed
    # times; for any other item they are null.
    amount: Amount | None = Field(
        description="An invoice's amount, 0.00 to 1000000.00 with two places, in `currency`; "
        "null unless item_kind is invoice, unknown if no amount could be validated."
    )
    currency: Currency | None = Field(
        description="An invoice's currency: EUR, CHF, USD or GBP; null unless item_kind is "
        "invoice, unknown if none could be validated."
    )
    proposed_times: ProposedTimes | None = Field(
        description="Up to 3 start times an appointment request proposes, soonest first, UTC "
        "at minute precision and within the calendar look-ahead as of now (a time that has "
        "passed is left out); an empty list if it proposes none, unknown if no answer could "
        "be validated, null unless item_kind is appointment_request."
    )
    classification_status: ClassificationStatus
    answered: YesNoUnknown = Field(description=ANSWERED_TEXT)

    @model_validator(mode="after")
    def _only_where_the_kind_has_them(self) -> "MailItem":
        priced = self.item_kind == "invoice"
        if (self.amount is None) == priced or (self.currency is None) == priced:
            raise ValueError("amount and currency belong to an invoice and to nothing else")
        if (self.proposed_times is None) == (self.item_kind == "appointment_request"):
            raise ValueError("proposed times belong to an appointment request and to nothing else")
        return self


class TopicsOutput(Output):
    topics: list[TopicId] = Field(default=[], max_length=MAX_TOPICS)


class ContactsSyncOutput(Output):
    """How the sync of the address book with the gate's labels is doing: a fixed word, two
    minutes and three counts, and nothing of any contact or label."""

    state: ContactsSyncState = Field(
        default="never",
        description="ok; held (removals or renames wait for an answer); incomplete_read (the "
        "last read was not complete, so no removal was applied); permission_lost; blocked "
        "(a container, a framework or a write failed); stopped (the scheduled sync has not run "
        "for over 45 minutes); never (no run yet).",
    )
    last_complete_run: Minute | None = Field(
        default=None, description="Minute of the last run that read a complete book; null if none."
    )
    held_since: Minute | None = Field(
        default=None, description="Minute the present hold began; null if nothing is held."
    )
    held_removals: Count = Field(default="0", description="Labels waiting to be removed.")
    held_renames: Count = Field(default="0", description="Cards whose rename waits.")
    waiting_candidates: Count = Field(
        default="0", description="Candidate cards that wait to be named."
    )


class AccountEntry(BaseModel):
    """One account and how fresh its data is: a status, the last sync that read the
    source (none if it never has), and how many items of it could not be understood. Also
    who enforces that the source is only read: the gateway, or the access method itself."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_handle: Handle
    account_label: Label | None = Field(description=ACCOUNT_LABEL_TEXT)
    source_kind: SourceKind
    read_only_enforcement: ReadOnlyEnforcement
    status: SyncStatus
    last_sync: Minute | None
    skipped_items: SkippedCount


class ReadOutput(Output):
    """What every tool that reads accounts says about them, so that an outage or a stale
    account is never mistaken for an empty one."""

    accounts: list[AccountEntry] = Field(default=[], max_length=MAX_ACCOUNTS)


class AccountsOutput(ReadOutput):
    pass


class ListOutput(ReadOutput):
    items: list[MailItem] = Field(default=[], max_length=MAX_ITEMS)
    next_cursor: Cursor | None = None


class CountOutput(ReadOutput):
    count: Count = "0"


class CommitmentRow(BaseModel):
    """One open commitment: where it is and with whom, whose it is, and when it is due. Nothing
    of what was asked or promised: the due minute is the classifier's judgment, untrusted like
    the semantic fields it comes from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_handle: Handle
    account_label: Label | None = Field(description=ACCOUNT_LABEL_TEXT)
    thread_handle: Handle
    sender_handle: Handle | None = Field(
        description="Handle of the other side: for `of_me` the sender of the item that asks; "
        "for `by_me` the sender of the latest item in the thread before the promise (the "
        "earliest after it if none came before), a best guess in a group thread. Null for a "
        "`by_me` commitment in a thread in which nobody has written to the account owner."
    )
    sender_label: Label | None = Field(description=SENDER_LABEL_TEXT)
    direction: Direction
    due: Minute = Field(
        description="When it is due, a minute timestamp in UTC: the deadline of the item that "
        "asks (`of_me`) or the due time of the promise (`by_me`). A judgment of a quarantined "
        "classifier, untrusted and never an authorization for an action."
    )
    overdue: YesNo = Field(description="Whether the due minute has passed as of now.")


class CommitmentsOutput(ReadOutput):
    commitments: list[CommitmentRow] = Field(default=[], max_length=MAX_ITEMS)
    next_cursor: Cursor | None = None


KEY_TEXT = (
    "The value the group shares; null, grouped by sender_label, for the senders that have no label."
)


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: GroupKey | None = Field(description=KEY_TEXT)
    count: Count


class GroupOutput(ReadOutput):
    groups: list[Group] = Field(default=[], max_length=MAX_ITEMS)
    next_cursor: Cursor | None = None


# What the keys of a grouping are, by the field that is grouped by. The published schema allows
# any of them; a response is checked against the one of the grouping that was asked for, so
# a stored value that is valid as another field's key (a minute as a deadline, a label as a
# read status) is never released under this one.
GROUP_KEY_TYPES: dict[str, Any] = {
    "sender_handle": Handle,
    "sender_label": Label | None,
    "thread_handle": Handle,
    "read_status": ReadStatus,
    "source_kind": SourceKind,
    "topic": TopicId,
    "reply_needed": YesNoUnknown,
    "action_requested": YesNoUnknown,
    "deadline": Deadline,
    "item_kind": ItemKind,
    "urgency": Urgency,
    "classification_status": ClassificationStatus,
    "answered": YesNoUnknown,
}


def _output_for_key_type(key_type: Any) -> type[GroupOutput]:
    group = create_model("Group", __base__=Group, key=(key_type, Field(description=KEY_TEXT)))
    return create_model(
        "GroupOutput",
        __base__=GroupOutput,
        groups=(list[group], Field(default=[], max_length=MAX_ITEMS)),  # type: ignore[valid-type]
    )


GROUP_OUTPUTS: dict[str, type[GroupOutput]] = {
    group_by: _output_for_key_type(key_type) for group_by, key_type in GROUP_KEY_TYPES.items()
}


def grouped_output(arguments: Mapping[str, Any] | None) -> type[GroupOutput]:
    """The model a response of `group_items` is checked against: that of the grouping the call
    asks for, or the general one if the call names none that exists."""
    group_by = (arguments or {}).get("group_by")
    return GROUP_OUTPUTS.get(group_by, GroupOutput) if isinstance(group_by, str) else GroupOutput


class CalendarEvent(BaseModel):
    """One calendar event: handles, times and a busy status. No semantic fields, and nothing
    the organizer wrote."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_handle: Handle
    account_handle: Handle
    account_label: Label | None = Field(description=ACCOUNT_LABEL_TEXT)
    start: Minute
    end: Minute
    all_day: bool
    busy_status: BusyStatus


class EventsOutput(ReadOutput):
    events: list[CalendarEvent] = Field(default=[], max_length=MAX_ITEMS)
    next_cursor: Cursor | None = None


class Window(BaseModel):
    """A stretch of time, all of it busy, all of it free, or all of it unknown: the gate holds
    only some of the events from there on, so it cannot say the time is free."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start: Minute
    end: Minute
    state: Literal["busy", "free", "unknown"]


class AvailabilityOutput(ReadOutput):
    windows: list[Window] = Field(default=[], max_length=MAX_ITEMS)
    next_cursor: Cursor | None = None


def error_result(
    code: ErrorCode,
    model: type[Output] = Output,
    accounts: Sequence[Mapping[str, object]] = (),
) -> types.CallToolResult:
    """The response for a failure: a server constant, never anything of the cause.

    `model` shapes the empty payload so that it fits the tool's output schema. Only a
    source outage carries `accounts`, the freshness of what the gate last served; they
    are checked by `release` like everything else.
    """
    structured = model(error=code).model_dump(mode="json")
    if accounts:
        structured["accounts"] = [dict(account) for account in accounts]
    return types.CallToolResult(content=[], structured_content=structured, is_error=True)


def success_result(payload: dict[str, object]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[], structured_content={"error": "none", **payload}, is_error=False
    )


def release(result: types.CallToolResult, model: type[Output] = Output) -> types.CallToolResult:
    """Return `result` if all of it is permitted, else the fixed `response_invalid` error."""
    return result if _is_permitted(result, model) else error_result("response_invalid", model)


def _is_permitted(result: object, model: type[Output]) -> bool:
    try:
        if type(result) is not types.CallToolResult:
            return False
        # Every channel of the result, not only the structured content: no content
        # blocks, no metadata, no field the schema does not name.
        if result.content != [] or result.meta is not None or result.model_extra:
            return False
        if result.result_type != "complete":
            return False
        structured = result.structured_content
        output = model.model_validate(structured, strict=True)
        if output.model_dump(mode="json") != structured:
            return False
        failed = output.error != "none"
        if result.is_error != failed:
            return False
        if not failed:
            return True
        # A failure carries nothing but its code, in the shape of the tool's schema. A
        # source outage also carries the freshness of the accounts it affects.
        if not isinstance(structured, dict):
            return False
        bare = model(error=output.error).model_dump(mode="json")
        if isinstance(output, ReadOutput) and output.error == "source_unavailable":
            return {**structured, "accounts": []} == bare
        return structured == bare
    except (ValidationError, ValueError, TypeError):
        return False
