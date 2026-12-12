"""Read received WhatsApp messages from a bridge's store directory, read-only.

Two store layouts are understood, and the directory tells which: a `wacli.db` means the
live bridge, wacli v0.26.1, and otherwise the directory is read as the layout of
`lharries/whatsapp-mcp`, which is fixture-tested only (docs/whatsapp.md).

- **wacli**: one history file, `wacli.db`, whose `messages` columns are those of the pinned
  source (docs/whatsapp.md). The bridge keeps its session keys in a separate `session.db`,
  which this module never opens. wacli records a remote revocation it saw in a
  `SESSION_REVOKED` file beside the store; this module checks that the file exists, never
  reads it, and the account is then `blocked`. A logout that wacli did not see leaves no mark,
  so the silence rule (`max_silence`) is what makes a stopped bridge `stale`.
- **lharries**: `messages.db`, the history, and `whatsapp.db`, the session of a whatsmeow
  device. The gate reads the session file for one thing, whether a device row exists: a bridge
  that was logged out or never paired has none, and the account is then `blocked`.

From the history the gate takes only what an item needs: the message's ID, the sender, the
chat's JID, the time, whether it carries media (a flag made in SQL, never the type) and its
text, which goes to the quarantined classifier and nowhere else; the operator's own messages
are read for their chat, time and text the same way. Chat and contact names, file
names and types, media paths and keys, and every other column are never selected. Nothing is
copied (ADR 0004).

Nothing here may change a database or run a bridge command: the connections are those of
`chatdb`, opened `mode=ro`, `query_only`, with an authorizer that refuses everything except
reading. This module raises `chatdb`'s errors, which carry no detail on purpose. A store whose
tables or columns are not the expected ones fails the query and so ends as such an error
(`stale`), never as an empty result.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from glovebox.chatdb import ChatDbBlocked, ChatDbError, ChatDbSilent, open_read_only

# The most messages one read returns. A window holding more is cut to the newest, and the
# rest is reported as skipped, so that the account is `incomplete`, not `current`.
MAX_MESSAGES = 50_000
FETCH_ROWS = 1_000

# Attachment presence as a 0 or 1 made in SQL: the media type itself is never selected.
HAS_MEDIA_SQL = "coalesce(trim(media_type), '') <> ''"

# What SQL leaves out is only what is provably not a message to read: the operator's own, a
# status update or broadcast list (not a conversation to triage), and rows whose time is a
# real value outside the bounds. A row whose sender flag, time or chat cannot be read (NULL,
# not a date or number) stays in, so that the reader counts it.
WHATSAPP_MCP_MESSAGES_QUERY = f"""
select id, chat_jid, sender, content, timestamp, {HAS_MEDIA_SQL} as media, is_from_me
from messages
where coalesce(is_from_me = 1, 0) = 0
  and coalesce(chat_jid, '') not like '%@broadcast'
  and not (
    typeof(timestamp) = 'text'
    and coalesce(date(substr(timestamp, 1, 10)) = substr(timestamp, 1, 10), 0)
    and (timestamp < ? or timestamp >= ?)
  )
"""
# The operator's own messages, by the same bounds: the chat, the time and the text, which only
# the classifier reads. Only a flag of 1 establishes that a message is the operator's. A
# broadcast list or a status update is no conversation, so writing in it answers nothing.
WHATSAPP_MCP_SENT_QUERY = """
select chat_jid, timestamp, content
from messages
where coalesce(is_from_me = 1, 0) = 1
  and coalesce(chat_jid, '') not like '%@broadcast'
  and not (
    typeof(timestamp) = 'text'
    and coalesce(date(substr(timestamp, 1, 10)) = substr(timestamp, 1, 10), 0)
    and (timestamp < ? or timestamp >= ?)
  )
"""
WHATSAPP_MCP_ACTIVITY_QUERY = (
    "select timestamp from messages where timestamp >= ? and timestamp < ?"
)
# wacli stores `ts` as Unix seconds (the pinned writer), so the one range a time can have is
# below this limit (the year 5138). SQL and the decoder both use it: a time below it is placed
# by its value, and a future one is left out; a time at or above it is milliseconds or damage,
# so it is kept in and counted, whatever a clock would make of it.
UNIX_SECONDS_LIMIT = 100_000_000_000
# wacli writes 0 when it had no time, so 0 and below say nothing about when: those rows are kept
# and counted too.
WACLI_MESSAGES_QUERY = f"""
select msg_id, chat_jid, sender_jid, display_text, ts, {HAS_MEDIA_SQL} as media, from_me
from messages
where coalesce(from_me = 1, 0) = 0
  and coalesce(chat_jid, '') not like '%@broadcast'
  and not (
    typeof(ts) in ('integer', 'real')
    and ts > 0
    and (ts < ? or (ts >= ? and ts < {UNIX_SECONDS_LIMIT}))
  )
