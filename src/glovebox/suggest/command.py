"""`glovebox label suggest`: read the sources, rank the address book, show the plan, and write
the labels the operator confirms.

The plan goes to the operator's terminal and nowhere else: names, addresses and numbers appear
only there. The existing labels are read from the gate's database opened read-only. The list
within `--top` is written after an interactive "yes" or `--yes`; the identities on no card are
asked about one line at a time, on a terminal only, and everything confirmed is written at the
end through `label_import.write_label_identities` (the write path of `label import`), in one
transaction that only adds.
"""

import shlex
import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from string import ascii_lowercase
from typing import TextIO

from glovebox.access import Access, LabelTie
from glovebox.contacts.book import YES_REFUSED, Book, BookEmpty, BookUnreadable, LiveBook
from glovebox.contacts.card import Card
from glovebox.contacts.newcards import CardMaker, add_or_report, gate_write_after_cards
from glovebox.contacts.plan import Plan, lines_of
from glovebox.contacts.reconcile import STALE, plan_of
from glovebox.contacts.vcard_book import VCardBook
from glovebox.label_import import shown, write_label_identities
from glovebox.suggest import imap, imessage, label_matches, o365, signal_desktop, whatsapp
from glovebox.suggest.ask import STOP, Question, ask
from glovebox.suggest.cards import CardPlan, Offer, ask_cards
from glovebox.suggest.config import SourceConfig, load_config
from glovebox.suggest.events import Links, SourceRead, SuggestError, merged
from glovebox.suggest.mail import MAIL_CHANNELS
from glovebox.suggest.names import Author, Held, Hint, Hints
from glovebox.suggest.numbers import country_code
from glovebox.suggest.people import (
    card_names,
    people_of,
    resolve,
    with_whatsapp_ids,
    without_unmatched_rewrites,
)
from glovebox.suggest.ranking import Ranked, Standing, in_window, rank
from glovebox.suggest.ties import TieLine, fresh_ties, newly_given, ties_for
from glovebox.suggest.unmatched import Candidate, Unmatched, find_unmatched
from glovebox.suggest.unproposed import (
    SharedIdentity,
    Unproposed,
    find_shared,
    in_order,
    not_proposed,
)

DEFAULT_TOP = 100
MAX_TOP = 250
DEFAULT_MORE = 50
MAX_MORE = 250
ON_A_CARD = "on a card, not proposed"
NOT_ON_A_CARD = "not on a card"
BULK_HIDDEN = "mail senders hidden as likely newsletters or no-reply"
BULK_LISTED = "mail senders listed as likely newsletters or no-reply"
# The letters that choose one of the cards that share an identity, without the one that stops.
OFFER_LETTERS = ascii_lowercase.replace(STOP, "")
# In front of the letter that chooses a name the contact chose for themselves.
CONTACT_KEY = "!"
# The tag of a line that asks whether to record the ties a store newly gives: `t1`.
TIE_PREFIX = "t"
Entry = Candidate | Unproposed | SharedIdentity
Reader = Callable[[SourceConfig, datetime], SourceRead]
# What each kind needs of its entry in the config, checked for every source before any is read:
# a source that cannot be read fails alone, but an entry that is wrong is the operator's to fix.
CHECKS: dict[str, Callable[[SourceConfig], object]] = {
    "imessage": SourceConfig.path,
    "whatsapp": SourceConfig.path,
    signal_desktop.KIND: SourceConfig.path,
    "imap": imap.check,
    "o365": o365.check,
}


