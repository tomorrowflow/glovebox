"""What the mail sources (`imap`, `o365`) share: one message becomes events.

A message in Sent gives a `sent` event to each of its recipients (`To` and `Cc`), unless it
went to more than `MAX_RECIPIENTS` people: that is a circular, not a contact. A message in the
inbox gives a `received` event for its sender. Only addresses on a card are kept.
"""

from collections.abc import Collection, Iterable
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
    identities: Collection[str],
) -> list[Event]:
    """The events of one message, of the `identities` only."""
    if direction == "sent" and len(mail.addresses) > MAX_RECIPIENTS:
        return []
    found = (address_identity(address)[0] for address in mail.addresses)
    return [
        Event(i, channel, direction, mail.when) for i in found if i is not None and i in identities
    ]
