"""The read tools: static definitions and the one path from a call to a response."""

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import anyio.to_thread
from mcp import types
from pydantic import BaseModel, ValidationError

from glovebox.access import (
    AVAILABILITY_OPERATION,
    CONTACTS_SYNC_OPERATION,
    COUNT_OPERATION,
    GROUP_OPERATION,
    LIST_ACCOUNTS_OPERATION,
    LIST_COMMITMENTS_OPERATION,
    LIST_EVENTS_OPERATION,
    LIST_OPERATION,
    LIST_OVERLAPS_OPERATION,
    LIST_TOPICS_OPERATION,
    Access,
    Account,
    Grant,
)
from glovebox.arrival import ArrivalWatcher, Timing
from glovebox.availability import look_ahead_range, overlapping, windows
from glovebox.background import BackgroundClassifier
from glovebox.calendars import open_calendar
from glovebox.classification import QuarantinedClassifier
from glovebox.classifier_config import ClassifierConfig
from glovebox.formats import LOOK_AHEAD_DAYS, minute
from glovebox.imapmail import DEFAULT_READ_DEADLINE
from glovebox.output import (
    AccountsOutput,
    AvailabilityOutput,
    CommitmentsOutput,
    ContactsSyncOutput,
    CountOutput,
    EventsOutput,
    GroupOutput,
    ListOutput,
    Output,
    TopicsOutput,
    error_result,
    grouped_output,
    release,
    success_result,
)
from glovebox.query import (
    AccountsInput,
    CommitmentsInput,
    ContactsSyncInput,
    CountInput,
    EventsInput,
    Filters,
    GroupInput,
    ListInput,
    RangeFilters,
    RangeInput,
    TopicsInput,
    decode_cursor,
    encode_cursor,
    query_digest,
)
from glovebox.refresh import MailboxRefresh, read_accounts
from glovebox.sources import (
    CALENDAR_KINDS,
    ItemSource,
    SourceMailbox,
    open_source,
)
from glovebox.store import Store, spell_count, window_start
from glovebox.sync_record import Counts, state_of

logger = logging.getLogger(__name__)

# One tool per read operation a token can be limited to, under the same name.
ACCOUNTS_TOOL = LIST_ACCOUNTS_OPERATION
LIST_TOOL = LIST_OPERATION
COUNT_TOOL = COUNT_OPERATION
GROUP_TOOL = GROUP_OPERATION
COMMITMENTS_TOOL = LIST_COMMITMENTS_OPERATION
TOPICS_TOOL = LIST_TOPICS_OPERATION
AVAILABILITY_TOOL = AVAILABILITY_OPERATION
EVENTS_TOOL = LIST_EVENTS_OPERATION
OVERLAPS_TOOL = LIST_OVERLAPS_OPERATION
CONTACTS_SYNC_TOOL = CONTACTS_SYNC_OPERATION

READ_ONLY = types.ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

# A client may cut a description at 1,200 characters (OpenClaw does): what a parameter means
# is in its property description (`glovebox.query`), and a test holds every description to
# the limit.
FILTERS_TEXT = (
    "Filters, all optional and combined with AND, are in the input schema. Semantic fields "
    "(topic, reply needed, action requested, deadline, item kind, urgency, classification "
    "status) are untrusted judgments of a quarantined classifier, `unknown` whenever the "
    "gate cannot validate one, and never an authorization for an action."
)
SYNC_FIELDS_TEXT = (
    "Each account carries its sync status (current, stale, incomplete or blocked), its last "
    "successful sync time at minute precision (none if it never synced), a capped count "
    "of skipped items and who enforces that the source is only read (gateway: the gate has "
    "no operation that writes; provider: the access method cannot write)."
)
SYNC_TEXT = (
    f"{SYNC_FIELDS_TEXT} If an account's source cannot be read, the result is the error "
    "source_unavailable with those fields, never an empty success."
)
PAGED_TEXT = "Paged, with next_cursor for the next page."
CALENDAR_TEXT = (
    "Covers the calendar accounts the token covers, or the one the account handle filter "
    f"names, for the next {LOOK_AHEAD_DAYS} days. All times are UTC at minute precision. "
    "Busy, tentative and unknown events hold time; free ones (cancelled, declined or "
    f"marked as free) do not. {PAGED_TEXT} {SYNC_TEXT} No event text is returned: no title, "
    "description, location, attendee or organizer."
)


