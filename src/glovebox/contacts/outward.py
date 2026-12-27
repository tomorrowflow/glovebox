"""Steps 4 and 5 of the sync run: the candidates the operator answered, and the gate to Contacts
(GLB-4.04, `docs/prd/contacts-sync.md`, "The sync run", "The gate to Contacts" and "The written
record").

`Outward.contribute` reads the book once more as stored (cards, `Glovebox` and `Glovebox: to
confirm` with their members), settles every live record of the gate's written record against it,
and, only where the config says `write_contacts` and the read was complete, writes to Contacts:
numbers a store ties to a person added to that person's marked card, new candidate cards, and the
duplicates groups of the conflicts a hard link found. What it hands back is what the run's one gate
transaction writes (`Contribution`: label changes, ties, the moves of the record, the digests no
card holds) and the counts. `Outward.tidy` then takes a confirmed card out of `Glovebox: to
confirm` and a hint off a card that no longer waits, after the gate was written.

**Contacts first, then the gate, and no save is assumed all or nothing.** The intent of every write
is recorded in the gate in a transaction of its own **before** the save (`Access.record_intents`),
so that a run killed between the two stores leaves a record the next run settles: a card on the
book that the record knows is joined (`waiting` or `added`), never a second card and never a card
no record knows. Each card is one save of its own, read before and after, **what is there decides
and never what a save answered**, and the first failure stops the writes of the run, which counts
it. A run that finds nothing to do writes nothing to Contacts.

A record is moved by what the book shows and by nothing else: the operator typed a name and moved a
card (`confirmed`), labeled the identity on the terminal (`closed`), or deleted the card or took the
identity off it and **two complete reads in a row, at least 10 minutes apart, found it on no card**
(`declined`, and the identity is never written again). An incomplete read declines nothing.

Output and records hold counts only: no name, number, address or identifier. The hint is read for
one candidate at a time (`sources.chosen_name`) and goes to its card and nowhere else.
"""

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from glovebox.access import CONTACTS_ORIGIN, Access, LabelChange, LabelTie
from glovebox.contacts.book import BookRead, BookRefused, Refusal
from glovebox.contacts.candidates import (
    Holder,
    Offer,
    Verdict,
    card_identities_of,
    holder_of,
    offers,
    room_for,
    settle,
)
from glovebox.contacts.card import Card
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.duplicates import Fate, find_duplicates
from glovebox.contacts.framework_api import GroupRecord, NotInstalled, StoredCard
from glovebox.contacts.group_book import GroupBook, GroupRead
from glovebox.contacts.grouping import GroupMaker
from glovebox.contacts.hardlinks import LinkPlan, facts_of, plan_links
from glovebox.contacts.identities import card_identities
from glovebox.contacts.live import pinned_container
from glovebox.contacts.marker import NOTE, marker_line
from glovebox.contacts.marking import UpdaterFactory
from glovebox.contacts.newcards import WriterFactory
from glovebox.contacts.plan import join_key
from glovebox.contacts.sources import EVENT_WINDOW_DAYS, Stores, chosen_name
from glovebox.contacts.updater_api import CardUpdater, UpdaterFailed
from glovebox.contacts.writer_api import (
    CONFIRM_GROUP_NAME,
    GROUP_NAME,
    QUOTED_CONFIRM_GROUP_NAME,
    AddCard,
    AddGroup,
    CardWriter,
    Marker,
    NewCard,
    SaveRequest,
    WriterFailed,
)
from glovebox.suggest.people import (
    card_names,
    people_of,
    resolve,
    with_whatsapp_ids,
    without_unmatched_rewrites,
)
from glovebox.suggest.ranking import in_window, rank
from glovebox.suggest.unmatched import Unmatched, find_unmatched
from glovebox.sync_record import SEEN_AFTER
from glovebox.written_record import (
    ADDED,
    ADDITION,
    CANDIDATE,
    CARDS_CHANGED_PER_RUN,
    CLOSED,
    CONFIRMED,
    DECLINED,
    INTENDED,
    LIVE,
    WAITING,
    Step,
    Written,
)

type StoresReader = Callable[[], Stores | None]

LEFT = "left"  # a card the application did not change: counted, not a stop of the run's writes
STOPPED_WORDS = {
    "container": "the pinned container was not as it was",
    "card": "a card was not as it was before the save",
    "candidate_missing": "the new candidate card was not found by its number or address",
    "candidate_twice": "the number or address of the new candidate card is on more than one card",
    "candidate_form": "the new candidate card is not as it was made",
    "save": "Contacts did not do a save",
    "group": "the group could not be found or made",
}