def run(
    contacts: Path | None,
    config_path: Path,
    *,
    top: int,
    region: str | None,
    yes: bool,
    now: datetime,
    out: TextIO,
    stdin: TextIO,
    more: int = DEFAULT_MORE,
    find: str | None = None,
    include_bulk: bool = False,
    book: Book | None = None,
    live: LiveBook | None = None,
    card_maker: CardMaker | None = None,
) -> int:
    """`contacts` is the vCard file the operator exported; `book` replaces the reader of that
    file as the source of the people, and the file is then only named in the cleanup hint.

    With `live` (`--contacts`, GLB-3.06) the people come from the live book instead and
    `contacts` is None: the counts of the reconciliation are printed first, the ties found
    beside a label are written with it, and `--yes` is refused, as it is for `label import`.
    With `card_maker` too (GLB-3.07) a person confirmed on no card, who has a number or address,
    can be given a card in Contacts before the labels are written (`suggest/cards.py`)."""
    if live is not None and yes:
        raise SuggestError(YES_REFUSED)
    if contacts is not None:
        contacts = contacts.expanduser()  # a quoted `~/…` reaches us unexpanded, as in the docs
    config = load_config(config_path)
    for source in config.sources:
        if source.kind not in CHECKS:
            raise SuggestError(f"a source's `kind` is one of: {', '.join(CHECKS)}")
        source.name()
        CHECKS[source.kind](source)
    if top < 1:
        raise SuggestError("--top is at least 1")
    if more < 0:
        raise SuggestError("--more is 0 or more")
    if find is not None and not find.strip():
        raise SuggestError("--find needs some text to look for")
    code = country_code(region) if region is not None else None
    if top > MAX_TOP:
        print(f"--top is capped at {MAX_TOP}", file=out)
        top = MAX_TOP
    if more > MAX_MORE:
        print(f"--more is capped at {MAX_MORE}", file=out)
        more = MAX_MORE
    if live is not None:
        book_read = live.read()
        cards = list(book_read.cards)
    else:
        if book is None:
            if contacts is None:
                raise SuggestError("give the .vcf file, or --contacts")
            book = VCardBook(contacts)
        cards = _cards_of(book)
    labels = _existing_labels(config.gate_db)
    window = timedelta(days=365 * config.window_years)
    people, skipped = people_of(cards, code)
    # The gate's accounts are read for one thing only: which login files the sidecar must not use.
    gate_logins = (
        o365.gate_login_files(config.gate_db)
        if any(source.kind == "o365" for source in config.sources)
        else []
    )
    # A name a messenger holds is read, shown and found by only where a person is typing and
    # reading: otherwise the stores are asked whether a name is held, never what it is.
    terminal = not yes and _is_terminal(stdin, out)
    readers = _readers(gate_logins, terminal)
    reads = [_read(readers, source, now - window) for source in config.sources]

    events = [event for read in reads for event in read.events]
    links = merged(read.links for read in reads)
    known_ids = frozenset(known for read in reads for known in read.known_ids)
    found_identities = known_ids | {event.identity for event in events}
    found_identities |= {number for event in events if (number := links.number_of(event.identity))}
    resolution = resolve(
        without_unmatched_rewrites(with_whatsapp_ids(people, known_ids), found_identities), labels
    )
    on_cards = frozenset(resolution.shared).union(
        *(person.matching for person in resolution.people)
    )
    ranked, unowned = rank(
        resolution.people,
        in_window(events, now, window),
        now,
        links,
        labels.keys() | on_cards,
        labels.keys(),
    )
    eligible = [entry for entry in ranked if entry.eligible]
    proposals = [entry for entry in eligible if not entry.person.labeled]
    chosen = proposals[:top]
    already = [entry for entry in eligible if entry.person.labeled]
    held_names = _merged_names(reads)
    found = find_unmatched(
        unowned, links, labels, on_cards, card_names(cards, code), now, held_names, include_bulk
    )
    tie_plan = None
    card_plan = None
    if live is not None:
        access = Access(config.gate_db)
        reconciliation = plan_of(access, book_read, region, code, False)
        for line in _reconciliation_lines(reconciliation, config_path):
            print(line, file=out)
        tie_plan = _tie_plan(ranked, chosen, found, links, labels, access.contact_ties())
        if card_maker is not None:
            card_plan = CardPlan(
                card_maker,
                {candidate.identities: candidate for candidate in found.candidates},
                shown(book_read.container),
                now.astimezone(UTC).date(),
                code,
                lambda: plan_of(access, live.read(), region, code, False) == reconciliation,
            )

    for line in _plan_lines(chosen, proposals, top, already, tie_plan):
        print(line, file=out)
    print("", file=out)
    counts = [
        ("cards read", len(cards)),
        ("cards matched", len(ranked)),
        ("cards skipped (unreadable, or the name is not a valid label)", skipped),
        ("already labeled", f"{resolution.already_labeled} identities"),
        ("duplicate identities dropped", resolution.duplicates),
        ("unmatched messenger IDs", found.count),
    ]
    if any(read.kind in MAIL_CHANNELS and read.failure is None for read in reads):
        counts += _mail_counts(found, include_bulk)
    if links.conflicting:
        counts.append(("IDs with conflicting numbers, left without one", len(links.conflicting)))
    for name, count in counts:
        print(f"{name}: {count}", file=out)
    for place, (source, read) in enumerate(zip(config.sources, reads, strict=True), start=1):
        print(_source_line(place, source, read, now - window, now), file=out)
    print("", file=out)
    if all(read.failure is not None for read in reads):
        print("no source could be read: nothing written", file=out)
        _print_cleanup(contacts, config.sources, gate_logins, out)
        return 1

    unproposed = in_order(
        [
            *not_proposed(ranked, top),
            *find_shared(unowned, links, labels, on_cards, resolution.shared, now),
        ]
    )
    ties = {} if tie_plan is None else tie_plan.fresh
    listed = [
        *_print_section(ON_A_CARD, unproposed, more, find, code, ties, out),
        *_print_section(NOT_ON_A_CARD, found.candidates, more, find, code, ties, out),
    ]
    if tie_plan is not None:
        _print_ties_asked(tie_plan.asked, out)
    if find is not None and (matching := sum(c.matches(find, code) for c in found.hidden_bulk)):
        print(
            f'hidden mail senders matching "{shown(find.strip())}": {matching} '
            "(--include-bulk lists them)",
            file=out,
        )
    if (listed or (tie_plan and tie_plan.asked)) and not terminal:
        print("no question is asked: one is asked on a terminal, and not with --yes", file=out)
    selected = [(entry.person.label, entry.identities) for entry in chosen]
    questions = listed if terminal else []
    if tie_plan is not None and not terminal:
        tie_plan = replace(tie_plan, asked=())
    status = _confirm_and_write(
        config.gate_db, selected, questions, labels, links, yes, out, stdin, tie_plan, card_plan
    )
    _print_cleanup(contacts, config.sources, gate_logins, out)
    return status


