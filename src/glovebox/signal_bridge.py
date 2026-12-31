"""The Signal bridge: a separate process on the gate's host that the gate reads over HTTP.

Signal gives a linked device messages once, as they arrive, and no history. The bridge runs
the maintained `signal-cli` (JSON-RPC mode, linked to the operator's account), keeps the
received messages, and the text of those the operator wrote on their other devices, for the
30-day window in a local history and serves them to the gate as the messenger document of
`glovebox.sources.parse_conversations`. It holds the raw text and a
session that could send (ADR 0004, 0005): agents never reach it, the gate asks it with GET only
(of the document, and of a notice that a message arrived, so that it reads when there is
something to read),
and the bridge itself writes exactly one kind of request to `signal-cli`, the read-only
`listDevices` query that proves the session is still linked (`PROBE_METHOD`); it sends no
message, reaction, receipt or deletion and changes nothing on Signal's side.

    python -m glovebox.signal_bridge link --device-name Glovebox   # operator, once: pairing
    python -m glovebox.signal_bridge serve --account +49... --token-file FILE
    python -m glovebox.signal_bridge stats   # operator: counts and times of the history, no text

Everything signal-cli reports is read through `parse_envelope`, which takes the sender, the
group, the text and whether there are attachments, and nothing else: names, quotes, previews,
reactions, filenames and media types are never read. A message's time is when the bridge
received it, not the sender's own timestamp.
"""

import argparse
import hmac
import json
import os
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Final, Literal
from urllib.parse import parse_qs, urlsplit

from glovebox.credentials import CredentialsError, read_credentials
from glovebox.sources import (
    FROM_ME,
    MAX_DOCUMENT_BYTES,
    MAX_NOTICE_WAIT_SECONDS,
    MAX_TEXT_CHARS,
    NOTICE_PATH,
    OUTGOING_GAPS,
    OUTGOING_INCLUDED,
    is_loopback,
)

WINDOW: Final = timedelta(days=30)
# What the received messages of one answer may weigh: the gate refuses a document over
# `MAX_DOCUMENT_BYTES`, wrappers and all. Messages beyond it are sent as `MISSING_MESSAGE`
# (at most `MAX_MISSING_SHOWN` of them), which the gate counts as missing (`incomplete`). The
# operator's own messages never displace a received one: they get what the received messages
# leave of the whole document.
DOCUMENT_BUDGET: Final = 3 * 1024 * 1024
DEFAULT_PORT: Final = 9205
RESTART_DELAY_SECONDS: Final = 5.0
TICK_SECONDS: Final = 0.1
# A quiet account looks the same as a revoked session from the outside, so the bridge asks
# signal-cli, which asks Signal's server, for the account's linked devices: a read that changes
# nothing on Signal's side and fails for a device that is no longer linked. The account is
# served only while a probe has succeeded within PROBE_VALID_INTERVALS intervals.
PROBE_METHOD: Final = "listDevices"
PROBE_INTERVAL: Final = timedelta(minutes=5)
PROBE_VALID_INTERVALS: Final = 3
# How often expired messages are dropped from the history, whatever else is happening, and the
# bridge notes that it is listening.
PRUNE_INTERVAL_SECONDS: Final = 60.0
# The bridge is taken to have been listening between two notes of it no further apart than this.
HEARTBEAT_GRACE: Final = timedelta(minutes=3)
# After a gap, how long messages that queued meanwhile are still arriving (they come in dated
# when the bridge is back), so that the gap is taken to run on this long.
CATCH_UP: Final = timedelta(minutes=10)
# The most gaps the document names; a bridge that flaps more often than that says that
# everything before the newest ones is one gap.
MAX_GAPS: Final = 50
# A message the bridge could not serve, as the document says it: the gate counts it as missing
# (`incomplete`). It names a sender because the gate takes a message that names none for one of
# the operator's and puts the whole window in doubt, however long ago it was lost; which of the
# operator's messages may be missing is what `outgoing_gaps` says, to the minute.
MISSING_MESSAGE: Final = {"from": "missing"}
# The most of them the document names, whatever number were lost: the gate counts what it is
# told of, and the number kept is only bounded by 30 days of notifications, so naming them all
# could outgrow the gate's limit by itself. What they weigh (about 21 KB) comes out of the room
# the document has beyond the received messages' budget, and no received message is dropped
# for them, and fewer are named when the answer has less room than that (`placeholders_that_fit`).
# The account is `incomplete` however many (one is named, in the compact form if that is what
# it takes), and the gap to the newest loss is named whole, so a count above what is named is
# the only thing the document does not say.
MAX_MISSING_SHOWN: Final = 1000
# How the document is written, and written when that leaves it over the gate's limit: `json`'s
# own separators, and without white space.
READABLE_SEPARATORS: Final = (", ", ": ")
COMPACT_SEPARATORS: Final = (",", ":")
# What `stats` says of the notifications signal-cli sent, by kind (`heard_kind`): whether the
# phone's own sent messages reach this device at all is told by `sent` and `sent_dropped` against
# `sync_other` and `other`, which show that it hears anything.
HEARD: Final = {
    "received": "messages, edits and deletions from others",
    "sent": "the operator's messages kept",
    "sent_dropped": "the operator's messages not kept",
    "sent_unstored": "the operator's messages heard but not stored",
    "sync_other": "other syncs from the operator's devices",
    "other": "anything else",
    "uncounted": "notifications that could not be counted",
}
# What the counts say about whether the operator's messages reach the bridge is not to be relied
# on while any of these is above 0: a message that arrived and could not be stored, or a
# notification that could not be counted.
INCOMPLETE_COUNTS: Final = ("sent_unstored", "uncounted")
SECONDS_PER_DAY: Final = 24 * 60 * 60
# What signal-cli says, in lower case, when the account is no longer a linked device.
SESSION_LOST_MARKERS: Final = (
    "not registered",
    "authorization failed",
    "authorizationfailed",
    "unregistered",
)