@dataclass(frozen=True)
class OutwardCounts:
    """What steps 4 and 5 did, in counts. `stopped` is a fixed word where a write was stopped."""

    confirmed: int = 0
    declined: int = 0
    waiting: int = 0
    no_valid_label: int = 0
    added: int = 0  # numbers added to marked cards
    candidate_cards: int = 0
    groups: int = 0
    clashes: int = 0
    not_writable: int = 0
    competing: int = 0  # numbers that links of two cards ask for, added to neither
    hint_unread: int = 0  # candidate cards made whose hint the book did not show afterwards
    unsettled: int = 0  # records `intended` that a card holds which is not marked or not pinned
    left: int = 0  # cards the application would not change (its permission, a timeout)
    stopped: str | None = None
    sources_failed: int = 0


@dataclass(frozen=True)
class Contribution:
    """What the outward steps add to the run's gate transaction, and what they did."""

    changes: tuple[LabelChange, ...] = ()
    ties: tuple[LabelTie, ...] = ()
    steps: tuple[Step, ...] = ()
    missing: tuple[str, ...] | None = ()  # digests; None after a read that was not complete
    seen: tuple[str, ...] = ()
    counts: OutwardCounts = field(default_factory=OutwardCounts)
    active: bool = False  # steps 4 and 5 ran at all


@dataclass(frozen=True)
class Scene:
    """One read of the book as stored, with the lookups the steps need, computed once."""

    read: GroupRead
    stored: tuple[StoredCard, ...]  # readable, every container
    identities: Mapping[str, frozenset[str]]  # stored identifier -> its card identities
    holders: Mapping[str, tuple[StoredCard, ...]]  # identity -> the cards that hold it
    glovebox: frozenset[str]  # identifiers of the members of `Glovebox`
    confirm: frozenset[str]  # ... of every group of `confirm_groups`
    # The groups that are the sync's `Glovebox: to confirm`, in the order of their identifiers (see
    # `Scene.of`).
    confirm_groups: tuple[GroupRecord, ...]

    @classmethod
    def of(cls, read: GroupRead, country_code: str | None, written: Written) -> "Scene":
        """The book as stored. A group is the sync's `Glovebox: to confirm` when it has exactly
        that name, or the quoted form iCloud gave it (GLB-4.06) and every member is a card the
        sync made: a marked card of which every number and address has a candidate record of any
        state (a card the operator has named since is still one, until the sync takes it out; one
        that holds a number of its own is not). A quoted group that holds any other card is
        somebody's own group, and is left alone. An empty one is adopted, as an empty group of
        the exact name always was: only the sync names a group so."""
        stored = tuple(each for each in read.cards if each.card.problem is None)
        identities: dict[str, frozenset[str]] = {}
        holders: dict[str, list[StoredCard]] = {}
        for each in stored:
            found = frozenset(
                item.value
                for item in card_identities(each.card, country_code)
                if join_key(item.value) == item.value
            )
            identities[each.identifier] = found
            for identity in found:
                holders.setdefault(identity, []).append(each)
        made = {
            each.identifier
            for each in stored
            if each.card.marked
            and identities[each.identifier]
            and all(
                (entry := written.entry(identity)) is not None and entry.kind == CANDIDATE
                for identity in identities[each.identifier]
            )
        }
        confirm_groups = tuple(
            sorted(
                (
                    group
                    for group in read.named
                    if group.name == CONFIRM_GROUP_NAME
                    or (
                        group.name == QUOTED_CONFIRM_GROUP_NAME
                        and read.members.get(group.identifier, frozenset()) <= made
                    )
                ),
                key=lambda group: group.identifier,
            )
        )
        return cls(
            read,
            stored,
            identities,
            {identity: tuple(cards) for identity, cards in holders.items()},
            _members(read, GROUP_NAME),
            frozenset().union(
                *(read.members.get(group.identifier, frozenset()) for group in confirm_groups)
            ),
            confirm_groups,
        )

    @property
    def confirm_target(self) -> str | None:
        """The group a new candidate card goes in: the one group of the exact name (two of them
        are two groups somebody made: None, and the writes stop), or where there is none the
        quoted one with the lowest identifier (each is proven the sync's own, and iCloud renames
        a group again after every edit on the phone, so the group it quoted last time may be the
        only kind left). None too where there is no group at all: one is made then."""
        exact = [group for group in self.confirm_groups if group.name == CONFIRM_GROUP_NAME]
        if exact:
            return exact[0].identifier if len(exact) == 1 else None
        return self.confirm_groups[0].identifier if self.confirm_groups else None

    def holder(self, identity: str) -> list[Holder]:
        return [
            holder_of(
                each.identifier,
                each.card,
                pinned=each.container == self.read.pinned,
                in_glovebox=each.identifier in self.glovebox,
                in_confirm=each.identifier in self.confirm,
            )
            for each in self.holders.get(identity, ())
        ]

    def card(self, identifier: str) -> StoredCard | None:
        return next((each for each in self.stored if each.identifier == identifier), None)