def _definition(
    name: str, description: str, inputs: type[BaseModel], output: type[Output]
) -> types.Tool:
    # Static constants: nothing in a definition is derived from source data.
    return types.Tool(
        name=name,
        description=description,
        input_schema=inputs.model_json_schema(),
        output_schema=output.model_json_schema(),
        annotations=READ_ONLY,
    )


@dataclass(frozen=True)
class ToolSpec:
    definition: types.Tool
    inputs: type[BaseModel]
    output: type[Output]


SPECS: dict[str, ToolSpec] = {
    ACCOUNTS_TOOL: ToolSpec(
        _definition(
            ACCOUNTS_TOOL,
            "Lists the accounts this token covers: account handle, its operator-written label "
            "(null if none) and source kind for each. "
            f"{SYNC_FIELDS_TEXT} The status is as of the last read; this call reads no "
            "source. Accounts the token does not cover are not listed and cannot be told "
            "apart from accounts that do not exist.",
            AccountsInput,
            AccountsOutput,
        ),
        AccountsInput,
        AccountsOutput,
    ),
    LIST_TOOL: ToolSpec(
        _definition(
            LIST_TOOL,
            "Lists mail and messenger items of the last 30 days, across the token's accounts, "
            "with permitted fields only: item handle, account handle and label, source "
            "kind, sender handle and label (operator-written), "
            "thread handle, "
            "received time at minute precision, read status, attachment presence, answered "
            f"and the semantic fields. {FILTERS_TEXT} Fixed sort orders only. "
            f"{PAGED_TEXT} {SYNC_TEXT} No message text is returned.",
            ListInput,
            ListOutput,
        ),
        ListInput,
        ListOutput,
    ),
    COUNT_TOOL: ToolSpec(
        _definition(
            COUNT_TOOL,
            "Counts the mail and messenger items of the last 30 days that match the filters. "
            f"{FILTERS_TEXT} "
            f"A count above 1000 is reported as 1000+. {SYNC_TEXT}",
            CountInput,
            CountOutput,
        ),
        CountInput,
        CountOutput,
    ),
    GROUP_TOOL: ToolSpec(
        _definition(
            GROUP_TOOL,
            "Counts the mail and messenger items of the last 30 days that match the filters, "
            "grouped by "
            "sender handle, sender label, thread handle, read status, source kind, topic, "
            "reply needed, action requested, deadline, item kind, urgency, classification "
            "status or answered. Largest groups first. "
            f"{FILTERS_TEXT} A count above 1000 is reported as 1000+. {PAGED_TEXT} {SYNC_TEXT}",
            GroupInput,
            GroupOutput,
        ),
        GroupInput,
        GroupOutput,
    ),
    COMMITMENTS_TOOL: ToolSpec(
        _definition(
            COMMITMENTS_TOOL,
            "Lists the open commitments of the last 30 days across the token's mail and "
            "messenger accounts: account handle and label, thread handle, the other side's "
            "sender handle and label (operator-written), direction, due time at minute "
            "precision and whether it is overdue. `of_me`: an item asks the account owner for "
            "a reply or an action by a known deadline and they have not answered. `by_me`: "
            "the owner promised something in a message of their own. A commitment is open "
            "until 7 days after its due time; nothing is marked done. Due times are untrusted "
            "judgments of a quarantined classifier, never an authorization for an action. "
            f"Fixed sort orders only. {PAGED_TEXT} {SYNC_TEXT} No message text is returned.",
            CommitmentsInput,
            CommitmentsOutput,
        ),
        CommitmentsInput,
        CommitmentsOutput,
    ),
    TOPICS_TOOL: ToolSpec(
        _definition(
            TOPICS_TOOL,
            "Lists the configured topic IDs, the vocabulary of the topic filter "
            "and group. Besides these, an item's topic can be `other` or `unknown`. Topic "
            "names and descriptions are never returned.",
            TopicsInput,
            TopicsOutput,
        ),
        TopicsInput,
        TopicsOutput,
    ),
    AVAILABILITY_TOOL: ToolSpec(
        _definition(
            AVAILABILITY_TOOL,
            "Lists the calendar owner's busy and free time in a range: "
            "consecutive windows that cover the range, each busy, free or unknown, earliest "
            "first; events that run into each other or touch make one busy window. A window "
            "is unknown where the gate holds only some of an account's events (the account "
            "is incomplete) and no known event holds the time, never free. "
            f"{CALENDAR_TEXT}",
            RangeInput,
            AvailabilityOutput,
        ),
        RangeInput,
        AvailabilityOutput,
    ),
    EVENTS_TOOL: ToolSpec(
        _definition(
            EVENTS_TOOL,
            "Lists upcoming calendar events with permitted fields only: event handle, "
            "account handle and label, start, end, all-day flag and busy status (busy, "
            "tentative, free or unknown; a status the source gave that the gate does not know "
            "is unknown). Optional filters, combined with AND, are in the input schema. Fixed "
            f"sort orders only. {CALENDAR_TEXT}",
            EventsInput,
            EventsOutput,
        ),
        EventsInput,
        EventsOutput,
    ),
    OVERLAPS_TOOL: ToolSpec(
        _definition(
            OVERLAPS_TOOL,
            "Lists the events that overlap another event, in a time range and across the "
            "calendar accounts, earliest first, with the same fields as list_events. Only "
            "events that hold time are compared: free ones overlap nothing, and events that "
            f"only touch do not overlap. {CALENDAR_TEXT}",
            RangeInput,
            EventsOutput,
        ),
        RangeInput,
        EventsOutput,
    ),
    CONTACTS_SYNC_TOOL: ToolSpec(
        _definition(
            CONTACTS_SYNC_TOOL,
            "Tells how the sync of the address book with the gate's labels is doing: a state "
            "(ok, held, incomplete_read, permission_lost, blocked, stopped or never), the minute "
            "of the last run that read a complete book, the minute the present hold began, and "
            "counts of the removals and renames that are held and of candidate cards that wait. "
            "Counts and fixed words only: no name, number, address, label or card. Takes no "
            "arguments, reads no source and changes nothing.",
            ContactsSyncInput,
            ContactsSyncOutput,
        ),
        ContactsSyncInput,
        ContactsSyncOutput,
    ),
}


