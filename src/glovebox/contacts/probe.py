"""The operator-run probe of the Contacts framework: its writer and its steps (GLB-3.01).

`scripts/contacts_probe.py` runs it on the Mac mini, in the operator's own login, to settle what
the spec (docs/prd/contacts-source-of-truth.md) takes from knowledge of macOS: the permission
prompt, the statuses, the containers, whether a note or a labeled date can carry the marker, what
a failed save leaves behind, what deleting a group does, and how a merge shows. The commands
around the steps are in `probe_commands.py`, the records and what is printed in `probe_model.py`.

Writes go to one container the operator names, and only after `check_test_container` passes on a
fresh listing before every save; every save names that container, never the framework's default.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from glovebox.contacts.candidates import owned_candidate, owned_group
from glovebox.contacts.card import Card
from glovebox.contacts.guard import ContainerRecord, GuardRefused, check_test_container
from glovebox.contacts.identities import card_identities
from glovebox.contacts.marker import MARKER_WORDS, marker_line
from glovebox.contacts.probe_model import (
    AddCard,
    AddGroup,
    AddMember,
    AddRelation,
    AppendDate,
    AppendPhone,
    Backend,
    BackendFailure,
    CardKeys,
    CardRecord,
    DateField,
    DeleteCard,
    DeleteGroup,
    GroupRecord,
    Operation,
    Person,
    RelationField,
    RemoveMember,
    RemoveRelations,
    Report,
    SaveOutcome,
    SaveRequest,
    date_markers,
    group_name,
    group_token,
    note_markers,
    owner_name,
    owner_token,
)
from glovebox.contacts.writer_api import CONFIRM_GROUP_NAME
from glovebox.written_record import Written

# Which person of the fictional cast (fixtures/cast.json) each step uses.
NOTE_PERSON = 0
DATE_PERSON = 1
SAVE_PEOPLE = (2, 3)
MERGE_PERSON = 4
CAST_NEEDED = 5

NO_KEYS = CardKeys()
NOTE_KEYS = CardKeys(note=True)
DATE_KEYS = CardKeys(dates=True)
MARKER_KEYS = CardKeys(note=True, dates=True)
GATE_KEYS = CardKeys(dates=True, contacts=True)


@dataclass(frozen=True)
class Artifacts:
    """What the probe can prove it made. A card or group that only looks like one is `skipped`."""

    cards: tuple[str, ...]
    groups: tuple[str, ...]
    skipped_cards: int
    skipped_groups: int

    def deletions(self) -> list[Operation]:
        return [
            *(DeleteGroup(identifier) for identifier in self.groups),
            *(DeleteCard(identifier) for identifier in self.cards),
        ]


def _nameless(card: CardRecord) -> bool:
    return not (card.given or card.family or card.organization)


def find_owned(
    cards: Sequence[CardRecord],
    groups: Sequence[GroupRecord],
    cast: Sequence[Person],
    token: str | None,
) -> Artifacts:
    """The probe's own cards and groups, by positive proof of ownership.

    A card is the probe's if its organization name is the probe's owner name (a token) and it is
    named like the cast. A card with no name at all, which has no organization to carry the
    proof, is the probe's if its department is the owner name. A group is, if its name is the
    probe's group name with a token and every member is a card of the probe with the same token.
    The shared marker `added by Glovebox` and a group name that only starts like the probe's are
    no proof, since anyone can write them: such records are left alone, and a probe-like one that
    cannot be proven is counted as skipped.

    With a `token`, the one a run keeps in memory and made up at random, only that run's records
    count, and a group of it with no members does. With no token (a restart, `cleanup`), any
    token counts, but a group needs at least one member, which is then what proves it: an empty
    group with the probe's name is ambiguous and is skipped.
    """
    names = {(person.given, person.family) for person in cast}
    owner_of: dict[str, str] = {}
    skipped_cards = 0
    for card in cards:
        found = owner_token(card.organization) or owner_token(card.department)
        if found is None or (token is not None and found != token):
            continue
        if (card.given, card.family) in names or _nameless(card):
            owner_of[card.identifier] = found
        else:
            skipped_cards += 1
    owned_groups: list[str] = []
    skipped_groups = 0
    for group in groups:
        found = group_token(group.name)
        if found is None or (token is not None and found != token):
            continue
        proven = all(owner_of.get(member) == found for member in group.member_ids)
        if proven and (token is not None or group.member_ids):
            owned_groups.append(group.identifier)
        else:
            skipped_groups += 1
    return Artifacts(tuple(sorted(owner_of)), tuple(owned_groups), skipped_cards, skipped_groups)


def find_gate_owned(
    cards: Sequence[CardRecord], groups: Sequence[GroupRecord], written: Written
) -> Artifacts:
    """The sync's candidate cards and their group, proven by what is on the card and in the gate's
    written record, never by a token held in memory (GLB-4.04): so it holds after a restart.

    A card is the sync's if it carries the marker, has no name and every number and address it
    holds has a live candidate record (`candidates.owned_candidate`). The group `Glovebox: to
    confirm` is, if every member is such a card; an empty one counts only where the gate has made a
    record at all. A nameless marked card with no record, or a group of that name with a member
    that is not proven, is a lookalike and is left (a group of that name is counted as skipped)."""
    proven: dict[str, bool] = {}
    for card in cards:
        held = Card(
            organization=card.organization,
            numbers=card.numbers,
            emails=card.addresses,
            marked=bool(date_markers(card) or note_markers(card.note)),
        )
        identities = tuple(each.value for each in card_identities(held, None))
        proven[card.identifier] = _nameless(card) and owned_candidate(identities, held, written)
    owned_cards = sorted(identifier for identifier, ours in proven.items() if ours)
    owned_groups: list[str] = []
    skipped = 0
    for group in groups:
        if group.name != CONFIRM_GROUP_NAME:
            continue
        if owned_group(
            group.name, group.member_ids, owned_cards, may_be_empty=bool(written.entries)
        ):
            owned_groups.append(group.identifier)
        else:
            skipped += 1
    return Artifacts(tuple(owned_cards), tuple(owned_groups), 0, skipped)


def _targets(operation: Operation) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The cards and groups that already exist and that an operation deletes, changes or takes
    a member out of: the ones that need proof that the probe made them."""
    match operation:
        case (
            DeleteCard(identifier=card)
            | AppendPhone(identifier=card)
            | AppendDate(identifier=card)
            | AddRelation(identifier=card)
            | RemoveRelations(identifier=card)
        ):
            return (card,), ()
        case DeleteGroup(identifier=group):
            return (), (group,)
        case RemoveMember(card=card, group=group):
            return (card,), (group,)
        case _:
            return (), ()