def _members(read: GroupRead, name: str) -> frozenset[str]:
    return frozenset(
        member
        for group in read.named
        if group.name == name
        for member in read.members.get(group.identifier, frozenset())
    )


class Outward:
    """Steps 4 and 5 for one config: the book as stored (`GroupBook`), the writers (made only
    when a card is to be written) and the message stores (read only when a card might be)."""

    def __init__(
        self,
        config: ContactsConfig,
        book: GroupBook,
        writer: WriterFactory,
        updater: UpdaterFactory,
        stores: StoresReader,
    ) -> None:
        self._config = config
        self._book = book
        self._writer = writer
        self._updater = updater
        self._stores = stores

    @property
    def writes(self) -> bool:
        """Whether the config lets the sync write to Contacts at all."""
        return self._config.write_contacts

    # -- step 4 and 5

    def wanted(self, written: Written) -> bool:
        """Whether the book as stored needs to be read at all: the config writes to Contacts, or
        the gate has a record the sync still watches."""
        return self._config.write_contacts or any(
            each.state in LIVE for each in written.entries.values()
        )

    def seen(self, written: Written, read: BookRead, country_code: str | None) -> tuple[str, ...]:
        """The digests of the live records that a card of an incomplete read holds: the first miss
        of each is forgotten, since a read that is not the whole book cannot say it is gone."""
        found = {
            written.digest(item.value)
            for card in read.cards
            if card.problem is None
            for item in card_identities(card, country_code)
        }
        return tuple(
            sorted(
                each.digest
                for each in written.entries.values()
                if each.state in LIVE and each.digest in found
            )
        )

    def contribute(
        self,
        access: Access,
        written: Written,
        *,
        now: datetime,
        country_code: str | None,
        changes: Sequence[LabelChange],
    ) -> Contribution:
        """Settle every live record and, where the config says so, write to Contacts. `changes` are
        the label changes of step 3 that this run will write, which the steps read as already made.
        A refusal of the book is raised (`BookRefused`) before anything is saved."""
        scene = Scene.of(self._reading(), country_code, written)
        labels = _labels_after(access, changes)
        ties = access.contact_ties()
        steps: dict[str, Step] = {}
        made: dict[str, LabelChange] = {}
        new_ties: list[LabelTie] = []
        missing: list[str] = []
        counts = _Tally()
        retry: list[str] = []
        self._settle_candidates(written, scene, labels, now, steps, made, missing, counts, retry)
        self._watch_additions(written, scene, now, steps, missing, counts)
        if self._config.write_contacts:
            self._write(
                access,
                written,
                scene,
                labels,
                ties,
                now=now,
                country_code=country_code,
                retry=retry,
                steps=steps,
                made=made,
                new_ties=new_ties,
                counts=counts,
            )
        waiting = _waiting_after(written, steps)
        return Contribution(
            changes=tuple(made.values()),
            ties=tuple(new_ties),
            steps=tuple(steps.values()),
            missing=tuple(sorted(set(missing) - {s.digest for s in steps.values()})),
            counts=counts.freeze(waiting),
            active=True,
        )

    # -- step 4: the candidates the operator answered

    def _settle_candidates(
        self,
        written: Written,
        scene: Scene,
        labels: Mapping[str, tuple[str, str]],
        now: datetime,
        steps: dict[str, Step],
        made: dict[str, LabelChange],
        missing: list[str],
        counts: "_Tally",
        retry: list[str],
    ) -> None:
        by_digest = {written.digest(identity): identity for identity in scene.holders}
        for entry in sorted(written.entries.values(), key=lambda each: each.digest):
            if entry.kind != CANDIDATE or entry.state not in (INTENDED, WAITING):
                continue
            if entry.digest in steps:
                continue
            identity = by_digest.get(entry.digest)
            held = scene.holder(identity) if identity is not None else []
            verdict, holder = settle(entry.state, labels.get(identity or ""), held)
            if verdict is Verdict.CONFIRM and holder is not None:
                self._confirm(written, scene, holder, labels, steps, made)
                counts.confirmed += 1
            elif verdict in (Verdict.LABELED, Verdict.CLOSED):
                target = CONFIRMED if verdict is Verdict.LABELED else CLOSED
                steps[entry.digest] = Step(entry.digest, CANDIDATE, entry.state, target)
                counts.confirmed += verdict is Verdict.LABELED
            elif verdict is Verdict.SETTLED:
                steps[entry.digest] = Step(entry.digest, CANDIDATE, INTENDED, WAITING)
            elif entry.state == INTENDED and not all(each.pinned and each.marked for each in held):
                counts.unsettled += 1  # a card holds it that no mark says the sync made
            elif verdict is Verdict.NO_LABEL:
                counts.no_valid_label += 1
            elif verdict is Verdict.RETRY:
                retry.append(entry.digest)
            elif verdict is Verdict.MISSING:
                missing.append(entry.digest)
                if _missed_twice(written, entry.digest, now):
                    steps[entry.digest] = Step(entry.digest, CANDIDATE, WAITING, DECLINED)
                    counts.declined += 1

    def _confirm(
        self,
        written: Written,
        scene: Scene,
        holder: Holder,
        labels: Mapping[str, tuple[str, str]],
        steps: dict[str, Step],
        made: dict[str, LabelChange],
    ) -> None:
        """Label every number and address of the card that has none with the card's name (origin
        `contacts`) and move the records of the card to `confirmed`."""
        assert holder.label is not None
        for identity in sorted(scene.identities[holder.identifier]):
            entry = written.entry(identity)
            alone = len(scene.holders[identity]) == 1  # a number on two cards keeps its label
            if alone and identity not in labels and identity not in made:
                made[identity] = LabelChange(identity, None, holder.label, CONTACTS_ORIGIN)
            if entry is not None and entry.kind == CANDIDATE and entry.state in (INTENDED, WAITING):
                steps[entry.digest] = Step(entry.digest, CANDIDATE, entry.state, CONFIRMED)

    def _watch_additions(
        self,
        written: Written,
        scene: Scene,
        now: datetime,
        steps: dict[str, Step],
        missing: list[str],
        counts: "_Tally",
    ) -> None:
        """An addition the sync made that no card holds now is a miss; the second complete read,
        at least 10 minutes later, declines it, and it is never written again."""
        for entry in written.entries.values():
            if entry.kind != ADDITION or entry.state != ADDED:
                continue
            if any(written.digest(identity) == entry.digest for identity in scene.holders):
                continue
            missing.append(entry.digest)
            if _missed_twice(written, entry.digest, now):
                steps[entry.digest] = Step(entry.digest, ADDITION, ADDED, DECLINED)
                counts.declined += 1

    # -- step 5: the gate to Contacts

    def _reading(self) -> GroupRead:
        return self._book.read(with_members=True, with_named=(GROUP_NAME, CONFIRM_GROUP_NAME))

    def _write(
        self,
        access: Access,
        written: Written,
        scene: Scene,
        labels: Mapping[str, tuple[str, str]],
        ties: Sequence[tuple[str, str]],
        *,
        now: datetime,
        country_code: str | None,
        retry: Sequence[str],
        steps: dict[str, Step],
        made: dict[str, LabelChange],
        new_ties: list[LabelTie],
        counts: "_Tally",
    ) -> None:
        stores = self._stores()
        if stores is not None:
            counts.sources_failed = stores.failed
        if stores is None or not stores.usable:
            return
        links = plan_links(
            scene.stored,
            scene.read.pinned,
            labels,
            ties,
            facts_of(stores.links),
            written,
            country_code,
        )
        counts.clashes, counts.not_writable = links.clashes, links.not_writable
        counts.competing = links.competing
        self._gate_only_links(links, labels, written, steps, made, new_ties, counts)
        if self._add_numbers(
            access, written, links, labels, steps, made, new_ties, counts, country_code
        ):
            if links.additions:
                # What the additions changed: a number just put on a card is on a card now, and the
                # intents recorded for it are in the record.
                written = access.written()
                scene = Scene.of(self._reading(), country_code, written)
            self._offer_candidates(
                access, written, scene, labels, stores, now, country_code, retry, steps, counts
            )
        if counts.stopped is None:
            self._group_conflicts(scene, links, labels, ties, country_code, counts)

    def _gate_only_links(
        self,
        links: LinkPlan,
        labels: Mapping[str, tuple[str, str]],
        written: Written,
        steps: dict[str, Step],
        made: dict[str, LabelChange],
        new_ties: list[LabelTie],
        counts: "_Tally",
    ) -> None:
        for link in links.labeled:
            if link.identity not in made:
                made[link.identity] = LabelChange(link.identity, None, link.label, CONTACTS_ORIGIN)
                new_ties.append(LabelTie(link.identity, link.number, link.label))
        for identity, number in links.second_ties:
            held = labels.get(identity)
            if held is not None:
                new_ties.append(LabelTie(identity, number, held[0]))
        for link in links.settled:
            self._label_number(link.identity, link.number, link.label, labels, made, new_ties)
            entry = written.entry(link.number)
            if entry is not None:
                steps.setdefault(entry.digest, Step(entry.digest, ADDITION, INTENDED, ADDED))

    def _label_number(
        self,
        identity: str,
        number: str,
        label: str,
        labels: Mapping[str, tuple[str, str]],
        made: dict[str, LabelChange],
        new_ties: list[LabelTie],
    ) -> None:
        """Label `number` with the card's label and tie `identity` to it, in this run's gate write.
        `identity` is labeled, or the tie is not written."""
        if number not in made:
            held = labels.get(number)
            if held is None:
                made[number] = LabelChange(number, None, label, CONTACTS_ORIGIN)
            elif held[0] == label:
                made[number] = LabelChange(number, label, label, CONTACTS_ORIGIN, held[1])
        held_label = (
            labels[identity][0]
            if identity in labels
            else made[identity].label
            if identity in made
            else None
        )
        if held_label is not None:
            new_ties.append(LabelTie(identity, number, held_label))

    def _add_numbers(
        self,
        access: Access,
        written: Written,
        links: LinkPlan,
        labels: Mapping[str, tuple[str, str]],
        steps: dict[str, Step],
        made: dict[str, LabelChange],
        new_ties: list[LabelTie],
        counts: "_Tally",
        country_code: str | None,
    ) -> bool:
        """Add the numbers a store ties to a person to that person's marked card, one save for each
        card (at most `CARDS_CHANGED_PER_RUN`), read before and after. False where a write stopped
        the run's writes."""
        by_card: dict[str, list[str]] = {}
        anchors: dict[str, set[str]] = {}
        tied: dict[str, set[str]] = {}
        for link in links.additions:
            assert link.card is not None
            if link.number not in by_card.setdefault(link.card, []):
                by_card[link.card].append(link.number)
            anchors.setdefault(link.card, set()).update(link.anchors)
            tied.setdefault(link.card, set()).update(link.tied)
        wanted = dict(list(by_card.items())[:CARDS_CHANGED_PER_RUN])
        if not wanted:
            return True
        fresh = [
            Step(written.digest(number), ADDITION, None, INTENDED)
            for numbers in wanted.values()
            for number in numbers
            if written.entry(number) is None
        ]
        access.record_intents(fresh)
        updater = self._updater_or_refused()
        for card, numbers in wanted.items():
            outcome = self._add_to_card(
                updater, card, numbers, anchors[card], tied[card], country_code, written
            )
            if outcome == LEFT:
                counts.left += 1  # the application did not do it: the card is left as it is
                continue
            if outcome is not None:
                counts.stopped = outcome
                return False
            for link in links.additions:
                if link.card != card:
                    continue
                entry = written.entry(link.number)
                steps[written.digest(link.number)] = Step(
                    written.digest(link.number),
                    ADDITION,
                    entry.state if entry is not None else INTENDED,
                    ADDED,
                )
                self._label_number(link.identity, link.number, link.label, labels, made, new_ties)
            counts.added += len(numbers)
        return True

    def _add_to_card(
        self,
        updater: CardUpdater,
        card: str,
        numbers: Sequence[str],
        anchors: Collection[str],
        tied: Collection[str],
        country_code: str | None,
        written: Written,
    ) -> str | None:
        """One card: the book is read afresh and the card must be one card of the pinned
        container, marked, still found by each of `anchors` (what tied the person to it) and by
        no other card, none of the other identities `tied` to the person on any other card, with
        none of `numbers` on any card; one save; the book is read again and
        the card must hold what it did and its numbers and addresses and fields as they were. None
        when it is so, `LEFT` when the application did not change the card (its permission to
        control Contacts, a timeout: the card is counted and left, never written another way), else
        the fixed word of what was not."""
        before = self._reading()
        fresh = Scene.of(before, country_code, written)
        held = fresh.card(card)
        if (
            held is None
            or held.container != before.pinned
            or not held.card.marked
            or any(fresh.holders.get(number) for number in numbers)
            or not anchors
            or any(
                [each.identifier for each in fresh.holders.get(a, ())] != [card] for a in anchors
            )
            or any(each.identifier != card for key in tied for each in fresh.holders.get(key, ()))
        ):
            return "card"
        try:
            pinned = pinned_container(updater.containers(), self._config)
            with suppress(UpdaterFailed):
                updater.add_identities(pinned.identifier, card, numbers, ())
        except (BookRefused, UpdaterFailed):
            return "container"
        now_held = Scene.of(self._reading(), country_code, written).card(card)
        if now_held is not None and now_held.card == held.card:
            return LEFT
        if now_held is None or not _only_added(held.card, now_held.card, numbers, country_code):
            return "card"
        return None

    def _offer_candidates(
        self,
        access: Access,
        written: Written,
        scene: Scene,
        labels: Mapping[str, tuple[str, str]],
        stores: Stores,
        now: datetime,
        country_code: str | None,
        retry: Sequence[str],
        steps: dict[str, Step],
        counts: "_Tally",
    ) -> None:
        settled_waiting = sum(1 for each in steps.values() if each.to == WAITING)
        leaving = sum(1 for each in steps.values() if each.to in (CONFIRMED, CLOSED, DECLINED))
        room = room_for(written, settled_waiting - leaving)
        found = _unmatched(scene, stores, labels, now, country_code)
        retrying = _intended_without_card(found, written, retry)
        chosen = offers(found, written, room, retrying, labels.keys())
        if not chosen:
            return
        group = scene.confirm_target
        if group is None and scene.confirm_groups:
            counts.stopped = "group"  # two of the exact name: none is chosen, none is made
            return
        writer = self._writer_or_refused()
        day = now.date()
        for offer in chosen:
            fresh = [
                Step(written.digest(identity), CANDIDATE, None, INTENDED)
                for identity in offer.identities
                if written.entry(identity) is None
            ]
            hint = chosen_name(stores, offer.chats)
            access.record_intents(fresh)
            group = group or self._make_confirm_group(writer)
            if group is None:
                counts.stopped = "group"
                return
            if not self._make_card(writer, offer, hint, group, day):
                counts.stopped = "save"
                return
            after = Scene.of(self._reading(), country_code, written)
            identifier, stopped = _candidate_card(after, offer)
            if stopped is not None:
                counts.stopped = stopped
                return
            assert identifier is not None
            if hint is not None and not _hint_read(self._book, identifier):
                # The card is the sync's own without it; a container that does not give the hint
                # back must not stop a correct save (the first iCloud write, GLB-4.06).
                counts.hint_unread += 1
            for step in fresh:
                steps[step.digest] = Step(step.digest, CANDIDATE, INTENDED, WAITING)
            for digest in (written.digest(i) for i in offer.identities if written.entry(i)):
                steps.setdefault(digest, Step(digest, CANDIDATE, INTENDED, WAITING))
            counts.candidate_cards += 1

    def _make_confirm_group(self, writer: CardWriter) -> str | None:
        """The group `Glovebox: to confirm`, found or made by a save of its own and listed again:
        two or none stop the writes."""
        pin = self._config.container
        try:
            named = [g.identifier for g in writer.groups(pin) if g.name == CONFIRM_GROUP_NAME]
            if not named:
                pinned_container(writer.containers(), self._config)
                writer.save(SaveRequest(pin, (AddGroup(CONFIRM_GROUP_NAME),)))
                named = [g.identifier for g in writer.groups(pin) if g.name == CONFIRM_GROUP_NAME]
        except (BookRefused, WriterFailed):
            return None
        return named[0] if len(named) == 1 else None

    def _make_card(
        self, writer: CardWriter, offer: Offer, hint: str | None, group: str, day: date
    ) -> bool:
        """One save: the card with no name, the numbers or addresses, the mark and the hint, in
        the group. False where it could not be made; what is there is read afterwards."""
        numbers = tuple(i for i in offer.identities if i.startswith("+"))
        emails = tuple(i for i in offer.identities if not i.startswith("+"))
        mark = Marker(note=marker_line(day)) if self._config.marker == NOTE else Marker(day=day)
        card = NewCard("", "", numbers, emails, mark, hint)
        try:
            pinned_container(writer.containers(), self._config)
            writer.save(SaveRequest(self._config.container, (AddCard(card, group),)))
        except (BookRefused, WriterFailed):
            return False
        return True

    def _group_conflicts(
        self,
        scene: Scene,
        links: LinkPlan,
        labels: Mapping[str, tuple[str, str]],
        ties: Sequence[tuple[str, str]],
        country_code: str | None,
        counts: "_Tally",
    ) -> None:
        """A duplicates group for each set of cards a hard link joins that no group holds yet (two
        of its cards), under the next free number. No label changes and no card; a group is never
        removed."""
        if not links.conflicts:
            return
        joined = [*ties, *links.second_ties, *links.joins]
        plan = find_duplicates(scene.read, labels.keys(), joined, country_code)
        held = tuple(
            scene.read.members.get(group.identifier, frozenset()) for group in scene.read.earlier
        )
        wanted = [
            each
            for each in plan.sets
            if each.fate is Fate.GROUP
            and any(
                pair <= {member.identifier for member in each.members} for pair in links.conflicts
            )
            and not any(len({m.identifier for m in each.here} & group) >= 2 for group in held)
        ]
        if not wanted:
            return
        maker = GroupMaker(self._config, self._book, self._updater)
        done = maker.make([each.group for each in wanted], [g.name for g in scene.read.earlier])
        counts.groups += done.created

    # -- after the gate was written

    def tidy(self, access: Access, *, country_code: str | None) -> int:
        """Take a card out of `Glovebox: to confirm` once its candidate is confirmed or closed, and
        a hint off a card that no longer waits: after the gate's write, so that a run that dies in
        between is finished by the next (a card with a hint and a final record is found again).
        The call count of what was changed; a call that fails ends the tidy."""
        written = access.written()
        scene = Scene.of(self._reading(), country_code, written)
        by_digest = {written.digest(identity): identity for identity in scene.holders}
        final: set[str] = set()  # cards whose candidate is confirmed or closed
        waiting: set[str] = set()  # cards that hold an identity a live record watches
        for entry in written.entries.values():
            identity = by_digest.get(entry.digest)
            if identity is None or entry.kind != CANDIDATE:
                continue
            cards = {each.identifier for each in scene.holders[identity]}
            if entry.state in (INTENDED, WAITING):
                waiting |= cards
            elif entry.state in (CONFIRMED, CLOSED):
                final |= cards
        leaving = sorted((final & scene.confirm) - waiting)
        carriers = (scene.confirm | final) - waiting
        try:
            hinted = sorted(self._book.hinted(carriers)) if carriers else []
        except BookRefused:
            return 0
        if not leaving and not hinted:
            return 0
        updater = self._updater_or_refused()
        # A card leaves each of the sync's groups that holds it (an earlier run may have made a
        # second one, which is read as one: `Scene.confirm_groups`).
        calls: list[tuple[str, str | None]] = [  # (card, the group it leaves; None: its hint goes)
            (card, group.identifier)
            for group in scene.confirm_groups
            for card in leaving
            if card in scene.read.members.get(group.identifier, frozenset())
        ]
        calls += [(card, None) for card in hinted]
        done = 0
        for card, group in calls:
            try:
                pin = pinned_container(updater.containers(), self._config).identifier
                if group is not None:
                    saved = updater.leave_group(pin, group, card)
                else:
                    saved = updater.remove_hint(pin, card)
            except (BookRefused, UpdaterFailed):
                break  # a call that fails ends the tidy: the next run finds the rest
            if not saved.ok:
                break
            done += 1
        return done

    # -- helpers

    def _writer_or_refused(self) -> CardWriter:
        try:
            return self._writer()
        except NotInstalled:
            raise BookRefused(Refusal.NO_READER) from None

    def _updater_or_refused(self) -> CardUpdater:
        try:
            return self._updater()
        except NotInstalled:
            raise BookRefused(Refusal.NO_READER) from None


