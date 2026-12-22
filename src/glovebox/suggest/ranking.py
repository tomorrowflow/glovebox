"""Ranking people by how recently and how steadily the operator wrote to them.

A **contact day** is a distinct (channel, calendar day in UTC) with at least one message the
operator sent to the person; the events of all the person's identities count. Each contact day
scores `0.5 ** (age_days / 365)`, a half-life of one year, and a person's score is the sum over
the contact days inside the window. A person is eligible with at least `MIN_CONTACT_DAYS` of
them and at least one message received from them, on any channel, inside the window (the
two-way rule: someone who never answers is not a contact).

An event belongs to a person by its identity, or else by the number the sources tie that identity
to (`Links`: a LID the session's map joins to a number on a card), so the join comes before the
ranking. The same standing is that of an identity that is on no card (`unmatched`).
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from glovebox.suggest.events import Event, Links
from glovebox.suggest.people import Resolved

MIN_CONTACT_DAYS = 3
HALF_LIFE_DAYS = 365


@dataclass(frozen=True)
class Standing:
    """What the events of one person, or of one identity, come to."""

    score: float
    contact_days: int
    channels: tuple[str, ...]  # the channels the operator wrote on, sorted
    received: bool  # something came back, on any channel
    last_contact: date | None  # the newest contact day

    @property
    def eligible(self) -> bool:
        return self.contact_days >= MIN_CONTACT_DAYS and self.received

    @property
    def ineligible_reason(self) -> str | None:
        """Which rule is not met, in the words of the plan; None for an eligible standing."""
        reasons = []
        if self.contact_days < MIN_CONTACT_DAYS:
            reasons.append(f"{self.contact_days} of {MIN_CONTACT_DAYS} contact days")
        if not self.received:
            reasons.append("nothing received")
        return ", ".join(reasons) or None


@dataclass(frozen=True)
class Ranked:
    person: Resolved
    standing: Standing
    # The other IDs the person's chats record, beyond the card's identities: the LID of a chat
    # that was joined to a card's number, the sender IDs of a WhatsApp chat, the second key of a
    # Signal conversation. Never one that has a label or belongs to anyone else.
    chat_ids: tuple[str, ...]
    # The other IDs the person's chats record that already have a label: never written to, only
    # offered a tie (GLB-3.06). The same chats, the same exclusions as `chat_ids`.
    labeled_ids: tuple[str, ...] = ()

    @property
    def identities(self) -> tuple[str, ...]:
        """What a label for the person is written under: the card's identities that have none,
        and the other IDs their chats record."""
        return tuple(identity.value for identity in self.person.unlabeled) + self.chat_ids

    @property
    def score(self) -> float:
        return self.standing.score

    @property
    def contact_days(self) -> int:
        return self.standing.contact_days

    @property
    def channels(self) -> tuple[str, ...]:
        return self.standing.channels

    @property
    def eligible(self) -> bool:
        return self.standing.eligible


def standing_of(events: Iterable[Event], now: datetime) -> Standing:
    """The standing of `events`, all of them inside the window."""
    own = list(events)
    days = {(e.channel, e.when.date()) for e in own if e.direction == "sent"}
    return Standing(
        sum(0.5 ** ((now.date() - day).days / HALF_LIFE_DAYS) for _, day in days),
        len(days),
        tuple(sorted({channel for channel, _ in days})),
        any(e.direction == "received" for e in own),
        max((day for _, day in days), default=None),
    )


def in_window(events: Iterable[Event], now: datetime, window: timedelta) -> list[Event]:
    """The events from the start of the window to `now`: later and earlier ones count for
    nothing."""
    start = now - window
    return [event for event in events if start <= event.when <= now]


def rank(
    people: Sequence[Resolved],
    events: Iterable[Event],
    now: datetime,
    links: Links,
    unavailable: Collection[str],
    labeled: Collection[str] = (),
) -> tuple[list[Ranked], list[Event]]:
    """The people with at least one of `events` (all inside the window), best score first (ties
    by name), and the events that are nobody's. `unavailable` is every identity that may not be
    added to a person as one of their chats' other IDs (it has a label, or is on a card);
    `labeled` are those that have a label, which a person's `labeled_ids` lists apart."""
    owner = {identity: place for place, person in enumerate(people) for identity in person.matching}
    owned: defaultdict[int, list[Event]] = defaultdict(list)
    unowned: list[Event] = []
    chats: set[str] = set()
    for event in events:
        chats.add(event.identity)
        place = owner.get(event.identity)
        number = links.number_of(event.identity)
        if place is None and number is not None:
            place = owner.get(number)
        if place is None:
            unowned.append(event)
        else:
            owned[place].append(event)
    ranked = []
    for place, own in owned.items():
        person = people[place]
        recorded = {event.identity for event in own}
        for identity in list(recorded):
            recorded |= links.same_chat.get(identity, frozenset()) - chats - links.ambiguous
        # An ID that spells a number another person has is theirs, not this person's.
        elsewhere = {i for i in recorded if owner.get(links.number_of(i) or "", place) != place}
        chat_ids = sorted(recorded - person.matching - set(unavailable) - elsewhere)
        labeled_ids = sorted(recorded.intersection(labeled) - person.matching - elsewhere)
        ranked.append(Ranked(person, standing_of(own, now), tuple(chat_ids), tuple(labeled_ids)))
    ranked.sort(key=lambda entry: (-entry.score, entry.person.label))
    return ranked, unowned