class Writer:
    """The one way the probe saves. It checks the guard on a fresh listing before every save,
    names the container in the request, and deletes, changes or takes a member out of only a card
    or group that the container holds and that `find_owned` proves the probe made: whoever calls
    it, nothing else goes."""

    def __init__(
        self,
        backend: Backend,
        container: str,
        cast: Sequence[Person],
        token: str | None,
        gate: Written | None = None,
    ) -> None:
        self.backend = backend
        self.container = container
        self.cast = cast
        self.token = token  # a run's own token, or None to prove ownership by any token
        # The gate's written record (GLB-4.04), where the cleanup also proves the sync's own
        # candidate cards and their group by it: what is on the card and in the gate.
        self.gate = gate

    def verify(self) -> ContainerRecord:
        return check_test_container(self.backend.containers(), self.container)

    def raw_cards(self, keys: CardKeys = NO_KEYS) -> Sequence[CardRecord]:
        return self.backend.cards(self.container, unified=False, keys=keys)

    def person_cards(
        self, *, unified: bool, keys: CardKeys, person: int = MERGE_PERSON
    ) -> list[CardRecord]:
        """The container's cards named like one person of the cast."""
        named = self.cast[person]
        cards = self.backend.cards(self.container, unified=unified, keys=keys)
        return [card for card in cards if (card.given, card.family) == (named.given, named.family)]

    def owned(self) -> Artifacts:
        """What the container holds that the probe can prove it made, and, with the gate's record,
        the candidate cards of the sync that the record proves."""
        groups = self.backend.groups(self.container)
        ours = find_owned(self.raw_cards(), groups, self.cast, self.token)
        if self.gate is None:
            return ours
        theirs = find_gate_owned(self.raw_cards(GATE_KEYS), groups, self.gate)
        return Artifacts(
            tuple(sorted({*ours.cards, *theirs.cards})),
            tuple(sorted({*ours.groups, *theirs.groups})),
            ours.skipped_cards,
            ours.skipped_groups + theirs.skipped_groups,
        )

    def save(self, operations: Sequence[Operation]) -> SaveOutcome:
        self.verify()
        owned: Artifacts | None = None
        for operation in operations:
            cards, groups = _targets(operation)
            if not (cards or groups):
                continue
            owned = owned or self.owned()
            if not (set(cards) <= set(owned.cards) and set(groups) <= set(owned.groups)):
                deleting = isinstance(operation, DeleteCard | DeleteGroup)
                raise GuardRefused("delete_not_proven_ours" if deleting else "not_proven_ours")
        return self.backend.save(SaveRequest(self.container, tuple(operations)))


@dataclass
class Saved:
    outcome: SaveOutcome
    cards: list[str]  # identifiers new in the container after the save, saved or not
    groups: list[str]


