"""The commands of the Contacts probe and its entry point (GLB-3.01).

`read` writes nothing and reads no field of a card. The others write only to the container named
with `--container`, which has to pass the guard (`glovebox.contacts.guard`), and each asks one
`y` on a terminal first, saying what it will add and remove. `docs/environments.md`, "The
Contacts probe", has the whole run.
"""

import argparse
from collections.abc import Callable, Sequence
from dataclasses import replace

from glovebox.contacts.guard import ContainerRecord, GuardRefused
from glovebox.contacts.probe import (
    DATE_KEYS,
    MARKER_KEYS,
    MERGE_PERSON,
    Run,
    Writer,
    find_owned,
    probe_atomic,
    probe_date,
    probe_group,
    probe_note,
    step,
)
from glovebox.contacts.probe_model import (
    MARKER_WORDS,
    AddCard,
    Backend,
    BackendFailure,
    CardKeys,
    CardRecord,
    Context,
    DateField,
    DeleteCard,
    DeleteGroup,
    Failure,
    FrameworkUnavailable,
    Operation,
    Report,
    date_markers,
    load_cast,
    marker_line,
    note_markers,
)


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


def _start(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> tuple[Run, ContainerRecord] | None:
    """The guard on the named container, and a run over it, or None if the guard refuses."""
    writer = Writer(backend, args.container)
    container = _verify(report, writer)
    if container is None:
        return None
    return Run(writer, report, context.today, load_cast(context.cast)), container


def _confirmed(report: Report, context: Context, prompt: str) -> bool:
    """Every command that writes asks first, on a terminal, and only a `y` counts."""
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


def _marker_read(
    read: Callable[[CardKeys], list[CardRecord]],
) -> tuple[list[CardRecord], Failure | None]:
    """Read with the note and the dates; if the note cannot be fetched, with the dates alone, and
    say how the first read failed."""
    try:
        return read(MARKER_KEYS), None
    except BackendFailure as error:
        return read(DATE_KEYS), error.failure


def cmd_read(backend: Backend, report: Report, args: argparse.Namespace, context: Context) -> int:
    """Only counts: the containers, their types, which is the default. A card is counted by its
    identifier alone and no field of one is read."""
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
    started = _start(backend, report, args, context)
    if started is None:
        return 1
    run, container = started
    report.line("other_containers", len(backend.containers()) - 1)
    if not _confirmed(
        report,
        context,
        f"add fictional cards and groups to the test container ({container.cards} cards now)"
        " and remove them again? [y/N] ",
    ):
        return 1
    try:
        note_usable = step(report, "note", lambda: probe_note(run))
        date_usable = step(report, "date", lambda: probe_date(run))
        step(report, "atomic", lambda: probe_atomic(run))
        step(report, "group", lambda: probe_group(run))
        report.line(
            "marker_form", "note" if note_usable else "date_field" if date_usable else "none"
        )
    except GuardRefused as refused:
        report.line("guard_changed", True)
        report.line("guard_reason", refused.reason)
    finally:
        run.remove_created()
    report.line("cards_before", container.cards)
    report.line("cards_after", len(run.writer.raw_cards()))
    report.line("groups_before", container.groups)
    report.line("groups_after", len(backend.groups(args.container)))
    return 0


def _without_note(card: AddCard) -> AddCard:
    return replace(card, note=None)


def cmd_merge_setup(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    started = _start(backend, report, args, context)
    if started is None:
        return 1
    run, _ = started
    present = len(run.person_cards(unified=False, keys=DATE_KEYS))
    if present:
        report.line("merge_person_present", present)
        return 1
    if not _confirmed(
        report, context, "add two fictional cards to the test container for a merge by hand? [y/N] "
    ):
        return 1
    person, today = run.cast[MERGE_PERSON], context.today
    marker = DateField(MARKER_WORDS, today.year, today.month, today.day)
    note = marker_line(today)
    both = (
        run.card(MERGE_PERSON, note=note, dates=(marker,), phone=person.phone),
        run.card(MERGE_PERSON, note=note, dates=(marker,), email=person.email),
    )
    outcome = run.writer.save(both)
    report.line("merge_setup_note_included", outcome.ok)
    if not outcome.ok:
        outcome = run.writer.save([_without_note(card) for card in both])
    report.line("merge_setup_save", outcome.ok)
    if not outcome.ok:
        report.failure("merge_setup", outcome.failure)
        return 1
    report.line("merge_setup_cards", len(run.person_cards(unified=False, keys=DATE_KEYS)))
    report.line("next_step", "merge_the_two_cards_by_hand_then_run_merge_check")
    return 0


def cmd_merge_check(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    started = _start(backend, report, args, context)
    if started is None:
        return 1
    run, _ = started
    raw, failure = _marker_read(lambda keys: run.person_cards(unified=False, keys=keys))
    unified, _ = _marker_read(lambda keys: run.person_cards(unified=True, keys=keys))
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
    if failure is not None:
        report.line("merge_note_read", "failed")
        report.failure("merge_note_read", failure)
    else:
        notes = sum(note_markers(card.note) for card in raw)
        report.line("merge_note_markers", notes)
        report.line("merge_marker_survives_note", notes > 0)
    return 0


def cmd_cleanup(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    """Remove from the test container what an earlier run of the probe left behind, and only what
    it can prove is the probe's (`find_owned`): never a card that only carries the shared marker,
    never a group that only has a probe-like name. Those are counted and left."""
    writer = Writer(backend, args.container)
    if _verify(report, writer) is None:
        return 1
    cards, _ = _marker_read(lambda keys: list(writer.raw_cards(keys)))
    owned = find_owned(cards, backend.groups(args.container), load_cast(context.cast))
    report.line("cleanup_cards", len(owned.cards))
    report.line("cleanup_groups", len(owned.groups))
    report.line("cleanup_skipped_cards", owned.skipped_cards)
    report.line("cleanup_skipped_groups", owned.skipped_groups)
    marked_not_ours = sum(
        1
        for card in cards
        if card.identifier not in owned.cards and (date_markers(card) or note_markers(card.note))
    )
    report.line("cleanup_marked_not_ours", marked_not_ours)
    if not (owned.cards or owned.groups):
        return 0
    if not _confirmed(
        report,
        context,
        f"remove {len(owned.cards)} cards and {len(owned.groups)} groups that the probe made"
        " from the test container? [y/N] ",
    ):
        return 1
    operations: list[Operation] = [
        *(DeleteGroup(identifier) for identifier in owned.groups),
        *(DeleteCard(identifier) for identifier in owned.cards),
    ]
    outcome = writer.save(operations)
    report.line("cleanup_save", outcome.ok)
    report.line("cards_after", len(writer.raw_cards()))
    return 0 if outcome.ok else 1


COMMANDS = {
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
    read = commands.add_parser("read", help="status and containers; no card field is read")
    read.add_argument("--ids", action="store_true", help="show container identifiers (terminal)")
    for name, text in (
        ("run", "the automatic probes in the test container; removes what it makes"),
        ("merge-setup", "add two fictional cards to merge by hand in Contacts"),
        ("merge-check", "after the merge: does the marker survive, and how is it read"),
        (
            "cleanup",
            "remove the cards and groups the probe can prove it made from the test container",
        ),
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
        return int(COMMANDS[args.command](backend, report, args, context))
    except BackendFailure as error:
        report.failure("probe", error.failure)
    except Exception:
        # Only that it failed: an exception's text can quote what the framework was asked about.
        report.line("probe_failure", "exception")
    return 1
