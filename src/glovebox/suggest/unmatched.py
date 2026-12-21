"""The identities a messenger recorded for a one-to-one chat that belong to no person of the
address book (GLB-2.01).

An **unmatched identity** is one that is on no card the sidecar could read with a valid name (a
skipped card is no person) and has no label. An identity that two or more cards share is on a
card: it is dropped from both and is not listed here. The identities of one number are one
candidate: `+4915550101` in iMessage and Signal, its WhatsApp ID, and a LID that the session's
map joins to it count their contact days together, as the identities of one card do. A label goes
under each identity a source actually recorded for the candidate, never under one that was only
derived.

An address that only mail recorded (`imap`, `o365`) is a **mail sender** (GLB-2.11): the same
rules apply, with the address as the identity, the server's dates and no held name; mail must have
been received from it, and a likely newsletter or no-reply address is hidden unless asked for.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

from glovebox.label_import import E164
from glovebox.suggest import find
from glovebox.suggest.bulk import bulk_rule
from glovebox.suggest.events import Event, Links
from glovebox.suggest.mail import MAIL_CHANNELS
from glovebox.suggest.names import Held, Hints, hints_of
from glovebox.suggest.ranking import Standing, standing_of


@dataclass(frozen=True)
class Candidate:
    prefix: ClassVar[str] = "u"  # the tag of its lines in the plan: `u1`
    identities: tuple[str, ...]  # recorded for the chats and without a label, sorted
    channels: Mapping[str, tuple[str, ...]]  # identity -> the sources that recorded it
    number: str | None  # the E.164 number the identities stand for, if any does
    hidden: str | None  # why there is none, in the words of the plan
    standing: Standing
    names: tuple[str, ...]  # the names of the cards that hold the number: for `--find` only
    hints: Hints  # the names the messengers hold for it (GLB-2.04), where a terminal asked
    # The rule (`suggest.bulk`) that marks a sender only mail recorded as a likely newsletter or
    # no-reply address; None for any other. Such a sender is listed only under `--include-bulk`.
    bulk: str | None = None

    def matches(self, text: str, country_code: str | None) -> bool:
        """Whether `text` names the candidate: part of one of its identities, of its number, of
        the name of a card that holds its number or of a held name that may be shown
        (`find.matches`)."""
        number = [self.number] if self.number else []
        named = [hint.text for hint in self.hints.offered]
        return find.matches(
            text,
            country_code,
            [*self.identities, *self.names, *named, *number],
            [*self.identities, *number],
        )


@dataclass(frozen=True)
class Unmatched:
    candidates: list[Candidate]  # at least one contact day; the eligible first, best score first
    count: int  # every unmatched messenger identity in the window, with a contact day or not
    # Every address that only mail recorded, that mail was received from, with a contact day or not.
    mail_count: int = 0
    # The senders that `--include-bulk` would add to `candidates`: with a contact day, and an
    # address that a rule of `suggest.bulk` marks. Empty when the option is on.
    hidden: list[Candidate] = field(default_factory=list)


def find_unmatched(
    unowned: Iterable[Event],
    links: Links,
    labels: Mapping[str, str],
    on_cards: Collection[str],
    names: Mapping[str, Sequence[str]],
    now: datetime,
    held_names: Mapping[str, Sequence[Held]],
    include_bulk: bool = False,
) -> Unmatched:
    """The candidates among the events that belong to no person, and how many distinct
    identities there are in all: those a candidate lists and those of a chat with no contact
    day, so the count never says less than the lines do. `on_cards` is every identity that is
    on a card, those that two cards share included: none is a candidate, and none is the
    other ID of one. `held_names` are the names the messengers hold under an identity, which a
    candidate takes for every identity a source recorded for it.

    An address that only mail recorded is a **mail sender** (GLB-2.11), counted apart
    (`mail_count`) and a candidate only if mail was received from it, with the same contact-day
    rule as any other; a likely newsletter or no-reply address is left out of the candidates into
    `hidden` unless `include_bulk`."""
    groups: defaultdict[str, list[Event]] = defaultdict(list)
    event_identities: set[str] = set()
    for event in unowned:
        number = links.number_of(event.identity)
        if event.identity in on_cards or number in on_cards:
            continue
        groups[number or event.identity].append(event)
        event_identities.add(event.identity)
    candidates: list[Candidate] = []
    likely_bulk: list[Candidate] = []
    counted: set[str] = set()  # each identity once, aliases and chats with no sent day included
    mail_counted: set[str] = set()
    for key, events in groups.items():
        channels = recorded_ids(events, links, event_identities, on_cards, key)
        identities = sorted(i for i in channels if i not in labels and i not in on_cards)
        standing = standing_of(events, now)
        mail_only = all(
            channel in MAIL_CHANNELS for sources in channels.values() for channel in sources
        )
        if mail_only and not standing.received:
            continue
        (mail_counted if mail_only else counted).update(identities)
        if not identities or standing.contact_days == 0:
            continue
        number = key if E164.fullmatch(key) else None
        why_hidden = None
        if number is None:
            why_hidden = next((links.hidden[i] for i in identities if i in links.hidden), None)
        held_by = dict.fromkeys(
            name for value in (*identities, number) if value for name in names.get(value, ())
        )
        candidate = Candidate(
            tuple(identities),
            {i: tuple(sorted(channels[i])) for i in identities},
            number,
            why_hidden,
            standing,
            tuple(held_by),
            hints_of(name for i in channels for name in held_names.get(i, ())),
            bulk_rule(identities[0]) if mail_only else None,
        )
        (likely_bulk if candidate.bulk and not include_bulk else candidates).append(candidate)
    candidates.sort(key=lambda c: (not c.standing.eligible, -c.standing.score, c.identities))
    return Unmatched(candidates, len(counted), len(mail_counted), likely_bulk)


def recorded_ids(
    events: Iterable[Event],
    links: Links,
    chats: Collection[str],
    on_cards: Collection[str],
    key: str,
) -> dict[str, set[str]]:
    """The identity -> sources that recorded it, for the identities of `events` (one person: the
    group `key`, a number or an ID) and the other IDs their chats record. `chats` are the
    identities that are chats of their own: none is another chat's alias. An alias that spells
    the number of another person on a card is theirs, not this chat's."""
    channels: defaultdict[str, set[str]] = defaultdict(set)
    chat_ids = set(chats)
    for event in events:
        channels[event.identity].add(event.channel)
        others = links.same_chat.get(event.identity, frozenset())
        for other in others - chat_ids - links.ambiguous:
            number = links.number_of(other)
            if number is None or number not in on_cards or number == key:
                channels[other].add(event.channel)
    return channels
