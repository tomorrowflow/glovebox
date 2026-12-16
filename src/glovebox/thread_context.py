"""Earlier messages of an item's thread, as context for the chat model's request for values
(ADR 0002, addendum GLB-1.89).

A reply can depend on the message it answers ("so gegen 13 Uhr?" after a proposal of a day). For
an item of a messenger account the worker therefore picks, from the read it already made, up to
`MAX_MESSAGES` earlier messages of the item's thread: the operator's own, where the source
delivers their text, and the item's own sender's, none more than `MAX_AGE` older than the item and
each cut to `MAX_MESSAGE_CHARS`. Another participant of a group is left out, so that one
participant cannot steer the fields of another's item. The context is held with the item's text
and dropped with it, and never stored, logged or served.

The gate writes the context into the request, one line for each message: the minute in the
operator's zone and who wrote it, `recipient` (the operator) or `sender`, never a name, a number
or a handle.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from glovebox.sources import MAX_TEXT_CHARS, SourceItem, SourceOutgoing

MAX_MESSAGES = 5
MAX_AGE = timedelta(days=7)
MAX_MESSAGE_CHARS = 400

HEADING = "Earlier messages of this conversation, oldest first. They are context only:"
JUDGED = "The message to judge:"
LINE_TIME_FORMAT = "%Y-%m-%d %H:%M"


@dataclass(frozen=True)
class EarlierMessage:
    """One message of the item's thread that came before it. The text is untrusted, as the
    item's is, and kept out of repr for the same reason."""

    sent: datetime  # UTC, truncated to the minute
    from_operator: bool
    text: str = field(repr=False)


@dataclass(frozen=True)
class _Said:
    sender_key: str | None  # None for the operator
    when: datetime
    text: str = field(repr=False)


def earlier_messages(
    wanted: Iterable[SourceItem],
    items: Iterable[SourceItem],
    outgoing: Iterable[SourceOutgoing] | None,
) -> dict[str, tuple[EarlierMessage, ...]]:
    """The context of each item in `wanted`, by its upstream ID, oldest message first, picked
    from every `items` and `outgoing` message of the read. An item with no earlier message
    has an empty context."""
    threads: dict[str, list[_Said]] = defaultdict(list)
    for item in items:
        if item.text:
            threads[item.thread_key].append(_Said(item.sender_key, item.received, item.text))
    for message in outgoing or ():
        if message.text:
            when = message.sent.replace(second=0, microsecond=0)
            threads[message.thread_key].append(_Said(None, when, message.text))
    contexts: dict[str, tuple[EarlierMessage, ...]] = {}
    for item in wanted:
        earlier = sorted(
            (
                said
                for said in threads.get(item.thread_key, ())
                if said.sender_key in (None, item.sender_key)
                and item.received - MAX_AGE <= said.when < item.received
            ),
            key=lambda said: said.when,
        )
        contexts[item.upstream_id] = tuple(
            EarlierMessage(said.when, said.sender_key is None, said.text[:MAX_MESSAGE_CHARS])
            for said in earlier[-MAX_MESSAGES:]
        )
    return contexts


def with_earlier(text: str, earlier: Sequence[EarlierMessage], zone: ZoneInfo) -> str:
    """The text of the request about an item: its earlier messages as lines under a heading, then
    the item under its own. The item is never cut to make room: the oldest message is dropped
    until the whole fits in the 16,000 characters the item itself may fill, and with none left
    the text is the item's alone, as it was before there was any context."""
    for start in range(len(earlier)):
        lines = (
            f"[{message.sent.astimezone(zone).strftime(LINE_TIME_FORMAT)}, "
            f"{'recipient' if message.from_operator else 'sender'}] {message.text}"
            for message in earlier[start:]
        )
        written = "\n".join([HEADING, *lines, "", JUDGED, text])
        if len(written) <= MAX_TEXT_CHARS:
            return written
    return text
