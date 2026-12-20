"""SQLite persistence: permitted fields, handle mappings and sync state, nothing else.

Raw text is fetched, reduced to permitted fields and discarded (ADR 0004). The
handle registry therefore does not keep upstream IDs, sender addresses or thread
keys: it keeps a keyed digest of each, with a key that exists only in this
database, which is enough to give the same upstream entity the same handle again.
Handles themselves come from randomness and have no relation to what they stand for.
The same goes for the cache of classifications: an item's text is kept only as a keyed
digest, enough to tell that it changed.
"""

import hashlib
import hmac
import json
import secrets
import sqlite3
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, get_args

from glovebox import db
from glovebox.availability import look_ahead_range
from glovebox.calendars import BLOCKING_STATUSES, SourceCalendar, clip_to_look_ahead, look_ahead
from glovebox.classification import SEMANTIC_FIELDS, UNKNOWN, Classification, Commitment, Times
from glovebox.db import MINT_ATTEMPTS, new_handle
from glovebox.fields import ClassificationStatus
from glovebox.formats import (
    COMMITMENT_OPEN_DAYS,
    COUNT_CAP,
    COUNT_CAPPED,
    MAX_EVENTS,
    MINUTE_LENGTH,
    SKIPPED_CAP,
    SKIPPED_CAPPED,
    WINDOW_DAYS,
    minute,
)
from glovebox.labels import contact_digest, label_has_words, sender_identity
from glovebox.query import (
    CommitmentFilters,
    CommitmentSortOrder,
    EventFilters,
    EventSortOrder,
    Filters,
    GroupBy,
    SortOrder,
)
from glovebox.sources import (
    READ_ONLY_ENFORCEMENT,
    ReadStatus,
    SourceGap,
    SourceItem,
    SourceMailbox,
    SourceOutgoing,
    SyncStatus,
)

# What `sync_state.last_sync` holds for an account that has never synced: the column
# cannot be null, and no minute is ever empty.
NEVER_SYNCED = ""

# What `sync_state.coverage_end` holds for a calendar account whose stored events are all it has.
FULL_COVERAGE = ""

# The fixed sort orders, each ending in the item handle so that a page boundary is stable.
SORT_ORDERS: dict[SortOrder, str] = {
    "received_desc": "received desc, item_handle",
    "received_asc": "received asc, item_handle",
    "unread_first": (
        "case read_status when 'unread' then 0 when 'unknown' then 1 else 2 end,"
        " received desc, item_handle"
    ),
    "attachments_first": "has_attachments desc, received desc, item_handle",
}
# The fixed sort orders of events, each ending in the event handle so that a page boundary is
# stable.
EVENT_SORT_ORDERS: dict[EventSortOrder, str] = {
    "start_asc": "start_time, end_time, event_handle",
    "start_desc": "start_time desc, end_time desc, event_handle",
}
# The fixed sort orders of commitments, each ending in what tells two of them apart (the item's
# handle or the message's digest) so that a page boundary is stable.
COMMITMENT_SORT_ORDERS: dict[CommitmentSortOrder, str] = {
    "due_asc": "due, direction, row_key",
    "due_desc": "due desc, direction, row_key",
}
EVENT_COLUMNS = (
    "event_handle, account_handle, start_time, end_time, all_day, busy_status, accounts.label"
)
EVENTS_WITH_LABELS = "events left join accounts on accounts.handle = events.account_handle"
STATUSES = get_args(ClassificationStatus)
# A stored item or commitment that waits for the classifier: not asked about, or the classifier
# could not answer. One it refused for good (`refused`) does not, until its digest changes.
ITEM_WAITING = "(classification_status in ('pending', 'unavailable') and not refused)"
COMMITMENT_WAITING = "(status in ('pending', 'unavailable') and not refused)"
# How an unknown value is stored: the word itself, or for proposed times its JSON string.
UNKNOWN_VALUES = (UNKNOWN, json.dumps(UNKNOWN))

ITEM_COLUMN_COUNT = 23  # the columns of the items table, in the order it declares them
# The values one statement is given for an `in (...)`, well below any limit.
SQL_VARIABLES = 500
# `config_digest` and `classification_status` in the rows `commit_mailbox` reads of the stored
# items.
CONFIG_COLUMN = 2
STATUS_COLUMN = 12

# Where an item's labels are read from, at every call: the operator's labels are tables of
# their own, so a change shows at the next read, and the label of a sender is found by the
# keyed digest of its identity (`items.contact_digest`), never by anything it wrote.
ITEMS_WITH_LABELS = (
    "items left join contact_labels on contact_labels.digest = items.contact_digest"
    " left join accounts on accounts.handle = items.account_handle"
)

# Whether the operator answered an item, derived at every read and never stored: `unknown` for an
# account whose source does not deliver outgoing messages, else `yes` if the operator wrote in the
# item's thread in a later minute than the item was received (any message of theirs in a group
# does), else `unknown` if the source says that some of their messages after the item may be
# missing (a gap that runs past the item's minute), and `no` only if neither. A message found is
# proof wherever the gaps are. The filters and the served field use this one expression, so a list
# and a count of the same filter agree.
ANSWERED = (
    "case when not coalesce((select outgoing_covered from sync_state"
    " where sync_state.account_handle = items.account_handle), 0) then 'unknown'"
    " when exists (select 1 from outgoing where outgoing.account_handle = items.account_handle"
    " and outgoing.thread_handle = items.thread_handle and outgoing.sent > items.received)"
    " then 'yes'"
    " when exists (select 1 from outgoing_gaps where"
    " outgoing_gaps.account_handle = items.account_handle"
    " and outgoing_gaps.gap_end > items.received) then 'unknown'"
    " else 'no' end"
)

GROUP_COLUMNS: dict[GroupBy, str] = {
    "sender_handle": "sender_handle",
    "sender_label": "contact_labels.label",
    "thread_handle": "thread_handle",
    "read_status": "read_status",
    "source_kind": "items.source_kind",
    "topic": "topic",
    "reply_needed": "reply_needed",
    "action_requested": "action_requested",
    "deadline": "deadline",
    "item_kind": "item_kind",
    "urgency": "urgency",
    "classification_status": "classification_status",
    "answered": f"({ANSWERED})",
}

# The columns of an item row that the classifier decides, with its status.
SEMANTIC_COLUMNS = (
    "topic, reply_needed, action_requested, deadline, item_kind, urgency,"
    " amount, currency, proposed_times, classification_status"
)


