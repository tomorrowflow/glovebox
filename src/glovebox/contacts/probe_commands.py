"""The commands of the Contacts probe and its entry point (GLB-3.01).

`read` writes nothing and reads no field of a card. The others write only to the container named
with `--container`, which has to pass the guard (`glovebox.contacts.guard`), and each asks one
`y` on a terminal first, saying what it will add and remove. `docs/environments.md`, "The
Contacts probe", has the whole run.
"""

import argparse
import os
import secrets
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TextIO

from glovebox.contacts.guard import ContainerRecord, GuardRefused
from glovebox.contacts.marker import MARKER_WORDS, marker_line
from glovebox.contacts.probe import (
    DATE_KEYS,
    MARKER_KEYS,
    MERGE_PERSON,
    NO_KEYS,
    Run,
    Writer,
    probe_atomic,
    probe_date,
    probe_group,
    probe_note,
    step,
)
from glovebox.contacts.probe_model import (
    AddCard,
    Backend,
    BackendFailure,
    CardKeys,
    CardRecord,
    Context,
    DateField,
    Failure,
    FrameworkUnavailable,
    Report,
    date_markers,
    load_cast,
    note_markers,
)
from glovebox.contacts.probe_writes import (
    HAND_PERSON,
    probe_leave_group,
    probe_nameless,
    probe_plain_updates,
    probe_updates,
    stocked_card,
)
from glovebox.written_record import read_written

AGENT_LABEL = "glovebox.contacts-probe"  # the label of deploy/launchd/glovebox.contacts-probe.plist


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


def _guard_changed(report: Report, refused: GuardRefused) -> None:
    """The guard refused in the middle of a run: the container changed under the probe."""
    report.line("guard_changed", True)
    report.line("guard_reason", refused.reason)


