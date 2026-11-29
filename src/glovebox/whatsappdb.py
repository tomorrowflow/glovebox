"""Read received WhatsApp messages from a bridge's store directory, read-only.

A WhatsApp bridge built on whatsmeow (the layout is that of `lharries/whatsapp-mcp`, see
docs/whatsapp.md) keeps two SQLite files in one directory: `messages.db`, its history of
chats and messages, and `whatsapp.db`, the linked-device session. The gate opens both
read-only. From the history it takes only what an item needs: the message's ID, the sender's
number, the chat's JID, the time, whether it carries media and its text, which goes to the
quarantined classifier and nowhere else. Chat names, file names, media URLs and keys, and
every other column are never selected. Nothing is copied (ADR 0004).

From the session file the gate learns one thing: whether a linked device is paired. A bridge
that was logged out or never paired has no device row, and the account is then `blocked`,
never an empty result.

Nothing here may change either database: the connections are those of `chatdb`, opened
`mode=ro`, `query_only`, with an authorizer that refuses everything except reading. This
module raises `chatdb`'s errors, which carry no detail on purpose.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from glovebox.chatdb import ChatDbBlocked, ChatDbSilent, open_read_only

HISTORY_FILE = "messages.db"
SESSION_FILE = "whatsapp.db"
# The most messages one read returns. A window holding more is cut to the newest, and the
# rest is reported as skipped, so that the account is `incomplete`, not `current`.
MAX_MESSAGES = 50_000
FETCH_ROWS = 1_000
# Times are kept as text in the writer's local offset, so SQL can only bound them coarsely:
# the bound is two days on each side of the window, and the exact cut is made here.
BOUND_MARGIN = timedelta(days=2)
# A status update or a broadcast list is not a conversation to triage.
BROADCAST_SUFFIX = "@broadcast"

PAIRED_QUERY = "select 1 from whatsmeow_device limit 1"
# SQL leaves out only what is provably not a message to read: the operator's own, broadcasts,
# and rows whose time starts with a real date (its first ten characters) outside the coarse
# bounds. A row whose sender flag, time or chat cannot be read (NULL, not text, not a date)
# stays in, so that the reader counts it.
MESSAGES_QUERY = """
select id, chat_jid, sender, content, timestamp, media_type, is_from_me
from messages
where coalesce(is_from_me = 1, 0) = 0
  and coalesce(chat_jid, '') not like ?
  and not (
    typeof(timestamp) = 'text'
    and coalesce(date(substr(timestamp, 1, 10)) = substr(timestamp, 1, 10), 0)
    and (timestamp < ? or timestamp >= ?)
  )
"""
ACTIVITY_QUERY = "select timestamp from messages where timestamp >= ? and timestamp < ?"


@dataclass(frozen=True)
class WhatsAppMessage:
    id: str
    sender: str
    chat: str
    received: datetime  # UTC
    has_attachments: bool
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class WhatsAppMessages:
    messages: list[WhatsAppMessage]
    skipped: int  # messages that could not be understood, or did not fit under the cap


def read_messages(
    store: Path, since: datetime, *, now: datetime, max_silence: timedelta | None
) -> WhatsAppMessages:
    """The received messages from the minute of `since` to the end of the minute of `now`
    (UTC), newest first, at most MAX_MESSAGES.

    Raises ChatDbBlocked if the store cannot be opened or its session holds no paired
    device, and ChatDbSilent if `max_silence` is set and the history shows no activity of
    either direction in that long before `now`: a bridge that lost its connection leaves a
    readable file. Rows dated after the minute of `now` count for nothing.
    """
    first = since.replace(second=0, microsecond=0)
    until = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    _require_paired_device(store / SESSION_FILE)
    upper = _day(until + BOUND_MARGIN)
    found: list[WhatsAppMessage] = []
    skipped = 0
    with open_read_only(store / HISTORY_FILE) as database:
        cursor = database.execute(
            MESSAGES_QUERY, (f"%{BROADCAST_SUFFIX}", _day(first - BOUND_MARGIN), upper)
        )
        while rows := cursor.fetchmany(FETCH_ROWS):
            for row in rows:
                received = _time_of(row[4])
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
        newest = None
        if max_silence is not None:
            bound = _day(now - max_silence - BOUND_MARGIN)
            stamps = [stamp for (stamp,) in database.execute(ACTIVITY_QUERY, (bound, upper))]
            times = [moment for stamp in stamps if (moment := _time_of(stamp)) is not None]
            newest = max((moment for moment in times if moment < until), default=None)
    if max_silence is not None and (newest is None or now - newest > max_silence):
        raise ChatDbSilent
    kept = _newest(found)
    return WhatsAppMessages(kept, skipped + len(found) - len(kept))


def _day(moment: datetime) -> str:
    return moment.date().isoformat()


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
    message_id, chat, sender, text, _, media_type, from_me = row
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
        has_attachments=isinstance(media_type, str) and bool(media_type),
        text=text if isinstance(text, str) else "",
    )


def _time_of(value: object) -> datetime | None:
    """A UTC time from the writer's text (`2026-01-05 18:00:00.123456789+01:00`). A time
    with no offset is not understood."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return None if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
