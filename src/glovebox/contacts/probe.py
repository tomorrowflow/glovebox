"""The operator-run probe of the Contacts framework (GLB-3.01).

`scripts/contacts_probe.py` runs it on the Mac mini, in the operator's own login, to settle what
the spec (docs/prd/contacts-source-of-truth.md) takes from knowledge of macOS: the permission
prompt, the statuses, the containers, whether a note or a labeled date can carry the marker,
what a failed save leaves behind, what deleting a group does, and how a merge shows.

Everything here is decided above a `Backend`, which turns the framework into plain records, so
that a fake proves what the probe prints. The real backend is `probe_framework.py`.

What the probe prints is one `key: value` line each, the value a fixed word, yes or no, or a
count: never a name, a number, an identifier or an error message. The only text of a card that
exists outside the backend is the fictional cast's, and it is never printed. The identifier of a
container is the one exception: `read --ids` shows them on a terminal, since the operator needs
one to name the test container.

Writes go to one container the operator names, and only after `check_test_container` passes on a
fresh listing before every save; every save names that container, never the framework's default.
"""

import argparse
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol, TextIO

from glovebox.contacts.guard import ContainerRecord, GuardRefused, check_test_container

MARKER_WORDS = "added by Glovebox"
GROUP_PREFIX = "Glovebox probe"

_MARKER_LINE = re.compile(r"added by Glovebox ([0-9]{4})-([0-9]{2})-([0-9]{2})\Z")
_WORD = re.compile(r"[a-z][a-z0-9_]*\Z")

# The person of the fictional cast the merge step uses (the fifth).
MERGE_PERSON = 4
CAST_NEEDED = 5


@dataclass(frozen=True)
class Failure:
    """How a framework call failed: a fixed word, and the framework's error code if it gave one."""

    word: str
    code: int | None = None


class BackendFailure(Exception):
    def __init__(self, failure: Failure) -> None:
        super().__init__(failure.word)
        self.failure = failure


class FrameworkUnavailable(Exception):
    """The Contacts framework cannot be loaded here (not macOS, or the extra is not installed)."""


@dataclass(frozen=True)
class DateField:
    label: str
    year: int
    month: int
    day: int


@dataclass(frozen=True)
class CardRecord:
    identifier: str
    given: str
    family: str
    note: str | None = None
    dates: tuple[DateField, ...] = ()


@dataclass(frozen=True)
class GroupRecord:
    identifier: str
    name: str
    members: int


@dataclass(frozen=True)
class CardKeys:
    """Keys fetched on top of the identifier and the name. A key that is not fetched is absent."""

    note: bool = False
    dates: bool = False


@dataclass(frozen=True)
class AccessAnswer:
    returned: bool  # the framework called back before the timeout
    granted: bool
    failure: Failure | None = None


@dataclass(frozen=True)
class AddCard:
    given: str
    family: str
    note: str | None = None
    dates: tuple[DateField, ...] = ()
    phone: str | None = None
    email: str | None = None


@dataclass(frozen=True)
class AddGroup:
    name: str


@dataclass(frozen=True)
class AddMember:
    """A card and a group named by position: the nth `AddCard` and the nth `AddGroup` of the
    request. `None` names an object the request never adds, which is how a part is made to fail."""

    card: int | None
    group: int | None


@dataclass(frozen=True)
class DeleteGroup:
    identifier: str


@dataclass(frozen=True)
class DeleteCard:
    identifier: str


Operation = AddCard | AddGroup | AddMember | DeleteGroup | DeleteCard


@dataclass(frozen=True)
class SaveRequest:
    container: str  # always named: the framework's default container is never used
    operations: tuple[Operation, ...]


@dataclass(frozen=True)
class SaveOutcome:
    ok: bool
    failure: Failure | None = None


class Backend(Protocol):
    """The framework as plain records. Failures are raised as `BackendFailure`."""

    def authorization_status(self) -> str:
        """`not_determined`, `restricted`, `denied`, `authorized`, `limited` or `unknown`."""
        ...

    def request_access(self, timeout: float) -> AccessAnswer: ...

    def containers(self) -> Sequence[ContainerRecord]: ...

    def cards(self, container: str, *, unified: bool, keys: CardKeys) -> Sequence[CardRecord]: ...

    def groups(self, container: str) -> Sequence[GroupRecord]: ...

    def containers_of_card(self, identifier: str) -> Sequence[str]: ...

    def save(self, request: SaveRequest) -> SaveOutcome: ...