@dataclass(frozen=True)
class TiePlan:
    """The ties of a `--contacts` run (`suggest/ties.py`): `fresh` is each messenger-only
    identity that may be written with its card identity, written with the confirmation of the
    line its label is confirmed on; `carried` the ties a store newly gives for the people
    within `--top`, written with the bulk answer; `asked` those of the other people, a question
    each, on a terminal only."""

    fresh: Mapping[str, str]
    carried: tuple[TieLine, ...]
    asked: tuple[TieLine, ...]


def _tie_plan(
    ranked: Sequence[Ranked],
    chosen: Sequence[Ranked],
    found: Unmatched,
    links: Links,
    labels: Mapping[str, str],
    known: Sequence[tuple[str, str]],
) -> TiePlan:
    new = newly_given(ranked, links, labels, known)
    within = {entry.person.matching for entry in chosen}
    return TiePlan(
        fresh_ties(ranked, found.candidates, links),
        tuple(line for line in new if line.key in within),
        tuple(sorted((line for line in new if line.key not in within), key=_by_person)),
    )


def _by_person(line: TieLine) -> tuple[str, tuple[str, ...]]:
    return line.person, tuple(tie.identity for tie in line.ties)


def _reconciliation_lines(plan: Plan, config_path: Path) -> list[str]:
    """What `label import --contacts` would do now, as counts and no name, ahead of this
    command's own plan; this command changes no label that exists (GLB-3.06)."""
    lines = [*lines_of(plan, names=False), ""]
    if not plan.empty:
        lines.append(
            "run `glovebox label import --contacts --config "
            f"{shlex.quote(str(config_path))}` to apply these: label suggest only adds labels"
        )
        lines.append("")
    return lines