"""
WACLI_SENT_QUERY = f"""
select chat_jid, ts, display_text
from messages
where coalesce(from_me = 1, 0) = 1
  and coalesce(chat_jid, '') not like '%@broadcast'
  and not (
    typeof(ts) in ('integer', 'real')
    and ts > 0
    and (ts < ? or (ts >= ? and ts < {UNIX_SECONDS_LIMIT}))
  )
"""
WACLI_ACTIVITY_QUERY = "select ts from messages where ts >= ? and ts < ?"
PAIRED_QUERY = "select 1 from whatsmeow_device limit 1"

# The lharries layout keeps times as text in the writer's local offset, so SQL can only bound
# them coarsely: the bound is two days on each side of the window, and the exact cut is made
# in Python.
BOUND_MARGIN = timedelta(days=2)


@dataclass(frozen=True)
class Layout:
    """One bridge's store: its files, its queries (each takes a low and a high bound), how the
    bounds are made from the window and how a stored time becomes a UTC time. The messages query
    returns the columns id, chat, sender, text, time, has-media flag, sent-by-me, in that order;
    the sent query the chat, the time and the text of the operator's own messages."""

    history_file: str
    session_file: str | None  # a file read only for a paired device; None if never opened
    revoked_marker: str | None  # a file whose presence, never its content, means a lost session
    messages_query: str
    sent_query: str
    activity_query: str
    window_bounds: Callable[[datetime, datetime], tuple[object, object]]
    activity_bounds: Callable[[datetime, datetime, timedelta], tuple[object, object]]
    time_of: Callable[[object], datetime | None]


def _day(moment: datetime) -> str:
    return moment.date().isoformat()


def _text_time_of(value: object) -> datetime | None:
    """A UTC time from the writer's text (`2026-01-05 18:00:00.123456789+01:00`). A time
    with no offset is not understood."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return None if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _unix_time_of(value: object) -> datetime | None:
    """A UTC time from a Unix time in seconds, within the range the query places by value
    (above 0 and below UNIX_SECONDS_LIMIT); a time outside it is not understood."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    if not 0 < value < UNIX_SECONDS_LIMIT:
        return None
    try:
        return datetime.fromtimestamp(value, UTC)
    except (ValueError, OverflowError, OSError):
        return None


WHATSAPP_MCP = Layout(
    history_file="messages.db",
    session_file="whatsapp.db",
    revoked_marker=None,
    messages_query=WHATSAPP_MCP_MESSAGES_QUERY,
    sent_query=WHATSAPP_MCP_SENT_QUERY,
    activity_query=WHATSAPP_MCP_ACTIVITY_QUERY,
    window_bounds=lambda first, until: (_day(first - BOUND_MARGIN), _day(until + BOUND_MARGIN)),
    activity_bounds=lambda now, until, silence: (
        _day(now - silence - BOUND_MARGIN),
        _day(until + BOUND_MARGIN),
    ),
    time_of=_text_time_of,
)
WACLI = Layout(
    history_file="wacli.db",
    session_file=None,
    revoked_marker="SESSION_REVOKED",
    messages_query=WACLI_MESSAGES_QUERY,
    sent_query=WACLI_SENT_QUERY,
    activity_query=WACLI_ACTIVITY_QUERY,
    window_bounds=lambda first, until: (int(first.timestamp()), int(until.timestamp())),
    activity_bounds=lambda now, until, silence: (
        int((now - silence).timestamp()),
        int(until.timestamp()),
    ),
    time_of=_unix_time_of,
)


@dataclass(frozen=True)
class WhatsAppMessage:
    id: str
    sender: str
    chat: str
    received: datetime  # UTC
    has_attachments: bool
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class WhatsAppSent:
    """A message of the operator: the chat it was written in, when, and its text, for the
    classifier alone."""

    chat: str
    sent: datetime  # UTC, to the minute
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class WhatsAppMessages:
    messages: list[WhatsAppMessage]
    skipped: int  # messages that could not be understood, or did not fit under the cap
    sent: list[WhatsAppSent] = field(default_factory=list)  # the operator's own
    # Up to when the operator's own messages are not all in `sent` (some could not be placed or
    # fit); None if they all are.
    sent_gap_end: datetime | None = None