@dataclass
class Context:
    """Everything the probe takes from outside, so that a test supplies all of it."""

    backend_factory: Callable[[], Backend]
    out: TextIO
    interactive: bool  # standard input and output are both a terminal
    ask: Callable[[str], str]
    today: date  # the run's date, UTC, which the marker carries
    session: str  # "ssh" or "local"
    macos_major: int
    cast: Path


class Report:
    """Writes `key: value` lines. A value is yes or no, a count, or a fixed lower-case word."""

    def __init__(self, out: TextIO) -> None:
        self._out = out

    def line(self, key: str, value: bool | int | str) -> None:
        if isinstance(value, bool):
            text = "yes" if value else "no"
        elif isinstance(value, int):
            text = str(value)
        elif _WORD.match(value):
            text = value
        else:
            raise ValueError(f"not a fixed word: {key}")
        self._out.write(f"{key}: {text}\n")
        self._out.flush()

    def failure(self, prefix: str, failure: Failure | None) -> None:
        self.line(f"{prefix}_failure", failure.word if failure else "unknown")
        if failure is not None and failure.code is not None:
            self.line(f"{prefix}_error_code", failure.code)

    def identifier(self, key: str, value: str) -> None:
        """A container identifier, on a terminal only."""
        self._out.write(f"{key}: {value}\n")
        self._out.flush()


def marker_line(day: date) -> str:
    return f"{MARKER_WORDS} {day.isoformat()}"


def is_marker_line(line: str) -> bool:
    found = _MARKER_LINE.match(line)
    if found is None:
        return False
    try:
        date(int(found[1]), int(found[2]), int(found[3]))
    except ValueError:
        return False
    return True


def note_markers(note: str | None) -> int:
    return sum(is_marker_line(line) for line in (note or "").splitlines())


def date_markers(card: CardRecord) -> int:
    return sum(
        field.label == MARKER_WORDS and _real_date(field.year, field.month, field.day)
        for field in card.dates
    )


