"""iMessage events from the Mac's Messages database, opened read-only as `chatdb` opens it.

Only the handle (a number or an Apple-ID address) of a chat that has exactly one handle, the
direction and the date are selected. `text` and `attributedBody` are never named, and neither is
anything else about a message or its chat. A group chat (more than one handle) gives no event,
and neither does a reaction or a system item.
"""

import time
from datetime import datetime

from glovebox.chatdb import (
    APPLE_EPOCH,
    FIRST_REACTION_TYPE,
    LAST_REACTION_TYPE,
    SECONDS_OF_DATE,
    ChatDbBlocked,
    ChatDbError,
    open_read_only,
    time_of,
)
from glovebox.labels import contact_identity
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import Event, SourceRead, SuggestError

CHANNEL = "imessage"
# The chat's one handle is the other party of every message in it, whichever way it went: the
# `handle_id` of a sent message is not reliable.
QUERY = f"""
select h.id, m.is_from_me, m.date
from message m
join chat_message_join j on j.message_id = m.ROWID
join chat_handle_join ch on ch.chat_id = j.chat_id
join handle h on h.ROWID = ch.handle_id
where (select count(*) from chat_handle_join x where x.chat_id = j.chat_id) = 1
  and coalesce(m.item_type, 0) = 0
  and coalesce(m.associated_message_type, 0)
    not between {FIRST_REACTION_TYPE} and {LAST_REACTION_TYPE}
  and {SECONDS_OF_DATE} >= ?
"""


def read_events(source: SourceConfig, since: datetime) -> SourceRead:
    started = time.monotonic()
    try:
        with open_read_only(source.path()) as database:
            rows = database.execute(QUERY, ((since - APPLE_EPOCH).total_seconds(),)).fetchall()
    except ChatDbBlocked:
        raise SuggestError(
            "the Messages database cannot be opened: check its path and that this terminal "
            "has Full Disk Access"
        ) from None
    except ChatDbError:
        raise SuggestError("the Messages database could not be read") from None
    events = []
    for handle, from_me, date in rows:
        identity = contact_identity(handle) if isinstance(handle, str) else None
        when = time_of(date)
        if identity is not None and when is not None:
            events.append(Event(identity, CHANNEL, "sent" if from_me == 1 else "received", when))
    return SourceRead(CHANNEL, events, time.monotonic() - started)