def _print_ties_asked(lines: Sequence[TieLine], out: TextIO) -> None:
    """The labeled IDs of the people outside `--top` that a store now ties to their card: each
    is a line of its own, asked on a terminal."""
    if not lines:
        return
    print(f"labeled IDs that a store now ties to a card ({len(lines)}):", file=out)
    for place, line in enumerate(lines, start=1):
        print(f" {TIE_PREFIX}{place}  {_tie_subject(line)}", file=out)
        for tie in line.ties:
            print(f"     {_tie_text(tie.identity, tie.card_identity)}", file=out)


def _tie_subject(line: TieLine) -> str:
    count = len(line.ties)
    return f"{shown(line.person)}, {count} ID{'' if count == 1 else 's'}"


def _mail_counts(found: Unmatched, include_bulk: bool) -> list[tuple[str, int | str]]:
    """The counts of the mail senders on no card (GLB-2.11), before `--find` and `--more`: all of
    them, and the ones a rule marks as likely newsletters or no-reply addresses, hidden by default
    and listed with `--include-bulk`. Pages never change them."""
    bulk: tuple[str, int | str]
    if include_bulk:
        listed = sum(1 for candidate in found.candidates if candidate.bulk_rule_name)
        bulk = (BULK_LISTED, listed)
    else:
        bulk = (BULK_HIDDEN, f"{len(found.hidden_bulk)} (--include-bulk lists them)")
    return [("unmatched mail senders", found.mail_count), bulk]


def _print_cleanup(
    contacts: Path | None,
    sources: Sequence[SourceConfig],
    gate_logins: Sequence[Path],
    out: TextIO,
) -> None:
    """What the operator is left to delete: the address book they exported (none when the
    people came from Contacts) and each Office 365 login made for the run, but never a file
    that is one of the gate's own logins."""
    if contacts is not None:
        print(f"to delete the address book you exported: rm {shlex.quote(str(contacts))}", file=out)
    for source in sources:
        if source.kind == "o365":
            login = source.path("credentials")
            if not o365.is_gate_login(login, gate_logins):
                print(f"to delete the Office 365 login: rm {shlex.quote(str(login))}", file=out)


def _is_terminal(stdin: TextIO, out: TextIO) -> bool:
    """Whether a person is typing and reading: only then is a line of the plan asked about."""
    return stdin.isatty() and out.isatty()


