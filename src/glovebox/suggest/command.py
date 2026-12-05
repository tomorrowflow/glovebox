"""`glovebox label suggest`: read the sources, rank the address book, show the plan, and write
the labels the operator confirms.

The plan goes to the operator's terminal and nowhere else: names, addresses and numbers appear
only there. The existing labels are read from the gate's database opened read-only, and the
write goes through `label_import.write_labels`, after an interactive "yes" or `--yes`.
"""

import shlex
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TextIO

from glovebox.access import Access
from glovebox.label_import import shown, write_labels
from glovebox.suggest import imap, imessage, o365, signal_desktop, whatsapp
from glovebox.suggest.config import SourceConfig, load_config
from glovebox.suggest.events import SourceRead, SuggestError
from glovebox.suggest.numbers import country_code
from glovebox.suggest.people import (
    people_of,
    resolve,
    with_whatsapp_ids,
    without_unmatched_rewrites,
)
from glovebox.suggest.ranking import Ranked, rank
from glovebox.vcard import Card, parse_cards

DEFAULT_TOP = 100
MAX_TOP = 250
Reader = Callable[[SourceConfig, datetime], SourceRead]
# What each kind needs of its entry in the config, checked for every source before any is read:
# a source that cannot be read is skipped, but an entry that is wrong is the operator's to fix.
CHECKS: dict[str, Callable[[SourceConfig], object]] = {
    "imessage": SourceConfig.path,
    "whatsapp": SourceConfig.path,
    signal_desktop.KIND: SourceConfig.path,
    "imap": imap.check,
    "o365": o365.check,
}


def run(
    contacts: Path,
    config_path: Path,
    *,
    top: int,
    region: str | None,
    yes: bool,
    now: datetime,
    out: TextIO,
    stdin: TextIO,
) -> int:
    contacts = contacts.expanduser()  # a quoted `~/…` reaches us unexpanded, as in the docs
    config = load_config(config_path)
    for source in config.sources:
        if source.kind not in CHECKS:
            raise SuggestError(f"a source's `kind` is one of: {', '.join(CHECKS)}")
        source.name()
        CHECKS[source.kind](source)
    if top < 1:
        raise SuggestError("--top is at least 1")
    code = country_code(region) if region is not None else None
    if top > MAX_TOP:
        print(f"--top is capped at {MAX_TOP}", file=out)
        top = MAX_TOP
    cards = _cards_of(contacts)
    labels = _existing_labels(config.gate_db)
    window = timedelta(days=365 * config.window_years)
    people, skipped = people_of(cards, code)
    # Mail is read for the people of the address book only: no other address is kept.
    wanted = frozenset(identity.value for person in people for identity in person.identities)
    # The gate's accounts are read for one thing only: which login files the sidecar must not use.
    gate_logins = (
        o365.gate_login_files(config.gate_db)
        if any(source.kind == "o365" for source in config.sources)
        else []
    )
    readers = _readers(wanted, gate_logins)
    reads = [_read(readers, source, now - window) for source in config.sources]

    events = [event for read in reads for event in read.events]
    known_ids = frozenset(known for read in reads for known in read.known_ids)
    found_identities = known_ids | {event.identity for event in events}
    resolution = resolve(
        without_unmatched_rewrites(with_whatsapp_ids(people, known_ids), found_identities), labels
    )
    ranked, matched = rank(resolution.people, events, now, window)
    eligible = [entry for entry in ranked if entry.eligible]
    proposals = [entry for entry in eligible if not entry.person.labeled]
    chosen = proposals[:top]
    already = [entry for entry in eligible if entry.person.labeled]

    for line in _plan_lines(chosen, proposals, top, already):
        print(line, file=out)
    print("", file=out)
    counts = [
        ("cards read", len(cards)),
        ("cards matched", matched),
        ("cards skipped (unreadable, or the name is not a valid label)", skipped),
        ("already labeled", f"{resolution.already_labeled} identities"),
        ("duplicate identities dropped", resolution.duplicates),
        ("unmatched messenger IDs", sum(read.unmatched for read in reads)),
    ]
    for name, count in counts:
        print(f"{name}: {count}", file=out)
    for place, (source, read) in enumerate(zip(config.sources, reads, strict=True), start=1):
        print(_source_line(place, source, read, now - window, now), file=out)
    print("", file=out)
    if all(read.failure is not None for read in reads):
        print("no source could be read: nothing written", file=out)
        _print_cleanup(contacts, config.sources, gate_logins, out)
        return 1

    selected = [
        (entry.person.label, tuple(identity.value for identity in entry.person.unlabeled))
        for entry in chosen
    ]
    identities = sum(len(values) for _, values in selected)
    status = _confirmed_write(config.gate_db, selected, len(chosen), identities, yes, out, stdin)
    _print_cleanup(contacts, config.sources, gate_logins, out)
    return status


def _print_cleanup(
    contacts: Path, sources: Sequence[SourceConfig], gate_logins: Sequence[Path], out: TextIO
) -> None:
    """What the operator is left to delete: the address book and each Office 365 login made for
    the run, but never a file that is one of the gate's own logins."""
    print(f"to delete the address book you exported: rm {shlex.quote(str(contacts))}", file=out)
    for source in sources:
        if source.kind == "o365":
            login = source.path("credentials")
            if not o365.is_gate_login(login, gate_logins):
                print(f"to delete the Office 365 login: rm {shlex.quote(str(login))}", file=out)