class _Tally:
    """The counts of a run while it is made, frozen into `OutwardCounts` at the end."""

    def __init__(self) -> None:
        self.confirmed = self.declined = self.no_valid_label = self.added = 0
        self.candidate_cards = self.groups = self.left = 0
        self.clashes = self.not_writable = self.competing = self.sources_failed = 0
        self.hint_unread = self.unsettled = 0
        self.stopped: str | None = None

    def freeze(self, waiting: int) -> OutwardCounts:
        return OutwardCounts(
            confirmed=self.confirmed,
            declined=self.declined,
            waiting=waiting,
            no_valid_label=self.no_valid_label,
            added=self.added,
            candidate_cards=self.candidate_cards,
            groups=self.groups,
            left=self.left,
            clashes=self.clashes,
            not_writable=self.not_writable,
            competing=self.competing,
            hint_unread=self.hint_unread,
            unsettled=self.unsettled,
            stopped=self.stopped,
            sources_failed=self.sources_failed,
        )


def _labels_after(access: Access, changes: Iterable[LabelChange]) -> dict[str, tuple[str, str]]:
    """The labels the gate holds, as the run's own changes of step 3 leave them."""
    labels = {
        identity: (label, origin) for identity, label, origin in access.contact_label_origins()
    }
    for change in changes:
        if change.label is None:
            labels.pop(change.contact, None)
        else:
            labels[change.contact] = (change.label, change.origin)
    return labels