def _confirm_and_write(
    gate_db: Path,
    selected: Sequence[tuple[str, tuple[str, ...]]],
    questions: Sequence[Question],
    labels: Mapping[str, str],
    links: Links,
    yes: bool,
    out: TextIO,
    stdin: TextIO,
    tie_plan: TiePlan | None = None,
    card_plan: CardPlan | None = None,
) -> int:
    """Ask what is to be asked, then write everything confirmed in one transaction. `selected`
    is the list within `--top`, which the bulk question (or `--yes`) confirms; `questions` are
    the lines of the plan that are asked one at a time. The status is 1 when the operator was
    asked and confirmed nothing, and when they interrupt, which writes nothing; 0 when something
    was written or there was nothing to propose. At a label question the end of the input stops
    the questions as `q` does, and keeps what was confirmed. With a `tie_plan` (`--contacts`) the
    ties go in the same transaction: those found beside a label with that label's confirmation,
    and the ones a store newly gives with the line they are on. There `q` at a label question,
    and the end of the input at the bulk question or a label question, also end every question
    after it, the label and tie questions (a `q` at a tie question is an answer of no, as any
    answer but `y` is); a vCard run asks its label questions after the bulk question whatever
    the answer to it.

    With a `card_plan` (GLB-3.07) a last question follows the others, unless they were stopped:
    whether to add a card for the people just confirmed on no card. Contacts comes first: the
    cards are made and read back before the gate is written, and if they are not all made the
    gate is not written at all, so that what the operator confirmed is asked again and the cards
    that were made are found, marked, by the next run (`contacts/newcards.py`)."""
    confirmed: list[tuple[str, tuple[str, ...]]] = []
    tied: list[LabelTie] = []
    chosen_cards: list[Offer] = []
    asked = False
    stopped = False
    try:
        identities = _identity_count(selected)
        if identities and yes:
            confirmed = list(selected)
        elif identities:
            out.write(f"write {identities} label(s) for {len(selected)} contact(s)? [y/N] ")
            out.flush()
            asked = True
            answer = stdin.readline()
            # The end of the input here ends every question after it, for `--contacts`; a vCard
            # run goes on to its label questions as it always did.
            stopped = tie_plan is not None and not answer
            if answer.strip().lower() in ("y", "yes"):
                confirmed = list(selected)
        if tie_plan is not None and confirmed:
            # The people within `--top` are confirmed together with the ties on their lines.
            tied += [tie for line in tie_plan.carried for tie in line.ties]
        if questions and not stopped:
            print("", file=out)
            asked = True
            answers = ask(
                questions,
                lambda label: _named_elsewhere(label, labels, links, confirmed),
                out,
                stdin,
            )
            confirmed += answers.labels
            stopped = stopped or answers.stopped
            if confirmed:
                summary = f"{_identity_count(confirmed)} label(s) for {len(confirmed)} contact(s)"
                print(f"confirmed: {summary}", file=out)
        if tie_plan is not None and tie_plan.asked and not stopped:
            print("", file=out)
            asked = True
            tied += _ask_ties(tie_plan.asked, out, stdin)
        if card_plan is not None and not stopped and (offers := card_plan.offers(confirmed)):
            print("", file=out)
            asked = True
            chosen_cards = ask_cards(card_plan, offers, out, stdin)
    except KeyboardInterrupt:
        print("\ninterrupted: nothing written", file=out)
        return 1
    if not confirmed and not tied:
        print("nothing written" if asked else "nothing to write", file=out)
        return 1 if asked else 0
    made = 0
    if card_plan is not None and chosen_cards:
        if not card_plan.unchanged():
            raise SuggestError(STALE)
        wishes = [offer.wish for offer in chosen_cards]
        added = add_or_report(
            card_plan.maker, wishes, day=card_plan.day, country_code=card_plan.code, out=out
        )
        if added is None:
            return 1
        made = added.count
        # A card that is there holds a number or an address the label was not confirmed under
        # (the number a LID is tied to): it is labeled with the person, as the card names it.
        for offer in added.made_of(chosen_cards):
            confirmed = [*confirmed, *offer.also_labeled()]
    if tie_plan is None:
        inserted = write_label_identities(Access(gate_db), confirmed, insert_only=True)
        new_ties = 0
    else:
        pairs = [(i, label) for label, identities in confirmed for i in identities]
        found = [*ties_for(confirmed, tie_plan.fresh), *tied]
        with gate_write_after_cards(made, out):
            inserted, new_ties = Access(gate_db).write_contact_labels_with_ties(
                pairs, found, insert_only=True
            )
    count = _identity_count(confirmed)
    if count or tie_plan is None:
        print(f"wrote {len(inserted)} label(s)", file=out)
    if len(inserted) < count:
        print(f"{count - len(inserted)} already labeled meanwhile, left as they are", file=out)
    if tie_plan is not None:
        print(f"wrote {new_ties} tie(s)", file=out)
    try:
        report = label_matches.lines(label_matches.read_matches(gate_db, inserted))
    except SuggestError as error:  # the labels are written: a count that fails changes nothing
        report = [f"the stored items could not be counted: {error}"]
    for line in report:
        print(line, file=out)
    return 0