@dataclass(frozen=True)
class PreparedItem:
    """An in-window item with its handle and a keyed digest of its text."""

    item_handle: str
    item: SourceItem
    content_digest: str


@dataclass(frozen=True)
class PreparedMessage:
    """An in-window message of the operator that has text or a key, with a keyed digest of its
    thread, minute and text (of its key alone, where it has one): what a stored commitment is
    known by."""

    message_digest: str
    message: SourceOutgoing


@dataclass(frozen=True)
class WaitingMessage:
    """A stored commitment that waits for a classification, with the digest of the message it
    was stored for."""

    message_digest: str
    sent: str


@dataclass(frozen=True)
class WaitingItem:
    """A stored item that waits for a classification, with the digest of the text it was
    stored for: the text to classify is the one with this digest."""

    item_handle: str
    received: str
    content_digest: str


@dataclass(frozen=True)
class ClassificationOutcome:
    """One stored item's classification as far as statistics need it. `invalid` is the fields
    that failed validation, or None if the classification was stored before they were
    recorded."""

    account: str
    status: ClassificationStatus
    unknown: frozenset[str]
    invalid: tuple[str, ...] | None


@dataclass(frozen=True)
class ClassificationSnapshot:
    """Every stored item's outcome and, by account handle, the minute of each account's last
    successful sync (none for an account that never synced), as of one moment."""

    outcomes: list[ClassificationOutcome]
    last_syncs: dict[str, str]


@dataclass(frozen=True)
class AnsweredCounts:
    """How one account's stored items read for `answered`, and what stands behind it, as counts
    for the operator's statistics. `unknown_not_delivered` is the items that are `unknown` because
    the source says nothing of the operator's messages, `unknown_gap` those because a span in which
    they may be missing ends after the item; `outgoing` and `gaps` are the messages and spans
    stored. `last_sync` is the minute of the account's last successful read, which the counts
    are as of, or None if it never had one."""

    account: str
    last_sync: str | None = None
    yes: int = 0
    no: int = 0
    unknown_not_delivered: int = 0
    unknown_gap: int = 0
    outgoing: int = 0
    gaps: int = 0


@dataclass(frozen=True)
class PreparedMailbox:
    account: str
    items: list[PreparedItem]
    skipped: int = 0  # items the source held that could not be understood
    # The read status of the stored items the source did not hand over again, by item handle.
    refreshed: dict[str, ReadStatus] = field(default_factory=dict)
    # The operator's messages inside the window, or None if the source does not deliver them.
    outgoing: list[SourceOutgoing] | None = None
    # The spans (first and last minute) of the window in which they may be missing.
    outgoing_gaps: list[tuple[str, str]] = field(default_factory=list)
    # The messages among them that have text, for the classifier to read, or a key, which
    # names the commitment that waits for the text a source hands over apart from a read.
    commitments: list[PreparedMessage] = field(default_factory=list)
    # The source could not read the messages this time: their commitments are kept as stored.
    outgoing_unread: bool = False