def _missed_twice(written: Written, digest: str, now: datetime) -> bool:
    first = written.first_missed.get(digest)
    return first is not None and now - first >= SEEN_AFTER


def _waiting_after(written: Written, steps: Mapping[str, Step]) -> int:
    """The candidate records that wait once `steps` are applied."""
    states = {entry.digest: entry for entry in written.entries.values() if entry.kind == CANDIDATE}
    waiting = {digest for digest, entry in states.items() if entry.state == WAITING}
    for digest, step in steps.items():
        if step.kind != CANDIDATE:
            continue
        (waiting.add if step.to == WAITING else waiting.discard)(digest)
    return len(waiting)


def _only_added(before: Card, after: Card, numbers: Collection[str], code: str | None) -> bool:
    """The card is as it was, with the numbers added and nothing else: its names, nickname and mark
    are the same, every number it held is still there (as a multiset, wherever the application
    put the new number: it puts it first) and its addresses are as they were, exactly as many
    numbers were added as were asked for, and the identities it holds now are those it held and
    those added."""
    if replace(after, numbers=before.numbers, emails=before.emails) != before:
        return False
    kept = Counter(before.numbers) <= Counter(after.numbers)
    added = sum((Counter(after.numbers) - Counter(before.numbers)).values())
    if not kept or added != len(numbers) or after.emails != before.emails:
        return False
    held = {item.value for item in card_identities(before, code)}
    now = {item.value for item in card_identities(after, code)}
    return now == held | set(numbers)