def _ask_ties(lines: Sequence[TieLine], out: TextIO, stdin: TextIO) -> list[LabelTie]:
    """One yes or no for each person whose labeled IDs a store now ties to their card; anything
    but a `y` leaves the line as it is, and the end of the input stops the questions."""
    confirmed: list[LabelTie] = []
    for place, line in enumerate(lines, start=1):
        out.write(f"{TIE_PREFIX}{place} {_tie_subject(line)}: record the tie(s)? [y/N] ")
        out.flush()
        answer = stdin.readline()
        if not answer:
            break
        if answer.strip().lower() in ("y", "yes"):
            confirmed += line.ties
    return confirmed


def _identity_count(pairs: Sequence[tuple[str, tuple[str, ...]]]) -> int:
    return sum(len(identities) for _, identities in pairs)


def _named_elsewhere(
    label: str,
    labels: Mapping[str, str],
    links: Links,
    confirmed: Sequence[tuple[str, tuple[str, ...]]],
) -> int:
    """How many other contacts have `label`: in the gate, where a number and its WhatsApp ID are
    one contact and an address and a number of one person are two, and among those confirmed."""
    in_gate = {links.number_of(i) or i for i, held in labels.items() if held == label}
    return len(in_gate) + sum(1 for held, _ in confirmed if held == label)


def _print_section(
    title: str,
    entries: Sequence[Entry],
    more: int,
    find: str | None,
    code: str | None,
    ties: Mapping[str, str],
    out: TextIO,
) -> list[Question]:
    """A section of the plan, cut at `more` lines after `find` has chosen, and a question for
    each line it shows: they are asked about on a terminal. Each kind of line is numbered on its
    own (`c1`, `s1`, `u1`) in the order shown."""
    if more == 0 or not entries:
        return []
    chosen = list(entries)
    if find is not None:
        chosen = [entry for entry in entries if entry.matches(find, code)]
        title += f', matching "{shown(find.strip())}"'
        if not chosen:
            print(f"{title}: none of {len(entries)}", file=out)
            return []
    listed = chosen[:more]
    print(f"{title} ({len(listed)} shown of {len(chosen)}):", file=out)
    questions: list[Question] = []
    placed: Counter[str] = Counter()
    for entry in listed:
        placed[entry.prefix] += 1
        lines, question = _describe(f"{entry.prefix}{placed[entry.prefix]}", entry, ties)
        for line in lines:
            print(line, file=out)
        questions.append(question)
    if len(chosen) > len(listed):
        raise_more = f"--more N lists up to {MAX_MORE}, " if more < MAX_MORE else ""
        print(
            f"  {len(chosen) - len(listed)} more not shown: {raise_more}"
            "--find TEXT narrows the list",
            file=out,
        )
    return questions


def _describe(tag: str, entry: Entry, ties: Mapping[str, str]) -> tuple[list[str], Question]:
    """The lines of the plan for one entry and the question about it."""
    match entry:
        case Candidate():
            keyed = _hint_keys(entry.hints)
            return _candidate_lines(tag, entry, keyed, ties), Question(
                tag,
                entry.identities,
                _subject(entry.identities),
                {key: hint.text for key, hint in keyed},
            )
        case Unproposed():
            count = len(entry.identities)
            subject = f"{entry.label}, {count} identit{'y' if count == 1 else 'ies'}"
            return _unproposed_lines(tag, entry, ties), Question(
                tag, entry.identities, subject, {"y": entry.label}
            )
        case SharedIdentity():
            offers = {_offer_key(place): name for place, name in enumerate(entry.names)}
            return _shared_lines(tag, entry, offers), Question(
                tag, entry.identities, _subject(entry.identities), offers
            )


def _offer_key(place: int) -> str:
    """The key of the card name at `place`: a letter, and past the letters `#26`, `#27`, ...
    which is no label, so it can never be taken for one that was typed."""
    return OFFER_LETTERS[place] if place < len(OFFER_LETTERS) else f"#{place + 1}"


