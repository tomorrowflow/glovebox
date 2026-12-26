"""`glovebox contacts sync` and `contacts status` (GLB-4.02, `docs/prd/contacts-sync.md`, "The sync
run" and "Contacts to the gate"): what one run applies, holds and records.

Everything runs over the `FakeBook` and the fictional cast; nothing touches Contacts. The seam is
the command through `cli.run`, with the gate's database read back as the operator would see it.
"""

import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from glovebox.access import LABELS_CHANGED, Access
from glovebox.contacts.book import Refusal
from glovebox.contacts.card import Card
from glovebox.contacts.lock import container_lock
from tests.fake_book import FakeBook
from tests.fake_writer import PIN, FakeWriter
from tests.hostile import CORPUS, corpus_fragments
from tests.reconcile_world import (
    BOB,
    CARA,
    CARA_LID,
    CAROL,
    EARLIER,
    ELLA,
    NOW,
    Terminal,
    fillers,
    person,
)
from tests.sync_world import BOB_CARD, ELLA_CARD, Scene, at, cast, make_scene, numbered


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    return make_scene(tmp_path)


def whole_book() -> list[Card]:
    """A book large enough that one card fewer is still a whole read."""
    return [*cast(), *fillers(30)]


def removal_book(scene: Scene, count: int) -> tuple[FakeBook, list[str]]:
    """`count` labels from Contacts on numbers that no card holds, and a book of the cast."""
    gone = scene.labeled_from_contacts(count)
    return FakeBook(*cast()), gone


def state_line(result_out: str) -> str:
    [line] = [line for line in result_out.splitlines() if line.startswith("state: ")]
    return line.removeprefix("state: ")


# --- each row of the table of "Contacts to the gate" ---------------------------------------------


def test_a_rename_is_applied_with_nobody_asked(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")

    result = scene.sync(FakeBook(BOB_CARD))

    assert result.status == 0 and result.err == ""
    assert scene.world.labels() == {BOB: ("Robert Sample", "contacts")}
    assert "to the gate: 1 renamed, 0 new, 0 follow their card, 0 removed" in result.out
    assert state_line(result.out) == "ok"


def test_a_new_identity_of_an_adopted_card_is_labeled(scene: Scene) -> None:
    scene.world.label(BOB, "Robert Sample", "contacts")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,), emails=(ELLA,)))

    result = scene.sync(book)

    assert scene.world.labels() == {
        BOB: ("Robert Sample", "contacts"),
        ELLA: ("Robert Sample", "contacts"),
    }
    assert "1 new" in result.out


def test_a_label_that_is_its_cards_follows_it_and_takes_the_origin_contacts(scene: Scene) -> None:
    scene.world.label(BOB, "Robert Sample")  # origin gate, the card's own name

    result = scene.sync(FakeBook(BOB_CARD))

    assert scene.world.labels() == {BOB: ("Robert Sample", "contacts")}
    assert "1 follow their card" in result.out


def test_a_new_card_line_and_a_marked_card_with_no_label_are_never_applied(scene: Scene) -> None:
    scene.world.label(CAROL, "Carol Placeholder")  # origin gate, on no card: `new card`
    book = FakeBook(
        BOB_CARD,
        person("Dave", "Marked", emails=("dave@example.test",), marked=True),
    )
    scene.world.label(BOB, "Robert Sample", "contacts")

    result = scene.sync(book)

    assert scene.world.labels() == {
        BOB: ("Robert Sample", "contacts"),
        CAROL: ("Carol Placeholder", "gate"),
    }
    assert state_line(result.out) == "ok"