class Store:
    def __init__(self, path: Path) -> None:
        self._path = path
        db.prepare(path)
        with self._transaction() as database:
            for name in ("handle_key", "cursor_key", "content_key"):
                database.execute(
                    "insert or ignore into meta (key, value) values (?, ?)",
                    (name, secrets.token_hex(32)),
                )

    def _transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        return db.transaction(self._path)

    def _reader(self) -> AbstractContextManager[sqlite3.Connection]:
        return db.reader(self._path)

    @contextmanager
    def _item_reader(self) -> Iterator[sqlite3.Connection]:
        """A reader that can run the conditions of `_where`: the `sender_label` filter calls
        `label_has_words` on the operator's labels."""
        with self._reader() as database:
            database.create_function("label_has_words", 2, label_has_words, deterministic=True)
            yield database

    def cursor_key(self) -> bytes:
        """The key page cursors are signed with. It never leaves this database."""
        with self._reader() as database:
            return _meta_key(database, "cursor_key")

    def prepare_mailbox(
        self, account: str, mailbox: SourceMailbox, synced_at: datetime
    ) -> PreparedMailbox:
        """Give each in-window item its handle and a keyed digest of its text.

        Mail outside the rolling window at `synced_at` is not ingested. Nothing is changed
        here but the handle registry. An account the operator removed in the meantime has
        no items to prepare.
        """
        window_start, window_end = window(synced_at)
        with self._transaction() as database:
            known = database.execute("select 1 from accounts where handle = ?", (account,))
            if known.fetchone() is None:
                return PreparedMailbox(account, [], mailbox.skipped)
            key = _meta_key(database, "handle_key")
            content_key = _meta_key(database, "content_key")
            refreshed = _item_handles(database, key, account, list(mailbox.refreshed))
            items = [
                PreparedItem(
                    _handle(database, key, "item", account, item.upstream_id),
                    item,
                    _content_digest(content_key, item.text),
                )
                for item in mailbox.items
                if window_start <= minute(item.received) <= window_end
            ]
        outgoing = (
            None
            if mailbox.outgoing is None
            else [
                message
                for message in mailbox.outgoing
                if window_start <= minute(message.sent) <= window_end
            ]
        )
        # One commitment for each message, though a mail names it under several threads: its
        # first entry, the one with its own thread, is the one kept.
        messages: dict[str, PreparedMessage] = {}
        for message in outgoing or []:
            if message.text or message.key:
                digest = _message_digest(content_key, message)
                messages.setdefault(digest, PreparedMessage(digest, message))
        return PreparedMailbox(
            account,
            items,
            mailbox.skipped,
            {handle: mailbox.refreshed[upstream] for upstream, handle in refreshed.items()},
            outgoing,
            _gap_minutes(mailbox.outgoing_gaps, window_start, window_end),
            list(messages.values()),
            mailbox.outgoing_unread,
        )

    def commit_mailbox(
        self,
        kind: str,
        prepared: PreparedMailbox,
        config_digest: str,
        synced_at: datetime,
        unanswered: Classification,
        complete: bool = True,
        commitment_digest: str | None = None,
    ) -> int:
        """Make the account's stored items match one fetch, in one transaction.

        An item keeps the classification stored for exactly its text under the current
        classifier configuration (`config_digest`), whatever its status: that is the
        background classifier's work, found again however many reads came between, and a read
        never makes a classification. Any other item is stored as `unanswered`, which is
        `pending` for an account that has a classifier to ask. An item the source did not hand
        over again (`prepared.refreshed`) is kept as it is, with the read status the source
        has now. Items of any account that have left the window are dropped. The account is
        current, or incomplete if the source held items that could not be understood. An
        account the operator removed in the meantime is not written to.

        A fetch that is not `complete` is the part of the account a failed read got to: the
        stored items it did not come back to stay, so that the next read continues from there,
        and the sync state, which the caller marks as the failure it is, is left alone.

        The messages of the operator that have text, or a key where the text is read apart from
        a read, are kept as commitments the same way, under
        `commitment_digest`: one made for exactly that message and configuration stays, whatever
        its status, and any other waits as `unanswered` says (`pending`, or `unavailable` for
        an account with no classifier). They too are replaced as a whole by a complete fetch, so
        a message the source no longer holds, or a source that stopped delivering their text,
        leaves none. None for `commitment_digest` leaves them as they are, and so does a source
        that delivers them but could not read them this time (`outgoing_unread`), so that a
        failed read does not have the window read for a promise again at the next one.

        Returns how many items and commitments now wait for the classifier.
        """
        window_start, _ = window(synced_at)
        account = prepared.account
        with self._transaction() as database:
            known = database.execute("select 1 from accounts where handle = ?", (account,))
            if known.fetchone() is None:
                return 0
            key = _meta_key(database, "handle_key")
            stored = {
                row[0]: row
                for row in database.execute(
                    f"select item_handle, content_digest, config_digest, {SEMANTIC_COLUMNS},"
                    " invalid_fields, refused from items where account_handle = ?",
                    (account,),
                )
            }
            if complete:
                fetched = {prepared_item.item_handle for prepared_item in prepared.items}
                database.executemany(
                    "delete from items where item_handle = ?",
                    [
                        (handle,)
                        for handle in stored
                        if handle not in fetched and handle not in prepared.refreshed
                    ],
                )
            database.executemany(
                "update items set read_status = ? where item_handle = ? and account_handle = ?",
                [(status, handle, account) for handle, status in prepared.refreshed.items()],
            )
            database.execute("delete from items where received < ?", (window_start,))
            # A held item whose classification was made under another configuration is
            # classified again, as any item is at a read: it waits, and its text is fetched by
            # the background classifier.
            stale = [
                handle
                for handle in prepared.refreshed
                if handle in stored and stored[handle][CONFIG_COLUMN] != config_digest
            ]
            database.executemany(
                "update items set topic = ?, reply_needed = ?, action_requested = ?,"
                " deadline = ?, item_kind = ?, urgency = ?, amount = ?, currency = ?,"
                " proposed_times = ?, classification_status = ?, invalid_fields = ?,"
                " refused = ?, config_digest = ? where item_handle = ?",
                [
                    (
                        *_classification_values(unanswered),
                        _encode_invalid(unanswered.invalid_fields),
                        int(unanswered.refused),
                        config_digest,
                        handle,
                    )
                    for handle in stale
                ],
            )
            waiting = len(stale) if unanswered.status == "pending" else 0
            waiting += int(
                sum(
                    stored[handle][STATUS_COLUMN] == "pending"
                    for handle in prepared.refreshed
                    if handle in stored and handle not in stale
                )
            )
            for prepared_item in prepared.items:
                item = prepared_item.item
                classification = (
                    _stored_classification(
                        stored.get(prepared_item.item_handle),
                        prepared_item.content_digest,
                        config_digest,
                    )
                    or unanswered
                )
                waiting += classification.status == "pending"
                database.execute(
                    f"insert or replace into items values ({', '.join('?' * ITEM_COLUMN_COUNT)})",
                    (
                        prepared_item.item_handle,
                        account,
                        kind,
                        _handle(database, key, "sender", account, item.sender_key),
                        _handle(database, key, "thread", account, item.thread_key),
                        minute(item.received),
                        item.read_status,
                        int(item.has_attachments),
                        *_classification_values(classification),
                        prepared_item.content_digest,
                        config_digest,
                        contact_digest(key, _contact_identity_of(item)),
                        _encode_invalid(classification.invalid_fields),
                        int(classification.refused),
                    ),
                )
            database.execute("delete from outgoing where sent < ?", (window_start,))
            database.execute("delete from outgoing_gaps where gap_end < ?", (window_start,))
            database.execute("delete from commitments where sent < ?", (window_start,))
            if complete:
                if commitment_digest is not None and not prepared.outgoing_unread:
                    waiting += self._commit_commitments(
                        database, key, prepared, commitment_digest, unanswered.status
                    )
                # The operator's messages are replaced as a whole, like the items: what the
                # source no longer holds is gone, and a source that stopped delivering them
                # leaves none behind, nor the spans in which it said they were incomplete.
                database.execute("delete from outgoing where account_handle = ?", (account,))
                database.execute("delete from outgoing_gaps where account_handle = ?", (account,))
                database.executemany(
                    "insert into outgoing_gaps values (?, ?, ?)",
                    [(account, start, end) for start, end in prepared.outgoing_gaps],
                )
                database.executemany(
                    "insert or ignore into outgoing values (?, ?, ?)",
                    [
                        (
                            account,
                            _handle(database, key, "thread", account, message.thread_key),
                            minute(message.sent),
                        )
                        for message in prepared.outgoing or []
                        if message.answers
                    ],
                )
                status: SyncStatus = "incomplete" if prepared.skipped else "current"
                database.execute(
                    "insert or replace into sync_state"
                    " (account_handle, source_kind, status, last_sync, skipped, outgoing_covered)"
                    " values (?, ?, ?, ?, ?, ?)",
                    (
                        account,
                        kind,
                        status,
                        minute(synced_at),
                        prepared.skipped,
                        int(prepared.outgoing is not None),
                    ),
                )
        return waiting

    def _commit_commitments(
        self,
        database: sqlite3.Connection,
        key: bytes,
        prepared: PreparedMailbox,
        config_digest: str,
        unanswered: ClassificationStatus,
    ) -> int:
        """Make the account's commitments match the messages of one complete fetch. Returns how
        many commitments now wait for their first classification."""
        account = prepared.account
        stored = dict(
            database.execute(
                "select message_digest, config_digest from commitments where account_handle = ?",
                (account,),
            ).fetchall()
        )
        fetched = {prepared_message.message_digest for prepared_message in prepared.commitments}
        database.executemany(
            "delete from commitments where account_handle = ? and message_digest = ?",
            [(account, digest) for digest in stored if digest not in fetched],
        )
        for prepared_message in prepared.commitments:
            if stored.get(prepared_message.message_digest) == config_digest:
                continue
            message = prepared_message.message
            database.execute(
                "insert or replace into commitments values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    account,
                    prepared_message.message_digest,
                    _handle(database, key, "thread", account, message.thread_key),
                    minute(message.sent),
                    UNKNOWN,
                    None,
                    unanswered,
                    config_digest,
                    0,
                ),
            )
        (waiting,) = database.execute(
            "select count(*) from commitments where account_handle = ? and status = 'pending'",
            (account,),
        ).fetchone()
        return int(waiting)

    def waiting_commitments(
        self, account: str, config_digest: str, limit: int = -1
    ) -> list[WaitingMessage]:
        """The account's stored commitments that have no answer under the current classifier
        configuration, newest first, the order they are worth classifying in; the first `limit`
        of them (all, for a negative one)."""
        with self._reader() as database:
            rows = database.execute(
                "select message_digest, sent from commitments where account_handle = ?"
                f" and ({COMMITMENT_WAITING} or config_digest != ?)"
                " order by sent desc, message_digest limit ?",
                (account, config_digest, limit),
            ).fetchall()
        return [WaitingMessage(*row) for row in rows]

    def settled_messages(self, account: str, keys: Sequence[str], config_digest: str) -> set[str]:
        """The keys among `keys` of the account's messages of the operator whose commitment is
        made under `config_digest`: a source that reads their text apart from a read need not
        read it again. One that waits for the classifier, or is to be made again under another
        configuration, is not among them."""
        with self._reader() as database:
            content_key = _meta_key(database, "content_key")
            by_digest = {_key_digest(content_key, key): key for key in keys}
            wanted = list(by_digest)
            settled: set[str] = set()
            for start in range(0, len(wanted), SQL_VARIABLES):
                chunk = wanted[start : start + SQL_VARIABLES]
                rows = database.execute(
                    "select message_digest from commitments where account_handle = ?"
                    f" and config_digest = ? and not {COMMITMENT_WAITING}"
                    f" and message_digest in ({', '.join('?' * len(chunk))})",
                    (account, config_digest, *chunk),
                )
                settled.update(by_digest[row[0]] for row in rows)
        return settled

    def store_commitment(
        self, account: str, message_digest: str, config_digest: str, result: Commitment
    ) -> None:
        """Store one message's commitment, on its own, so that no one waits for the rest. A
        message a read has since dropped from the window is not written to."""
        with self._transaction() as database:
            database.execute(
                "update commitments set commitment = ?, due = ?, status = ?, refused = ?,"
                " config_digest = ? where account_handle = ? and message_digest = ?",
                (
                    result.commitment,
                    result.due,
                    result.status,
                    int(result.refused),
                    config_digest,
                    account,
                    message_digest,
                ),
            )

    def known_items(
        self,
        account: str,
        upstream_ids: Sequence[str],
        config_digest: str,
        *,
        answered: bool = False,
    ) -> set[str]:
        """The upstream IDs among `upstream_ids` that the account has a stored item for: what a
        source need not hand over again but for the read status. With `answered`, only those
        whose classification is made under `config_digest`: an item that waits for the
        classifier, or is to be classified again under another configuration, is one whose text
        is still needed (ADR 0002)."""
        with self._reader() as database:
            handles = _item_handles(
                database, _meta_key(database, "handle_key"), account, upstream_ids
            )
            by_handle = {handle: upstream for upstream, handle in handles.items()}
            wanted = list(by_handle)
            held: set[str] = set()
            for start in range(0, len(wanted), SQL_VARIABLES):
                chunk = wanted[start : start + SQL_VARIABLES]
                rows = database.execute(
                    "select item_handle from items where account_handle = ?"
                    + (f" and config_digest = ? and not {ITEM_WAITING}" if answered else "")
                    + f" and item_handle in ({', '.join('?' * len(chunk))})",
                    (account, *((config_digest,) if answered else ()), *chunk),
                )
                held.update(by_handle[row[0]] for row in rows)
        return held

    def waiting_items(self, account: str, config_digest: str) -> list[WaitingItem]:
        """The account's stored items that have no answer under the current classifier
        configuration: not asked yet, not answered, or answered under another configuration.
        Newest first, the order they are worth classifying in."""
        with self._reader() as database:
            rows = database.execute(
                "select item_handle, received, content_digest from items where account_handle = ?"
                f" and ({ITEM_WAITING} or config_digest != ?)"
                " order by received desc, item_handle",
                (account, config_digest),
            ).fetchall()
        return [WaitingItem(*row) for row in rows]

    def store_classification(
        self,
        item: PreparedItem,
        config_digest: str,
        classification: Classification,
    ) -> None:
        """Store one item's classification, on its own, so that no one waits for the rest.

        Only the item as it was classified is written to: if a read has since stored another
        text under the handle, or the item has left the window or the account is gone, the
        classification answers for something no longer there and is dropped.
        """
        with self._transaction() as database:
            database.execute(
                "update items set topic = ?, reply_needed = ?, action_requested = ?,"
                " deadline = ?, item_kind = ?, urgency = ?, amount = ?, currency = ?,"
                " proposed_times = ?, classification_status = ?, invalid_fields = ?,"
                " refused = ?, config_digest = ? where item_handle = ? and content_digest = ?",
                (
                    *_classification_values(classification),
                    _encode_invalid(classification.invalid_fields),
                    int(classification.refused),
                    config_digest,
                    item.item_handle,
                    item.content_digest,
                ),
            )

    def classification_snapshot(self) -> ClassificationSnapshot:
        """What the classifier made of every stored item, for the operator's statistics: the
        item's account, its status and which of its semantic fields are `unknown`, with the
        accounts' last successful syncs that they are as of. Nothing of the item itself, and no
        tool serves it. Both are read in one transaction, so that a refresh that commits between
        the reads cannot pair its items with the sync time before it, or the reverse."""
        with self._reader() as database:
            database.execute("begin")
            rows = database.execute(
                f"select account_handle, {SEMANTIC_COLUMNS}, invalid_fields from items"
            ).fetchall()
            synced = _last_syncs(database)
        return ClassificationSnapshot(
            [
                ClassificationOutcome(
                    account=row[0],
                    status=row[10],
                    unknown=frozenset(
                        name
                        for name, value in zip(SEMANTIC_FIELDS, row[1:10], strict=True)
                        if (value is None if name == "deadline" else value in UNKNOWN_VALUES)
                    ),
                    invalid=_decode_invalid(row[11]),
                )
                for row in rows
            ],
            synced,
        )

    def answered_counts(self) -> list[AnsweredCounts]:
        """Why stored items read `answered` as they do, per account, for the operator's
        statistics: the served value of every item (`ANSWERED`, which the tools use) and, for an
        `unknown`, whether the source delivers the operator's messages at all. Counts only; no
        tool serves it. The reads share one transaction, so that a refresh that commits between
        them cannot pair the causes of one read with the coverage, or the sync time, of another."""
        with self._reader() as database:
            database.execute("begin")
            items = database.execute(
                f"select account_handle, {ANSWERED}, coalesce((select outgoing_covered"
                " from sync_state where sync_state.account_handle = items.account_handle), 0)"
                " from items"
            ).fetchall()
            outgoing = dict(
                database.execute(
                    "select account_handle, count(*) from outgoing group by account_handle"
                ).fetchall()
            )
            gaps = dict(
                database.execute(
                    "select account_handle, count(*) from outgoing_gaps group by account_handle"
                ).fetchall()
            )
            synced = _last_syncs(database)
        by_value: Counter[tuple[str, str]] = Counter()
        for account, value, delivered in items:
            if value == "unknown":
                value = "gap" if delivered else "not_delivered"
            by_value[account, value] += 1
        accounts = (
            {account for account, _, _ in items} | outgoing.keys() | gaps.keys() | synced.keys()
        )
        return [
            AnsweredCounts(
                account,
                synced.get(account),
                yes=by_value[account, "yes"],
                no=by_value[account, "no"],
                unknown_not_delivered=by_value[account, "not_delivered"],
                unknown_gap=by_value[account, "gap"],
                outgoing=outgoing.get(account, 0),
                gaps=gaps.get(account, 0),
            )
            for account in sorted(accounts)
        ]

    def commit_calendar(
        self, account: str, kind: str, calendar: SourceCalendar, synced_at: datetime
    ) -> None:
        """Make the account's stored events match one complete fetch, in one transaction.

        Events outside the look-ahead at `synced_at` are not ingested, and one that runs past
        its end is stored cut there. At most MAX_EVENTS are kept, the earliest first; the
        rest count as skipped, and the start of the first one left out is recorded as where
        the account's coverage ends, so that time from then on is never reported as free.
        So is the point from which the source says some of its events are not all known
        (`calendar.incomplete_from`). The account is current, or incomplete if the source held
        events that could not be understood, expanded or kept. An account the operator
        removed in the meantime is not written to.
        """
        window_start, _ = look_ahead(synced_at)
        with self._transaction() as database:
            known = database.execute("select 1 from accounts where handle = ?", (account,))
            if known.fetchone() is None:
                return
            key = _meta_key(database, "handle_key")
            database.execute("delete from events where account_handle = ?", (account,))
            database.execute("delete from events where end_time <= ?", (minute(window_start),))
            skipped = calendar.skipped
            kept = 0
            incomplete_from = (
                [] if calendar.incomplete_from is None else [minute(calendar.incomplete_from)]
            )
            for event in sorted(calendar.events, key=lambda e: (e.start, e.upstream_id)):
                served = clip_to_look_ahead(event.start, event.end, synced_at)
                if served is None:
                    continue
                if kept == MAX_EVENTS:
                    skipped += 1
                    incomplete_from.append(minute(served[0]))
                    continue
                kept += 1
                database.execute(
                    "insert or replace into events values (?, ?, ?, ?, ?, ?)",
                    (
                        _handle(database, key, "event", account, event.upstream_id),
                        account,
                        minute(served[0]),
                        minute(served[1]),
                        int(event.all_day),
                        event.busy_status,
                    ),
                )
            coverage_end = min(incomplete_from, default=FULL_COVERAGE)
            status: SyncStatus = "incomplete" if skipped else "current"
            database.execute(
                "insert or replace into sync_state"
                " (account_handle, source_kind, status, last_sync, skipped, coverage_end)"
                " values (?, ?, ?, ?, ?, ?)",
                (account, kind, status, minute(synced_at), skipped, coverage_end),
            )

    def unknown_from(self, accounts: Sequence[str]) -> str | None:
        """The earliest minute from which the stored events of any of `accounts` are not
        complete, or None if all of them are complete. From there on, one account may hold
        time that no stored event says it holds, whatever the others hold."""
        marks = ", ".join("?" for _ in accounts)
        with self._reader() as database:
            (earliest,) = database.execute(
                "select min(coverage_end) from sync_state where coverage_end != ?"
                f" and account_handle in ({marks})",
                (FULL_COVERAGE, *accounts),
            ).fetchone()
        return None if earliest is None else str(earliest)

    def mark_unsynced(self, account: str, kind: str, status: SyncStatus) -> None:
        """Record that the last sync of the account failed.

        The account keeps its last successful sync time, and its stored items stay as they
        were. An account that never synced is recorded as such. An account the operator
        removed in the meantime is not written to.
        """
        with self._transaction() as database:
            known = database.execute("select 1 from accounts where handle = ?", (account,))
            if known.fetchone() is None:
                return
            database.execute(
                "insert into sync_state (account_handle, source_kind, status, last_sync)"
                " values (?, ?, ?, ?)"
                " on conflict (account_handle) do update set status = excluded.status",
                (account, kind, status, NEVER_SYNCED),
            )

    def account_sync(self, accounts: Sequence[str]) -> list[dict[str, Any]]:
        """Each of `accounts` with its sync status, in the order given, as stored.

        An account that never synced is `stale` with no sync time. Nothing here vouches for
        the values. An account that no longer exists is left out.
        """
        marks = ", ".join("?" for _ in accounts)
        with self._reader() as database:
            rows = database.execute(
                "select accounts.handle, accounts.source_kind, sync_state.status,"
                " sync_state.last_sync, sync_state.skipped, accounts.label from accounts"
                " left join sync_state on sync_state.account_handle = accounts.handle"
                f" where accounts.handle in ({marks})",
                tuple(accounts),
            ).fetchall()
        by_handle = {
            row[0]: {
                "account_handle": row[0],
                "account_label": row[5],
                "source_kind": row[1],
                "read_only_enforcement": READ_ONLY_ENFORCEMENT.get(row[1], "gateway"),
                "status": "stale" if row[2] is None else row[2],
                "last_sync": None if row[3] in (None, NEVER_SYNCED) else row[3],
                "skipped_items": spell_skipped(0 if row[4] is None else row[4]),
            }
            for row in rows
        }
        return [by_handle[handle] for handle in accounts if handle in by_handle]

    def list_items(
        self,
        accounts: Sequence[str],
        now: datetime,
        filters: Filters,
        order: SortOrder,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        """One page of the items of `accounts` inside the window, as stored.

        Nothing here vouches for the values. Items of any other account in the
        database are not served.
        """
        where, parameters = _where(accounts, now, filters)
        with self._item_reader() as database:
            rows = database.execute(
                "select item_handle, account_handle, items.source_kind, sender_handle,"
                " thread_handle, received, read_status, has_attachments,"
                f" {SEMANTIC_COLUMNS}, contact_labels.label, accounts.label, {ANSWERED}"
                f" from {ITEMS_WITH_LABELS} where {where}"
                f" order by {SORT_ORDERS[order]} limit ? offset ?",
                (*parameters, limit, offset),
            ).fetchall()
        not_before = minute(now)
        return [
            {
                "item_handle": row[0],
                "account_handle": row[1],
                "source_kind": row[2],
                "sender_handle": row[3],
                "sender_label": row[18],
                "account_label": row[19],
                "thread_handle": row[4],
                "received": row[5],
                "read_status": row[6],
                # Anything but 0 or 1 stays as it is, for the output validator to refuse.
                "has_attachments": {0: False, 1: True}.get(row[7], row[7]),
                "topic": row[8],
                "reply_needed": row[9],
                "action_requested": row[10],
                "deadline": UNKNOWN if row[11] is None else row[11],
                "item_kind": row[12],
                "urgency": row[13],
                "amount": row[14],
                "currency": row[15],
                "proposed_times": _served_times(row[16], not_before),
                "classification_status": row[17],
                "answered": row[20],
            }
            for row in rows
        ]

    def count_items(self, accounts: Sequence[str], now: datetime, filters: Filters) -> str:
        """How many items match, as the response spells it: capped at `1000+`."""
        where, parameters = _where(accounts, now, filters)
        with self._item_reader() as database:
            # Counting stops one past the cap: no more is ever reported.
            (count,) = database.execute(
                f"select count(*) from (select 1 from {ITEMS_WITH_LABELS} where {where} limit ?)",
                (*parameters, COUNT_CAP + 1),
            ).fetchone()
        return spell_count(count)

    def group_items(
        self,
        accounts: Sequence[str],
        now: datetime,
        filters: Filters,
        group_by: GroupBy,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        """One page of group counts, largest first and then by key.

        Groups are ordered by the count as reported, so the order says nothing about
        sizes above the cap.
        """
        where, parameters = _where(accounts, now, filters)
        column = GROUP_COLUMNS[group_by]
        with self._item_reader() as database:
            rows = database.execute(
                f"select {column}, count(*) from {ITEMS_WITH_LABELS} where {where}"
                f" group by {column}"
                f" order by min(count(*), ?) desc, {column} limit ? offset ?",
                (*parameters, COUNT_CAP + 1, limit, offset),
            ).fetchall()
        # A deadline that is not known is stored as no value and spelled `unknown`; the senders
        # that have no label are the group with no key, not one called `unknown`.
        missing = UNKNOWN if group_by == "deadline" else None
        return [
            {"key": missing if row[0] is None else row[0], "count": spell_count(row[1])}
            for row in rows
        ]

    def list_commitments(
        self,
        accounts: Sequence[str],
        now: datetime,
        filters: CommitmentFilters,
        order: CommitmentSortOrder,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        """One page of the open commitments of `accounts`, as stored: the incoming items that ask
        for a reply or an action with a known deadline and that the operator has not answered
        (`of_me`), and the promises the classifier found in the operator's own messages (`by_me`).

        A commitment is open until its due minute and `COMMITMENT_OPEN_DAYS` days after, so one
        due exactly that long ago is closed. It is overdue once the minute of `now` is past the
        due minute. Nothing here vouches for the values. Commitments of any other account in the
        database are not served.
        """
        first, last = window(now)
        closed_through = minute(now - timedelta(days=COMMITMENT_OPEN_DAYS))
        now_minute = minute(now)
        marks = ", ".join("?" for _ in accounts)
        parameters: list[object] = [now_minute, *[*accounts, first, last, closed_through] * 2]
        conditions: list[str] = []
        for condition, value in (
            ("direction = ?", filters.direction),
            ("due >= ?", filters.due_from),
            ("due <= ?", filters.due_to),
            ("overdue = ?", filters.overdue),
        ):
            if value is not None:
                conditions.append(condition)
                parameters.append(value)
        with self._reader() as database:
            rows = database.execute(
                "select direction, account_handle, thread_handle, sender_handle, sender_label,"
                " account_label, due, case when due < ? then 'yes' else 'no' end as overdue"
                f" from ({_open_commitments(marks)})"
                f" where {' and '.join(conditions) or '1'}"
                f" order by {COMMITMENT_SORT_ORDERS[order]} limit ? offset ?",
                (*parameters, limit, offset),
            ).fetchall()
        return [
            {
                "direction": row[0],
                "account_handle": row[1],
                "thread_handle": row[2],
                "sender_handle": row[3],
                "sender_label": row[4],
                "account_label": row[5],
                "due": row[6],
                "overdue": row[7],
            }
            for row in rows
        ]

    def list_events(
        self,
        accounts: Sequence[str],
        now: datetime,
        filters: EventFilters,
        order: EventSortOrder,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        """One page of the events of `accounts` inside the look-ahead, as stored.

        Nothing here vouches for the values. Events of any other account in the database
        are not served.
        """
        where, parameters = _event_where(accounts, now, filters.range_from, filters.range_to)
        for condition, value in (
            ("busy_status = ?", filters.busy_status),
            ("all_day = ?", None if filters.all_day is None else int(filters.all_day)),
        ):
            if value is not None:
                where += f" and {condition}"
                parameters.append(value)
        with self._reader() as database:
            rows = database.execute(
                f"select {EVENT_COLUMNS} from {EVENTS_WITH_LABELS} where {where}"
                f" order by {EVENT_SORT_ORDERS[order]} limit ? offset ?",
                (*parameters, limit, offset),
            ).fetchall()
        return [_event(row) for row in rows]

    def blocking_events(
        self, accounts: Sequence[str], now: datetime, range_from: str, range_to: str
    ) -> list[dict[str, Any]]:
        """Every event of `accounts` that holds time and overlaps the range, by start.

        A range of no length, or that ends before it starts, has none.
        """
        where, parameters = _event_where(accounts, now, range_from, range_to)
        marks = ", ".join("?" for _ in BLOCKING_STATUSES)
        with self._reader() as database:
            rows = database.execute(
                f"select {EVENT_COLUMNS} from {EVENTS_WITH_LABELS}"
                f" where {where} and busy_status in ({marks})"
                f" order by {EVENT_SORT_ORDERS['start_asc']}",
                (*parameters, *BLOCKING_STATUSES),
            ).fetchall()
        return [_event(row) for row in rows]


# The item of a commitment's thread nearest to its message on one side: the received minute and
# the item handle, joined (both are of a fixed length), so that the nearest is the `max` or the
# `min` of them. SQLite takes no outer column in the `order by` of a subquery, but does in a
# `where`.
_NEARBY_ITEM = (
    "(select {pick}(nearby.received || nearby.item_handle) from items as nearby"
    " where nearby.account_handle = commitments.account_handle"
    " and nearby.thread_handle = commitments.thread_handle"
    " and nearby.received {side} commitments.sent)"
)


def _open_commitments(marks: str) -> str:
    """The query that selects every open commitment of the accounts the `marks` stand for, one
    row each, with the columns `list_commitments` reads. Its parameters, twice over (once for
    each half): the accounts, the first and last minute of the window and the last minute at
    which a due minute is already closed.

    `of_me` rows are the stored items; `by_me` rows are the stored commitments that are a
    promise with a due minute. The other side of a promise is the sender of the item in its
    thread that the operator most likely wrote to: the latest before the message was sent, else
    the earliest after it, else none. Column names come from this module; every value is a
    parameter.
    """
    return (
        "select 'of_me' as direction, items.account_handle as account_handle,"
        " items.thread_handle as thread_handle, items.sender_handle as sender_handle,"
        " contact_labels.label as sender_label, accounts.label as account_label,"
        " items.deadline as due, items.item_handle as row_key"
        f" from {ITEMS_WITH_LABELS}"
        f" where items.account_handle in ({marks}) and items.received >= ? and items.received <= ?"
        " and items.deadline > ?"
        " and (items.reply_needed = 'yes' or items.action_requested = 'yes')"
        f" and {ANSWERED} != 'yes'"
        " union all"
        " select 'by_me', promise.account_handle, promise.thread_handle,"
        " other.sender_handle, contact_labels.label, accounts.label, promise.due,"
        " promise.message_digest"
        " from (select account_handle, thread_handle, due, message_digest,"
        f" substr(coalesce({_NEARBY_ITEM.format(pick='max', side='<=')},"
        f" {_NEARBY_ITEM.format(pick='min', side='>')}), {MINUTE_LENGTH + 1}) as other_item"
        f" from commitments where account_handle in ({marks})"
        " and sent >= ? and sent <= ? and due > ? and commitment = 'yes') as promise"
        " left join items as other on other.item_handle = promise.other_item"
        " left join contact_labels on contact_labels.digest = other.contact_digest"
        " left join accounts on accounts.handle = promise.account_handle"
    )


def _event(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "event_handle": row[0],
        "account_handle": row[1],
        "account_label": row[6],
        "start": row[2],
        "end": row[3],
        # Anything but 0 or 1 stays as it is, for the output validator to refuse.
        "all_day": {0: False, 1: True}.get(row[4], row[4]),
        "busy_status": row[5],
    }


def _event_where(
    accounts: Sequence[str], now: datetime, range_from: str | None, range_to: str | None
) -> tuple[str, list[object]]:
    """The conditions that select the events of `accounts` that overlap a range.

    The range is cut to the look-ahead first, so no event is selected for time outside it, and
    a range with no time left selects nothing. As in `_where`, column names come from this
    module and every value is a parameter.
    """
    start, end = look_ahead_range(now, range_from, range_to)
    marks = ", ".join("?" for _ in accounts)
    conditions = [f"account_handle in ({marks})", "end_time > ?", "start_time < ?"]
    if start >= end:
        conditions.append("0")
    return " and ".join(conditions), [*accounts, start, end]


def spell_count(count: int) -> str:
    return COUNT_CAPPED if count > COUNT_CAP else str(count)


def spell_skipped(count: object) -> str:
    """How many items were skipped, as the response spells it: capped at `10+`."""
    if isinstance(count, int) and count > SKIPPED_CAP:
        return SKIPPED_CAPPED
    return str(count)


def window_start(now: datetime) -> datetime:
    """The start of the rolling window that ends at `now`."""
    return now - timedelta(days=WINDOW_DAYS)


def window(now: datetime) -> tuple[str, str]:
    """The first and last minute of the rolling window that ends at `now`, inclusive."""
    return minute(window_start(now)), minute(now)


def _gap_minutes(gaps: Sequence[SourceGap], first: str, last: str) -> list[tuple[str, str]]:
    """The gaps cut to the window from `first` to `last` (minutes), as minutes: an open end is
    the window's own, and a gap with nothing of the window left is none."""
    cut = [
        (
            first if gap.start is None else max(first, minute(gap.start)),
            last if gap.end is None else min(last, minute(gap.end)),
        )
        for gap in gaps
    ]
    return [(start, end) for start, end in cut if start <= end]


def _where(accounts: Sequence[str], now: datetime, filters: Filters) -> tuple[str, list[object]]:
    """The conditions of one query, with their parameters.

    Column names come from this module, never from input; every value is a parameter.
    The caller has already narrowed `accounts` by the account handle filter, so that
    filter is not applied again here.
    """
    start, end = window(now)
    marks = ", ".join("?" for _ in accounts)
    conditions = [f"account_handle in ({marks})", "received >= ?", "received <= ?"]
    parameters: list[object] = [*accounts, start, end]
    optional: list[tuple[str, object]] = [
        ("read_status = ?", filters.read_status),
        ("received >= ?", filters.received_from),
        ("received <= ?", filters.received_to),
        (
            "has_attachments = ?",
            None if filters.has_attachments is None else int(filters.has_attachments),
        ),
        ("sender_handle = ?", filters.sender_handle),
        # Only the operator's label is compared, never a word a sender wrote (`label_has_words`).
        ("label_has_words(contact_labels.label, ?)", filters.sender_label),
        ("thread_handle = ?", filters.thread_handle),
        ("topic = ?", filters.topic),
        ("reply_needed = ?", filters.reply_needed),
        ("action_requested = ?", filters.action_requested),
        ("item_kind = ?", filters.item_kind),
        ("urgency = ?", filters.urgency),
        # An unknown deadline is stored as no value, which no range matches.
        ("deadline >= ?", filters.deadline_from),
        ("deadline <= ?", filters.deadline_to),
        ("classification_status = ?", filters.classification_status),
        (f"{ANSWERED} = ?", filters.answered),
    ]
    for condition, value in optional:
        if value is not None:
            conditions.append(condition)
            parameters.append(value)
    return " and ".join(conditions), parameters


def _contact_identity_of(item: SourceItem) -> str | None:
    """The identity a contact label could name for this item's sender, if the source gave one."""
    return None if item.contact_key is None else sender_identity(item.contact_key)


def _content_digest(key: bytes, text: str) -> str:
    """A keyed digest of an item's text: enough to tell that it changed, not to recover or
    guess it."""
    return hmac.new(key, text.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()


def _message_digest(key: bytes, message: SourceOutgoing) -> str:
    """A keyed digest of a message of the operator's thread, minute and text, or of its key
    alone where it has one (a message does not change once it is in the Sent folder): what a
    stored commitment is known by. Not the text itself, and not a way back to it."""
    if message.key is not None:
        return _key_digest(key, message.key)
    return _content_digest(
        key, json.dumps([message.thread_key, minute(message.sent), message.text])
    )


def _key_digest(key: bytes, upstream_key: str) -> str:
    """The digest of a message of the operator that a source names by its upstream ID."""
    return _content_digest(key, json.dumps(["key", upstream_key]))


def _stored_classification(
    row: Any, content_digest: str, config_digest: str
) -> Classification | None:
    """The classification in a stored item row, if it was made for this text and configuration,
    whatever its status: `pending` and `unavailable` are kept as they are."""
    if row is None or (row[1], row[2]) != (content_digest, config_digest):
        return None
    topic, reply_needed, action_requested, deadline, item_kind, urgency = row[3:9]
    amount, currency, proposed_times, status, invalid_fields, refused = row[9:15]
    if status not in STATUSES:
        return None
    return Classification(
        topic,
        reply_needed,
        action_requested,
        deadline,
        item_kind,
        urgency,
        amount,
        currency,
        _decode_times(proposed_times),
        status,
        refused=bool(refused),
        invalid_fields=_decode_invalid(invalid_fields),
    )


def _classification_values(classification: Classification) -> tuple[object, ...]:
    """A classification as the columns of `SEMANTIC_COLUMNS` hold it, in their order."""
    return (
        classification.topic,
        classification.reply_needed,
        classification.action_requested,
        classification.deadline,
        classification.item_kind,
        classification.urgency,
        classification.amount,
        classification.currency,
        _encode_times(classification.proposed_times),
        classification.status,
    )


def _encode_invalid(fields: tuple[str, ...] | None) -> str | None:
    """The fields that failed validation as stored: their names, comma-separated (none is the
    empty string), or null for a classification made before they were recorded."""
    return None if fields is None else ",".join(fields)


def _decode_invalid(stored: str | None) -> tuple[str, ...] | None:
    return None if stored is None else tuple(filter(None, stored.split(",")))


def _last_syncs(database: sqlite3.Connection) -> dict[str, str]:
    """The minute of each account's last successful sync; an account that never synced is left
    out."""
    return {
        account: last_sync
        for account, last_sync in database.execute(
            "select account_handle, last_sync from sync_state"
        ).fetchall()
        if last_sync != NEVER_SYNCED
    }


def _encode_times(times: Times | None) -> str | None:
    """Proposed times as stored: a JSON list of minutes, or the JSON string `unknown`."""
    return None if times is None else json.dumps(times)


def _decode_times(stored: str | None) -> Times | None:
    if stored is None:
        return None
    times = json.loads(stored)
    return UNKNOWN if times == UNKNOWN else tuple(times)


def _served_times(stored: str | None, not_before: str) -> list[str] | str | None:
    """Proposed times as served: only those no earlier than the minute of the clock now. They
    are stored as proposed at receipt, whenever the classification was made, so one that has
    passed is never offered, across restarts and for a row that is not classified again."""
    times = _decode_times(stored)
    if times is None or times == UNKNOWN:
        return times
    return [time for time in times if not_before <= time]


def _meta_key(database: sqlite3.Connection, name: str) -> bytes:
    row = database.execute("select value from meta where key = ?", (name,)).fetchone()
    return bytes.fromhex(row[0])


def _handle_digest(key: bytes, kind: str, scope: str, upstream: str) -> str:
    material = "\0".join((kind, scope, upstream)).encode("utf-8", "surrogatepass")
    return hmac.new(key, material, hashlib.sha256).hexdigest()


def _item_handles(
    database: sqlite3.Connection, key: bytes, account: str, upstream_ids: Sequence[str]
) -> dict[str, str]:
    """The handles of the account's items among `upstream_ids`, by upstream ID, for those that
    have one. None is minted."""
    by_digest = {
        _handle_digest(key, "item", account, upstream): upstream for upstream in upstream_ids
    }
    digests = list(by_digest)
    found: dict[str, str] = {}
    for start in range(0, len(digests), SQL_VARIABLES):
        chunk = digests[start : start + SQL_VARIABLES]
        rows = database.execute(
            f"select digest, handle from handles where kind = 'item'"
            f" and digest in ({', '.join('?' * len(chunk))})",
            chunk,
        )
        found.update({by_digest[digest]: handle for digest, handle in rows})
    return found


def _handle(database: sqlite3.Connection, key: bytes, kind: str, scope: str, upstream: str) -> str:
    """The handle for one upstream entity, minted on first sight and the same ever after."""
    digest = _handle_digest(key, kind, scope, upstream)
    row = database.execute(
        "select handle from handles where kind = ? and digest = ?", (kind, digest)
    ).fetchone()
    if row is not None:
        handle: str = row[0]
        return handle
    for _ in range(MINT_ATTEMPTS):
        handle = new_handle()
        try:
            database.execute("insert into handles values (?, ?, ?)", (handle, kind, digest))
        except sqlite3.IntegrityError:
            continue  # the handle is taken: draw another
        return handle
    raise RuntimeError("no free handle")