def _unmatched(
    scene: Scene,
    stores: Stores,
    labels: Mapping[str, tuple[str, str]],
    now: datetime,
    country_code: str | None,
) -> Unmatched:
    """The unmatched identities of the 90 days, by the rules of `label suggest`: names none."""
    cards = [each.card for each in scene.stored]
    plain = {identity: label for identity, (label, _) in labels.items()}
    people, _ = people_of(cards, country_code)
    known = stores.known_ids
    events = list(stores.events)
    found_identities = known | {event.identity for event in events}
    found_identities |= {n for e in events if (n := stores.links.number_of(e.identity))}
    resolution = resolve(
        without_unmatched_rewrites(with_whatsapp_ids(people, known), found_identities), plain
    )
    on_cards = frozenset(resolution.shared).union(
        *(person.matching for person in resolution.people)
    )
    window = timedelta(days=EVENT_WINDOW_DAYS)
    _, unowned = rank(
        resolution.people,
        in_window(events, now, window),
        now,
        stores.links,
        plain.keys() | on_cards,
        plain.keys(),
    )
    return find_unmatched(
        unowned, stores.links, plain, on_cards, card_names(cards, country_code), now, {}
    )


def _intended_without_card(found: Unmatched, written: Written, retry: Sequence[str]) -> set[str]:
    """The identities of this run's candidates whose record says intended and whose card the run
    that recorded it did not make."""
    return {
        identity
        for candidate in found.candidates
        for identity in card_identities_of(candidate)
        if written.digest(identity) in retry
    }


def _candidate_card(scene: Scene, offer: Offer) -> tuple[str | None, str | None]:
    """The identifier of the card the sync made for `offer`, or else the stop word (a key of
    `STOPPED_WORDS`) of the part that is not as it was made. Every identity of the offer is on
    exactly one card, the same card for all, which is in the pinned container, carries the mark and
    has no name. That is all it is the sync's own by; the hint is no proof of it (`_hint_read`)."""
    cards = {
        each.identifier for identity in offer.identities for each in scene.holders.get(identity, ())
    }
    if not cards or any(not scene.holders.get(i) for i in offer.identities):
        return None, "candidate_missing"
    if len(cards) != 1 or any(len(scene.holders[i]) != 1 for i in offer.identities):
        return None, "candidate_twice"
    [identifier] = cards
    held = scene.card(identifier)
    if held is None or held.container != scene.read.pinned or not held.card.marked:
        return None, "candidate_form"
    if held.card.given_name or held.card.family_name or held.card.organization:
        return None, "candidate_form"
    return identifier, None


def _hint_read(book: GroupBook, identifier: str) -> bool:
    """Whether the book, read once more, shows the hint on the card: a failed read is no."""
    with suppress(BookRefused):
        return identifier in book.hinted({identifier})
    return False
