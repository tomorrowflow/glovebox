"""WhatsApp events from wacli's `wacli.db`, opened read-only as `whatsappdb` opens it.

Only the chat's JID, the direction, the time and the sender's JID are selected: no text, caption,
name or file column is named. A 1:1 chat is one whose JID ends in `@s.whatsapp.net` (a number) or
`@lid` (an ID that hides the number), and its JID is the other party of every message in it. Group
(`@g.us`), broadcast, newsletter and status chats give no event, and neither does a chat under any
other ID: it is skipped and counted. The sender IDs of the received messages of a chat are the
other IDs the store records for it. A LID chat is joined to its number by the LID map of
`session.db` (`lid_map`), where that is available.
"""

import time
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime

from glovebox.chatdb import ChatDbBlocked, ChatDbError, open_read_only
from glovebox.labels import sender_identity
from glovebox.suggest import lid_map
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import (
    Event,
    Links,
    SourceRead,
    SuggestError,
    settled,
    spelled_number,
)

CHANNEL = "whatsapp"
DIRECT_SUFFIX = lid_map.NUMBER_SUFFIX
LID_SUFFIX = lid_map.LID_SUFFIX
PERSONAL_SUFFIXES = (DIRECT_SUFFIX, LID_SUFFIX)
# Not a conversation with one person, and not an ID that stands for one either.
NOT_PERSONAL_SUFFIXES = ("@g.us", "@broadcast", "@newsletter")
# `ts` is Unix seconds; 0 and below say nothing about when.
QUERY = "select chat_jid, from_me, ts, sender_jid from messages where ts >= ?"
# Which IDs the store holds at all, whatever the age of their messages: the membership a number
# is checked against. It is not an event, so it adds no contact day.
KNOWN_QUERY = f"select distinct chat_jid from messages where chat_jid like '%{DIRECT_SUFFIX}'"
FETCH_ROWS = 1_000
HIDDEN_LID = "number hidden (LID)"


def read_events(source: SourceConfig, since: datetime) -> SourceRead:
    started = time.monotonic()
    events: list[Event] = []
    senders: defaultdict[str, set[str]] = defaultdict(set)
    other_chats: set[str] = set()
    try:
        with open_read_only(source.path()) as database:
            known = frozenset(
                identity
                for (jid,) in database.execute(KNOWN_QUERY)
                if isinstance(jid, str) and (identity := sender_identity(jid)) is not None
            )
            cursor = database.execute(QUERY, (int(since.timestamp()),))
            while rows := cursor.fetchmany(FETCH_ROWS):
                for jid, from_me, stamp, sender in rows:
                    if not isinstance(jid, str) or not isinstance(stamp, int | float):
                        continue
                    if jid.endswith(NOT_PERSONAL_SUFFIXES):
                        continue
                    identity = sender_identity(jid) if jid.endswith(PERSONAL_SUFFIXES) else None
                    if identity is None:
                        other_chats.add(jid)
                        continue
                    when = _time_of(stamp)
                    if when is None:
                        continue
                    sent = from_me == 1
                    events.append(Event(identity, CHANNEL, "sent" if sent else "received", when))
                    if not sent and isinstance(sender, str):
                        other = sender_identity(sender)
                        if (
                            other is not None
                            and other != identity
                            and other.endswith(PERSONAL_SUFFIXES)
                        ):
                            senders[identity].add(other)
    except ChatDbBlocked:
        raise SuggestError("the WhatsApp database cannot be opened: check its path") from None
    except ChatDbError:
        raise SuggestError("the WhatsApp database could not be read") from None
    chats = {event.identity for event in events}
    chat_lids = {identity for identity in chats if identity.endswith(LID_SUFFIX)}
    joined = (
        lid_map.read_lid_map(source.path().parent / lid_map.SESSION_FILE, chat_lids)
        if chat_lids
        else lid_map.LidMap({})
    )
    links = _links_of(chats, chat_lids, joined, senders)
    note = _note_of(
        len(chat_lids), len(chat_lids) - len(links.hidden), joined.problem, len(other_chats)
    )
    return SourceRead(CHANNEL, events, time.monotonic() - started, known, links=links, note=note)


def _links_of(
    chats: set[str],
    chat_lids: set[str],
    joined: lid_map.LidMap,
    senders: Mapping[str, set[str]],
) -> Links:
    """What the chats say of each other: the LIDs the map joined, those it did not (hidden) and
    those it gives two numbers (conflicting, for the merge with other stores), and the other IDs
    each chat records, which are that chat's number unless they spell one or are a chat of
    their own."""
    claims = list(joined.numbers.items())
    for chat, others in senders.items():
        number = joined.numbers.get(chat) or spelled_number(chat)
        if number is not None:
            claims += [(o, number) for o in others - chats if spelled_number(o) is None]
    numbers, conflicting = settled(claims)
    return Links(
        numbers,
        {chat: frozenset(others) for chat, others in senders.items()},
        {lid: HIDDEN_LID for lid in chat_lids if lid not in numbers},
        conflicting=conflicting | joined.conflicting,
    )


def _note_of(lids: int, joined: int, problem: str | None, other_chats: int) -> str | None:
    """What the source line says about the chats that are no number: counts and fixed text."""
    parts = []
    if lids and problem is not None:
        parts.append(
            f"LID map unavailable ({problem}): {_chats(lids, 'LID ')} not joined to a number"
        )
    elif lids:
        parts.append(f"LID map joined {joined} of {lids} LID chats to a number")
    if other_chats:
        parts.append(f"{_chats(other_chats)} under another kind of ID skipped")
    return "; ".join(parts) or None


def _chats(count: int, kind: str = "") -> str:
    return f"{count} {kind}chat" if count == 1 else f"{count} {kind}chats"


def _time_of(stamp: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(stamp, UTC)
    except (ValueError, OverflowError, OSError):
        return None
