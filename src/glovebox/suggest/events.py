"""What a source tells the sidecar: an event per message and other party (a mail to several
people is one event for each), and nothing about its content."""

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from glovebox.label_import import E164

# A WhatsApp number chat, `<digits>@s.whatsapp.net`, or a device of it, `<digits>:12@...`.
NUMBER_JID = re.compile(r"([0-9]+)(?::[0-9]+)?@s\.whatsapp\.net")


class SuggestError(Exception):
    """The command cannot run. The message is fixed text: it never holds a name, an address, a
    number or a path's content."""


@dataclass(frozen=True)
class Links:
    """What the sources record about which identities are one person, beyond the events: the
    IDs of one one-to-one chat, and the numbers a store ties an ID to."""

    # An identity a source recorded for a chat -> the E.164 number it stands for, where the
    # store says so (a LID of a number chat, a LID the session's map joins, a Signal `serviceId`
    # beside its conversation's number). A number or a WhatsApp number ID needs no entry.
    numbers: Mapping[str, str] = field(default_factory=dict)
    # A chat's own identity (the one its events carry) -> the other identities the store records
    # for that same chat: the sender IDs of its received messages, both keys of a Signal row.
    same_chat: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # An identity with no number to join it by -> why, in the words of the plan.
    hidden: Mapping[str, str] = field(default_factory=dict)
    # Identities that the store records for more than one chat. Which person they are is a guess,
    # so none of them is the other ID of any chat.
    ambiguous: frozenset[str] = frozenset()

    def number_of(self, identity: str) -> str | None:
        """The E.164 number `identity` stands for, if it is one or a store ties it to one."""
        return spelled_number(identity) or self.numbers.get(identity)


def spelled_number(identity: str) -> str | None:
    """The E.164 number an identity spells: a number, or a WhatsApp ID of one."""
    if E164.fullmatch(identity):
        return identity
    if (jid := NUMBER_JID.fullmatch(identity)) and E164.fullmatch(f"+{jid.group(1)}"):
        return f"+{jid.group(1)}"
    return None


def merged(links: Iterable[Links]) -> Links:
    """The links of several sources as one."""
    numbers: dict[str, str] = {}
    same_chat: dict[str, frozenset[str]] = {}
    hidden: dict[str, str] = {}
    for one in links:
        for identity, number in one.numbers.items():
            numbers.setdefault(identity, number)
        for identity, others in one.same_chat.items():
            same_chat[identity] = same_chat.get(identity, frozenset()) | others
        hidden.update(one.hidden)
    recorded = Counter(other for others in same_chat.values() for other in others)
    ambiguous = frozenset(other for other, chats in recorded.items() if chats > 1)
    return Links(numbers, same_chat, hidden, ambiguous)


@dataclass(frozen=True)
class Event:
    identity: str  # canonical (`labels.contact_identity`), the other party of the message
    channel: str  # the source kind: `imessage`, `whatsapp`, `imap`, `o365`
    direction: Literal["sent", "received"]
    when: datetime  # UTC


@dataclass(frozen=True)
class SourceRead:
    kind: str
    events: list[Event]
    seconds: float  # how long the read took
    # Messenger IDs that occur in the source and could be matched to a number (a WhatsApp JID).
    known_ids: frozenset[str] = field(default_factory=frozenset)
    failure: str | None = None  # why the source could not be read (fixed text), if it could not
    links: Links = field(default_factory=Links)
    # What a source says of its own chats for the source line of the plan (fixed text: counts
    # only), such as how many were joined to a number and how many were skipped.
    note: str | None = None