def _start(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> tuple[Run, ContainerRecord] | None:
    """The guard on the named container, and a run over it, or None if the guard refuses."""
    writer = Writer(backend, args.container, load_cast(context.cast), secrets.token_hex(4))
    container = _verify(report, writer)
    if container is None:
        return None
    return Run(writer, report, context.today), container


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
    report.line("cards_total", sum(container.cards for container in containers))
    if args.ids:
        if context.interactive:
            for number, container in enumerate(containers, start=1):
                report.identifier(f"container_{number}_id", container.identifier)
        else:
            report.line("ids", "refused_not_a_terminal")
    return 0


def _scratch_run(
    backend: Backend,
    report: Report,
    args: argparse.Namespace,
    context: Context,
    prompt: str,
    steps: Callable[[Run], None],
) -> int:
    """A run that makes fictional cards and groups in the test container, takes `steps` over
    them, and removes what it can still prove it made; the counts before and after say whether
    it did."""
    started = _start(backend, report, args, context)
    if started is None:
        return 1
    run, container = started
    report.line("other_containers", len(backend.containers()) - 1)
    if not _confirmed(report, context, prompt.format(cards=container.cards)):
        return 1
    try:
        steps(run)
    except GuardRefused as refused:
        _guard_changed(report, refused)
    finally:
        run.remove_created()
    report.line("cards_before", container.cards)
    report.line("cards_after", len(run.writer.raw_cards()))
    report.line("groups_before", container.groups)
    report.line("groups_after", len(backend.groups(args.container)))
    return 0


def cmd_run(backend: Backend, report: Report, args: argparse.Namespace, context: Context) -> int:
    def steps(run: Run) -> None:
        note_usable = step(report, "note", lambda: probe_note(run))
        date_usable = step(report, "date", lambda: probe_date(run))
        step(report, "atomic", lambda: probe_atomic(run))
        step(report, "group", lambda: probe_group(run))
        report.line(
            "marker_form", "note" if note_usable else "date_field" if date_usable else "none"
        )

    return _scratch_run(
        backend,
        report,
        args,
        context,
        "add fictional cards and groups to the test container ({cards} cards now)"
        " and remove them again? [y/N] ",
        steps,
    )


def cmd_write_run(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    """The new writes on cards the probe makes (GLB-4.01): the three updates, a card with no name
    in a group, one card out of a group. The hand-edited card and the merged card are
    `write-setup` and `write-check`."""

    def steps(run: Run) -> None:
        step(report, "plain", lambda: probe_plain_updates(run))
        step(report, "nameless", lambda: probe_nameless(run))
        step(report, "leave", lambda: probe_leave_group(run))

    return _scratch_run(
        backend,
        report,
        args,
        context,
        "add fictional cards and groups to the test container ({cards} cards now), change"
        " them, and remove them again? [y/N] ",
        steps,
    )


def cmd_write_setup(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    """Two fictional cards that stay: one for the operator to give a note, a photo and a postal
    address by hand, and one with no name in a group, to look at in Contacts and on the phone."""
    started = _start(backend, report, args, context)
    if started is None:
        return 1
    run, _ = started
    present = len(run.person_cards(unified=False, keys=NO_KEYS, person=HAND_PERSON))
    if present:
        report.line("hand_card_present", present)
        return 1
    if not _confirmed(
        report,
        context,
        "add two fictional cards and a group to the test container, to be changed by hand"
        " and looked at? [y/N] ",
    ):
        return 1
    saved = run.save([stocked_card(run, HAND_PERSON)])
    report.line("hand_card_save", saved.outcome.ok)
    if not saved.outcome.ok:
        report.failure("hand_card_save", saved.outcome.failure)
    step(report, "nameless", lambda: probe_nameless(run))
    report.line("next_step", "add_a_note_a_photo_and_a_postal_address_by_hand_then_run_write_check")
    return 0 if saved.outcome.ok else 1


def cmd_write_check(
    backend: Backend, report: Report, args: argparse.Namespace, context: Context
) -> int:
    """The three updates on the one card of the hand-edited kind or the merged kind, which stays
    in the test container for the operator to look at."""
    writer = Writer(backend, args.container, load_cast(context.cast), None)
    if _verify(report, writer) is None:
        return 1
    prefix = args.card
    found = writer.person_cards(
        unified=False, keys=DATE_KEYS, person=HAND_PERSON if prefix == "hand" else MERGE_PERSON
    )
    report.line(f"{prefix}_card_records", len(found))
    if len(found) != 1:
        report.line("write_check", "no_card_found" if not found else "not_one_record")
        return 1
    if found[0].identifier not in writer.owned().cards:
        report.line("write_check", "not_proven_ours")
        return 1
    if not _confirmed(
        report,
        context,
        "add one number and one date to the card, add one related name and remove it again? [y/N] ",
    ):
        return 1
    try:
        step(
            report,
            prefix,
            lambda: probe_updates(writer, report, found[0].identifier, prefix, context.today),
        )
    except GuardRefused as refused:
        _guard_changed(report, refused)
        return 1
    report.line("next_step", "look_at_the_card_in_contacts_then_run_cleanup")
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
    gate = None
    if args.gate_db is not None:
        # The sync's candidate cards, proven by what is on the card and in the scratch gate's
        # written record, never a token (GLB-4.04): what the operator's run of the sync left.
        gate = read_written(args.gate_db)
        report.line("cleanup_gate_record", gate is not None)
    writer = Writer(backend, args.container, load_cast(context.cast), None, gate)
    if _verify(report, writer) is None:
        return 1
    owned = writer.owned()
    report.line("cleanup_cards", len(owned.cards))
    report.line("cleanup_groups", len(owned.groups))
    report.line("cleanup_skipped_cards", owned.skipped_cards)
    report.line("cleanup_skipped_groups", owned.skipped_groups)
    cards, _ = _marker_read(lambda keys: list(writer.raw_cards(keys)))
    ours = set(owned.cards)
    report.line(
        "cleanup_marked_not_ours",
        sum(
            1
            for card in cards
            if card.identifier not in ours and (date_markers(card) or note_markers(card.note))
        ),
    )
    if not (owned.cards or owned.groups):
        return 0
    if not _confirmed(
        report,
        context,
        f"remove {len(owned.cards)} cards and {len(owned.groups)} groups that the probe made"
        " from the test container? [y/N] ",
    ):
        return 1
    outcome = writer.save(owned.deletions())
    report.line("cleanup_save", outcome.ok)
    report.line("cards_after", len(writer.raw_cards()))
    if gate is not None:
        left = writer.owned()
        report.line("cleanup_candidate_cards_left", len(left.cards))
    return 0 if outcome.ok else 1


COMMANDS = {
    "read": cmd_read,
    "agent": cmd_read,  # what launchd starts (GLB-4.01): `read`, with its lines in a file (`main`)
    "run": cmd_run,
    "write-run": cmd_write_run,
    "write-setup": cmd_write_setup,
    "write-check": cmd_write_check,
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
    agent = commands.add_parser(
        "agent",
        help="what launchd starts (GLB-4.01): status and counts, written to a mode-0600 file",
    )
    agent.add_argument(
        "--output", type=Path, required=True, help="the file the lines are appended to (mode 0600)"
    )
    agent.set_defaults(ids=False)
    for name, text in (
        ("run", "the automatic probes in the test container; removes what it makes"),
        (
            "write-run",
            "the new writes on fictional cards: three updates, no name, out of a group",
        ),
        ("write-setup", "add a card to edit by hand and a card with no name, which stay"),
        ("merge-setup", "add two fictional cards to merge by hand in Contacts"),
        ("merge-check", "after the merge: does the marker survive, and how is it read"),
        (
            "cleanup",
            "remove the cards and groups the probe can prove it made from the test container",
        ),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--container", required=True, help="identifier from `read --ids`")
    commands.choices["cleanup"].add_argument(
        "--gate-db",
        type=Path,
        default=None,
        help="the scratch gate's database: also removes the sync's candidate cards it proves",
    )
    check = commands.add_parser(
        "write-check", help="the three updates on the hand-edited card or the merged card"
    )
    check.add_argument("--container", required=True, help="identifier from `read --ids`")
    check.add_argument("--card", choices=("hand", "merged"), required=True)
    for command in commands.choices.values():
        command.add_argument(
            "--timeout", type=float, default=60.0, help="seconds to wait for the permission prompt"
        )
    return parser


def open_private(path: Path) -> tuple[TextIO, int]:
    """The file the agent appends to, mode 0600 from its first byte and made so if it existed
    with wider rights, and the number of blocks an earlier start wrote to it."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    os.fchmod(descriptor, 0o600)
    stream = os.fdopen(descriptor, "a+", encoding="utf-8")
    stream.seek(0)
    return stream, sum(line.startswith("agent_run: ") for line in stream)


def main(argv: Sequence[str], context: Context) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "agent":
        return _run(args, context, Report(context.out))
    try:
        stream, earlier = open_private(args.output)
    except OSError:
        Report(context.out).line("agent_output", "unwritable")
        return 1
    with stream:
        report = Report(stream)
        report.line("agent_run", earlier + 1)
        report.line("agent_minute", int(context.clock() // 60))
        report.line("started_by", "launchd" if context.launchd_label == AGENT_LABEL else "other")
        try:
            status = _run(args, context, report)
        finally:
            report.line("agent_finished", True)
    Report(context.out).line("agent_output", "written")
    return status


def _run(args: argparse.Namespace, context: Context, report: Report) -> int:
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