def read_messages(
    store: Path, since: datetime, *, now: datetime, max_silence: timedelta | None
) -> WhatsAppMessages:
    """The received messages from the minute of `since` to the end of the minute of `now`
    (UTC), newest first, at most MAX_MESSAGES, and the operator's own messages of the same
    window as where and when only.

    Raises ChatDbBlocked if the store cannot be opened, for the wacli layout its revocation
    marker exists, or for the lharries layout its session holds no paired device, and
    ChatDbSilent if `max_silence` is set and the history shows no activity of either direction
    in that long before `now`: a bridge that lost its connection leaves a readable file. Rows
    dated after the minute of `now` count for nothing.
    """
    layout = _layout_of(store)
    first = since.replace(second=0, microsecond=0)
    until = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if layout.revoked_marker is not None and _present(store / layout.revoked_marker):
        raise ChatDbBlocked
    if layout.session_file is not None:
        _require_paired_device(store / layout.session_file)
    found: list[WhatsAppMessage] = []
    skipped = 0
    with open_read_only(store / layout.history_file) as database:
        cursor = database.execute(layout.messages_query, layout.window_bounds(first, until))
        while rows := cursor.fetchmany(FETCH_ROWS):
            for row in rows:
                received = layout.time_of(row[4])
                if received is None:
                    skipped += 1
                    continue
                if not first <= received < until:
                    continue  # inside the coarse SQL bounds, outside the window
                message = _message_of(row, received)
                if message is None:
                    skipped += 1
                    continue
                found.append(message)
                if len(found) > 2 * MAX_MESSAGES:
                    # Only the newest are kept: the text of the rest goes as soon as it is
                    # known to be over the cap.
                    skipped += len(found) - MAX_MESSAGES
                    found = _newest(found)
        # One per chat, minute and text is all that is used, which also bounds what is held.
        written_in: dict[tuple[str, datetime, str], WhatsAppSent] = {}
        sent_gap_end: datetime | None = None
        for chat, stamp, content in database.execute(
            layout.sent_query, layout.window_bounds(first, until)
        ):
            written = layout.time_of(stamp)
            if written is None or not isinstance(chat, str) or not chat:
                # It may have answered an item, so it is counted: the account is `incomplete`,
                # and its place being unknown, the whole window is in doubt.
                skipped += 1
                sent_gap_end = now
            elif first <= written < until:
                minute = written.replace(second=0, microsecond=0)
                text = content if isinstance(content, str) else ""
                written_in[(chat, minute, text)] = WhatsAppSent(chat, minute, text)
        sent = sorted(written_in.values(), key=lambda message: message.sent, reverse=True)
        if len(sent) > MAX_MESSAGES:
            # The oldest, over the cap, may have answered an item: the time before the oldest
            # one kept is in doubt.
            skipped += len(sent) - MAX_MESSAGES
            sent = sent[:MAX_MESSAGES]
            sent_gap_end = max(sent_gap_end or sent[-1].sent, sent[-1].sent)
        newest = None
        if max_silence is not None:
            bounds = layout.activity_bounds(now, until, max_silence)
            stamps = [stamp for (stamp,) in database.execute(layout.activity_query, bounds)]
            times = [moment for stamp in stamps if (moment := layout.time_of(stamp)) is not None]
            newest = max((moment for moment in times if moment < until), default=None)
    if max_silence is not None and (newest is None or now - newest > max_silence):
        raise ChatDbSilent
    kept = _newest(found)
    return WhatsAppMessages(kept, skipped + len(found) - len(kept), sent, sent_gap_end)


def _layout_of(store: Path) -> Layout:
    """wacli if the store holds its history file, else the lharries layout."""
    return WACLI if _present(store / WACLI.history_file) else WHATSAPP_MCP


def _present(path: Path) -> bool:
    """Whether a file exists, by looking at the directory entry and nothing else: the file is
    never opened. A directory that cannot be looked into is blocked."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except PermissionError:
        raise ChatDbBlocked from None
    except OSError:
        raise ChatDbError from None
    return True


def _newest(messages: list[WhatsAppMessage]) -> list[WhatsAppMessage]:
    return sorted(messages, key=lambda message: message.received, reverse=True)[:MAX_MESSAGES]


def _require_paired_device(session: Path) -> None:
    """A session file with a device row is a paired account. A missing, unreadable or
    unpaired one is blocked; one whose layout is not understood fails as an error, which is
    `stale`."""
    with open_read_only(session) as database:
        if database.execute(PAIRED_QUERY).fetchone() is None:
            raise ChatDbBlocked


def _message_of(row: tuple[object, ...], received: datetime) -> WhatsAppMessage | None:
    message_id, chat, sender, text, _, media, from_me = row
    if (
        from_me != 0  # a NULL or foreign flag does not establish that it was received
        or not isinstance(message_id, str)
        or not message_id
        or not isinstance(chat, str)
        or not chat
        or not isinstance(sender, str)
        or not sender
    ):
        return None
    return WhatsAppMessage(
        id=message_id,
        sender=sender,
        chat=chat,
        received=received,
        has_attachments=media == 1,
        text=text if isinstance(text, str) else "",
    )