def test_what_is_kept_as_stored_is_not_touched(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    twin = person("Bobby", "Twin", numbers=(BOB,))  # a number on two cards belongs to neither
    book = FakeBook(BOB_CARD, twin, person("Kim", "Nameless", emails=("kim@example.test",)))

    scene.sync(book)

    assert scene.world.labels() == {BOB: ("Bob Old", "contacts")}


def test_a_card_whose_name_is_no_valid_label_is_never_trimmed(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    book = FakeBook(person(" Robert", "Sample", numbers=(BOB,)))

    scene.sync(book)

    assert scene.world.labels() == {BOB: ("Bob Old", "contacts")}


# --- nothing is taken for gone on one read -------------------------------------------------------


def test_a_number_missed_by_one_read_keeps_its_label_and_loses_it_at_the_second(
    scene: Scene,
) -> None:
    book, gone = removal_book(scene, 1)

    first = scene.sync(book, now=at(0))
    too_soon = scene.sync(book, now=at(5))
    second = scene.sync(book, now=at(10))

    assert "0 removed" in first.out and "0 removed" in too_soon.out
    assert state_line(first.out) == state_line(too_soon.out) == "ok"
    assert "1 removed" in second.out and scene.world.labels() == {}
    assert gone[0] not in scene.world.labels()


def test_ten_minutes_apart_is_measured_to_the_second_not_to_the_minute(scene: Scene) -> None:
    book, _ = removal_book(scene, 1)
    first_miss = NOW + timedelta(seconds=59)  # stored as 09:30 if it were cut to a minute

    scene.sync(book, now=first_miss)
    nine_minutes_one_second = scene.sync(book, now=first_miss + timedelta(minutes=9, seconds=1))
    ten_minutes = scene.sync(book, now=first_miss + timedelta(minutes=10))

    assert "0 removed" in nine_minutes_one_second.out
    assert "1 removed" in ten_minutes.out


def test_a_number_that_is_back_between_two_reads_loses_nothing(scene: Scene) -> None:
    book, gone = removal_book(scene, 1)
    others = whole_book()
    book.replace(*others)
    card = person("Gone", "A", numbers=(gone[0],))

    scene.sync(book, now=at(0))
    book.replace(*others, card)
    back = scene.sync(book, now=at(12))
    book.replace(*others)
    third = scene.sync(book, now=at(25))  # missed again: the clock starts over
    fourth = scene.sync(book, now=at(36))

    assert "0 removed" in back.out and "0 removed" in third.out
    assert "1 removed" in fourth.out and scene.world.labels() == {}


def test_an_incomplete_read_that_sees_the_number_again_clears_its_first_miss(
    scene: Scene,
) -> None:
    book, gone = removal_book(scene, 1)
    others = whole_book()
    seen = person("Gone", "A", numbers=(gone[0],))
    book.replace(*others)

    scene.sync(book, now=at(0))  # a complete read misses it: recorded
    book.replace(*others, seen, Card(problem="unreadable"))
    incomplete = scene.sync(book, now=at(12))  # not the whole book, but the number is there
    assert scene.rows("select * from contacts_missing") == []
    book.replace(*others)
    first_again = scene.sync(book, now=at(25))  # a new first miss, not a second one
    kept = scene.world.labels()
    second_again = scene.sync(book, now=at(36))

    assert state_line(incomplete.out) == "incomplete_read"
    assert "0 removed" in first_again.out and set(kept) == {gone[0]}
    assert "1 removed" in second_again.out and scene.world.labels() == {}


def test_an_incomplete_read_that_sees_the_number_clears_the_miss_of_the_ids_tied_to_it(
    scene: Scene,
) -> None:
    scene.world.label(CARA, "Cara Placeholder", "contacts")
    scene.world.label(CARA_LID, "Cara Placeholder", "contacts")
    scene.world.tie(CARA_LID, CARA, "Cara Placeholder")
    others = whole_book()
    book = FakeBook(*others)

    scene.sync(book, now=at(0))
    assert len(scene.rows("select * from contacts_missing")) == 2  # the number and its LID
    book.replace(
        *others, person("Cara", "Placeholder", numbers=(CARA,)), Card(problem="unreadable")
    )
    scene.sync(book, now=at(12))

    assert scene.rows("select * from contacts_missing") == []


def test_an_incomplete_read_that_does_not_see_the_number_neither_counts_nor_clears_a_miss(
    scene: Scene,
) -> None:
    book, gone = removal_book(scene, 1)
    others = whole_book()
    book.replace(*others)

    scene.sync(book, now=at(0))
    first_miss = scene.rows("select * from contacts_missing")
    # The number may be on the card that could not be read: it is not seen, so nothing changes.
    book.replace(*others, Card(problem="unreadable", numbers=(gone[0],)))
    incomplete = scene.sync(book, now=at(12))
    after_incomplete = scene.rows("select * from contacts_missing")
    book.replace(*others)
    second = scene.sync(book, now=at(25))

    assert state_line(incomplete.out) == "incomplete_read"
    assert len(first_miss) == 1 and after_incomplete == first_miss
    assert "1 removed" in second.out  # two complete reads, both missing it, 25 minutes apart


def test_a_tie_the_removal_brings_with_it_is_removed_with_the_number(scene: Scene) -> None:
    scene.world.label(CARA, "Cara Placeholder", "contacts")
    scene.world.label(CARA_LID, "Cara Placeholder", "contacts")
    scene.world.tie(CARA_LID, CARA, "Cara Placeholder")
    book = FakeBook(*cast())

    scene.sync(book, now=at(0))
    result = scene.sync(book, now=at(10))

    assert "1 removed" in result.out and scene.world.labels() == {}
    assert scene.world.access.contact_ties() == []


# --- the threshold, over 24 hours ----------------------------------------------------------------


def test_a_batch_of_six_removals_is_held_whole_and_five_are_applied(scene: Scene) -> None:
    six, _ = removal_book(scene, 6)
    scene.sync(six, now=at(0))

    held = scene.sync(six, now=at(10))

    assert "held for you: 6 removals, 0 renames" in held.out and state_line(held.out) == "held"
    assert len(scene.world.labels()) == 6  # not even the first five

    scene.world.access.remove_contact_label(numbered(6)[5])
    applied = scene.sync(six, now=at(20))

    assert "5 removed" in applied.out and state_line(applied.out) == "ok"
    assert scene.world.labels() == {}


def test_five_applied_and_one_more_inside_24_hours_is_held_then_applied_after_them(
    scene: Scene,
) -> None:
    book, gone = removal_book(scene, 5)
    scene.sync(book, now=at(0))
    assert "5 removed" in scene.sync(book, now=at(10)).out

    scene.world.label("+4915550999", "Late One", "contacts")
    scene.sync(book, now=at(30))
    held = scene.sync(book, now=at(45))
    still = scene.sync(book, now=at(hours=23))
    after = scene.sync(book, now=at(10, hours=24))

    assert "held for you: 1 removals" in held.out and state_line(held.out) == "held"
    assert state_line(still.out) == "held"
    assert "1 removed" in after.out and state_line(after.out) == "ok"
    assert scene.world.labels() == {}


def test_the_hold_began_when_it_first_did_and_not_when_it_was_seen_again(scene: Scene) -> None:
    book, _ = removal_book(scene, 6)
    scene.sync(book, now=at(0))
    scene.sync(book, now=at(10))
    scene.sync(book, now=at(25))

    shown = scene.status(now=at(26)).out

    assert "held for you: 6 removals, 0 renames, since 2026-12-21T09:40Z" in shown


# --- a read that is not the whole book ----------------------------------------------------------


@pytest.mark.parametrize(
    "why",
    ["unreadable", "containers", "cards", "region"],
)
def test_every_incomplete_read_holds_all_removals(scene: Scene, why: str) -> None:
    book, _ = removal_book(scene, 1)
    scene.sync(book, now=at(0))  # the first read that misses the number: the next one is due
    if why == "unreadable":
        book.replace(*book.cards(), Card(problem="unreadable", numbers=(CARA,)))
    elif why == "containers":
        scene.world.stamp(containers=2, cards=2)
    elif why == "cards":
        book.replace(*book.cards(), *fillers(2))
        scene.world.stamp(containers=1, cards=40)
    else:
        scene.write_config(default_region=None)
        book.replace(*book.cards(), person("Tom", "Berg", numbers=("0170 5550104",)))

    result = scene.sync(book, now=at(10))

    assert state_line(result.out) == "incomplete_read" and "incomplete" in result.out
    assert "held for you: 1 removals" in result.out and "0 removed" in result.out
    assert len(scene.world.labels()) == 1


def test_a_shrinking_book_cannot_lower_the_baseline(scene: Scene) -> None:
    book, _ = removal_book(scene, 1)
    scene.world.stamp(containers=1, cards=100)

    book.replace(*cast(), *fillers(90))  # 92 cards: within a tenth of 100, a whole read
    whole = scene.sync(book, now=at(0))
    book.replace(*cast(), *fillers(83))  # 85: within a tenth of 92 but not of 100
    shrunk = scene.sync(book, now=at(10))
    book.replace(*cast(), *fillers(83))
    shrunk_again = scene.sync(book, now=at(20))

    assert state_line(whole.out) == "ok"
    assert state_line(shrunk.out) == state_line(shrunk_again.out) == "incomplete_read"
    assert len(scene.world.labels()) == 1
    assert scene.rows("select containers, cards from contacts_baseline") == [(1, 92)]


def test_only_a_reconciliation_the_operator_confirms_lowers_the_baseline(scene: Scene) -> None:
    book, _ = removal_book(scene, 1)
    scene.world.stamp(containers=1, cards=100)
    book.replace(*cast(), *fillers(83))  # 85 cards

    assert state_line(scene.sync(book, now=at(0)).out) == "incomplete_read"
    confirmed = scene.world.run(book, "--fewer-cards", typed="n\n")
    assert confirmed.status == 1  # asked, nothing confirmed: the baseline stays
    assert state_line(scene.sync(book, now=at(10)).out) == "incomplete_read"

    scene.world.label(BOB, "Bob Old", "contacts")  # a line the operator confirms
    assert scene.world.run(book, "--fewer-cards", typed="y\n").status == 0

    assert scene.rows("select containers, cards from contacts_baseline") == []
    assert state_line(scene.sync(book, now=at(20)).out) == "ok"


# --- renames -------------------------------------------------------------------------------------


def renamed_cast(count: int) -> tuple[FakeBook, list[str]]:
    identities = numbered(count, 300)
    return (
        FakeBook(
            *[person("New", chr(ord("A") + n), numbers=(i,)) for n, i in enumerate(identities)]
        ),
        identities,
    )


def test_ten_renames_are_applied_and_eleven_are_held(scene: Scene) -> None:
    book, identities = renamed_cast(11)
    for identity in identities:
        scene.world.label(identity, "Old Name", "contacts")

    held = scene.sync(book)
    assert "held for you: 0 removals, 11 renames" in held.out and state_line(held.out) == "held"
    assert {label for label, _ in scene.world.labels().values()} == {"Old Name"}

    scene.world.access.remove_contact_label(identities[10])
    book.replace(*book.cards()[:10])
    applied = scene.sync(book)

    assert "10 renamed" in applied.out and state_line(applied.out) == "ok"


# --- a hold the operator answers -----------------------------------------------------------------


def test_a_hold_answered_n_stays_and_one_answered_y_ends(scene: Scene) -> None:
    book, _ = removal_book(scene, 6)
    scene.sync(book, now=at(0))
    assert state_line(scene.sync(book, now=at(10)).out) == "held"

    declined = scene.world.run(book, typed="n\n")
    still = scene.sync(book, now=at(20))
    assert declined.status == 1 and len(scene.world.labels()) == 6
    assert state_line(still.out) == "held"

    answered = scene.world.run(book, typed="y\n")
    after = scene.sync(book, now=at(30))
    assert answered.status == 0 and scene.world.labels() == {}
    assert state_line(after.out) == "ok" and "held for you: 0 removals" in after.out


# --- states --------------------------------------------------------------------------------------


def test_the_first_state_of_the_order_is_the_one_that_holds(scene: Scene) -> None:
    book, _ = removal_book(scene, 6)
    scene.sync(book, now=at(0))
    scene.sync(book, now=at(10))  # held

    book.replace(*book.cards(), Card(problem="unreadable"))
    incomplete = scene.sync(book, now=at(20))  # held and incomplete: incomplete_read is first
    assert state_line(incomplete.out) == "incomplete_read"
    assert "contacts sync: incomplete_read" in scene.status(now=at(21)).out

    stopped = scene.sync(book, now=at(30), scheduled=True)
    assert state_line(stopped.out) == "incomplete_read"
    assert scene.status(now=at(30 + 46)).out.startswith("contacts sync: stopped")


def test_a_sync_that_nobody_scheduled_never_looks_stopped(scene: Scene) -> None:
    scene.sync(FakeBook(*cast()), now=at(0))

    assert scene.status(now=at(hours=40)).out.startswith("contacts sync: ok")


def test_a_scheduled_run_makes_a_later_silence_a_stopped_sync_and_unscheduled_forgets_it(
    scene: Scene,
) -> None:
    scene.sync(FakeBook(*cast()), now=at(0), scheduled=True)

    assert scene.status(now=at(45)).out.startswith("contacts sync: ok")
    assert scene.status(now=at(46)).out.startswith("contacts sync: stopped")

    forgot = scene.status("--unscheduled", now=at(120))

    assert forgot.out.startswith("contacts sync: ok")
    assert "last scheduled run: never" in forgot.out and "last complete run: 2026" in forgot.out
    assert scene.status(now=at(hours=48)).out.startswith("contacts sync: ok")


def test_status_before_any_run_is_never_and_makes_no_database(tmp_path: Path) -> None:
    scene = make_scene(tmp_path / "fresh")
    (tmp_path / "fresh").mkdir(exist_ok=True)
    scene.world.db.unlink()  # a scratch gate that no run has made

    result = scene.status("--config", str(scene.config))

    assert result.out == "contacts sync: never\n" and not scene.world.db.exists()


def test_a_refused_permission_is_recorded_as_permission_lost(scene: Scene) -> None:
    scene.world.label(BOB, "Robert Sample", "contacts")

    result = scene.sync(FakeBook(BOB_CARD, refuses=Refusal.PERMISSION_DENIED))

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.PERMISSION_DENIED.value}\n"
    assert scene.status().out.startswith("contacts sync: permission_lost")
    assert scene.world.labels() == {BOB: ("Robert Sample", "contacts")}


@pytest.mark.parametrize(
    "reason", [Refusal.CONTAINER_MISSING, Refusal.ENUMERATION, Refusal.NO_READER]
)
def test_a_missing_container_or_framework_is_recorded_as_blocked(
    scene: Scene, reason: Refusal
) -> None:
    result = scene.sync(FakeBook(refuses=reason))

    assert result.err == f"glovebox: {reason.value}\n"
    assert scene.status().out.startswith("contacts sync: blocked")


def test_a_config_that_pins_no_container_is_blocked_with_one_fixed_line(scene: Scene) -> None:
    scene.write_config(container="")

    result = scene.world.cli(["contacts", "sync", "--config", str(scene.config)])

    assert result.err == f"glovebox: {Refusal.NO_PIN.value}\n"
    assert scene.status().out.startswith("contacts sync: blocked")


def test_a_failed_run_keeps_the_hold_the_run_before_it_recorded(scene: Scene) -> None:
    book, _ = removal_book(scene, 6)
    scene.sync(book, now=at(0))
    scene.sync(book, now=at(10))

    scene.sync(FakeBook(refuses=Refusal.PERMISSION_DENIED), now=at(20))

    assert "held for you: 6 removals, 0 renames, since" in scene.status(now=at(21)).out


# --- the lock, and a label that lands during a run -----------------------------------------------


def test_a_run_against_a_held_lock_writes_nothing_and_leaves_no_record(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    book = FakeBook(BOB_CARD)

    with container_lock(scene.world.db.parent, PIN):
        result = scene.sync(book)

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert book.reads == 0
    assert scene.world.access.sync_record() is None
    assert scene.world.labels() == {BOB: ("Bob Old", "contacts")}
    assert scene.sync(book).status == 0  # the lock is free again


def test_the_card_writers_and_a_confirmed_import_are_refused_while_a_run_holds_the_lock(
    scene: Scene,
) -> None:
    scene.world.label(CAROL, "Carol Placeholder")  # a `new card` line, which makes a card
    scene.world.label(CARA, "Cara Gone", "contacts")  # and a removal line, which writes the gate
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    busy = f"glovebox: {Refusal.GROUPS_BUSY.value}\n"

    with container_lock(scene.world.db.parent, PIN):
        cards = scene.world.write_cards(book, writer, typed="y\ny\n")
        removal = scene.world.write_cards(book, writer, typed="y\n")

    assert cards.err == busy and removal.err == busy
    assert writer.saves == [] and book.holds() == (ELLA_CARD,)
    assert scene.world.labels() == {
        CAROL: ("Carol Placeholder", "gate"),
        CARA: ("Cara Gone", "contacts"),
    }
    assert scene.world.access.last_reconciliation() == EARLIER  # what the label helper stamped


def test_a_confirmed_import_is_not_refused_when_no_run_holds_the_lock(scene: Scene) -> None:
    scene.world.label(CARA, "Cara Gone", "contacts")

    result = scene.world.write_cards(FakeBook(ELLA_CARD), FakeWriter(FakeBook()), typed="y\n")

    assert result.status == 0 and scene.world.labels() == {}


def test_a_run_against_a_held_lock_does_not_even_make_or_migrate_the_database(
    scene: Scene, tmp_path: Path
) -> None:
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    scene.config.write_text(
        json.dumps({"gate_db": str(fresh / "scratch.db"), "contacts": {"container": PIN}})
    )
    scene.config.chmod(0o600)

    with container_lock(fresh, PIN):
        result = scene.sync(FakeBook(*cast()))

    assert result.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert not (fresh / "scratch.db").exists()


def test_the_lock_file_is_beside_the_gate_database(scene: Scene) -> None:
    scene.sync(FakeBook(*cast()))

    assert [p.name for p in scene.world.db.parent.glob("glovebox-contacts-*.lock")] != []


def test_a_label_add_that_lands_during_a_run_fails_the_transaction_whole(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    scene.world.label(ELLA, "Ella Old", "contacts")
    original = Access.sync_memory

    def landing(self: Access, identities: object, now: object) -> object:
        # The plan is made; the operator types a label before the run writes.
        scene.world.access.set_contact_label(ELLA, "Ella Typed")
        return original(self, identities, now)  # type: ignore[arg-type]

    monkeypatch.setattr(Access, "sync_memory", landing)

    result = scene.sync(FakeBook(BOB_CARD, ELLA_CARD))

    assert result.status == 1 and result.err == f"glovebox: {LABELS_CHANGED}\n"
    assert scene.world.labels() == {BOB: ("Bob Old", "contacts"), ELLA: ("Ella Typed", "gate")}
    assert scene.status().out.startswith("contacts sync: blocked")
    monkeypatch.undo()
    assert scene.sync(FakeBook(BOB_CARD, ELLA_CARD)).status == 0  # the next run tries again
    assert scene.world.labels()[BOB] == ("Robert Sample", "contacts")
    assert scene.world.labels()[ELLA] == ("Ella Aaltonen", "contacts")


def test_two_runs_in_a_row_change_nothing_the_second_time(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    scene.world.label(ELLA, "Ella Aaltonen")  # follows its card
    book = FakeBook(BOB_CARD, ELLA_CARD)

    first = scene.sync(book, now=at(0))
    after_first = scene.world.labels(), scene.world.access.contact_ties()
    second = scene.sync(book, now=at(1))

    assert "1 renamed" in first.out and "1 follow their card" in first.out
    assert "0 renamed, 0 new, 0 follow their card, 0 removed" in second.out
    assert (scene.world.labels(), scene.world.access.contact_ties()) == after_first


def test_a_run_that_changes_nothing_writes_nothing_but_the_record(scene: Scene) -> None:
    scene.world.label(BOB, "Robert Sample", "contacts")
    book = FakeBook(BOB_CARD)
    scene.sync(book, now=at(0))
    before = scene.rows("select * from contact_labels"), scene.rows("select * from contact_ties")

    scene.sync(book, now=at(30), scheduled=True)

    assert (
        scene.rows("select * from contact_labels"),
        scene.rows("select * from contact_ties"),
    ) == before
    assert scene.rows("select * from contacts_missing") == []
    assert scene.rows("select * from contacts_removals") == []


# --- what the output and the record hold ----------------------------------------------------------


def hostile_book(text: str) -> FakeBook:
    return FakeBook(
        Card(given_name=text, family_name=text, organization=text, nickname=text, numbers=(BOB,)),
        Card(
            given_name="Cara",
            family_name="Sample",
            organization=text,
            nickname=text,
            numbers=(CARA,),
            emails=(f"{text}@example.test",),
        ),
        Card(organization=text, nickname=text, emails=(ELLA,)),
        Card(given_name="Dan", family_name="Hostile", numbers=(text,), emails=(text,)),
    )


@pytest.mark.parametrize("text", CORPUS.values(), ids=CORPUS.keys())
def test_the_output_and_the_record_hold_no_name_with_the_hostile_corpus(
    scene: Scene, text: str
) -> None:
    scene.world.label(BOB, "Somebody Else", "contacts")
    scene.world.label(ELLA, "Somebody Else", "contacts")
    scene.world.label("+4915550999", "Somebody Gone", "contacts")
    book = hostile_book(text)

    runs = [scene.sync(book, now=at(0)), scene.sync(book, now=at(10))]
    runs.append(scene.world.cli(["contacts", "status"], now=at(11)))
    runs.append(scene.world.cli(["label", "list", "--origins"], now=at(11)))

    fragments = corpus_fragments()
    for run in runs[:3]:
        assert not [f for f in fragments if f in (run.out + run.err).lower()]
    assert not [f for f in fragments if f in scene.record_dump().lower()]
    assert all(char.isprintable() or char == "\n" for run in runs[:3] for char in run.out)


def test_no_name_number_or_address_is_in_the_output_or_the_record(scene: Scene) -> None:
    book, gone = removal_book(scene, 2)
    scene.world.label(BOB, "Bob Old", "contacts")
    book.replace(BOB_CARD, ELLA_CARD)

    runs = [scene.sync(book, now=at(0)), scene.sync(book, now=at(10)), scene.status(now=at(11))]

    shown = "".join(run.out + run.err for run in runs) + scene.record_dump()
    for secret in ("Robert", "Sample", "Ella", "Gone", ELLA, BOB, *gone, "4915550"):
        assert secret not in shown


def test_the_sync_output_is_the_same_on_a_terminal_and_a_pipe(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    book = FakeBook(BOB_CARD)
    piped = scene.sync(book, now=at(0))
    scene.world.label(BOB, "Bob Old Again", "contacts")

    terminal = scene.world.cli(
        ["contacts", "sync", "--config", str(scene.config)],
        book=book,
        stdin=Terminal(),
        out=Terminal(),
        now=at(1),
    )

    assert piped.out == terminal.out


# --- what stays as it was ------------------------------------------------------------------------


def test_the_terminal_commands_still_refuse_yes(scene: Scene) -> None:
    book = FakeBook(BOB_CARD)
    refused = "glovebox: --yes is not accepted: every change is confirmed on a terminal\n"

    for argv in (
        ["label", "import", "--yes"],
        ["label", "suggest", "--yes", "--config", str(scene.config)],
    ):
        result = scene.world.cli(argv, book=book)
        assert result.status == 1 and result.err == refused
    assert book.reads == 0


def test_the_sync_takes_no_yes(scene: Scene) -> None:
    with pytest.raises(SystemExit):
        scene.sync(FakeBook(), "--yes")


def test_label_list_origins_shows_the_last_complete_run_only_once_there_is_one(
    scene: Scene,
) -> None:
    scene.world.label(BOB, "Robert Sample", "contacts")
    before = scene.world.cli(["label", "list", "--origins"])
    scene.sync(FakeBook(BOB_CARD), now=at(0))
    scene.sync(FakeBook(BOB_CARD, Card(problem="unreadable")), now=at(30))

    after = scene.world.cli(["label", "list", "--origins"])

    assert "complete contacts sync" not in before.out
    assert after.out.endswith("last complete contacts sync: 2026-12-21T09:30Z\n")


def test_the_status_counts_the_last_run(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    scene.sync(FakeBook(BOB_CARD, ELLA_CARD), now=at(0))

    shown = scene.status(now=at(1)).out

    assert shown.splitlines() == [
        "contacts sync: ok",
        "last run: 2026-12-21T09:30Z",
        "last scheduled run: never",
        "last complete run: 2026-12-21T09:30Z",
        "last read: 2 cards",
        "last run changed: 1 renamed, 0 new, 0 follow their card, 0 removed",
        "held for you: 0 removals, 0 renames",
        "removals applied in the last 24 hours: 0 of 5",
    ]


def test_a_test_config_over_a_gate_with_a_live_account_is_refused_and_records_nothing(
    scene: Scene,
) -> None:
    with closing(sqlite3.connect(scene.world.db)) as database, database:
        database.execute(
            "insert into accounts (handle, name, source_kind, source)"
            " values ('abcdefgh', 'work', 'imap', 'imaps://mail.example.test')"
        )
    scene.write_config(test=True)

    result = scene.world.cli(["contacts", "sync", "--config", str(scene.config)])

    assert result.status == 1 and result.err == f"glovebox: {Refusal.TEST_GATE_LIVE.value}\n"
    assert scene.world.access.sync_record() is None
    assert not list(scene.world.db.parent.glob("glovebox-contacts-*.lock"))