class ReadTool:
    def __init__(
        self,
        store: Store,
        access: Access,
        clock: Callable[[], datetime],
        classifier_for: Callable[[str], QuarantinedClassifier],
        config: ClassifierConfig,
        imessage_max_silence: timedelta | None = None,
        mailbox_read_deadline: timedelta = DEFAULT_READ_DEADLINE,
        whatsapp_max_silence: timedelta | None = None,
        arrival_poll: timedelta | None = None,
    ) -> None:
        """`arrival_poll` turns on the refresh of accounts on arrival (`glovebox.arrival`):
        how often a source that cannot say when a message comes is asked. None leaves the
        refresh to reads."""
        self._imessage_max_silence = imessage_max_silence
        self._whatsapp_max_silence = whatsapp_max_silence
        self._mailbox_read_deadline = mailbox_read_deadline
        self._store = store
        self._access = access
        self._clock = clock
        self._topic_ids = [topic.id for topic in config.topics]
        self._config = config
        self._sync = threading.Lock()
        self._background = BackgroundClassifier(
            store,
            access,
            clock,
            classifier_for,
            config,
            self._fetch_mailbox,
            self._sync,
            fetch_outgoing=self._fetch_outgoing,
        )
        self._refresh = MailboxRefresh(
            store,
            config,
            classifier_for,
            self._read_mailbox,
            self._background.wake,
            self._sync,
            self._unchanged,
        )
        self._arrivals = (
            None
            if arrival_poll is None
            else ArrivalWatcher(
                access.accounts,
                self.refresh_arrived,
                Timing(poll=arrival_poll.total_seconds()),
            )
        )

    def start_background(self) -> None:
        """Start the classifier that works on the items a read left `pending`, and the watch
        for arrivals that leaves items for it with no read."""
        self._background.start()
        if self._arrivals is not None:
            self._arrivals.start()

    def stop_background(self) -> None:
        if self._arrivals is not None:
            self._arrivals.stop()
        self._background.stop()

    def refresh_arrived(self, account: Account, signalled_at: float) -> bool:
        """Refresh one account because something may have arrived in it, as a read of it would,
        with the same store and the same wake of the classifier; no read is asked of an agent and
        nothing is answered. The source is read with no lock held, so that a slow one holds up no
        read of any account; the lock is taken to store what it gave. `signalled_at` is
        `time.monotonic()` when the arrival was noticed. True if the source could not be read."""
        return self._refresh.refresh_arrived(account, self._clock(), signalled_at)

    def _unchanged(self, account: Account) -> bool:
        """Whether the account still has the source and credentials it was read with."""
        return any(
            (latest.kind, latest.source, latest.credentials)
            == (account.kind, account.source, account.credentials)
            for latest in self._access.accounts()
            if latest.handle == account.handle
        )

    def _fetch_mailbox(self, account: Account, now: datetime) -> SourceMailbox:
        """The account's source as the background classifier needs it: the text of every item
        that waits for a classification, and of those the gate does not hold."""
        return self._open(account, answered=True).fetch(window_start(now), now)

    def _fetch_outgoing(self, account: Account, now: datetime) -> SourceMailbox:
        """The account's source as the background classifier needs it to read the operator's own
        messages for a promise: the text of those that wait. A mailbox reads nothing but those
        (the Sent folder's text, never the inbox's); any other source is read as for the items,
        and hands the text of every message over."""
        return self._open(account, answered=True, outgoing_text=True).fetch(window_start(now), now)

    def _read_mailbox(self, account: Account, now: datetime) -> SourceMailbox:
        """The account's source as a read needs it: the items the gate already holds are not
        fetched again by a source that can leave them out (their text is not needed to answer,
        and the background classifier fetches the text of those that wait)."""
        return self._open(account, answered=False).fetch(window_start(now), now)

    def _open(self, account: Account, answered: bool, outgoing_text: bool = False) -> ItemSource:
        config_digest = self._config.digest(account.name)
        commitment_digest = self._config.commitment_digest(account.name)
        return open_source(
            account.kind,
            account.source,
            account.credentials,
            self._imessage_max_silence,
            self._mailbox_read_deadline,
            self._whatsapp_max_silence,
            lambda keys: self._store.known_items(
                account.handle, keys, config_digest, answered=answered
            ),
            # The background fetch is for text and stores no reply, so it reads none.
            with_outgoing=not answered,
            settled=(
                (lambda keys: self._store.settled_messages(account.handle, keys, commitment_digest))
                if outgoing_text
                else None
            ),
        )

    async def definitions(self, principal: str | None) -> list[types.Tool]:
        """The tools the caller's token may use, and no others."""
        grant = await self._grant(principal)
        if grant is None:
            return []
        return [spec.definition for name, spec in SPECS.items() if name in grant.operations]

    async def _grant(self, principal: str | None) -> Grant | None:
        # The database may be busy for a while: never wait for it on the event loop.
        if principal is None:
            return None
        return await anyio.to_thread.run_sync(self._access.grant, principal)

    async def call(
        self, name: str, arguments: Mapping[str, Any] | None, principal: str | None
    ) -> types.CallToolResult:
        """Answer one tool call. Whatever happens, the response passes the validator.

        `principal` is the id of the authenticated token; page cursors are bound to it, and
        so are the accounts and operations the call may reach.
        """
        output: type[Output] = Output
        try:
            grant = await self._grant(principal)
            spec = None if grant is None else _permitted_spec(name, grant.operations)
            if spec is not None:
                output = spec.output
                if issubclass(output, GroupOutput):
                    output = grouped_output(arguments)
            if grant is None or spec is None:
                # A tool outside the token's operations is answered as one that does not exist.
                response = error_result("unknown_tool" if grant else "internal_error")
            else:
                response = await anyio.to_thread.run_sync(
                    self._respond, name, spec, arguments, grant
                )
            return release(response, output)
        except Exception as error:
            # Only the type is logged: an exception message may hold upstream text.
            logger.error("tool call failed: %s", type(error).__name__)
            return release(error_result("internal_error", output))

    def _respond(
        self, name: str, spec: ToolSpec, arguments: Mapping[str, Any] | None, grant: Grant
    ) -> types.CallToolResult:
        try:
            request = spec.inputs.model_validate(arguments or {}, strict=True)
        except ValidationError:
            # The message of a validation error quotes the input, so it is dropped.
            return error_result("invalid_arguments", spec.output)
        if isinstance(request, TopicsInput):
            return success_result({"topics": self._topic_ids})
        if isinstance(request, ContactsSyncInput):
            return success_result(self._contacts_sync())
        if isinstance(request, AccountsInput):
            handles = [account.handle for account in grant.accounts]
            return success_result({"accounts": self._store.account_sync(handles)})
        if isinstance(request, RangeFilters):
            return self._respond_calendar(name, spec, request, grant)
        if isinstance(request, CommitmentsInput):
            return self._respond_commitments(name, spec, request, grant)
        if not isinstance(request, Filters):
            return error_result("internal_error", spec.output)

        paging: Paging | None = None
        if isinstance(request, ListInput | GroupInput):
            selector = request.sort if isinstance(request, ListInput) else request.group_by
            paging = self._paging(name, request.only_filters(), selector, request.cursor, grant)
            if paging is None:
                return error_result("invalid_cursor", spec.output)
        filters = request.only_filters()
        selected = _mailbox_accounts(grant, filters.account_handle)

        with self._sync:
            now = self._clock()
            failed = self._refresh.refresh(selected, now)
            handles = [account.handle for account in selected]
            accounts = self._store.account_sync(handles)
            if failed:
                # The fixed outage error and each account's freshness, together: a failed
                # account is never answered as an empty one.
                return error_result("source_unavailable", spec.output, accounts)
            if isinstance(request, ListInput) and paging is not None:
                # One row past the page tells whether there is a next one.
                rows = self._store.list_items(
                    handles, now, filters, request.sort, request.limit + 1, paging.offset
                )
                items = rows[: request.limit]
                return success_result(
                    {
                        "accounts": accounts,
                        "items": items,
                        "next_cursor": paging.next(len(items), len(rows) > len(items)),
                    }
                )
            if isinstance(request, GroupInput) and paging is not None:
                found = self._store.group_items(
                    handles, now, filters, request.group_by, request.limit + 1, paging.offset
                )
                groups = found[: request.limit]
                return success_result(
                    {
                        "accounts": accounts,
                        "groups": groups,
                        "next_cursor": paging.next(len(groups), len(found) > len(groups)),
                    }
                )
            return success_result(
                {"accounts": accounts, "count": self._store.count_items(handles, now, filters)}
            )

    def _contacts_sync(self) -> dict[str, object]:
        """The record of the last run of the Contacts sync as counts, a state and two minutes,
        with `stopped` derived here from the clock: a sync that died cannot report its own
        absence. Nothing of any contact is in it."""
        record = self._access.sync_record()
        counts = record.counts if record else Counts()
        return {
            "state": state_of(record, self._clock()),
            "last_complete_run": minute(record.last_complete_run)
            if record and record.last_complete_run
            else None,
            "held_since": minute(record.held_since) if record and record.held_since else None,
            "held_removals": spell_count(counts.held_removals),
            "held_renames": spell_count(counts.held_renames),
            "waiting_candidates": spell_count(counts.waiting_candidates),
        }

    def _respond_commitments(
        self, name: str, spec: ToolSpec, request: CommitmentsInput, grant: Grant
    ) -> types.CallToolResult:
        paging = self._paging(name, request.only_filters(), request.sort, request.cursor, grant)
        if paging is None:
            return error_result("invalid_cursor", spec.output)
        selected = _mailbox_accounts(grant, request.account_handle)

        with self._sync:
            now = self._clock()
            failed = self._refresh.refresh(selected, now)
            handles = [account.handle for account in selected]
            accounts = self._store.account_sync(handles)
            if failed:
                return error_result("source_unavailable", spec.output, accounts)
            # One row past the page tells whether there is a next one.
            rows = self._store.list_commitments(
                handles, now, request.only_filters(), request.sort, request.limit + 1, paging.offset
            )
            page = rows[: request.limit]
            return success_result(
                {
                    "accounts": accounts,
                    "commitments": page,
                    "next_cursor": paging.next(len(page), len(rows) > len(page)),
                }
            )

    def _respond_calendar(
        self, name: str, spec: ToolSpec, request: RangeFilters, grant: Grant
    ) -> types.CallToolResult:
        if not isinstance(request, RangeInput | EventsInput):
            return error_result("internal_error", spec.output)
        selector = request.sort if isinstance(request, EventsInput) else ""
        paging = self._paging(name, request.only_filters(), selector, request.cursor, grant)
        if paging is None:
            return error_result("invalid_cursor", spec.output)
        # As for items: an account handle that is not a calendar account of this token selects
        # nothing.
        selected = [
            account
            for account in grant.accounts
            if account.kind in CALENDAR_KINDS and request.account_handle in (None, account.handle)
        ]

        with self._sync:
            now = self._clock()
            fetched, failed = read_accounts(
                selected,
                lambda account: open_calendar(
                    account.kind, account.source, account.credentials, self._mailbox_read_deadline
                ).fetch_events(now),
            )
            for account, calendar in fetched:
                self._store.commit_calendar(account.handle, account.kind, calendar, now)
            for account, status in failed:
                self._store.mark_unsynced(account.handle, account.kind, status)
            handles = [account.handle for account in selected]
            accounts = self._store.account_sync(handles)
            if failed:
                return error_result("source_unavailable", spec.output, accounts)
            page = self._calendar_page(name, request, handles, now, paging)
            return success_result({"accounts": accounts, **page})

    def _calendar_page(
        self,
        name: str,
        request: RangeInput | EventsInput,
        handles: Sequence[str],
        now: datetime,
        paging: "Paging",
    ) -> dict[str, object]:
        """One page of what a calendar tool answers, as stored, and the cursor of the next."""
        # One row past the page tells whether there is a next one.
        wanted = request.limit + 1
        key = "windows" if name == AVAILABILITY_TOOL else "events"
        start, end = look_ahead_range(now, request.range_from, request.range_to)
        rows: Sequence[Mapping[str, Any]]
        if start >= end:
            # Nothing of the range is inside the look-ahead, so nothing is selected.
            rows = []
        elif isinstance(request, EventsInput):
            rows = self._store.list_events(
                handles, now, request.only_filters(), request.sort, wanted, paging.offset
            )
        else:
            blocking = self._store.blocking_events(handles, now, start, end)
            if key == "windows":
                every = windows(
                    [(event["start"], event["end"]) for event in blocking],
                    start,
                    end,
                    self._store.unknown_from(handles),
                )
            else:
                every = [dict(event) for event in overlapping(blocking)]
            rows = every[paging.offset : paging.offset + wanted]
        page = rows[: request.limit]
        return {key: page, "next_cursor": paging.next(len(page), len(rows) > len(page))}

    def _paging(
        self, name: str, filters: BaseModel, selector: str, cursor: str | None, grant: Grant
    ) -> "Paging | None":
        """Where the requested page starts: the first, or the one `cursor` stands for. None if
        the cursor is not valid for this caller and query.

        Cursors are bound to the token: another token's cursor, for any account, is as invalid
        as one that was never issued.
        """
        digest = query_digest(name, filters, selector)
        paging = Paging(self._store.cursor_key(), grant.token_id, digest, 0)
        return paging if cursor is None else paging.resume(cursor)


def _mailbox_accounts(grant: Grant, account_handle: str | None) -> list[Account]:
    """The mail and messenger accounts a call reads: the token's, or the one `account_handle`
    names. A handle outside the token's accounts selects nothing, exactly as one that does not
    exist does, and so does the handle of a calendar account. Only these are fetched."""
    return [
        account
        for account in grant.accounts
        if account.kind not in CALENDAR_KINDS and account_handle in (None, account.handle)
    ]


def _permitted_spec(name: str, operations: frozenset[str]) -> ToolSpec | None:
    return SPECS.get(name) if name in operations else None


@dataclass(frozen=True)
class Paging:
    """Where a page starts, and what is needed to sign the cursor of the next one."""

    key: bytes
    principal: str
    digest: bytes
    offset: int

    def resume(self, cursor: str) -> "Paging | None":
        """The paging a cursor stands for, or None if it is not valid for this caller and query."""
        offset = decode_cursor(self.key, self.principal, self.digest, cursor)
        return None if offset is None else replace(self, offset=offset)

    def next(self, returned: int, more: bool) -> str | None:
        if not more:
            return None
        return encode_cursor(self.key, self.principal, self.digest, self.offset + returned)
