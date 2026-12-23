"""New cards from `glovebox label suggest --contacts` (GLB-3.07): a person the operator confirms
on no card, who has a number or an address, can be given a card in Contacts before the labels are
written.

The people are the synthetic stores of `tests/suggest_fixtures.py` (Bob through a WhatsApp LID that
its map joins to his number, Cara in iMessage, and a LID nothing joins), the book is the `FakeBook`
and the writes go through the `FakeWriter`, which fails a chosen save the way a framework can. The
rows of the recovery table are each a failure at a point: the gate holds what it held before, and
the next run converges on one card per person. Nothing here touches Contacts.
"""

import io
import json
import sqlite3
from pathlib import Path

import pytest

from glovebox import cli
from glovebox.access import GATE_ORIGIN, Access, AccessError
from glovebox.contacts.card import Card
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.newcards import CardMaker
from glovebox.contacts.writer_api import AddCard
from glovebox.suggest import command
from glovebox.suggest.events import SuggestError
from tests.conftest import clean_environment
from tests.fake_book import FakeBook
from tests.fake_writer import (
    INTERRUPTED,
    INTERRUPTED_BEFORE,
    LOST,
    PARTIAL,
    PIN,
    RAISES,
    REFUSED,
    SILENT,
    FakeWriter,
)
from tests.suggest_fixtures import NOW_AT, converse
from tests.suggest_world import Terminal, World, make_world
from tests.test_suggest_live import (
    BOB,
    CARA,
    HIDDEN_LID,
    LID,
    gate_state,
    lid_chat,
    link,
    reconcile,
)

ELLA_CARD = Card(given_name="Ella", family_name="Aaltonen", emails=("ella@example.test",))
FAILURES = [REFUSED, PARTIAL, LOST, RAISES, SILENT, INTERRUPTED, INTERRUPTED_BEFORE]


@pytest.fixture
def world(tmp_path: Path) -> World:
    """Bob (a LID chat joined to his number), Cara (iMessage) and a LID nothing joins, none of
    them on a card; Cara's line is `u1` and Bob's `u2`, which is what the typed answers assume."""
    world = make_world(tmp_path)
    lid_chat(world)
    link(world, LID, "4915550101")
    converse(world.messages, CARA, sent=[0, 1, 2], received=[3])
    return world


class InterruptedAt(Terminal):
    """A terminal whose operator presses Ctrl-C at the `n`th line they are asked for."""

    def __init__(self, text: str, at: int) -> None:
        super().__init__(text)
        self._at = at
        self._read = 0

    def readline(self, size: int | None = -1, /) -> str:  # type: ignore[override]
        self._read += 1
        if self._read == self._at:
            raise KeyboardInterrupt
        return super().readline()


def run(
    world: World,
    book: FakeBook,
    writer: FakeWriter,
    typed: str,
    *,
    stdin: io.StringIO | None = None,
    marker: str = "date_field",
) -> tuple[int, str]:
    config = ContactsConfig(
        gate_db=world.db, container=PIN, test=False, default_region=None, marker=marker
    )
    out = Terminal()
    status = command.run(
        None,
        world.config,
        top=command.DEFAULT_TOP,
        region=None,
        yes=False,
        now=NOW_AT,
        out=out,
        stdin=stdin or Terminal(typed),
        live=book,
        card_maker=CardMaker(config, book, lambda: writer),
    )
    return status, out.getvalue()


def cards_of(book: FakeBook, number: str) -> list[Card]:
    return [card for card in book.holds() if number in card.numbers]


def labels(world: World) -> dict[str, str]:
    return dict(Access(world.db).contact_labels())


# -- two people confirmed, two cards


def test_two_people_confirmed_on_no_card_are_given_two_marked_cards_in_the_group(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book, groups_named=[])

    status, output = run(world, book, writer, "Cara Stone\nBob Sample\ny\n")

    assert status == 0
    assert 'add 2 cards for the people confirmed on no card to "Glovebox" in' in output
    assert 'added 2 cards to "Glovebox"' in output and "wrote 3 label(s)" in output
    assert [(card.given_name, card.family_name, card.numbers) for card in book.holds()[1:]] == [
        ("Cara", "Stone", (CARA,)),
        ("Bob", "Sample", (BOB,)),
    ]
    assert all(card.marked and not card.emails for card in book.holds()[1:])
    assert writer.group_count() == 1 and writer.member_count() == 2
    # Bob's number is on his card now, so it is labeled with him as the LID it was found beside
    assert labels(world) == {CARA: "Cara Stone", BOB: "Bob Sample", LID: "Bob Sample"}
    assert Access(world.db).contact_ties() == [(LID, BOB)]


