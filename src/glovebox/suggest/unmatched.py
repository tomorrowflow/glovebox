"""The identities a messenger recorded for a one-to-one chat that belong to no person of the
address book (GLB-2.01).

An **unmatched identity** is one that is on no card the sidecar could read with a valid name (a
skipped card is no person) and has no label. An identity that two or more cards share is on a
card: it is dropped from both and is not listed here. The identities of one number are one
candidate: `+4915550101` in iMessage and Signal, its WhatsApp ID, and a LID that the session's
map joins to it count their contact days together, as the identities of one card do. A label goes
under each identity a source actually recorded for the candidate, never under one that was only
derived.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from glovebox.label_import import E164
from glovebox.labels import PHONE_NUMBER
from glovebox.suggest.events import Event, Links
from glovebox.suggest.numbers import card_number_identity
from glovebox.suggest.ranking import Standing, standing_of


@dataclass(frozen=True)
class Candidate:
    identities: tuple[str, ...]  # recorded for the chats and without a label, sorted
    channels: Mapping[str, tuple[str, ...]]  # identity -> the sources that recorded it
    number: str | None  # the E.164 number the identities stand for, if any does
    hidden: str | None  # why there is none, in the words of the plan
    standing: Standing
    names: tuple[str, ...]  # the names of the cards that hold the number: for `--find` only

    def matches(self, text: str, country_code: str | None) -> bool:
        """Whether `text` names the candidate: part of one of its identities, of its number
        (digits only, so `+49 155 5010` finds `+4915550101`; a number in national form is
        rewritten as `--default-region` says) or of the name of a card that holds its number."""
        needle = _folded(text)
        if not needle:
            return False
        haystack = [*self.identities, *self.names] + ([self.number] if self.number else [])
        if any(needle in _folded(value) for value in haystack):
            return True
        if not PHONE_NUMBER.fullmatch(text.strip()):
            return False
        rewritten, _ = card_number_identity(text, country_code)
        digits = [d for d in (_digits(text), _digits(rewritten or "")) if d]
        numbers = [_digits(value) for value in [*self.identities, self.number or ""]]
        return any(wanted in number for wanted in digits for number in numbers)


@dataclass(frozen=True)
class Unmatched:
    candidates: list[Candidate]  # at least one contact day; the eligible first, best score first
    count: int  # every unmatched identity in the window, with a contact day or not


def find_unmatched(
    unowned: Iterable[Event],
    links: Links,
    labels: Mapping[str, str],
    on_cards: Collection[str],
    names: Mapping[str, Sequence[str]],
    now: datetime,
) -> Unmatched:
    """The candidates among the events that belong to no person, and how many distinct
    identities there are in all: those a candidate lists and those of a chat with no contact
    day, so the count never says less than the lines do. `on_cards` is every identity that is
    on a card, those that two cards share included: none is a candidate, and none is the
    other ID of one."""
    groups: defaultdict[str, list[Event]] = defaultdict(list)
    event_identities: set[str] = set()
    for event in unowned:
        number = links.number_of(event.identity)
        if event.identity in on_cards or number in on_cards:
            continue
        groups[number or event.identity].append(event)
        event_identities.add(event.identity)
    candidates = []
    counted: set[str] = set()  # each identity once, aliases and chats with no sent day included
    for key, events in groups.items():
        channels: defaultdict[str, set[str]] = defaultdict(set)
        for event in events:
            channels[event.identity].add(event.channel)
            others = links.same_chat.get(event.identity, frozenset())
            for other in others - event_identities - links.ambiguous:
                if links.number_of(other) not in on_cards:  # a number on a card is that person's
                    channels[other].add(event.channel)
        identities = sorted(i for i in channels if i not in labels and i not in on_cards)
        counted.update(identities)
        standing = standing_of(events, now)
        if not identities or standing.contact_days == 0:
            continue
        number = key if E164.fullmatch(key) else None
        hidden = None
        if number is None:
            hidden = next((links.hidden[i] for i in identities if i in links.hidden), None)
        held_by = dict.fromkeys(
            name for value in (*identities, number) if value for name in names.get(value, ())
        )
        candidates.append(
            Candidate(
                tuple(identities),
                {i: tuple(sorted(channels[i])) for i in identities},
                number,
                hidden,
                standing,
                tuple(held_by),
            )
        )
    candidates.sort(key=lambda c: (not c.standing.eligible, -c.standing.score, c.identities))
    return Unmatched(candidates, len(counted))


def _folded(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold().strip()


def _digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", text)