def _confirmed_write(
    gate_db: Path,
    selected: Sequence[tuple[str, Sequence[str]]],
    people: int,
    identities: int,
    yes: bool,
    out: TextIO,
    stdin: TextIO,
) -> int:
    if not identities:
        print("nothing to write", file=out)
        return 0
    if not yes:
        out.write(f"write {identities} label(s) for {people} contact(s)? [y/N] ")
        out.flush()
        if stdin.readline().strip().lower() not in ("y", "yes"):
            print("nothing written", file=out)
            return 1
    written = write_labels(Access(gate_db), selected, insert_only=True)
    print(f"wrote {written} label(s)", file=out)
    if written < identities:
        print(f"{identities - written} already labeled meanwhile, left as they are", file=out)
    return 0


def _plan_lines(
    chosen: Sequence[Ranked], proposals: Sequence[Ranked], top: int, labeled: Sequence[Ranked]
) -> list[str]:
    lines = []
    for position, entry in enumerate(chosen, start=1):
        fields = [
            str(position),
            entry.person.label,
            f"{entry.score:.2f}",
            f"{entry.contact_days} contact days",
            ",".join(entry.channels),
            f"{len(entry.person.unlabeled)} identities",
        ]
        rewritten = [shown(i.value) for i in entry.person.unlabeled if i.kind == "rewritten"]
        derived = [shown(i.value) for i in entry.person.unlabeled if i.kind == "whatsapp"]
        if rewritten:
            fields.append(f"rewritten: {', '.join(rewritten)}")
        if derived:
            fields.append(f"whatsapp: {', '.join(derived)}")
        lines.append("\t".join(fields))
    if len(proposals) > len(chosen):
        lines.append(
            f"cut line: rank {len(chosen)} scores {chosen[-1].score:.2f}; "
            f"{len(proposals) - len(chosen)} more are eligible, the next scores "
            f"{proposals[len(chosen)].score:.2f}"
        )
    else:
        lowest = f"; the lowest scores {chosen[-1].score:.2f}" if chosen else ""
        lines.append(f"all {len(chosen)} eligible people fit under --top {top}{lowest}")
    if labeled:
        lines += ["", "already labeled, not proposed:"]
        lines += [f"  {entry.person.label}\t{entry.score:.2f}" for entry in labeled]
    return lines


def _readers(wanted: frozenset[str], gate_logins: Sequence[Path]) -> dict[str, Reader]:
    """The reader of each kind: `wanted` is every identity on the vCard, `gate_logins` the login
    files of the gate's accounts."""
    return {
        "imessage": imessage.read_events,
        "whatsapp": whatsapp.read_events,
        signal_desktop.KIND: signal_desktop.read_events,
        "imap": partial(imap.read_events, identities=wanted),
        "o365": partial(o365.read_events, identities=wanted, gate_files=gate_logins),
    }


def _read(readers: dict[str, Reader], source: SourceConfig, since: datetime) -> SourceRead:
    """The events of one source; a source that cannot be read does not stop the others."""
    try:
        return readers[source.kind](source, since)
    except SuggestError as error:
        return SourceRead(source.kind, [], 0.0, failure=str(error))


def _source_line(
    place: int, source: SourceConfig, read: SourceRead, since: datetime, until: datetime
) -> str:
    """One source of the run: its place in the config (never its path) and the name the operator
    gave it, what it held and the period that was scanned, which is the window whether or not
    anything was found in it; or why it could not be read or was left out."""
    name = source.name()
    who = f"source {place} ({read.kind}{f' {name}' if name else ''})"
    if read.failure is not None:
        return f"{who}: FAILED, {read.failure}"
    if read.skipped is not None:
        return f"{who}: {read.skipped}"
    held = f"{len(read.events)} events"
    if read.events:
        first = min(event.when for event in read.events).date()
        last = max(event.when for event in read.events).date()
        held += f" dated {first} to {last}"
    chats = (
        f", {read.matched} conversations with a number, {read.unmatched} unmatched (no number)"
        if read.matched is not None
        else ""
    )
    return (
        f"{who}: {held}, scanned {since.date()} to {until.date()}{chats}, "
        f"read in {read.seconds:.1f} s"
    )


def _cards_of(contacts: Path) -> list[Card]:
    try:
        cards = parse_cards(contacts.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        raise SuggestError("the vCard file cannot be read as a UTF-8 text file") from None
    if not cards:
        raise SuggestError("the vCard file holds no vCard")
    return cards


def _existing_labels(gate_db: Path) -> dict[str, str]:
    """The labels the gate holds, read through a connection that cannot write."""
    try:
        with closing(sqlite3.connect(f"{gate_db.absolute().as_uri()}?mode=ro", uri=True)) as db:
            rows = db.execute("select identity, label from contact_labels").fetchall()
    except sqlite3.Error:
        raise SuggestError("the gate database cannot be read: check `gate_db`") from None
    return {str(identity): str(label) for identity, label in rows}