def test_the_cards_hold_numbers_and_addresses_only_and_no_lid_or_service_id_is_in_any_save(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    run(world, book, writer, "Cara Stone\nBob Sample\ny\n")

    saved = repr(writer.saves)
    assert "@lid" not in saved and LID not in saved and "whatsapp" not in saved
    for save in writer.saves:
        assert save.container == PIN
        for operation in save.operations:
            assert isinstance(operation, AddCard)
            card = operation.card
            assert card.emails == () and len(card.numbers) == 1 and card.numbers[0] in (CARA, BOB)


def test_the_labels_a_run_with_cards_writes_have_the_origin_gate_and_no_reconciliation_is_kept(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    run(world, book, FakeWriter(book), "Cara Stone\nBob Sample\ny\n")

    access = Access(world.db)

    assert {(i, label, origin) for i, label, origin in access.contact_label_origins()} == {
        (CARA, "Cara Stone", GATE_ORIGIN),
        (BOB, "Bob Sample", GATE_ORIGIN),
        (LID, "Bob Sample", GATE_ORIGIN),
    }
    assert access.last_reconciliation() is None  # a suggest run is no reconciliation


def test_the_run_after_the_cards_were_made_offers_no_one_again_and_creates_nothing(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    run(world, book, writer, "Cara Stone\nBob Sample\ny\n")

    status, output = run(world, book, writer, "")

    assert status == 0, output
    assert len(writer.saves) == 2
    assert "add " not in output.split("numbers in national form")[-1]  # no card question
    assert len(cards_of(book, CARA)) == 1 and len(cards_of(book, BOB)) == 1


def test_a_note_marker_is_written_when_the_config_names_one(world: World) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    run(world, book, writer, "Cara Stone\nBob Sample\ny\n", marker="note")

    assert {made.marker.note for made in writer.made} == {"added by Glovebox 2026-01-10"}


# -- who is offered a card


def test_declining_the_card_question_writes_the_labels_and_ties_and_makes_no_card(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    status, output = run(world, book, writer, "Cara Stone\nBob Sample\nn\n")

    assert status == 0 and writer.calls == [] and "wrote 2 label(s)" in output
    assert labels(world) == {CARA: "Cara Stone", LID: "Bob Sample"}  # nothing under Bob's number
    assert len(book.holds()) == 1


def test_p_chooses_the_people_who_get_a_card_one_by_one(world: World) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    run(world, book, writer, "Cara Stone\nBob Sample\np\nn\ny\n")

    assert [made.given for made in writer.made] == ["Bob"]
    # both are labeled; only Bob has a card, so only his number is labeled besides his LID
    assert labels(world) == {CARA: "Cara Stone", BOB: "Bob Sample", LID: "Bob Sample"}


def test_a_person_who_is_only_an_id_is_given_no_card_and_the_question_is_not_asked(
    tmp_path: Path,
) -> None:
    only_id = make_world(tmp_path)  # a world whose only candidate is the LID nothing joins
    lid_chat(only_id, HIDDEN_LID)
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    status, output = run(only_id, book, writer, "Hidden Person\n")

    assert status == 0 and writer.calls == [] and "add " not in output.split("\n\n")[-1]
    assert labels(only_id) == {HIDDEN_LID: "Hidden Person"}


def test_only_the_people_with_a_number_are_offered_when_an_id_only_person_is_among_them(
    world: World,
) -> None:
    lid_chat(world, HIDDEN_LID)
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    _, output = run(world, book, writer, "Cara Stone\nBob Sample\nHidden Person\ny\n")

    assert "add 2 cards for the people confirmed on no card" in output
    assert sorted(made.given for made in writer.made) == ["Bob", "Cara"]
    assert labels(world)[HIDDEN_LID] == "Hidden Person"


def test_q_at_a_label_question_stops_the_card_question_and_what_was_confirmed_is_written(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    status, output = run(world, book, writer, "Cara Stone\nq\n")

    assert status == 0 and writer.calls == [] and labels(world) == {CARA: "Cara Stone"}
    assert "add " not in output.split("confirmed: ")[-1]


def test_the_end_of_the_input_at_the_card_question_makes_no_card_and_keeps_the_labels(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    status, _ = run(world, book, writer, "Cara Stone\nBob Sample\n")

    assert (
        status == 0
        and writer.calls == []
        and labels(world) == {CARA: "Cara Stone", LID: "Bob Sample"}
    )


def test_an_interrupt_at_the_card_question_writes_nothing_anywhere(world: World) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    before = gate_state(world.db)
    typed = "Cara Stone\nBob Sample\ny\n"

    status, output = run(world, book, writer, typed, stdin=InterruptedAt(typed, at=3))

    assert status == 1 and "interrupted: nothing written" in output
    assert writer.calls == [] and gate_state(world.db) == before


def test_no_question_is_asked_and_nothing_is_made_where_the_streams_are_not_a_terminal(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    config = ContactsConfig(world.db, PIN, False, None, "date_field")

    status = command.run(
        None,
        world.config,
        top=command.DEFAULT_TOP,
        region=None,
        yes=False,
        now=NOW_AT,
        out=io.StringIO(),
        stdin=io.StringIO("Cara Stone\nBob Sample\ny\n"),
        live=book,
        card_maker=CardMaker(config, book, lambda: writer),
    )

    assert status == 0 and writer.calls == [] and labels(world) == {}


# -- the recovery table: a failure at each point, and the run after it


def next_answers(book: FakeBook) -> str:
    """What the run after a failure is typed, by the cards that are there: Cara's line is `u1`
    while she has no card, and Bob's the next; a person who has a card is on one, and proposed
    within `--top`."""
    cara, bob = bool(cards_of(book, CARA)), bool(cards_of(book, BOB))
    if cara and bob:
        return "y\n"
    if cara:
        return "y\nBob Sample\ny\n"
    if bob:  # a save that answered yes and did nothing, then the next one made Bob's card
        return "y\nCara Stone\ny\n"
    return "Cara Stone\nBob Sample\ny\n"


@pytest.mark.parametrize("how", FAILURES)
@pytest.mark.parametrize("save", [1, 2])
def test_when_a_save_fails_the_gate_is_unchanged_and_the_next_run_converges(
    world: World, how: str, save: int
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book, fails={save: how})
    before = gate_state(world.db)

    status, output = run(world, book, writer, "Cara Stone\nBob Sample\ny\n")

    assert status == 1 and gate_state(world.db) == before
    assert "nothing was written to the gate" in output or "interrupted" in output
    assert (
        "Cara" not in output.split("add 2 cards")[1] and "Bob" not in output.split("add 2 cards")[1]
    )

    writer.fails.clear()
    status, output = run(world, book, writer, next_answers(book))

    assert status == 0, output
    assert len(cards_of(book, CARA)) == 1 and len(cards_of(book, BOB)) == 1  # one card each
    assert labels(world)[CARA] == "Cara Stone" and labels(world)[LID] == "Bob Sample"
    again_status, again = run(world, book, writer, "")
    assert again_status == 0 and "add " not in again.split("numbers in national form")[-1]


def test_a_card_left_by_a_failed_run_is_listed_as_added_by_glovebox_with_no_label(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book, fails={2: REFUSED})
    run(world, book, writer, "Cara Stone\nBob Sample\ny\n")

    shown = reconcile(world).run(book, "--default-region", "DE", typed="n\n")

    assert "added by Glovebox, no label (1)" in shown.out
    assert "m1  added by Glovebox, no label  Cara Stone  +4915550102" in shown.out

    answered = reconcile(world).run(book, typed="y\n")

    assert answered.status == 0
    assert reconcile(world).labels() == {CARA: ("Cara Stone", "contacts")}


def test_a_gate_that_cannot_be_written_after_the_cards_leaves_them_and_says_so(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    def refuse(self: Access, *args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(Access, "write_contact_labels_with_ties", refuse)
    with pytest.raises(AccessError, match="could not be written"):
        run(world, book, writer, "Cara Stone\nBob Sample\ny\n")
    monkeypatch.undo()

    assert len(cards_of(book, CARA)) == 1 and len(cards_of(book, BOB)) == 1
    assert labels(world) == {}
    status, _ = run(world, book, writer, "y\n")  # both are on a card now: proposed, confirmed
    assert status == 0 and len(writer.saves) == 2
    assert labels(world)[CARA] == "Cara Stone"


def test_the_command_line_makes_the_cards_in_the_container_the_configs_contacts_section_names(
    world: World,
) -> None:
    document = json.loads(world.config.read_text(encoding="utf-8"))
    document["contacts"] = {"container": PIN, "marker": "note"}
    world.config.write_text(json.dumps(document), encoding="utf-8")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    out = Terminal()

    status = cli.run(
        ["label", "suggest", "--contacts", "--config", str(world.config)],
        clean_environment(world.db),
        out,
        io.StringIO(),
        Terminal("Cara Stone\nBob Sample\ny\n"),
        book=book,
        writer=lambda: writer,
        now=NOW_AT,
    )

    assert status == 0 and 'added 2 cards to "Glovebox"' in out.getvalue()
    assert {made.marker.note for made in writer.made} == {"added by Glovebox 2026-01-10"}
    assert {save.container for save in writer.saves} == {PIN}


def test_a_book_that_gained_a_card_for_the_person_meanwhile_makes_no_second_one(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    # The maker's own read is the third of the run, after the plan's and the stale check's.
    book.before_read(3, lambda: book.add(Card(given_name="Kara", numbers=(CARA,))))

    status, output = run(world, book, writer, "Cara Stone\nBob Sample\ny\n")

    assert status == 0 and "1 not made, the person is on a card now" in output
    assert [made.given for made in writer.made] == ["Bob"]
    assert len(cards_of(book, CARA)) == 1


def test_a_plan_that_went_stale_before_the_cards_makes_none_and_writes_nothing(
    world: World,
) -> None:
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    before = gate_state(world.db)
    # The stale check is the second read of the run: the book has a new card in it.
    book.before_read(2, lambda: book.add(Card(given_name="Zed", emails=("zed@example.test",))))

    with pytest.raises(SuggestError, match="changed while the plan was open"):
        run(world, book, writer, "Cara Stone\nBob Sample\ny\n")

    assert writer.calls == [] and gate_state(world.db) == before