def _real_date(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class Person:
    given: str
    family: str
    phone: str
    email: str


def load_cast(path: Path) -> list[Person]:
    """The fictional cast, with the name split at its first space."""
    people = json.loads(path.read_text(encoding="utf-8"))["people"]
    cast = []
    for person in people:
        given, _, family = str(person["name"]).partition(" ")
        cast.append(Person(given, family, str(person["phone"]), str(person["email"])))
    if len(cast) < CAST_NEEDED:
        raise ValueError("the fictional cast has fewer people than the probe needs")
    return cast


class Writer:
    """The one way the probe saves. It checks the guard on a fresh listing before every save,
    names the container in the request, and deletes only what the container holds."""

    def __init__(self, backend: Backend, container: str) -> None:
        self.backend = backend
        self.container = container

    def verify(self) -> ContainerRecord:
        return check_test_container(self.backend.containers(), self.container)

    def save(self, operations: Sequence[Operation]) -> SaveOutcome:
        self.verify()
        if any(isinstance(operation, DeleteCard) for operation in operations):
            held = {card.identifier for card in self._cards()}
            for operation in operations:
                if isinstance(operation, DeleteCard) and operation.identifier not in held:
                    raise GuardRefused("delete_outside_container")
        if any(isinstance(operation, DeleteGroup) for operation in operations):
            groups = {group.identifier for group in self.backend.groups(self.container)}
            for operation in operations:
                if isinstance(operation, DeleteGroup) and operation.identifier not in groups:
                    raise GuardRefused("delete_outside_container")
        return self.backend.save(SaveRequest(self.container, tuple(operations)))

    def _cards(self) -> Sequence[CardRecord]:
        return self.backend.cards(self.container, unified=False, keys=CardKeys())


@dataclass
class Saved:
    outcome: SaveOutcome
    cards: list[str]  # identifiers new in the container after the save, saved or not
    groups: list[str]


@dataclass
class Run:
    backend: Backend
    writer: Writer
    report: Report
    today: date
    cast: list[Person]
    created_cards: list[str] = field(default_factory=list)
    created_groups: list[str] = field(default_factory=list)

    def save(self, operations: Sequence[Operation]) -> Saved:
        """Save, and note what appeared in the container, so that a half-made save is found too."""
        cards = {card.identifier for card in self.raw_cards()}
        groups = {group.identifier for group in self.backend.groups(self.writer.container)}
        outcome = self.writer.save(operations)
        new_cards = [card.identifier for card in self.raw_cards() if card.identifier not in cards]
        new_groups = [
            group.identifier
            for group in self.backend.groups(self.writer.container)
            if group.identifier not in groups
        ]
        self.created_cards.extend(new_cards)
        self.created_groups.extend(new_groups)
        return Saved(outcome, new_cards, new_groups)

    def raw_cards(self) -> Sequence[CardRecord]:
        return self.backend.cards(self.writer.container, unified=False, keys=CardKeys())

    def raw_count(self) -> int:
        return len(self.raw_cards())

    def person(self, index: int) -> tuple[str, str]:
        return (self.cast[index].given, self.cast[index].family)


_NOTE = CardKeys(note=True)
_DATES = CardKeys(dates=True)


def _find(cards: Sequence[CardRecord], identifier: str) -> CardRecord | None:
    return next((card for card in cards if card.identifier == identifier), None)


def _step(report: Report, name: str, step: Callable[[], bool | None]) -> bool:
    """Run one probe step and say whether it found its answer usable. A failing step is a line,
    not the end of the probe; a refusal of the guard is the end of it."""
    try:
        return bool(step())
    except BackendFailure as error:
        report.failure(name, error.failure)
    except GuardRefused:
        raise
    except Exception:
        report.line(f"{name}_failure", "exception")
    return False


def probe_note(run: Run) -> bool:
    """Can a note be written and read back, and if not, how does it fail?"""
    report, line = run.report, marker_line(run.today)
    saved = run.save([AddCard(*run.person(0), note=line)])
    report.line("note_write", saved.outcome.ok)
    if not saved.outcome.ok:
        report.failure("note_write", saved.outcome.failure)
        report.line("note_read", "not_tried")
        return False
    if not saved.cards:
        report.line("note_read", "card_missing")
        return False
    identifier = saved.cards[0]
    try:
        card = _find(run.backend.cards(run.writer.container, unified=False, keys=_NOTE), identifier)
    except BackendFailure as error:
        report.line("note_read", "failed")
        report.failure("note_read", error.failure)
        without_note = run.backend.cards(run.writer.container, unified=False, keys=CardKeys())
        report.line("note_card_found_without_note_key", _find(without_note, identifier) is not None)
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
    field_ = DateField(MARKER_WORDS, today.year, today.month, today.day)
    saved = run.save([AddCard(*run.person(1), dates=(field_,))])
    report.line("date_write", saved.outcome.ok)
    if not saved.outcome.ok:
        report.failure("date_write", saved.outcome.failure)
        report.line("date_read", "not_tried")
        return False
    if not saved.cards:
        report.line("date_read", "card_missing")
        return False
    card = _find(
        run.backend.cards(run.writer.container, unified=False, keys=_DATES), saved.cards[0]
    )
    if card is None:
        report.line("date_read", "card_missing")
        return False
    label_kept = any(found.label == MARKER_WORDS for found in card.dates)
    value_kept = any(
        (f.year, f.month, f.day) == (today.year, today.month, today.day) for f in card.dates
    )
    report.line("date_label_kept", label_kept)
    report.line("date_value_kept", value_kept)
    kept = field_ in card.dates
    report.line("date_read", "matches" if kept else ("different" if card.dates else "empty"))
    return kept


# The two ways the probe makes one part of a save fail, each beside two good cards and a group
# with both as members: a member of a group the request never adds, and a card the request
# never adds as a member of its group.
_INJECTIONS = (("unsaved_group", AddMember(0, None)), ("unsaved_card", AddMember(None, 0)))


def probe_atomic(run: Run) -> None:
    """Is one save request with cards and memberships all or nothing when a part fails?"""
    report = run.report
    for index, (name, bad_part) in enumerate(_INJECTIONS, start=1):
        before_cards = run.raw_count()
        before_groups = len(run.backend.groups(run.writer.container))
        saved = run.save(
            [
                AddCard(*run.person(2)),
                AddCard(*run.person(3)),
                AddGroup(f"{GROUP_PREFIX} {index}"),
                AddMember(0, 0),
                AddMember(1, 0),
                bad_part,
            ]
        )
        prefix = f"atomic_{name}"
        cards_left = run.raw_count() - before_cards
        groups_left = len(run.backend.groups(run.writer.container)) - before_groups
        report.line(f"{prefix}_save_failed", not saved.outcome.ok)
        if not saved.outcome.ok:
            report.failure(prefix, saved.outcome.failure)
        report.line(f"{prefix}_cards_left", cards_left)
        report.line(f"{prefix}_groups_left", groups_left)
        if saved.outcome.ok:
            report.line(f"{prefix}_all_or_nothing", "untested")
        else:
            report.line(f"{prefix}_all_or_nothing", cards_left == 0 and groups_left == 0)


def probe_group(run: Run) -> None:
    """One save with cards and memberships, how they read back, and what deleting the group does."""
    report, container = run.report, run.writer.container
    first, second = run.person(2), run.person(3)
    saved = run.save(
        [
            AddCard(*first),
            AddCard(*second),
            AddGroup(f"{GROUP_PREFIX} 3"),
            AddMember(0, 0),
            AddMember(1, 0),
        ]
    )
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

    raw = run.backend.cards(container, unified=False, keys=CardKeys())
    unified = run.backend.cards(container, unified=True, keys=CardKeys())
    report.line("cards_raw", len(raw))
    report.line("cards_unified", len(unified))
    report.line("unified_equals_raw", len(raw) == len(unified))
    mapped = [run.backend.containers_of_card(identifier) for identifier in saved.cards]
    report.line("container_of_card_found", all(len(found) >= 1 for found in mapped))
    report.line(
        "container_of_card_is_the_test_container", all(list(f) == [container] for f in mapped)
    )
    names = {first, second}
    unified_ids = [c.identifier for c in unified if (c.given, c.family) in names]
    unified_mapped = [run.backend.containers_of_card(identifier) for identifier in unified_ids]
    report.line("container_of_unified_card_found", bool(unified_ids) and all(unified_mapped))

    before = len(raw)
    deleted = run.save([DeleteGroup(group_id)])
    report.line("group_delete", deleted.outcome.ok)
    if not deleted.outcome.ok:
        report.failure("group_delete", deleted.outcome.failure)
        return
    still = any(g.identifier == group_id for g in run.backend.groups(container))
    after = run.raw_count()
    report.line("group_removed", not still)
    report.line("cards_lost_by_group_delete", max(before - after, 0))
    report.line("delete_group_keeps_cards", before == after)


def _verify(report: Report, writer: Writer) -> ContainerRecord | None:
    try:
        container = writer.verify()
    except GuardRefused as refused:
        report.line("guard", "refused")
        report.line("guard_reason", refused.reason)
        return None
    except BackendFailure as error:
        report.line("guard", "refused")
        report.line("guard_reason", "containers_unreadable")
        report.failure("containers", error.failure)
        return None
    report.line("guard", "passed")
    report.line("test_container_type", container.kind)
    report.line("test_container_cards", container.cards)
    report.line("test_container_groups", container.groups)
    return container


def _confirmed(report: Report, context: Context, prompt: str) -> bool:
    """Every write is confirmed on a terminal, and only a `y` counts."""
    if not context.interactive:
        report.line("write", "refused_not_a_terminal")
        return False
    if context.ask(prompt).strip().lower() != "y":
        report.line("write", "declined")
        return False
    return True


def _open_access(backend: Backend, report: Report, timeout: float) -> bool:
    status = backend.authorization_status()
    report.line("status_before", status)
    if status == "not_determined":
        answer = backend.request_access(timeout)
        report.line("access_request_returned", answer.returned)
        report.line("access_granted", answer.granted)
        if answer.failure is not None:
            report.failure("access_request", answer.failure)
        status = backend.authorization_status()
        report.line("status_after", status)
    report.line("access", "full" if status == "authorized" else "refused")
    return status == "authorized"


def cmd_read(backend: Backend, report: Report, args: argparse.Namespace, context: Context) -> int:
    """Read nothing but counts: the containers, their types, which is the default."""
    containers = backend.containers()
    report.line("containers", len(containers))
    for number, container in enumerate(containers, start=1):
        report.line(f"container_{number}_type", container.kind)
        report.line(f"container_{number}_cards", container.cards)
        report.line(f"container_{number}_groups", container.groups)
        report.line(f"container_{number}_default", container.is_default)
    report.line("container_local_present", any(c.kind == "local" for c in containers))
    report.line("container_default_count", sum(c.is_default for c in containers))
    if args.ids:
        if context.interactive:
            for number, container in enumerate(containers, start=1):
                report.identifier(f"container_{number}_id", container.identifier)
        else:
            report.line("ids", "refused_not_a_terminal")
    return 0


def cmd_run(backend: Backend, report: Report, args: argparse.Namespace, context: Context) -> int:
    writer = Writer(backend, args.container)
    container = _verify(report, writer)
    if container is None:
        return 1
    report.line("other_containers", len(backend.containers()) - 1)
    if not _confirmed(
        report,
        context,
        f"add fictional cards and groups to the test container ({container.cards} cards now)"
        " and remove them again? [y/N] ",
    ):
        return 1
    run = Run(backend, writer, report, context.today, load_cast(context.cast))
    before_cards, before_groups = container.cards, container.groups
    try:
        note_usable = _step(report, "note", lambda: probe_note(run))
        date_usable = _step(report, "date", lambda: probe_date(run))
        _step(report, "atomic", lambda: probe_atomic(run))
        _step(report, "group", lambda: probe_group(run))
        report.line(
            "marker_form", "note" if note_usable else "date_field" if date_usable else "none"
        )
    except GuardRefused as refused:
        report.line("guard_changed", True)
        report.line("guard_reason", refused.reason)
    finally:
        _remove_created(run)
    report.line("cards_before", before_cards)
    report.line("cards_after", run.raw_count())
    report.line("groups_before", before_groups)
    report.line("groups_after", len(backend.groups(args.container)))
    return 0


def _remove_created(run: Run) -> None:
    """Remove what this run made, by identifier, and only what is still there."""
    report, container = run.report, run.writer.container
    try:
        cards = {c.identifier for c in run.backend.cards(container, unified=False, keys=CardKeys())}
        groups = {g.identifier for g in run.backend.groups(container)}
        operations: list[Operation] = [
            *(DeleteGroup(i) for i in run.created_groups if i in groups),
            *(DeleteCard(i) for i in run.created_cards if i in cards),
        ]
        if operations:
            report.line("cleanup_save", run.writer.save(operations).ok)
    except (GuardRefused, BackendFailure):
        report.line("cleanup_save", False)


def _person_cards(run: Run, *, unified: bool, keys: CardKeys) -> list[CardRecord]:
    person = run.person(MERGE_PERSON)
    cards = run.backend.cards(run.writer.container, unified=unified, keys=keys)
    return [card for card in cards if (card.given, card.family) == person]


def cmd_merge_setup(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    writer = Writer(backend, args.container)
    container = _verify(report, writer)
    if container is None:
        return 1
    run = Run(backend, writer, report, context.today, load_cast(context.cast))
    present = len(_person_cards(run, unified=False, keys=CardKeys()))
    if present:
        report.line("merge_person_present", present)
        return 1
    if not _confirmed(
        report, context, "add two fictional cards to the test container for a merge by hand? [y/N] "
    ):
        return 1
    person = run.cast[MERGE_PERSON]
    today = context.today
    marker = DateField(MARKER_WORDS, today.year, today.month, today.day)
    note = marker_line(today)
    both = (
        AddCard(person.given, person.family, note=note, dates=(marker,), phone=person.phone),
        AddCard(person.given, person.family, note=note, dates=(marker,), email=person.email),
    )
    outcome = writer.save(both)
    report.line("merge_setup_note_included", outcome.ok)
    if not outcome.ok:
        outcome = writer.save([_without_note(card) for card in both])
    report.line("merge_setup_save", outcome.ok)
    if not outcome.ok:
        report.failure("merge_setup", outcome.failure)
        return 1
    report.line("merge_setup_cards", len(_person_cards(run, unified=False, keys=CardKeys())))
    report.line("next_step", "merge_the_two_cards_by_hand_then_run_merge_check")
    return 0


def _without_note(card: AddCard) -> AddCard:
    return AddCard(card.given, card.family, None, card.dates, card.phone, card.email)


def cmd_merge_check(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    writer = Writer(backend, args.container)
    if _verify(report, writer) is None:
        return 1
    run = Run(backend, writer, report, context.today, load_cast(context.cast))
    keys = CardKeys(note=True, dates=True)
    note_read = True
    try:
        raw = _person_cards(run, unified=False, keys=keys)
        unified = _person_cards(run, unified=True, keys=keys)
    except BackendFailure as error:
        note_read = False
        report.line("merge_note_read", "failed")
        report.failure("merge_note_read", error.failure)
        raw = _person_cards(run, unified=False, keys=_DATES)
        unified = _person_cards(run, unified=True, keys=_DATES)
    report.line("merge_cards_raw", len(raw))
    report.line("merge_cards_unified", len(unified))
    if not raw:
        report.line("merge_result", "no_card_found")
    elif len(raw) == 1:
        report.line("merge_result", "one_record")
    elif len(raw) == 2 and len(unified) == 1:
        report.line("merge_result", "linked")
    elif len(raw) == 2 and len(unified) == 2:
        report.line("merge_result", "not_merged")
    else:
        report.line("merge_result", "other")
    report.line(
        "merge_unified_container_count",
        max((len(backend.containers_of_card(card.identifier)) for card in unified), default=0),
    )
    dates = sum(date_markers(card) for card in raw)
    report.line("merge_date_markers", dates)
    report.line("merge_marker_survives_date", dates > 0)
    if note_read:
        notes = sum(note_markers(card.note) for card in raw)
        report.line("merge_note_markers", notes)
        report.line("merge_marker_survives_note", notes > 0)
    return 0


def cmd_cleanup(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    """Remove the cards that carry the marker and the groups `Glovebox probe N` from the test
    container: what merge-setup left behind."""
    writer = Writer(backend, args.container)
    if _verify(report, writer) is None:
        return 1
    try:
        cards = backend.cards(args.container, unified=False, keys=CardKeys(note=True, dates=True))
    except BackendFailure:
        cards = backend.cards(args.container, unified=False, keys=_DATES)
    marked = [c.identifier for c in cards if date_markers(c) or note_markers(c.note)]
    groups = [
        g.identifier for g in backend.groups(args.container) if g.name.startswith(GROUP_PREFIX)
    ]
    report.line("cleanup_cards", len(marked))
    report.line("cleanup_groups", len(groups))
    if not (marked or groups):
        return 0
    if not _confirmed(
        report,
        context,
        f"remove {len(marked)} marked cards and {len(groups)} probe groups"
        " from the test container? [y/N] ",
    ):
        return 1
    operations: list[Operation] = [
        *(DeleteGroup(identifier) for identifier in groups),
        *(DeleteCard(identifier) for identifier in marked),
    ]
    outcome = writer.save(operations)
    report.line("cleanup_save", outcome.ok)
    report.line("cards_after", len(backend.cards(args.container, unified=False, keys=CardKeys())))
    return 0 if outcome.ok else 1


_COMMANDS = {
    "read": cmd_read,
    "run": cmd_run,
    "merge-setup": cmd_merge_setup,
    "merge-check": cmd_merge_check,
    "cleanup": cmd_cleanup,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="contacts_probe.py",
        description="Probe Apple's Contacts framework on this Mac (GLB-3.01). Run it in Terminal"
        " in your own login. It writes only to the test container you name, and prints fixed"
        " words, yes or no, and counts.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser(
        "read", help="status and containers; no card is read, nothing written"
    )
    read.add_argument("--ids", action="store_true", help="show container identifiers (terminal)")
    for name, text in (
        ("run", "the automatic probes in the test container; removes what it makes"),
        ("merge-setup", "add two fictional cards to merge by hand in Contacts"),
        ("merge-check", "after the merge: does the marker survive, and how is it read"),
        ("cleanup", "remove the marked cards and the probe groups from the test container"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--container", required=True, help="identifier from `read --ids`")
    for command in commands.choices.values():
        command.add_argument(
            "--timeout", type=float, default=60.0, help="seconds to wait for the permission prompt"
        )
    return parser


def main(argv: Sequence[str], context: Context) -> int:
    args = build_parser().parse_args(argv)
    report = Report(context.out)
    report.line("session", context.session)
    report.line("macos_major", context.macos_major)
    try:
        backend = context.backend_factory()
    except FrameworkUnavailable:
        report.line("framework_available", False)
        return 1
    report.line("framework_available", True)
    try:
        if not _open_access(backend, report, args.timeout):
            return 1
        return int(_COMMANDS[args.command](backend, report, args, context))
    except BackendFailure as error:
        report.failure("probe", error.failure)
        return 1
