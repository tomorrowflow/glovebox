"""WhatsApp events from wacli's `wacli.db`, opened read-only as `whatsappdb` opens it.

Only the chat's JID, the direction, the time and the sender's JID are selected from `messages`: no
text, caption, name or file column is named. A 1:1 chat is one whose JID ends in `@s.whatsapp.net`
(a number) or `@lid` (an ID that hides the number), and its JID is the other party of every message
in it. Group (`@g.us`), broadcast, newsletter and status chats give no event, and neither does a
chat under any other ID: it is skipped and counted. The sender IDs of the received messages of a
chat are the other IDs the store records for it. A LID chat is joined to its number by the LID map
of `session.db` (`lid_map`), where that is available.

The names a contact holds are read from the four columns of `contacts` in `NAME_KINDS` (GLB-2.04,
`docs/whatsapp.md`), for the chats of the window only; `system_name`, whose author is not
established, and the names `messages` renders are never named. Without `reveal` (no terminal) the
query asks for a flag in each column's place and the name itself is never selected.
"""

import time
from collections import defaultdict
from collections.abc import Iterable, Mapping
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
)
from glovebox.suggest.names import NAMES_NOT_AVAILABLE, Author, Held, Kind, asked_for, held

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
# The columns of `contacts` that hold a name, by what the plan says of them. The two of the
# operator's own are what the phone's address book synced to the linked device; the two of the
# contact's are what a contact or a business set for itself.
CONTACT_NAME = Kind("WhatsApp contact name", Author.OPERATOR)
NAME_KINDS: dict[str, Kind] = {
    "full_name": CONTACT_NAME,
    "first_name": CONTACT_NAME,
    "push_name": Kind("WhatsApp push name", Author.CONTACT),
    "business_name": Kind("WhatsApp business name", Author.CONTACT),
}
JIDS_PER_QUERY = 400


def read_events(
    source: SourceConfig, since: datetime, *, reveal: bool = False, with_names: bool = True
) -> SourceRead:
    """The events of the store. With `with_names` False no name column of `contacts` is named in
    any statement at all, not even as the flag that a run with no terminal asks for: the Contacts
    sync reads this way (GLB-4.04), and reads a contact-chosen name only for a candidate it is
    about to make a card for (`contact_chosen_names`)."""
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
    names = _contact_names(source, chats, joined.numbers, reveal) if with_names else {}
    note = _note_of(
        len(chat_lids),
        len(chat_lids) - len(links.hidden),
        joined.problem,
        len(other_chats),
        names is None,
    )
    return SourceRead(
        CHANNEL,
        events,
        time.monotonic() - started,
        known,
        links=links,
        note=note,
        names=names or {},
    )


# The two columns whose author is the contact: what a contact or a business set for itself.
CHOSEN_COLUMNS = tuple(
    column for column, kind in NAME_KINDS.items() if kind.author is Author.CONTACT
)


def contact_chosen_names(
    source: SourceConfig, jids: Iterable[str]
) -> dict[str, tuple[object, object]]:
    """The names the contacts of `jids` chose for themselves, `push_name` and `business_name` and
    no other column, by canonical identity (GLB-4.04): the raw values, for `hint.hint_of` and
    nothing else. A store whose `contacts` is not the pinned table gives none. The caller asks
    only for the one candidate a card is being made for."""
    wanted = sorted({jid.lower() for jid in jids})
    found: dict[str, tuple[object, object]] = {}
    try:
        with open_read_only(source.path()) as database:
            for start in range(0, len(wanted), JIDS_PER_QUERY):
                part = wanted[start : start + JIDS_PER_QUERY]
                cursor = database.execute(
                    f"select jid, {', '.join(CHOSEN_COLUMNS)} from contacts "
                    f"where lower(jid) in ({', '.join('?' * len(part))})",
                    part,
                )
                for jid, push, business in cursor:
                    if isinstance(jid, str) and (identity := sender_identity(jid)) is not None:
                        found[identity] = (push, business)
    except (ChatDbBlocked, ChatDbError):
        return {}
    return found


def _contact_names(
    source: SourceConfig, chats: set[str], numbers: Mapping[str, str], reveal: bool
) -> dict[str, tuple[Held, ...]] | None:
    """The names held for each chat of the window, or None where the store's `contacts` is not the
    table of the pinned DDL (the events do not depend on it). A chat that the LID map joined to a
    number also takes the names held for that number's ID. Without `reveal` each column is asked
    for as a flag: whether it holds a name, never the name."""
    keys = {chat: [chat] for chat in chats}
    for chat, number in numbers.items():
        if chat in keys:
            keys[chat].append(f"{number.removeprefix('+')}{DIRECT_SUFFIX}")
    wanted = sorted({key for ids in keys.values() for key in ids})
    columns = list(NAME_KINDS)
    asked = [asked_for(one, reveal=reveal) for one in columns]
    rows: dict[str, tuple[object, ...]] = {}
    try:
        with open_read_only(source.path()) as database:
            for start in range(0, len(wanted), JIDS_PER_QUERY):
                part = wanted[start : start + JIDS_PER_QUERY]
                cursor = database.execute(
                    f"select jid, {', '.join(asked)} from contacts "
                    f"where lower(jid) in ({', '.join('?' * len(part))})",
                    part,
                )
                for jid, *values in cursor:
                    if isinstance(jid, str) and (identity := sender_identity(jid)) is not None:
                        rows[identity] = tuple(values)
    except (ChatDbBlocked, ChatDbError):
        return None
    return {
        chat: found
        for chat, ids in keys.items()
        if (found := tuple(_held_in(ids, rows, columns, reveal)))
    }


def _held_in(
    ids: Iterable[str], rows: Mapping[str, tuple[object, ...]], columns: list[str], reveal: bool
) -> Iterable[Held]:
    """The names of the contact rows of `ids`, one for each column that holds one."""
    for identity in ids:
        for column, value in zip(columns, rows.get(identity, ()), strict=False):
            if (name := held(NAME_KINDS[column], value, reveal=reveal)) is not None:
                yield name


def _links_of(
    chats: set[str],
    chat_lids: set[str],
    joined: lid_map.LidMap,
    senders: Mapping[str, set[str]],
) -> Links:
    """What the chats say of each other: the LIDs the map joined, those it did not (hidden) and
    those it gives two numbers (conflicting, for the merge with other stores), and the other IDs
    each chat records. Those take their chat's number in `merged`, once it is settled."""
    return Links(
        numbers=joined.numbers,
        same_chat={chat: frozenset(others) for chat, others in senders.items()},
        chats=frozenset(chats),
        hidden={lid: HIDDEN_LID for lid in chat_lids if lid not in joined.numbers},
        conflicting=joined.conflicting,
    )


def _note_of(
    lids: int, joined: int, problem: str | None, other_chats: int, no_names: bool
) -> str | None:
    """What the source line says about the chats that are no number, and about the names it could
    not read: counts and fixed text."""
    parts = []
    if lids and problem is not None:
        parts.append(
            f"LID map unavailable ({problem}): {_chats(lids, 'LID ')} not joined to a number"
        )
    elif lids:
        parts.append(f"LID map joined {joined} of {lids} LID chats to a number")
    if other_chats:
        parts.append(f"{_chats(other_chats)} under another kind of ID skipped")
    if no_names:
        parts.append(NAMES_NOT_AVAILABLE)
    return "; ".join(parts) or None


def _chats(count: int, kind: str = "") -> str:
    return f"{count} {kind}chat" if count == 1 else f"{count} {kind}chats"


def _time_of(stamp: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(stamp, UTC)
    except (ValueError, OverflowError, OSError):
        return None