def _hint_keys(hints: Hints) -> list[tuple[str, Hint]]:
    """The key of each name a messenger holds for a line, the operator's own names first: a letter
    for a name from the operator's phone contacts, and the same letter after `!` for one the contact
    chose. `!` is no part of a label, so the key of a contact's name is never a label that was
    typed, and a line offers its own names only."""
    placed: Counter[Author] = Counter()
    keyed = []
    for hint in hints.offered:
        key = _offer_key(placed[hint.author])
        placed[hint.author] += 1
        keyed.append((key if hint.author is Author.OPERATOR else CONTACT_KEY + key, hint))
    return keyed


def _subject(identities: Sequence[str]) -> str:
    """What a question names of a line with several identities: the first, and how many more."""
    more = len(identities) - 1
    return shown(identities[0]) + (f" (+{more} more)" if more > 0 else "")


def _detail(standing: Standing) -> str:
    """The days, the last one, whether anything came back, the score and, for a standing that is
    not eligible, which rule it misses."""
    detail = (
        f"     {standing.contact_days} contact days, last {standing.last_contact}, "
        f"received: {'yes' if standing.received else 'no'}, score {standing.score:.2f}"
    )
    if (reason := standing.ineligible_reason) is not None:
        detail += f"   not eligible: {reason}"
    return detail


def _tie_note(identities: Sequence[str], ties: Mapping[str, str]) -> list[str]:
    """The line that says which of `identities` are written with a tie, and to which card
    identity; none where there is none."""
    found = [_tie_text(i, ties[i]) for i in identities if i in ties]
    return [f"     ties: {', '.join(found)}"] if found else []


def _tie_text(identity: str, card_identity: str) -> str:
    return f"{shown(identity)} to {shown(card_identity)}"


def _candidate_lines(
    tag: str, candidate: Candidate, keyed: Sequence[tuple[str, Hint]], ties: Mapping[str, str]
) -> list[str]:
    """The lines of the plan for one candidate: its identities with the sources that recorded
    them, its standing, and the names the messengers hold for it, each under its key with its
    source and author, or only that a name is held."""
    who = ", ".join(
        f"{','.join(candidate.channels[identity])} {shown(identity)}"
        for identity in candidate.identities
    )
    if candidate.number is None:
        number = candidate.hidden
    elif candidate.number not in candidate.identities:
        number = f"number {candidate.number}"
    else:
        number = None
    lines = [f" {tag}  {who}{f' ({number})' if number else ''}", _detail(candidate.standing)]
    lines += _tie_note(candidate.identities, ties)
    lines += [
        f"     {key}) {hint.text}  {', '.join(hint.sources)}: {hint.author.value}"
        for key, hint in keyed
    ]
    if candidate.bulk_rule_name:
        lines.append(
            f"     likely newsletter or no-reply ({candidate.bulk_rule_name}): "
            "listed because of --include-bulk"
        )
    hints = candidate.hints
    if hints.refused:
        other = "another name is" if keyed else "a name is"
        lines.append(f"     {other} held that is no valid label: not shown")
    if hints.unread:
        lines.append("     a name is held (shown on a terminal only)")
    return lines


def _unproposed_lines(tag: str, person: Unproposed, ties: Mapping[str, str]) -> list[str]:
    """The line of a person on a card who was not proposed, with the reason."""
    standing = person.standing
    fields = [
        person.label,
        f"{standing.score:.2f}",
        f"{standing.contact_days} contact days",
        ",".join(standing.channels),
        person.reason,
    ]
    return [f" {tag}  " + "  ".join(fields), *_tie_note(person.identities, ties)]


def _shared_lines(tag: str, shared: SharedIdentity, offers: Mapping[str, str]) -> list[str]:
    """The lines of an identity that several cards hold: its identities, its standing and the
    name of each card under the key that chooses it. An identity that already has a label is
    shown too, marked, since it is what the operator looks the line up by."""
    who = ", ".join(
        shown(identity) + ("" if identity in shared.identities else " (labeled)")
        for identity in shared.every
    )
    return [
        f" {tag}  {who}, on {shared.cards} cards",
        _detail(shared.standing),
        *[f"     {key}) {label}" for key, label in offers.items()],
    ]


