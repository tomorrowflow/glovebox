"""Ranking people by how recently and how steadily the operator wrote to them.

A **contact day** is a distinct (channel, calendar day in UTC) with at least one message the
operator sent to the person; the events of all the person's identities count. Each contact day
scores `0.5 ** (age_days / 365)`, a half-life of one year, and a person's score is the sum over
the contact days inside the window. A person is eligible with at least `MIN_CONTACT_DAYS` of
them and at least one message received from them, on any channel, inside the window (the
two-way rule: someone who never answers is not a contact).
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from glovebox.suggest.events import Event
from glovebox.suggest.people import Resolved

MIN_CONTACT_DAYS = 3
HALF_LIFE_DAYS = 365


@dataclass(frozen=True)
class Ranked:
    person: Resolved
    score: float
    contact_days: int
    channels: tuple[str, ...]  # the channels the operator wrote on, sorted
    eligible: bool


def rank(
    people: Sequence[Resolved], events: Iterable[Event], now: datetime, window: timedelta
) -> tuple[list[Ranked], int]:
    """The people with at least one event in the window, best score first (ties by name), and
    how many people that is. Events from after `now` or before the window count for nothing."""
    start = now - window
    by_identity: dict[str, list[Event]] = defaultdict(list)
    for event in events:
        if start <= event.when <= now:
            by_identity[event.identity].append(event)
    ranked = []
    matched = 0
    for person in people:
        own = [event for identity in person.matching for event in by_identity.get(identity, ())]
        if not own:
            continue
        matched += 1
        days = {(e.channel, e.when.date()) for e in own if e.direction == "sent"}
        score = sum(0.5 ** ((now.date() - day).days / HALF_LIFE_DAYS) for _, day in days)
        answered = any(event.direction == "received" for event in own)
        ranked.append(
            Ranked(
                person,
                score,
                len(days),
                tuple(sorted({channel for channel, _ in days})),
                len(days) >= MIN_CONTACT_DAYS and answered,
            )
        )
    ranked.sort(key=lambda entry: (-entry.score, entry.person.label))
    return ranked, matched
