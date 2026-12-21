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
from dataclasses import dataclass, field
from datetime import date

from glovebox.contacts.guard import ContainerRecord, GuardRefused, check_test_container
from glovebox.contacts.probe_model import (
    MARKER_WORDS,
    AddCard,
    AddGroup,
    AddMember,
    Backend,
    BackendFailure,
    CardKeys,
    CardRecord,
    DateField,
    DeleteCard,
    DeleteGroup,
    Operation,
    Person,
    Report,
    SaveOutcome,
    SaveRequest,
    marker_line,
)

GROUP_PREFIX = "Glovebox probe"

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


class Writer:
    """The one way the probe saves. It checks the guard on a fresh listing before every save,
    names the container in the request, and deletes only what the container holds."""

    def __init__(self, backend: Backend, container: str) -> None:
        self.backend = backend
        self.container = container

    def verify(self) -> ContainerRecord:
        return check_test_container(self.backend.containers(), self.container)

    def raw_cards(self, keys: CardKeys = NO_KEYS) -> Sequence[CardRecord]:
        return self.backend.cards(self.container, unified=False, keys=keys)

    def save(self, operations: Sequence[Operation]) -> SaveOutcome:
        self.verify()
        held_cards = {card.identifier for card in self.raw_cards()}
        held_groups = {group.identifier for group in self.backend.groups(self.container)}
        for operation in operations:
            if isinstance(operation, DeleteCard) and operation.identifier not in held_cards:
                raise GuardRefused("delete_outside_container")
            if isinstance(operation, DeleteGroup) and operation.identifier not in held_groups:
                raise GuardRefused("delete_outside_container")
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
    cast: list[Person]
    created_cards: list[str] = field(default_factory=list)
    created_groups: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if len(self.cast) < CAST_NEEDED:
            raise ValueError("the fictional cast has fewer people than the probe needs")

    @property
    def backend(self) -> Backend:
        return self.writer.backend

    @property
    def container(self) -> str:
        return self.writer.container

    def save(self, operations: Sequence[Operation]) -> Saved:
        """Save, and note what appeared in the container, so that a half-made save is found too.
        A card counts as made by the probe only if it is named like the cast."""
        cards = {card.identifier for card in self.writer.raw_cards()}
        groups = {group.identifier for group in self.backend.groups(self.container)}
        outcome = self.writer.save(operations)
        cast = {(person.given, person.family) for person in self.cast}
        new_cards = [
            card.identifier
            for card in self.writer.raw_cards()
            if card.identifier not in cards and (card.given, card.family) in cast
        ]
        new_groups = [
            group.identifier
            for group in self.backend.groups(self.container)
            if group.identifier not in groups and group.name.startswith(GROUP_PREFIX)
        ]
        self.created_cards.extend(new_cards)
        self.created_groups.extend(new_groups)
        return Saved(outcome, new_cards, new_groups)

    def card(
        self,
        index: int,
        *,
        note: str | None = None,
        dates: tuple[DateField, ...] = (),
        phone: str | None = None,
        email: str | None = None,
    ) -> AddCard:
        person = self.cast[index]
        return AddCard(person.given, person.family, note, dates, phone, email)

    def person_cards(self, *, unified: bool, keys: CardKeys) -> list[CardRecord]:
        person = self.cast[MERGE_PERSON]
        cards = self.backend.cards(self.container, unified=unified, keys=keys)
        return [
            card for card in cards if (card.given, card.family) == (person.given, person.family)
        ]

    def remove_created(self) -> None:
        """Remove what this run made, by identifier, and only what is still there."""
        try:
            cards = {card.identifier for card in self.writer.raw_cards()}
            groups = {group.identifier for group in self.backend.groups(self.container)}
            operations: list[Operation] = [
                *(
                    DeleteGroup(identifier)
                    for identifier in self.created_groups
                    if identifier in groups
                ),
                *(
                    DeleteCard(identifier)
                    for identifier in self.created_cards
                    if identifier in cards
                ),
            ]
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


def _two_cards_in_a_group(run: Run, group: str, *more: Operation) -> Saved:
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
        saved = _two_cards_in_a_group(run, f"{GROUP_PREFIX} {index}", bad_part)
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
    saved = _two_cards_in_a_group(run, f"{GROUP_PREFIX} 3")
    report.line("membership_save", saved.outcome.ok)
    if not saved.outcome.ok:
        report.failure("membership_save", saved.outcome.failure)
        return
    if len(saved.groups) != 1:
        report.line("membership_group_found", False)
        return
    group_id = saved.groups[0]
    group = next((g for g in run.backend.groups(container) if g.identifier == group_id), None)
    report.line("members_after_save", group.members if group else 0)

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
