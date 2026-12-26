"""Marking the adopted cards of the pinned container (GLB-4.03, `docs/prd/contacts-sync.md`, "The
narrow change to the no-update contract" and "The handover").

This is where the sidecar first changes a card that exists, and what it changes is one date: the
mark `added by Glovebox` (`CardUpdater.add_marker`). Everything that decides is here, over the
updater and the book and so over fakes in the tests, and **no save is assumed all or nothing**
(GLB-3.07):

1. the book is read afresh, and a card that carries the mark already is never marked again,
   whoever put it there;
2. each card is **one save of its own**, and before it the card must still be **due**: adopted, in
   the pinned container and unmarked on the read just made, by the rule of the plan
   (`handover.cards_to_mark`, over every container read, since an identity another container's
   card shares adopts neither), so that a card that stopped qualifying since the plan was shown is
   not marked; the guard of a test container is checked on a fresh listing
   (`live.pinned_container`), so that every save is made for the pinned container;
3. the book is read again, and the card is looked for by its identifier: it is marked when it now
   carries the mark and is, in every field the reader sees, the card it was before. **What is there
   decides and never what a save answered**: a save that answered no and did it counts, a save
   that answered yes and did nothing, one that changed anything else, one that raised and one that
   did part of it stop the run;
4. **the first failure stops the run**, which says how many cards are marked. The read after one
   save is the read before the next, so that a run is one read for each card and one more.

A run that is interrupted, or stops, leaves marked cards that stay marked and unmarked ones that the
next run offers again: nothing is remembered but what the cards say. Taking a card back is the
operator's, by deleting its date in Contacts.
"""

from collections.abc import Callable, Collection, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date

from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import NotInstalled, StoredCard
from glovebox.contacts.group_book import GroupBook, GroupRead
from glovebox.contacts.handover import ToMark
from glovebox.contacts.live import pinned_container
from glovebox.contacts.updater_api import CardUpdater, UpdaterFailed

type UpdaterFactory = Callable[[], CardUpdater]


@dataclass(frozen=True)
class Marked:
    """What a run did, in counts: `marked` cards are marked and read back, `skipped` carried the
    mark already, and `stopped` is why the run ended before its last card, or None."""

    marked: int
    wanted: int
    skipped: int = 0
    stopped: Refusal | None = None


class CardMarker:
    def __init__(self, config: ContactsConfig, book: GroupBook, factory: UpdaterFactory) -> None:
        self._config = config
        self._book = book
        self._factory = factory

    def mark(
        self, cards: Sequence[ToMark], *, day: date, due: Callable[[GroupRead], Collection[ToMark]]
    ) -> Marked:
        """Mark `cards`, one save each, in the pinned container, and read each back. `due` says,
        for a read, which cards may be marked now (`handover.cards_to_mark`: adopted, in the
        pinned container, unmarked); a card that is not among them on the read before its save is
        not marked and stops the run, so that a card that stopped being adopted since the plan was
        shown (an earlier save, or the operator, changed the book) is never marked. A refusal of
        the read itself (the permission, the pin) is raised before anything is saved."""
        try:
            updater = self._factory()
        except NotInstalled:
            raise BookRefused(Refusal.NO_READER) from None
        read = self._book.read()
        marked = skipped = 0
        for card in cards:
            before = _held(read).get(card.identifier)
            if before is None:
                return Marked(marked, len(cards), skipped, Refusal.MARKS_STOPPED)
            if before.card.marked:
                skipped += 1
                continue
            if card.identifier not in {each.identifier for each in due(read)}:
                return Marked(marked, len(cards), skipped, Refusal.MARKS_STOPPED)
            try:
                pinned = pinned_container(updater.containers(), self._config)
                # The answer of the save, and an error of the framework, are not looked at: the
                # read after it decides, so that a save that did its work and said no is not a
                # failure, and one that said yes and did not is.
                with suppress(UpdaterFailed):
                    updater.add_marker(pinned.identifier, card.identifier, day)
                read = self._book.read()
            except UpdaterFailed:
                return Marked(marked, len(cards), skipped, Refusal.ENUMERATION)
            except BookRefused as refused:
                return Marked(marked, len(cards), skipped, refused.reason)
            after = _held(read).get(card.identifier)
            if after is None or after.card != replace(before.card, marked=True):
                return Marked(marked, len(cards), skipped, Refusal.MARKS_STOPPED)
            marked += 1
        return Marked(marked, len(cards), skipped)


def _held(read: GroupRead) -> dict[str, StoredCard]:
    """The cards of the pinned container as stored, by identifier."""
    return {stored.identifier: stored for stored in read.cards if stored.container == read.pinned}
