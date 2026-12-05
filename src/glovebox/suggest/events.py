"""What a source tells the sidecar: one event per message, and nothing about its content."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


class SuggestError(Exception):
    """The command cannot run. The message is fixed text: it never holds a name, an address, a
    number or a path's content."""


@dataclass(frozen=True)
class Event:
    identity: str  # canonical (`labels.contact_identity`), the one other party of a 1:1 chat
    channel: str  # the source kind: `imessage`, `whatsapp`
    direction: Literal["sent", "received"]
    when: datetime  # UTC


@dataclass(frozen=True)
class SourceRead:
    kind: str
    events: list[Event]
    seconds: float  # how long the read took
    # Messenger IDs that occur in the source and could be matched to a number (a WhatsApp JID),
    # and the number of 1:1 chats under an ID that cannot be (an `@lid` chat).
    known_ids: frozenset[str] = field(default_factory=frozenset)
    unmatched: int = 0
    # Set by a source that counts its chats: how many were matched to a number (`unmatched` is the
    # rest).
    matched: int | None = None
    # Set when the source was left out of the run: what the operator is told instead of its events.
    skipped: str | None = None
