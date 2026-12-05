"""WhatsApp events from wacli's `wacli.db`, opened read-only as `whatsappdb` opens it.

Only the chat's JID, the direction and the time are selected: no text, caption, name or file
column is named. A 1:1 chat is one whose JID ends in `@s.whatsapp.net`, and its JID is the other
party of every message in it. Group (`@g.us`), broadcast and status chats give no event. A 1:1
chat under any other ID (an `@lid`) cannot be matched to a number and is only counted.
"""

import time
from datetime import UTC, datetime

from glovebox.chatdb import ChatDbBlocked, ChatDbError, open_read_only
from glovebox.labels import sender_identity
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import Event, SourceRead, SuggestError

CHANNEL = "whatsapp"
DIRECT_SUFFIX = "@s.whatsapp.net"
# Not a conversation with one person, and not an ID that stands for one either.
NOT_PERSONAL_SUFFIXES = ("@g.us", "@broadcast", "@newsletter")
# `ts` is Unix seconds; 0 and below say nothing about when.
QUERY = "select chat_jid, from_me, ts from messages where ts >= ?"
# Which IDs the store holds at all, whatever the age of their messages: the membership a number
# is checked against. It is not an event, so it adds no contact day.
KNOWN_QUERY = f"select distinct chat_jid from messages where chat_jid like '%{DIRECT_SUFFIX}'"
FETCH_ROWS = 1_000


def read_events(source: SourceConfig, since: datetime) -> SourceRead:
    started = time.monotonic()
    events: list[Event] = []
    unmatched: set[str] = set()
    try:
        with open_read_only(source.path()) as database:
            known = frozenset(
                identity
                for (jid,) in database.execute(KNOWN_QUERY)
                if isinstance(jid, str) and (identity := sender_identity(jid)) is not None
            )
            cursor = database.execute(QUERY, (int(since.timestamp()),))
            while rows := cursor.fetchmany(FETCH_ROWS):
                for jid, from_me, stamp in rows:
                    if not isinstance(jid, str) or not isinstance(stamp, int | float):
                        continue
                    if jid.endswith(NOT_PERSONAL_SUFFIXES):
                        continue
                    identity = sender_identity(jid) if jid.endswith(DIRECT_SUFFIX) else None
                    if identity is None:
                        unmatched.add(jid)
                        continue
                    when = _time_of(stamp)
                    if when is not None:
                        sent = from_me == 1
                        events.append(
                            Event(identity, CHANNEL, "sent" if sent else "received", when)
                        )
    except ChatDbBlocked:
        raise SuggestError("the WhatsApp database cannot be opened: check its path") from None
    except ChatDbError:
        raise SuggestError("the WhatsApp database could not be read") from None
    return SourceRead(CHANNEL, events, time.monotonic() - started, known, len(unmatched))


def _time_of(stamp: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(stamp, UTC)
    except (ValueError, OverflowError, OSError):
        return None