def _plan_lines(
    chosen: Sequence[Ranked],
    proposals: Sequence[Ranked],
    top: int,
    labeled: Sequence[Ranked],
    tie_plan: TiePlan | None = None,
) -> list[str]:
    lines = []
    carried = {} if tie_plan is None else {line.key: line for line in tie_plan.carried}
    for position, entry in enumerate(chosen, start=1):
        fields = [
            str(position),
            entry.person.label,
            f"{entry.score:.2f}",
            f"{entry.contact_days} contact days",
            ",".join(entry.channels),
            f"{len(entry.identities)} identities",
        ]
        rewritten = [shown(i.value) for i in entry.person.unlabeled if i.kind == "rewritten"]
        derived = [shown(i.value) for i in entry.person.unlabeled if i.kind == "whatsapp"]
        if rewritten:
            fields.append(f"rewritten: {', '.join(rewritten)}")
        if derived:
            fields.append(f"whatsapp: {', '.join(derived)}")
        if entry.chat_ids:
            fields.append(f"chat IDs: {', '.join(shown(i) for i in entry.chat_ids)}")
        if tie_plan is not None:
            texts = [_tie_text(i, tie_plan.fresh[i]) for i in entry.chat_ids if i in tie_plan.fresh]
            if (line := carried.get(entry.person.matching)) is not None:
                texts += [_tie_text(t.identity, t.card_identity) for t in line.ties]
            if texts:
                fields.append(f"ties: {', '.join(texts)}")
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


def _merged_names(reads: Sequence[SourceRead]) -> dict[str, tuple[Held, ...]]:
    """The names the sources hold, under every identity one of them holds a name for."""
    names: dict[str, tuple[Held, ...]] = {}
    for read in reads:
        for identity, held in read.names.items():
            names[identity] = names.get(identity, ()) + held
    return names


def _readers(gate_logins: Sequence[Path], reveal: bool) -> dict[str, Reader]:
    """The reader of each kind: `gate_logins` are the login files of the gate's accounts, and
    `reveal` whether a messenger's names may be read, which is so on a terminal only."""
    return {
        "imessage": imessage.read_events,
        "whatsapp": partial(whatsapp.read_events, reveal=reveal),
        signal_desktop.KIND: partial(signal_desktop.read_events, reveal=reveal),
        "imap": imap.read_events,
        "o365": partial(o365.read_events, gate_files=gate_logins),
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
    anything was found in it; or why it could not be read."""
    name = source.name()
    who = f"source {place} ({read.kind}{f' {name}' if name else ''})"
    if read.failure is not None:
        return f"{who}: FAILED, {read.failure}"
    held = f"{len(read.events)} events"
    if read.events:
        first = min(event.when for event in read.events).date()
        last = max(event.when for event in read.events).date()
        held += f" dated {first} to {last}"
    chats = f", {read.note}" if read.note else ""
    return (
        f"{who}: {held}, scanned {since.date()} to {until.date()}{chats}, "
        f"read in {read.seconds:.1f} s"
    )


def _cards_of(book: Book) -> list[Card]:
    try:
        return book.cards()
    except BookUnreadable:
        raise SuggestError("the vCard file cannot be read as a UTF-8 text file") from None
    except BookEmpty:
        raise SuggestError("the vCard file holds no vCard") from None


def _existing_labels(gate_db: Path) -> dict[str, str]:
    """The labels the gate holds, read through a connection that cannot write."""
    try:
        with closing(sqlite3.connect(f"{gate_db.absolute().as_uri()}?mode=ro", uri=True)) as db:
            rows = db.execute("select identity, label from contact_labels").fetchall()
    except sqlite3.Error:
        raise SuggestError("the gate database cannot be read: check `gate_db`") from None
    return {str(identity): str(label) for identity, label in rows}
