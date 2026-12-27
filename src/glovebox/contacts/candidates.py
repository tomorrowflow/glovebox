"""Candidates: who is offered a card in `Glovebox: to confirm`, who confirms one, and whose a
nameless card is (GLB-4.04, `docs/prd/contacts-sync.md`, "Candidates" and "Confirming a candidate").

Everything here is a pure function of its arguments: no Contacts, no database, no terminal.

A **candidate** is an unmatched identity (`suggest/unmatched.py`: the identities of one number are
one) with a number or an address a card can hold, on no card and with no label, that had a
**two-way exchange** inside the last 90 days (the operator wrote on at least one day, and a message
came back) and is not in the written record. They are offered best score first, at most
`NEW_CANDIDATES_PER_RUN` in a run and so that at most `WAITING_LIMIT` wait.

**The record is the authority**, never the marker: a candidate is confirmed only where the gate's
written record says the sync offered one of its identities and it is still waiting
(`settle`). A marked card of somebody else's, in `Glovebox`, that the record does not know is never
labeled. A card named only in the hint has no name (`card_label` reads the given name, the family
name and the organization), so it is not confirmed.

**Whose a nameless card is** is decided from what is on the card and the gate alone, so that it
holds after a restart and no token held in memory is needed (`owned_candidate`, `owned_group`): the
card carries the marker, has no name, and every number and address it holds has a candidate record
in the gate that is still live; the group `Glovebox: to confirm` is the sync's only where every
member is such a card. A marked nameless card with no record, or a group of that name with a
member that is not proven, is a lookalike and is left alone.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import Enum

from glovebox.access import CONTACTS_ORIGIN
from glovebox.contacts.card import Card, card_label, card_name
from glovebox.contacts.plan import join_key
from glovebox.contacts.writer_api import is_confirm_name
from glovebox.formats import is_label
from glovebox.suggest.unmatched import Candidate, Unmatched
from glovebox.written_record import (
    CANDIDATE,
    INTENDED,
    NEW_CANDIDATES_PER_RUN,
    WAITING,
    WAITING_LIMIT,
    Written,
)

WHATSAPP_SUFFIX = "@s.whatsapp.net"
MESSENGER_SUFFIXES = (WHATSAPP_SUFFIX, "@lid")


@dataclass(frozen=True)
class Offer:
    """A candidate chosen for a card: the numbers or addresses the card will hold (one number, or
    the addresses where it has none) and the WhatsApp IDs its contact-chosen name is looked up
    under. The identities of the messengers are never put on a card."""

    identities: tuple[str, ...]
    chats: tuple[str, ...]
    score: float


def card_identities_of(candidate: Candidate) -> tuple[str, ...]:
    """What a card can hold for `candidate`: its E.164 number, or else its canonical addresses."""
    if candidate.number is not None:
        return (candidate.number,)
    return tuple(identity for identity in candidate.identities if join_key(identity) == identity)


def two_way(candidate: Candidate) -> bool:
    """The operator wrote on at least one day and something came back (the events handed in are
    those of the 90 days)."""
    return candidate.standing.contact_days >= 1 and candidate.standing.received


def offers(
    found: Unmatched,
    written: Written,
    room: int,
    retrying: Collection[str] = (),
    labeled: Collection[str] = (),
) -> list[Offer]:
    """The candidates to make a card for, best first: those of `found` a card can hold, that had a
    two-way exchange, with no record (a record of any state, `declined` included, is a candidate
    never offered again) except the identities in `retrying`, whose card a run that died before the
    save did not make, and none of whose identities, the number a messenger ID spells included, has
    a label (`labeled`). At most `room` of them and at most `NEW_CANDIDATES_PER_RUN`."""
    chosen: list[Offer] = []
    for candidate in found.candidates:
        if len(chosen) >= min(room, NEW_CANDIDATES_PER_RUN):
            break
        identities = card_identities_of(candidate)
        if not identities or not two_way(candidate):
            continue
        if any(
            written.entry(identity) is not None and identity not in retrying
            for identity in identities
        ):
            continue
        chats = {i for i in candidate.identities if i.endswith(MESSENGER_SUFFIXES)}
        if candidate.number is not None:
            chats.add(f"{candidate.number.removeprefix('+')}{WHATSAPP_SUFFIX}")
        if any(identity in labeled for identity in (*identities, *chats)):
            continue
        chosen.append(Offer(identities, tuple(sorted(chats)), candidate.standing.score))
    return chosen


def room_for(written: Written, settled_waiting: int = 0) -> int:
    """How many more candidates may wait: the 20 less those that do now, `settled_waiting` more
    being those this run found to be waiting after all."""
    return max(WAITING_LIMIT - written.waiting() - settled_waiting, 0)


class Verdict(Enum):
    """What a read says of a candidate record that is still live."""

    WAIT = "waits"
    SETTLED = (
        "recorded before the save, and a marked card of the pinned container holds it: waiting"
    )
    CONFIRM = "named and moved into Glovebox: confirmed"
    LABELED = "labeled by Contacts (merged into a card of somebody adopted): confirmed"
    CLOSED = "labeled on the terminal: closed"
    MISSING = "on no card"
    RETRY = "recorded before the save and on no card: the save is made again"
    NO_LABEL = "moved into Glovebox with no name that is a valid label: waits"


@dataclass(frozen=True)
class Holder:
    """A card that holds one identity of a candidate, as the verdict needs it."""

    identifier: str
    pinned: bool  # in the pinned container
    marked: bool
    label: str | None  # `card_label`, only where it passes the label rule
    in_glovebox: bool
    in_confirm: bool


def all_covered(holders: Sequence[Holder]) -> bool:
    """Every card is in the pinned container and carries the mark: the only cards a candidate's
    record may be settled on. A card that is not is somebody else's, or one nothing says the sync
    made."""
    return all(each.pinned and each.marked for each in holders)


def holder_of(
    identifier: str, card: Card, *, pinned: bool, in_glovebox: bool, in_confirm: bool
) -> Holder:
    label = card_label(card)
    return Holder(
        identifier,
        pinned,
        card.marked,
        label if label is not None and is_label(label) else None,
        in_glovebox,
        in_confirm,
    )


def settle(
    state: str, label_now: tuple[str, str] | None, holders: Sequence[Holder]
) -> tuple[Verdict, Holder | None]:
    """What a read says of the live candidate record whose identity is held by `holders` (the
    cards of every container that hold it) and has the label `label_now` (its text and its origin,
    as the gate will hold it after this run's changes from Contacts), None for none. `state` is
    `intended` or `waiting`."""
    if label_now is not None:
        return (Verdict.LABELED if label_now[1] == CONTACTS_ORIGIN else Verdict.CLOSED), None
    if not holders:
        return (Verdict.RETRY if state == INTENDED else Verdict.MISSING), None
    if not all_covered(holders):
        return Verdict.WAIT, None
    if len(holders) != 1:
        # Two cards hold it: nobody's to name. A record that only waits to be settled is settled
        # all the same, since a card is there for it; the rest is the operator's to clear.
        settled = state == INTENDED and not any(each.in_glovebox for each in holders)
        return (Verdict.SETTLED if settled else Verdict.WAIT), None
    [holder] = holders
    if holder.in_glovebox:
        if holder.label is None:
            return Verdict.NO_LABEL, holder
        return Verdict.CONFIRM, holder
    # The card is there, whatever the container or the operator has made of it since: a name typed
    # on the phone, a group it was taken out of. What the save made was checked when it was made.
    return (Verdict.SETTLED if state == INTENDED else Verdict.WAIT), holder


# -- whose a nameless card is, from the card and the gate alone


def owned_candidate(identities: Collection[str], card: Card, written: Written) -> bool:
    """Whether the sync made this card, by what is on it and in the gate and nothing else: it
    carries the marker, has no name, holds at least one number or address, and every number and
    address it holds has a candidate record that is still live (intended or waiting). A card that
    holds one more that the record does not know is the operator's now."""
    if not card.marked or card_name(card) is not None or not identities:
        return False
    entries = [written.entry(identity) for identity in identities]
    return all(
        entry is not None and entry.kind == CANDIDATE and entry.state in (INTENDED, WAITING)
        for entry in entries
    )


def owned_group(
    name: str, members: Collection[str], owned: Collection[str], *, may_be_empty: bool = False
) -> bool:
    """Whether the group is the sync's: it is named `Glovebox: to confirm`, or in the quoted form
    iCloud gave it (GLB-4.06), and every member is a card `owned_candidate` proved. An empty group
    of that name proves nothing (anybody can make one), unless `may_be_empty` says the caller is
    cleaning a test container."""
    if not is_confirm_name(name):
        return False
    return (bool(members) or may_be_empty) and set(members) <= set(owned)