@dataclass
class Run:
    writer: Writer
    report: Report
    today: date

    def __post_init__(self) -> None:
        if len(self.cast) < CAST_NEEDED:
            raise ValueError("the fictional cast has fewer people than the probe needs")
        if self.writer.token is None:
            raise ValueError("a run keeps a token of its own")

    @property
    def backend(self) -> Backend:
        return self.writer.backend

    @property
    def container(self) -> str:
        return self.writer.container

    @property
    def cast(self) -> Sequence[Person]:
        return self.writer.cast

    @property
    def token(self) -> str:
        assert self.writer.token is not None
        return self.writer.token

    def group_name(self, number: int) -> str:
        return group_name(self.token, number)

    def save(self, operations: Sequence[Operation]) -> Saved:
        """Save, and note what appeared in the container, so that a half-made save is found too.
        What appeared counts as the run's only with proof of ownership (`find_owned`)."""
        cards = {card.identifier for card in self.writer.raw_cards()}
        groups = {group.identifier for group in self.backend.groups(self.container)}
        outcome = self.writer.save(operations)
        owned = self.writer.owned()
        new_cards = [i for i in owned.cards if i not in cards]
        new_groups = [i for i in owned.groups if i not in groups]
        return Saved(outcome, new_cards, new_groups)

    def card(
        self,
        index: int,
        *,
        note: str | None = None,
        dates: tuple[DateField, ...] = (),
        phone: str | None = None,
        email: str | None = None,
        relations: tuple[RelationField, ...] = (),
    ) -> AddCard:
        person = self.cast[index]
        return AddCard(
            person.given,
            person.family,
            note,
            dates,
            phone,
            email,
            owner_name(self.token),
            relations=relations,
        )

    def nameless_card(self, *, phone: str) -> AddCard:
        """A card with no given name, no family name and no organization. Its proof of ownership
        is the department, a field the probe does not test (whether a department changes how
        Contacts shows a card with no name is the operator's answer)."""
        return AddCard("", "", phone=phone, department=owner_name(self.token))

    def person_cards(
        self, *, unified: bool, keys: CardKeys, person: int = MERGE_PERSON
    ) -> list[CardRecord]:
        return self.writer.person_cards(unified=unified, keys=keys, person=person)

    def remove_created(self) -> None:
        """Remove what this run made and can still prove it made, and nothing else."""
        try:
            operations = self.writer.owned().deletions()
            if operations:
                self.report.line("cleanup_save", self.writer.save(operations).ok)
        except (GuardRefused, BackendFailure):
            self.report.line("cleanup_save", False)


def _find(cards: Sequence[CardRecord], identifier: str) -> CardRecord | None:
    return next((card for card in cards if card.identifier == identifier), None)


def step(report: Report, name: str, probe: Callable[[], bool | None]) -> bool:
    """Run one probe step and say whether it found its answer usable. A failing step is a line,
    not the end of the probe; a refusal of the guard is the end of it."""
    try:
        return bool(probe())
    except BackendFailure as error:
        report.failure(name, error.failure)
    except GuardRefused:
        raise
    except Exception:
        report.line(f"{name}_failure", "exception")
    return False


def _write_failed(run: Run, name: str, saved: Saved) -> bool:
    """Report a refused save, and that nothing was read back. True if the save was refused."""
    run.report.line(f"{name}_write", saved.outcome.ok)
    if saved.outcome.ok:
        return False
    run.report.failure(f"{name}_write", saved.outcome.failure)
    run.report.line(f"{name}_read", "not_tried")
    return True


def probe_note(run: Run) -> bool:
    """Can a note be written and read back, and if not, how does it fail?"""
    report, line = run.report, marker_line(run.today)
    saved = run.save([run.card(NOTE_PERSON, note=line)])
    if _write_failed(run, "note", saved):
        return False
    if not saved.cards:
        report.line("note_read", "card_missing")
        return False
    identifier = saved.cards[0]
    try:
        card = _find(run.writer.raw_cards(NOTE_KEYS), identifier)
    except BackendFailure as error:
        report.line("note_read", "failed")
        report.failure("note_read", error.failure)
        report.line(
            "note_card_found_without_note_key",
            _find(run.writer.raw_cards(), identifier) is not None,
        )
        return False
    if card is None:
        result = "card_missing"
    elif not card.note:
        result = "empty"
    elif card.note == line:
        result = "matches"
    else:
        result = "different"
    report.line("note_read", result)
    return result == "matches"


