"""What the mail sources (`imap`, `o365`) share: one message becomes events.

A message in Sent gives a `sent` event to each of its recipients (`To` and `Cc`), unless it
went to more than `MAX_RECIPIENTS` people: that is a circular, not a contact. A message in the
inbox gives a `received` event for its sender. Every address is kept, on a card or not (GLB-2.11):
which one is a person's is decided when the events are ranked, by the canonical identity, so a
card's `EMAIL` matches as it always did. Only the address and the server's date of a message are
used: a source may receive a display name inside an address field, and drops it when it parses
the field, so no name is in a `Mail` or an `Event`.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from glovebox.label_import import address_identity
from glovebox.suggest.events import Event

MAX_RECIPIENTS = 5
# The `channel` of the events of the two mail sources (`imap.CHANNEL`, `o365.CHANNEL`): the plan
# tells a sender that mail alone recorded from a messenger identity by it.
MAIL_CHANNELS = frozenset({"imap", "o365"})


@dataclass(frozen=True)
class Mail:
    """What one message tells: when it was sent or received and the distinct addresses of the
    header fields that were asked for."""

    when: datetime  # UTC
    addresses: tuple[str, ...]


def distinct(addresses: Iterable[str]) -> tuple[str, ...]:
    """The addresses, each once, in the spelling a person's identity is matched on."""
    return tuple(dict.fromkeys(a.strip().lower() for a in addresses if a.strip()))


def events_of(
    mail: Mail,
    channel: str,
    direction: Literal["sent", "received"],
) -> list[Event]:
    """The events of one message, one for each address that is a mailbox."""
    if direction == "sent" and len(mail.addresses) > MAX_RECIPIENTS:
        return []
    found = (address_identity(address)[0] for address in mail.addresses)
    return [Event(i, channel, direction, mail.when) for i in found if i is not None]