Clock = Callable[[], datetime]


def says_session_lost(text: str) -> bool:
    """Whether something signal-cli said means the account is no longer a linked device."""
    lowered = text.lower()
    return any(marker in lowered for marker in SESSION_LOST_MARKERS)


@dataclass(frozen=True)
class Event:
    """One thing a received envelope means for the history."""

    # `sent`: a message the operator wrote on another device, kept as where, when and what.
    # `unreadable`: something that claims to be a message of the operator and cannot be placed.
    action: Literal["add", "edit", "delete", "sent", "unreadable"]
    key: str  # the sender and the sender's timestamp of the message the event is about
    conversation: str = ""
    sender: str = ""
    text: str = ""
    has_media: bool = False
    expires_in: timedelta | None = None
    sent_at: int | None = None  # `sent` only: when the operator's device wrote it, in ms


def _text(value: object) -> str:
    return value[:MAX_TEXT_CHARS] if isinstance(value, str) else ""


def _timestamp(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _group(message: Mapping[str, object]) -> str | None:
    """The conversation of a message written in a group, else None."""
    group = message.get("groupInfo")
    group_id = group.get("groupId") if isinstance(group, Mapping) else None
    return f"group:{group_id}" if isinstance(group_id, str) and group_id else None


def _sent_event(sync: Mapping[str, object]) -> Event | None:
    """A message the operator wrote on another device, as told to this one: the conversation,
    the timestamp and the text, which is kept 30 days at most and only for the classifier to
    read for a promise; never the quote, the previews or anything else. The same rule as for a
    received message decides whether it is one: it carries text, an attachment or a sticker, and
    is no reaction or deletion."""
    message = sync.get("sentMessage")
    if not isinstance(message, Mapping) or "reaction" in message:
        return None
    sent = _timestamp(message.get("timestamp"))
    attachments = message.get("attachments")
    has_content = (
        bool(message.get("message"))
        or "sticker" in message
        or (isinstance(attachments, list) and len(attachments) > 0)
    )
    person = message.get("destinationNumber") or message.get("destinationUuid")
    conversation = _group(message) or (
        f"dm:{person}" if isinstance(person, str) and person else None
    )
    if not has_content:
        return None
    if sent is None or conversation is None:
        return Event("unreadable", "")
    expires = message.get("expiresInSeconds")
    return Event(
        "sent",
        f"{conversation}|{sent}",
        conversation=conversation,
        text=_text(message.get("message")),
        expires_in=timedelta(seconds=min(expires, WINDOW // timedelta(seconds=1)))
        if isinstance(expires, int) and expires > 0
        else None,
        sent_at=sent,
    )


def _envelope(params: object) -> Mapping[str, object] | None:
    if not isinstance(params, Mapping):
        return None
    result = params.get("result", params)
    envelope = result.get("envelope") if isinstance(result, Mapping) else None
    return envelope if isinstance(envelope, Mapping) else None


def heard_kind(params: object, event: Event | None, stored: bool) -> str | None:
    """What kind of thing a `receive` notification was, for the counts `stats` prints and for
    nothing else (a key of `HEARD`), or None if it holds no envelope. `event` is what
    `parse_envelope` made of it (None where it made nothing, or raised), and `stored` whether
    the notification was taken: a message of the operator that was not still arrived, and is
    counted as that."""
    envelope = _envelope(params)
    if envelope is None:
        return None
    if event is not None:
        if event.action == "sent":
            return "sent" if stored else "sent_unstored"
        return "sent_dropped" if event.action == "unreadable" else "received"
    sync = envelope.get("syncMessage")
    if isinstance(sync, Mapping):
        if "sentMessage" not in sync:
            return "sync_other"
        return "sent_dropped" if stored else "sent_unstored"
    return "other"


def parse_envelope(params: object) -> Event | None:
    """The event a `receive` notification stands for, or None for everything that is not a
    message from someone else or one the operator wrote on another device: receipts, typing,
    reactions, calls, stories and anything that cannot be understood."""
    envelope = _envelope(params)
    if envelope is None:
        return None
    sender = envelope.get("sourceNumber") or envelope.get("sourceUuid")
    if not isinstance(sender, str) or not sender:
        return None
    sync = envelope.get("syncMessage")
    if isinstance(sync, Mapping):
        return _sent_event(sync)
    edit = envelope.get("editMessage")
    if isinstance(edit, Mapping):
        message = edit.get("dataMessage")
        target = _timestamp(edit.get("targetSentTimestamp"))
        if isinstance(message, Mapping) and target is not None:
            return Event("edit", f"{sender}|{target}", text=_text(message.get("message")))
        return None
    message = envelope.get("dataMessage")
    if not isinstance(message, Mapping):
        return None
    removed = message.get("remoteDelete")
    if isinstance(removed, Mapping):
        target = _timestamp(removed.get("timestamp"))
        return Event("delete", f"{sender}|{target}") if target is not None else None
    sent = _timestamp(message.get("timestamp")) or _timestamp(envelope.get("timestamp"))
    if sent is None or "reaction" in message:
        return None
    attachments = message.get("attachments")
    has_media = (isinstance(attachments, list) and len(attachments) > 0) or "sticker" in message
    text = _text(message.get("message"))
    if not text and not has_media:
        return None
    expires = message.get("expiresInSeconds")
    return Event(
        "add",
        f"{sender}|{sent}",
        conversation=_group(message) or f"dm:{sender}",
        sender=sender,
        text=text,
        has_media=has_media,
        expires_in=timedelta(seconds=min(expires, WINDOW // timedelta(seconds=1)))
        if isinstance(expires, int) and expires > 0
        else None,
    )


class History:
    """The bridge's local history: the received messages of the last 30 days, with their text.

    One SQLite file in the bridge's data directory, closed to everyone but the bridge's user.
    A message leaves it when it is 30 days old, when it expires (a disappearing message), or
    when its sender deletes it; deleted text is overwritten (`secure_delete`).
    """

    def __init__(self, path: Path) -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        os.chmod(path, 0o600)
        self._db.execute("pragma secure_delete = on")
        self._db.execute(
            "create table if not exists messages (key text primary key, conversation text not null,"
            " sender text not null, received integer not null, expires integer not null,"
            " has_media integer not null, text text not null)"
        )
        # The operator's own messages from other devices: where and when they were written, and
        # the text, so that the gate's classifier can read it for a promise. No sender. Kept as
        # long as the received ones and not a day more: the text leaves with the row.
        self._db.execute(
            "create table if not exists sent (key text primary key, conversation text not null,"
            " sent integer not null, expires integer not null, text text not null default '')"
        )
        columns = {row[1] for row in self._db.execute("pragma table_info(sent)")}
        # A table from before messages were dated by when they were written.
        if "received" in columns:
            self._db.execute("alter table sent rename column received to sent")
        # A table from before the text of the operator's messages was kept.
        if "text" not in columns:
            self._db.execute("alter table sent add column text text not null default ''")
        # The spans in which the bridge was listening (epoch seconds), so that what it could not
        # have heard is known: a gap is where nothing can be said of what the operator wrote.
        self._db.execute(
            "create table if not exists coverage (start integer primary key, end integer not null)"
        )
        # When a message the bridge could not keep was lost, so that a restart does not forget it.
        self._db.execute("create table if not exists missed (at integer not null)")
        # How many notifications of each kind arrived on each day (UTC) and when the last did:
        # counts only, so that it can be told whether the operator's own messages reach this
        # device at all.
        self._db.execute(
            "create table if not exists heard (day integer not null, kind text not null,"
            " count integer not null, last integer not null, primary key (day, kind)) without rowid"
        )

    def apply(self, event: Event, now: datetime) -> None:
        moment = int(now.timestamp())
        with self._lock:
            if event.action == "sent":
                # Dated by when the operator wrote it, which a message that arrives late (a
                # phone that was offline) has long passed, but never by a time ahead of this
                # clock: the timestamp comes from another device.
                written = min(moment, (event.sent_at or 0) // 1000)
                expires = datetime.fromtimestamp(written, UTC) + min(
                    event.expires_in or WINDOW, WINDOW
                )
                self._db.execute(
                    "insert or ignore into sent values (?, ?, ?, ?, ?)",
                    (event.key, event.conversation, written, int(expires.timestamp()), event.text),
                )
            elif event.action == "add":
                expires = now + min(event.expires_in or WINDOW, WINDOW)
                self._db.execute(
                    "insert or ignore into messages values (?, ?, ?, ?, ?, ?, ?)",
                    (
                        event.key,
                        event.conversation,
                        event.sender,
                        moment,
                        int(expires.timestamp()),
                        int(event.has_media),
                        event.text,
                    ),
                )
            elif event.action == "edit":
                self._db.execute(
                    "update messages set text = ? where key = ?", (event.text, event.key)
                )
            else:
                self._db.execute("delete from messages where key = ?", (event.key,))
            self._prune(moment)

    def prune(self, now: datetime) -> None:
        """Drop what is 30 days old or expired, so that no text outlives its time on disk
        whether or not anything arrives or is read."""
        with self._lock:
            self._prune(int(now.timestamp()))

    def recent(self, now: datetime) -> list[tuple[str, str, str, int, bool, str]]:
        """The messages inside the window, newest first: key, conversation, sender, received
        (epoch seconds), whether there are attachments, text."""
        with self._lock:
            self._prune(int(now.timestamp()))
            rows = self._db.execute(
                "select key, conversation, sender, received, has_media, text from messages"
                " order by received desc, key"
            ).fetchall()
        return [(k, c, s, r, bool(m), t) for k, c, s, r, m, t in rows]

    def recent_sent(self, now: datetime) -> list[tuple[str, str, int, str]]:
        """The operator's messages inside the window, newest first: key, conversation, when they
        wrote it (epoch seconds), text (empty for a message with none). Nothing else is kept of
        them."""
        with self._lock:
            self._prune(int(now.timestamp()))
            rows = self._db.execute(
                "select key, conversation, sent, text from sent order by sent desc, key"
            ).fetchall()
        return [(k, c, s, t) for k, c, s, t in rows]

    def note_miss(self, now: datetime) -> None:
        """Note that a message was lost at `now`."""
        with self._lock:
            self._db.execute("insert into missed values (?)", (int(now.timestamp()),))

    def note_heard(self, kind: str, now: datetime, count: int = 1) -> None:
        """Count `count` notifications of `kind` (a key of `HEARD`) received at `now`."""
        moment = int(now.timestamp())
        with self._lock:
            self._db.execute(
                "insert into heard values (?, ?, ?, ?) on conflict (day, kind)"
                " do update set count = count + excluded.count, last = excluded.last",
                (moment // SECONDS_PER_DAY, kind, count, moment),
            )

    def misses(self, now: datetime) -> list[datetime]:
        """When messages were lost that would still be inside the window."""
        with self._lock:
            self._prune(int(now.timestamp()))
            rows = self._db.execute("select at from missed").fetchall()
        return [datetime.fromtimestamp(at, UTC) for (at,) in rows]

    def cover(self, start: datetime, end: datetime) -> None:
        """Note that the bridge was listening from `start` to `end`, joining any span it touches."""
        first, last = int(start.timestamp()), int(end.timestamp())
        with self._lock:
            first, last = self._db.execute(
                "select min(coalesce(min(start), ?), ?), max(coalesce(max(end), ?), ?)"
                " from coverage where start <= ? and end >= ?",
                (first, first, last, last, last, first),
            ).fetchone()
            self._db.execute("delete from coverage where start <= ? and end >= ?", (last, first))
            self._db.execute("insert into coverage values (?, ?)", (first, last))

    def gaps(self, now: datetime) -> list[tuple[datetime, datetime]]:
        """The spans of the window in which the bridge was not listening, oldest first, each run
        on by CATCH_UP (messages that queued while it was away come in dated when it is back, so
        what was written around then cannot be told from what was not). At most MAX_GAPS: the
        older ones are one gap from the start of the window."""
        moment = int(now.timestamp())
        with self._lock:
            self._prune(moment)
            spans = self._db.execute("select start, end from coverage order by start").fetchall()
        return gaps_between(spans, moment)

    def _prune(self, moment: int) -> None:
        cutoff = moment - int(WINDOW.total_seconds())
        self._db.execute(
            "delete from messages where expires <= ? or received < ?", (moment, cutoff)
        )
        self._db.execute("delete from sent where expires <= ? or sent < ?", (moment, cutoff))
        self._db.execute("delete from coverage where end < ?", (cutoff,))
        self._db.execute("delete from missed where at < ?", (cutoff,))
        self._db.execute("delete from heard where day < ?", (cutoff // SECONDS_PER_DAY,))


def gaps_between(spans: Sequence[tuple[int, int]], moment: int) -> list[tuple[datetime, datetime]]:
    """The gaps of the window ending at `moment` (epoch seconds) that the covered `spans`, oldest
    first, leave: what `History.gaps` says."""
    now = datetime.fromtimestamp(moment, UTC)  # coverage is noted in whole seconds
    start = now - WINDOW
    gaps: list[tuple[datetime, datetime]] = []
    cursor = start
    for first, last in spans:
        begins = datetime.fromtimestamp(first, UTC)
        if begins > cursor:
            gaps.append((cursor, min(begins + CATCH_UP, now)))
        cursor = max(cursor, datetime.fromtimestamp(last, UTC))
    if cursor < now:
        gaps.append((cursor, now))
    if len(gaps) > MAX_GAPS:
        gaps = [(start, gaps[-MAX_GAPS][1]), *gaps[-MAX_GAPS + 1 :]]
    return gaps


def history_summary(path: Path, now: datetime) -> list[str]:
    """What `history.db` holds, as counts and times to the minute and nothing else: no key, text,
    conversation or sender. It is opened read-only, so the bridge may be running. Leads for the
    operator on why items read `answered: unknown`, not a diagnosis: a gap or a loss explains an
    item only if it ends after the item's time, which is to be compared with the items' own."""
    moment = int(now.timestamp())
    cutoff = moment - int(WINDOW.total_seconds())

    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)

    def window_of(table: str, column: str) -> str:
        count, first, last = db.execute(
            f"select count(*), min({column}), max({column}) from {table} where {column} >= ?",
            (cutoff,),
        ).fetchone()
        return f"{count}" + (f", from {_minute(first)} to {_minute(last)}" if count else "")

    with closing(db):
        # Only the part of a span inside the window is listening time of the window.
        spans = db.execute(
            "select max(start, ?), min(end, ?) from coverage where end >= ? and start <= ?"
            " order by start",
            (cutoff, moment, cutoff, moment),
        ).fetchall()
        (newest_loss,) = db.execute(
            "select max(at) from missed where at >= ?", (cutoff,)
        ).fetchone()
        lines = [
            f"received messages kept: {window_of('messages', 'received')}",
            f"sent messages kept: {window_of('sent', 'sent')}",
            f"lost messages: {window_of('missed', 'at')}",
        ]
        has_counts = db.execute("select 1 from sqlite_master where name = 'heard'").fetchone()
        heard = dict.fromkeys(HEARD, (0, 0))
        if has_counts:
            heard.update(
                (kind, (count, last))
                for kind, count, last in db.execute(
                    "select kind, sum(count), max(last) from heard where day >= ? group by kind",
                    (cutoff // SECONDS_PER_DAY,),
                )
                if kind in HEARD
            )
    listening = sum(end - start for start, end in spans) // 60
    lines.append(
        f"coverage spans: {len(spans)}, listening {listening} minutes"
        f" of the window's {WINDOW // timedelta(minutes=1)}"
    )
    if has_counts:
        lines.extend(
            f"heard, {HEARD[kind]}: {count}" + (f", newest {_minute(last)}" if count else "")
            for kind, (count, last) in heard.items()
        )
        incomplete = [heard[kind] for kind in INCOMPLETE_COUNTS if heard[kind][0]]
        if incomplete:
            newest = max(last for _, last in incomplete)
            lines.append(
                f"heard: incomplete up to {_minute(newest)}, a message of the operator's arrived"
                " and was not stored or a notification was not counted, so the counts before"
                " then do not show whether the operator's messages reach the bridge"
            )
    else:
        lines.append("heard: not counted before the bridge was last restarted")
    gaps = gaps_between(spans, moment)
    # The document names one more, from the start of the window to the newest loss, if there is one.
    lines.append(f"gaps the document names: {len(gaps) + (newest_loss is not None)}")
    lines.extend(f"  gap from {_spell(start)} to {_spell(end)}" for start, end in gaps[-5:])
    if newest_loss is not None:
        lines.append(
            f"  gap from the start of the window to {_minute(newest_loss)} (the newest loss)"
        )
    return lines


def _spell(moment: datetime) -> str:
    """A time as the document spells it: UTC, to the minute."""
    return (
        moment.astimezone(UTC).replace(second=0, microsecond=0).isoformat().replace("+00:00", "Z")
    )


def _minute(epoch_seconds: int) -> str:
    return _spell(datetime.fromtimestamp(epoch_seconds, UTC))


Entry = tuple[int, str, dict[str, object]]  # received (epoch seconds), conversation, message


def _fit(entries: Sequence[Entry], budget: int) -> tuple[list[Entry], list[Entry]]:
    """Of `entries`, which must be newest first, those that fit in `budget` bytes of JSON, and the
    rest: once one does not fit, no older one is kept either, so that what is dropped is a span
    ending in the past."""
    spent = 0
    kept: list[Entry] = []
    for index, entry in enumerate(entries):
        spent += len(json.dumps(entry[2]))
        if spent > budget:
            return kept, list(entries[index:])
        kept.append(entry)
    return kept, []


class Bridge:
    """The history, the session state, and the document the gate reads."""

    def __init__(
        self,
        account: str,
        config_dir: Path,
        history: History,
        clock: Clock,
        probe_interval: timedelta = PROBE_INTERVAL,
    ) -> None:
        self.account = account
        self.probe_interval = probe_interval
        self._config_dir = config_dir
        self._history = history
        self._clock = clock
        self.running = False  # signal-cli is up
        self.lost = False  # signal-cli said, or the probe showed, that the session is gone
        self._probe_id: str | None = None  # the probe whose answer is awaited
        # Guards the probe and the session state (stderr and stdout are read by different threads).
        self._session_lock = threading.Lock()
        self._probes = 0
        self._verified_at: float | None = None  # monotonic time of the last good probe
        # When a message could not be kept; what the history holds of it survives a restart.
        self._missed: list[datetime] = history.misses(clock())
        self._missed_lock = threading.Lock()
        self._beat: datetime | None = None  # when the bridge last noted that it was listening
        self._beat_lock = threading.Lock()
        self._uncounted = 0  # notifications the history could not count, owed to its next count
        # How many notifications of a message there have been since this process began, for the
        # gate to be told of the next one (`arrivals`).
        self._arrivals = 0
        self._arrived = threading.Condition()

    def arrivals(self, after: int | None, wait: float) -> int:
        """The count of message notifications `signal-cli` has delivered since the bridge began,
        answered at once if `after` is None, or once it differs from `after` or `wait` seconds
        (at most `MAX_NOTICE_WAIT_SECONDS`) have passed. A count that is lower than `after` is a
        bridge that restarted, which the gate takes as news. The count says nothing of what
        arrived: the gate reads the document for that."""
        with self._arrived:
            if after is not None:
                limit = max(0.0, min(wait, float(MAX_NOTICE_WAIT_SECONDS)))
                self._arrived.wait_for(lambda: self._arrivals != after, limit)
            return self._arrivals

    def _announce(self) -> None:
        with self._arrived:
            self._arrivals += 1
            self._arrived.notify_all()

    def prune(self) -> None:
        self._history.prune(self._clock())

    def heartbeat(self) -> datetime:
        """Note that the bridge is listening now, if it is: signal-cli is up and a probe has
        shown the session to be linked. Only what lies between such notes is covered, which is
        what lets the document say where the operator's messages may be missing. Returns the
        moment it was noted at."""
        with self._beat_lock:
            now = self._clock()
            if self.lost or not self.running or not self.verified():
                self._beat = None
                return now
            beat = self._beat
            start = (
                beat if beat is not None and timedelta(0) <= now - beat <= HEARTBEAT_GRACE else now
            )
            self._history.cover(start, now)
            self._beat = now
            return now

    def new_probe(self) -> str:
        """The JSON-RPC request line for the next probe, the only thing ever written to
        signal-cli."""
        with self._session_lock:
            self._probes += 1
            self._probe_id = f"probe-{self._probes}"
            request = {"jsonrpc": "2.0", "method": PROBE_METHOD, "id": self._probe_id}
        return json.dumps(request) + "\n"

    def session_lost(self) -> None:
        """signal-cli said the session is gone. A probe sent before it said so describes the
        session as it was, so its answer is dropped and cannot lift the loss; only a probe sent
        from now on can."""
        with self._session_lock:
            self.lost = True
            self._probe_id = None

    def verified(self) -> bool:
        """Whether a probe has succeeded recently enough to say the session is linked."""
        at = self._verified_at
        valid_for = PROBE_VALID_INTERVALS * self.probe_interval.total_seconds()
        return at is not None and time.monotonic() - at < valid_for

    def restart(self) -> None:
        """A new signal-cli run: nothing it said before counts until its own probe answers."""
        with self._session_lock:
            self._probe_id = None
            self._verified_at = None

    def ingest(self, line: str) -> None:
        """One line of signal-cli's output: a message notification or the answer to the
        probe. Anything else is dropped."""
        try:
            notification = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or nested past what Python can read
            return
        if not isinstance(notification, Mapping):
            return
        with self._session_lock:
            if self._probe_id is not None and notification.get("id") == self._probe_id:
                self._probe_answered(notification)
                return
        if notification.get("method") == "receive":
            params = notification.get("params")
            event: Event | None = None
            stored = True
            try:
                event = parse_envelope(params)
                if event is not None and event.action == "unreadable":
                    # A message of the operator's that cannot be placed is as good as lost.
                    print("signal bridge: dropped a message it could not place", file=sys.stderr)
                    self._missed_messages(add=True)
                elif event is not None:
                    self._history.apply(event, self._clock())
            except Exception as error:
                # The reader must outlive any one notification (a locked or full history, a
                # shape nobody foresaw): that message is lost, and the document says so. Only
                # the error's type is logged, never its text or the message's.
                print(
                    f"signal bridge: dropped a notification ({type(error).__name__})",
                    file=sys.stderr,
                )
                stored = False
                self._missed_messages(add=True)
            self._count_heard(params, event, stored)
            if event is not None or not stored:
                # A message, or one the history could not keep (which the document says as a
                # gap): the gate is to read again. A receipt or a typing notice is neither.
                self._announce()

    def _count_heard(self, params: object, event: Event | None, stored: bool) -> None:
        """Count a notification by kind, whether or not the history took it. A count that cannot
        be kept costs nothing else: it is made up by the next one that can, as a count of
        notifications that could not be counted, which `stats` reads as an incomplete check."""
        kind = heard_kind(params, event, stored)
        if kind is None:
            return
        now = self._clock()
        try:
            self._history.note_heard(kind, now)
        except sqlite3.Error:
            # Said on stderr as well, for a count that is never made up (the bridge stops, or
            # nothing more can be written): the history then holds no trace of it.
            print("signal bridge: could not count a notification", file=sys.stderr)
            self._uncounted += 1
            return
        if self._uncounted:
            try:
                self._history.note_heard("uncounted", now, self._uncounted)
                self._uncounted = 0
            except sqlite3.Error:
                pass  # tried again with the next count

    def _missed_messages(self, add: bool = False) -> int:
        """How many messages could not be kept and would still be inside the window, after
        noting one more if `add`."""
        now = self._clock()
        with self._missed_lock:
            self._missed = [at for at in self._missed if now - at < WINDOW]
            if add:
                self._missed.append(now)
                try:
                    self._history.note_miss(now)
                except sqlite3.Error:
                    pass  # the history that could not keep the message may not keep this either
            return len(self._missed)

    def _last_miss(self) -> datetime | None:
        """When the newest message was dropped that would still be inside the window."""
        with self._missed_lock:
            return max(self._missed, default=None)

    def _probe_answered(self, answer: Mapping[str, object]) -> None:
        """Take the answer to the awaited probe; the caller holds `_session_lock`."""
        self._probe_id = None
        error = answer.get("error")
        if error is None and isinstance(answer.get("result"), list):
            self._verified_at = time.monotonic()
            self.lost = False
            return
        # Any other answer is a failed probe: the success before it no longer counts, so the
        # account is not served until a new probe succeeds.
        self._verified_at = None
        if error is not None and says_session_lost(json.dumps(error)):
            self.lost = True

    def linked(self) -> bool:
        """Whether signal-cli's own account list has this account."""
        try:
            accounts = json.loads((self._config_dir / "data" / "accounts.json").read_text())[
                "accounts"
            ]
            return any(entry.get("number") == self.account for entry in accounts)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    def answer(self) -> tuple[int, bytes]:
        """The status and body for a GET: 403 for a session that is lost or was never linked,
        503 while signal-cli is not running or no probe has shown the session to be linked
        lately (a probe that fails without saying why is an outage, not a loss), else the
        document."""
        if self.lost or not self.linked():
            return 403, b""
        if not self.running or not self.verified():
            return 503, b""
        now = self.heartbeat()  # the one moment the document is made as of
        received_entries: list[Entry] = []
        for key, conversation, sender, received, has_media, text in self._history.recent(now):
            message: dict[str, object] = {
                "id": key,
                "from": sender,
                "sent": _minute(received),
                "text": text,
            }
            if has_media:
                message["media"] = [{}]
            received_entries.append((received, conversation, message))
        # The operator's own messages: where, when and the text for the classifier, and no
        # `from`. One per conversation, minute and text is all the gate can use (it tells two
        # texts of one minute apart, and a message with none counts once).
        own_entries: list[Entry] = []
        seen: set[tuple[str, str, str]] = set()
        for key, conversation, received, text in self._history.recent_sent(now):
            minute = _minute(received)
            if (conversation, minute, text) not in seen:
                seen.add((conversation, minute, text))
                outgoing: dict[str, object] = {"id": key, FROM_ME: True, "sent": minute}
                if text:
                    outgoing["text"] = text
                own_entries.append((received, conversation, outgoing))
        kept, dropped = _fit(received_entries, DOCUMENT_BUDGET)
        gaps = self._history.gaps(now)
        missed = self._missed_messages() + len(dropped)
        last_miss = self._last_miss()

        def render(
            own_kept: int | None,
            placeholders: int = MAX_MISSING_SHOWN,
            separators: tuple[str, str] = READABLE_SEPARATORS,
        ) -> bytes:
            """The document with the newest `own_kept` messages of the operator and at most
            `placeholders` for missing messages. The operator's messages left out are one
            missing message however many, and the document cannot vouch for the operator's
            messages up to the newest of them. With None it does not say that it delivers any of
            them: the gate then takes every item as `answered: unknown`."""
            delivered = [] if own_kept is None else own_entries[:own_kept]
            omitted = [] if own_kept is None else own_entries[own_kept:]
            entries = sorted([*kept, *delivered], key=lambda entry: entry[0], reverse=True)
            conversations: dict[str, list[dict[str, object]]] = {}
            for _, conversation, message in entries:
                conversations.setdefault(conversation, []).append(message)
            listed: list[dict[str, object]] = [
                {"id": conversation, "messages": list(reversed(messages))}
                for conversation, messages in conversations.items()
            ]
            missing = min(missed + (1 if omitted else 0), placeholders)
            if missing:
                listed.append({"id": "missing", "messages": [MISSING_MESSAGE] * missing})
            document: dict[str, object] = {"account": self.account, "conversations": listed}
            if own_kept is not None:
                unsure_until = last_miss
                if omitted:
                    when = datetime.fromtimestamp(omitted[0][0], UTC)
                    unsure_until = max(unsure_until or when, when)
                spans = [*gaps, (now - WINDOW, unsure_until)] if unsure_until is not None else gaps
                # The bridge keeps and serves the messages of the operator, which it says; where
                # it could not have heard them is named, so that no one takes silence there for
                # none.
                document[OUTGOING_INCLUDED] = True
                document[OUTGOING_GAPS] = [
                    {"from": _spell(start), "to": _spell(end)} for start, end in spans
                ]
            return json.dumps(document, separators=separators).encode()

        def placeholders_that_fit(own_kept: int | None, separators: tuple[str, str]) -> int:
            """How many placeholders the document with none of the operator's messages (`own_kept`
            0) or with no claim about them (None) has room for beside everything else in it,
            wrappers and gaps counted, whatever number it should name: what is over the limit is
            taken off them, and each weighs the same. 0 when not even one fits."""
            wanted = min(missed + (1 if own_kept == 0 and own_entries else 0), MAX_MISSING_SHOWN)
            over = len(render(own_kept, separators=separators)) - MAX_DOCUMENT_BYTES
            one = json.dumps([MISSING_MESSAGE], separators=separators)
            two = json.dumps([MISSING_MESSAGE] * 2, separators=separators)
            weight = len(two) - len(one)
            return max(0, wanted - max(0, (over + weight - 1) // weight))

        def choose(separators: tuple[str, str]) -> tuple[bytes, int]:
            """The answer written with `separators`, and how much it says of a loss: 2 for all of
            it (a placeholder, and the gap, or there is no loss), 1 for a placeholder only (the
            answer that says nothing of the operator's messages has no gaps), 0 for nothing."""

            def draw(own_kept: int | None, placeholders: int = MAX_MISSING_SHOWN) -> bytes:
                return render(own_kept, placeholders, separators)

            body = draw(len(own_entries))
            if len(body) <= MAX_DOCUMENT_BYTES:
                return body, 2
            placeholders = placeholders_that_fit(0, separators)
            if own_entries and placeholders < 1:
                fallback = placeholders_that_fit(None, separators)
                return draw(None, fallback), (min(fallback, 1) if missed else 2)
            said = 2 if placeholders >= 1 or not missed else 0
            body = draw(len(own_entries), placeholders)
            if len(body) <= MAX_DOCUMENT_BYTES or not own_entries:
                return body, said
            low, high = 0, len(own_entries) - 1
            while low < high:
                middle = (low + high + 1) // 2
                if len(draw(middle, placeholders)) <= MAX_DOCUMENT_BYTES:
                    low = middle
                else:
                    high = middle - 1
            return draw(low, placeholders), said

        # The gate refuses a document over MAX_DOCUMENT_BYTES. What it names of lost messages
        # gives way first, never an incoming item, and what is then left of it is all the
        # operator's own can have, wrappers and envelope counted: the newest that fit, found by
        # size of the whole serialized document. Received messages are never trimmed: a document
        # that they alone push over the limit was refused before the operator's text was
        # served, and stays so. When they fill it so that not even the note of an omitted
        # message of the operator fits, the answer says nothing of the operator's messages (no
        # note, no gaps): every item is then `unknown` for `answered`, never a `no` that a
        # message left out might have contradicted. Where there is a loss, it is said with its
        # gap down to the last byte: when that does not fit as the answer is written, the white
        # space goes (the only part of the answer that is neither an incoming item nor a gap).
        body, said = choose(READABLE_SEPARATORS)
        if missed and (len(body) > MAX_DOCUMENT_BYTES or said < 2):
            compact, compact_said = choose(COMPACT_SEPARATORS)
            if len(compact) <= MAX_DOCUMENT_BYTES and (
                len(body) > MAX_DOCUMENT_BYTES or compact_said > said
            ):
                return 200, compact
        return 200, body


def make_server(bridge: Bridge, token: str, host: str, port: int) -> ThreadingHTTPServer:
    """The HTTP side: GET with the bearer token of `/`, the document, and of `/arrivals`, the
    notice that tells the gate when to read it (GLB-5.03); nothing else."""

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: bytes = b"") -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            presented = self.headers.get("Authorization", "")
            target = urlsplit(self.path)
            if not hmac.compare_digest(presented.encode(), f"Bearer {token}".encode()):
                self._reply(401)
            elif self.path == "/":
                self._reply(*bridge.answer())
            elif target.path == NOTICE_PATH:
                self._notice(parse_qs(target.query))
            else:
                self._reply(404)

        def _notice(self, query: Mapping[str, list[str]]) -> None:
            """`?after=N&wait=S`: the count of arrivals, held back until it is not N."""
            try:
                after = int(query["after"][0]) if "after" in query else None
                wait = float(query["wait"][0]) if "wait" in query else 0.0
            except ValueError:
                self._reply(400)
                return
            count = bridge.arrivals(after, wait)
            self._reply(200, json.dumps({"arrivals": count}).encode())

        def _refuse(self) -> None:
            self._reply(405)

        do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _refuse

        def log_message(self, format: str, *args: object) -> None:
            pass  # a request line carries nothing worth keeping

    return ThreadingHTTPServer((host, port), Handler)


def signal_cli_command(signal_cli: str, config_dir: Path, account: str) -> list[str]:
    """The one long-running command: receive only, no attachment downloads, no stories. The
    receive mode and read receipts are signal-cli's defaults (on start, no read receipts)."""
    return [
        signal_cli,
        "--config",
        str(config_dir),
        "-a",
        account,
        "jsonRpc",
        "--ignore-attachments",
        "--ignore-stories",
    ]


def pump_stdout(stream: IO[str], bridge: Bridge) -> None:
    for line in stream:
        bridge.ingest(line)


def watch_stderr(stream: IO[str], bridge: Bridge) -> None:
    """Note that the session is gone; the text itself is dropped."""
    for line in stream:
        if says_session_lost(line):
            bridge.session_lost()


def housekeeping(bridge: Bridge, stop: threading.Event, interval: float) -> None:
    """Drop expired messages from the history at once (a restart after a long stop clears what
    expired meanwhile) and then every `interval`, so that no text stays on disk past its time
    because nothing arrived and nothing was read, and note each time that the bridge is
    listening. A failed pass (a full disk, a locked file)
    is tried again at the next one: this thread is what enforces the retention."""
    while True:
        try:
            bridge.prune()
            bridge.heartbeat()
        except sqlite3.Error:
            pass
        if stop.wait(interval):
            return


def supervise(bridge: Bridge, command: Sequence[str], stop: threading.Event) -> None:
    """Keep signal-cli running and feed its output to the bridge, until `stop` is set.

    Its input stays open and carries one request only, the `listDevices` probe, sent at the
    start of each run and then every `bridge.probe_interval`. The session counts as lost from
    the first sign of it (a lost-session line on stderr, or a probe answered with one) until a
    probe succeeds.
    """
    while not stop.is_set():
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError:
            bridge.running = False
            stop.wait(RESTART_DELAY_SECONDS)
            continue
        assert process.stdin is not None
        assert process.stdout is not None and process.stderr is not None
        bridge.restart()
        threading.Thread(target=watch_stderr, args=(process.stderr, bridge), daemon=True).start()
        reader = threading.Thread(target=pump_stdout, args=(process.stdout, bridge), daemon=True)
        reader.start()
        bridge.running = True
        next_probe = time.monotonic()
        # A run ends when signal-cli does, or when its reader has died: nothing it prints would
        # be read any more, so it is restarted rather than left looking healthy.
        while process.poll() is None and reader.is_alive() and not stop.wait(TICK_SECONDS):
            if time.monotonic() >= next_probe:
                next_probe = time.monotonic() + bridge.probe_interval.total_seconds()
                try:
                    process.stdin.write(bridge.new_probe())
                    process.stdin.flush()
                except OSError:
                    break  # signal-cli is going away; the run ends below
        bridge.running = False
        if process.poll() is None:
            process.terminate()
        process.wait()
        reader.join(timeout=5)
        stop.wait(RESTART_DELAY_SECONDS)


def private_directory(path: Path) -> Path:
    """The data directory, created closed to everyone but the user; one that is open is refused."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SystemExit("signal bridge: the data directory is accessible to group or others")
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="signal_bridge", description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-dir", type=Path, default=Path("~/.local/share/glovebox-signal"))
    parser.add_argument("--signal-cli", default="signal-cli", help="the signal-cli executable")
    commands = parser.add_subparsers(dest="command", required=True)
    link = commands.add_parser("link", help="pair as a linked device (operator, once)")
    link.add_argument("--device-name", default="Glovebox")
    serve = commands.add_parser("serve", help="receive and serve to the gate")
    serve.add_argument("--account", required=True, help="the linked number, e.g. +4915112345678")
    serve.add_argument(
        "--token-file", type=Path, required=True, help="the bearer token (mode 0600)"
    )
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    commands.add_parser("stats", help="print counts and times of the history, never text")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "stats":  # reads only: a wrong directory is not made
        try:
            print(
                "\n".join(
                    history_summary(args.data_dir.expanduser() / "history.db", datetime.now(UTC))
                )
            )
        except sqlite3.Error:
            print(
                "signal bridge: there is no readable history in the data directory", file=sys.stderr
            )
            return 1
        return 0
    data_dir = private_directory(args.data_dir.expanduser())
    config_dir = private_directory(data_dir / "signal-cli")
    if args.command == "link":
        # signal-cli prints the link (`sgnl://linkdevice?...`) for the phone to scan; render
        # it with any QR tool. Nothing here is read or kept.
        command = [args.signal_cli, "--config", str(config_dir), "link", "-n", args.device_name]
        return subprocess.run(command, check=False).returncode
    if not is_loopback(f"http://{args.host}"):
        print("signal bridge: it serves only this host", file=sys.stderr)
        return 2
    try:
        token = read_credentials(args.token_file).reveal()
    except CredentialsError as error:
        print(f"signal bridge: {error}", file=sys.stderr)
        return 2
    if not token:
        print("signal bridge: the token file is empty", file=sys.stderr)
        return 2
    bridge = Bridge(
        args.account, config_dir, History(data_dir / "history.db"), lambda: datetime.now(UTC)
    )
    stop = threading.Event()
    threading.Thread(
        target=housekeeping, args=(bridge, stop, PRUNE_INTERVAL_SECONDS), daemon=True
    ).start()
    threading.Thread(
        target=supervise,
        args=(bridge, signal_cli_command(args.signal_cli, config_dir, args.account), stop),
        daemon=True,
    ).start()
    server = make_server(bridge, token, args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