def probe_date(run: Run) -> bool:
    """Can a date with the custom label `added by Glovebox` be written and read back?"""
    report, today = run.report, run.today
    marker = DateField(MARKER_WORDS, today.year, today.month, today.day)
    saved = run.save([run.card(DATE_PERSON, dates=(marker,))])
    if _write_failed(run, "date", saved):
        return False
    if not saved.cards:
        report.line("date_read", "card_missing")
        return False
    card = _find(run.writer.raw_cards(DATE_KEYS), saved.cards[0])
    if card is None:
        report.line("date_read", "card_missing")
        return False
    report.line("date_label_kept", any(found.label == MARKER_WORDS for found in card.dates))
    report.line(
        "date_value_kept",
        any(
            (found.year, found.month, found.day) == (today.year, today.month, today.day)
            for found in card.dates
        ),
    )
    kept = marker in card.dates
    report.line("date_read", "matches" if kept else ("different" if card.dates else "empty"))
    return kept


# The two ways the probe makes one part of a save fail, each beside two good cards and a group
# with both as members: a member of a group the request never adds, and a card the request
# never adds as a member of its group.
_INJECTIONS = (("unsaved_group", AddMember(0, None)), ("unsaved_card", AddMember(None, 0)))


def two_cards_in_a_group(run: Run, group: str, *more: Operation) -> Saved:
    first, second = SAVE_PEOPLE
    return run.save(
        [
            run.card(first),
            run.card(second),
            AddGroup(group),
            AddMember(0, 0),
            AddMember(1, 0),
            *more,
        ]
    )


def probe_atomic(run: Run) -> None:
    """Is one save request with cards and memberships all or nothing when a part fails?"""
    report = run.report
    for index, (name, bad_part) in enumerate(_INJECTIONS, start=1):
        before_cards = len(run.writer.raw_cards())
        before_groups = len(run.backend.groups(run.container))
        saved = two_cards_in_a_group(run, run.group_name(index), bad_part)
        prefix = f"atomic_{name}"
        cards_left = len(run.writer.raw_cards()) - before_cards
        groups_left = len(run.backend.groups(run.container)) - before_groups
        report.line(f"{prefix}_save_failed", not saved.outcome.ok)
        if not saved.outcome.ok:
            report.failure(prefix, saved.outcome.failure)
        report.line(f"{prefix}_cards_left", cards_left)
        report.line(f"{prefix}_groups_left", groups_left)
        if saved.outcome.ok:
            report.line(f"{prefix}_all_or_nothing", "untested")
        else:
            report.line(f"{prefix}_all_or_nothing", cards_left == 0 and groups_left == 0)


def probe_reading(run: Run, cards: Sequence[str]) -> None:
    """How the saved cards read, per card and per person, and which container each is in."""
    report, container = run.report, run.container
    raw = run.writer.raw_cards()
    unified = run.backend.cards(container, unified=True, keys=CardKeys())
    report.line("cards_raw", len(raw))
    report.line("cards_unified", len(unified))
    report.line("unified_equals_raw", len(raw) == len(unified))
    mapped = [run.backend.containers_of_card(identifier) for identifier in cards]
    report.line("container_of_card_found", all(len(found) >= 1 for found in mapped))
    report.line(
        "container_of_card_is_the_test_container",
        all(list(found) == [container] for found in mapped),
    )
    names = {(run.cast[i].given, run.cast[i].family) for i in SAVE_PEOPLE}
    unified_mapped = [
        run.backend.containers_of_card(card.identifier)
        for card in unified
        if (card.given, card.family) in names
    ]
    report.line("container_of_unified_card_found", bool(unified_mapped) and all(unified_mapped))
    report.line(
        "container_of_unified_card_is_the_test_container",
        bool(unified_mapped) and all(list(found) == [container] for found in unified_mapped),
    )


def probe_group(run: Run) -> None:
    """One save with cards and memberships, how they read, and what deleting the group does."""
    report, container = run.report, run.container
    saved = two_cards_in_a_group(run, run.group_name(3))
    report.line("membership_save", saved.outcome.ok)
    if not saved.outcome.ok:
        report.failure("membership_save", saved.outcome.failure)
        return
    if len(saved.groups) != 1:
        report.line("membership_group_found", False)
        return
    group_id = saved.groups[0]
    group = next((g for g in run.backend.groups(container) if g.identifier == group_id), None)
    report.line("members_after_save", len(group.member_ids) if group else 0)

    step(report, "reading", lambda: probe_reading(run, saved.cards))

    before = len(run.writer.raw_cards())
    deleted = run.save([DeleteGroup(group_id)])
    report.line("group_delete", deleted.outcome.ok)
    if not deleted.outcome.ok:
        report.failure("group_delete", deleted.outcome.failure)
        return
    still = any(g.identifier == group_id for g in run.backend.groups(container))
    after = len(run.writer.raw_cards())
    report.line("group_removed", not still)
    report.line("cards_lost_by_group_delete", max(before - after, 0))
    report.line("delete_group_keeps_cards", before == after)
