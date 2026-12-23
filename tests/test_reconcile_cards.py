"""New cards from `glovebox label import --contacts` (GLB-3.07): a confirmed `new card` line makes
a card in Contacts, and only then writes the gate.

The commands run in this process over the `FakeBook` of the fictional cast, the `FakeWriter` that
leaves its cards in that book and fails a chosen save the way a framework can
(`tests/fake_writer.py`), and a real gate database. The rows of the recovery table of the spec
are each a failure at a point: what the gate holds afterwards is what it held before, and the
next run converges on one card per person. The unit tests of the maker are in
`tests/test_newcards.py`. Nothing here touches Contacts.
"""

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from glovebox.access import Access
from glovebox.contacts.card import Card
from glovebox.contacts.writer_api import AddCard
from tests.fake_book import FakeBook
from tests.fake_writer import (
    INTERRUPTED,
    INTERRUPTED_BEFORE,
    LOST,
    PARTIAL,
    RAISES,
    REFUSED,
    SILENT,
    FakeWriter,
)
from tests.reconcile_world import (
    CARA,
    CARA_JID,
    CARA_LID,
    CAROL,
    ELLA,
    NOW,
    World,
    make_world,
    person,
)

ELLA_CARD = person("Ella", "Aaltonen", emails=(ELLA,))


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def carol_cards(book: FakeBook) -> list[Card]:
    return [card for card in book.holds() if CAROL in card.emails]


def gate(world: World) -> tuple[object, ...]:
    """What the gate holds of labels, ties and the last reconciliation."""
    return (
        world.labels(),
        world.access.contact_ties(),
        world.access.last_reconciliation(),
    )


# -- a card is made, read back, and then the gate is written


def test_a_confirmed_new_card_makes_one_marked_card_in_the_group_and_then_writes_the_gate(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    result = world.write_cards(book, writer, typed="y\n")

    assert result.status == 0 and 'added 1 card to "Glovebox"' in result.out
    (made,) = carol_cards(book)
    assert made == Card(
        given_name="Carol", family_name="Placeholder", emails=(CAROL,), marked=True
    )  # nothing else: no number, no organization, no nickname
    assert writer.member_count() == 1 and len(writer.saves) == 1
    assert world.labels() == {CAROL: ("Carol Placeholder", "contacts")}
    last = world.access.last_reconciliation()
    assert last is not None and (last.at, last.containers, last.cards) == (NOW, 1, 2)


def test_a_second_run_after_a_card_was_made_proposes_nothing_and_creates_nothing(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    world.write_cards(book, writer, typed="y\n")

    again = world.write_cards(book, writer, typed="")

    assert again.status == 0 and again.out.splitlines()[-1] == "nothing to change"
    assert len(writer.saves) == 1 and len(carol_cards(book)) == 1


def test_the_card_holds_the_number_and_never_a_whatsapp_id_a_lid_or_any_other_id(
    world: World,
) -> None:
    for identity in (CARA, CARA_JID, CARA_LID):
        world.label(identity, "Cara Placeholder")
    world.tie(CARA_LID, CARA, "Cara Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    result = world.write_cards(book, writer, typed="y\n")

    assert result.status == 0
    (made,) = [card for card in book.holds() if CARA in card.numbers]
    assert made.numbers == (CARA,) and made.emails == ()
    saved = repr(writer.saves)
    assert "@lid" not in saved and "whatsapp" not in saved and CARA_LID not in saved
    # the labels the card now names take its origin, the LID tied to the number with them
    assert world.labels() == {
        identity: ("Cara Placeholder", "contacts") for identity in (CARA, CARA_JID, CARA_LID)
    }
    assert world.access.contact_ties() == [(CARA_LID, CARA)]
    assert world.write_cards(book, writer, typed="").out.splitlines()[-1] == "nothing to change"


def test_a_label_of_another_text_on_the_same_number_is_left_for_the_next_plan(
    world: World,
) -> None:
    world.label(CARA, "Cara Placeholder")
    world.label(CARA_JID, "Kara P")  # typed by hand: not the card's name
    book = FakeBook(ELLA_CARD)

    world.write_cards(book, FakeWriter(book), typed="y\n")

    assert world.labels() == {CARA: ("Cara Placeholder", "contacts"), CARA_JID: ("Kara P", "gate")}
    shown = world.write_cards(book, FakeWriter(book), typed="n\n")
    assert "rename  Kara P → Cara Placeholder" in shown.out


@pytest.mark.parametrize("marker", ["date_field", "note"])
def test_the_mark_is_written_in_the_form_the_config_names_with_the_date_of_the_run(
    world: World, marker: str
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    world.write_cards(book, writer, typed="y\n", marker=marker)

    (made,) = writer.made
    if marker == "note":
        assert made.marker.note == "added by Glovebox 2026-12-21" and made.marker.day is None
    else:
        assert made.marker.day == date(2026, 12, 21) and made.marker.note is None


def test_every_save_names_the_pinned_container_and_holds_the_permitted_fields_only(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")
    world.label(CARA, "Cara Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book, groups_named=[])

    world.write_cards(book, writer, typed="y\n")

    assert {save.container for save in writer.saves} == {writer.container}
    cards = [op for save in writer.saves for op in save.operations if isinstance(op, AddCard)]
    assert len(cards) == 2 and writer.group_count() == 1 and writer.member_count() == 2
    assert sorted(card.card.given for card in cards) == ["Cara", "Carol"]


def test_a_line_is_chosen_with_p_and_the_one_left_is_offered_again(world: World) -> None:
    world.label(CAROL, "Carol Placeholder")
    world.label(CARA, "Cara Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)

    first = world.write_cards(book, writer, typed="p\ny\nn\n")

    assert first.status == 0 and len(writer.made) == 1 and writer.made[0].given == "Cara"
    assert world.labels() == {
        CARA: ("Cara Placeholder", "contacts"),
        CAROL: ("Carol Placeholder", "gate"),
    }
    again = world.write_cards(book, writer, typed="n\n")
    assert f"c1  new card  Carol Placeholder  {CAROL}" in again.out and "Cara" not in again.out


def test_declined_nothing_is_made_and_the_gate_is_as_it_was(world: World) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    before = gate(world)

    result = world.write_cards(book, writer, typed="n\n")

    assert result.status == 1 and writer.calls == [] and gate(world) == before


def test_where_the_streams_are_not_a_terminal_no_card_is_made_and_nothing_is_asked(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    before = gate(world)

    result = world.write_cards(book, writer, typed="y\n", terminal=False)

    assert result.status == 0 and writer.calls == [] and gate(world) == before
    assert CAROL not in result.out and "Carol" not in result.out


def test_a_plan_that_went_stale_makes_no_card(world: World) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    book.before_read(2, lambda: book.add(person("Zed", "Late", emails=("zed@example.test",))))

    result = world.write_cards(book, writer, typed="y\n")

    assert result.status == 1 and "changed while the plan was open" in result.err
    assert writer.calls == [] and world.labels() == {CAROL: ("Carol Placeholder", "gate")}


def test_a_person_who_got_a_card_after_the_plan_was_checked_is_given_none_and_the_gate_is_left(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    # The maker's own read comes after the plan's two: a card for Carol turns up in it.
    book.before_read(3, lambda: book.add(person("Karol", emails=(CAROL,))))

    result = world.write_cards(book, writer, typed="y\n")

    assert result.status == 1 and "no card was made: each person is on a card now" in result.out
    assert writer.saves == [] and world.labels() == {CAROL: ("Carol Placeholder", "gate")}
    assert len(carol_cards(book)) == 1  # the one that is there, and no second


# -- the recovery table: a failure at each point, and the run after it


FAILURES = [REFUSED, PARTIAL, LOST, RAISES, SILENT, INTERRUPTED, INTERRUPTED_BEFORE]


@pytest.mark.parametrize("how", FAILURES)
def test_when_a_save_fails_the_gate_is_unchanged_and_the_next_run_converges_on_one_card(
    world: World, how: str
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book, fails={1: how})
    before = gate(world)

    failed = world.write_cards(book, writer, typed="y\n")

    assert failed.status == 1 and gate(world) == before
    assert "nothing was written to the gate" in failed.out or "interrupted" in failed.out
    assert "Carol" not in failed.out.split("add 1 card")[1]  # no name in what a failure says
    cards_left = len(carol_cards(book))
    assert cards_left == (1 if how in (PARTIAL, LOST, INTERRUPTED) else 0)

    writer.fails.clear()
    again = world.write_cards(book, writer, typed="y\n")

    assert again.status == 0
    assert len(carol_cards(book)) == 1  # one card for the person, never a second
    assert world.labels() == {CAROL: ("Carol Placeholder", "contacts")}
    last = world.write_cards(book, writer, typed="")
    assert last.out.splitlines()[-1] == "nothing to change"


def test_a_card_that_was_made_outside_the_group_stays_outside_and_is_counted(world: World) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book, fails={1: "outside"})

    result = world.write_cards(book, writer, typed="y\n")

    assert result.status == 0 and "1 not confirmed in the group" in result.out
    assert writer.member_count() == 0 and len(writer.saves) == 1  # nothing put it right


def test_a_label_typed_while_the_card_was_being_made_refuses_the_gate_write_and_the_card_stays(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    writer.before_save[1] = lambda: world.access.set_contact_label(CAROL, "Carol Else")

    result = world.write_cards(book, writer, typed="y\n")

    assert result.status == 1 and "the labels changed while the plan was open" in result.err
    assert "the cards that were added stay in Contacts" in result.out
    assert world.labels() == {CAROL: ("Carol Else", "gate")} and len(carol_cards(book)) == 1

    again = world.write_cards(book, writer, typed="y\n")  # the card names her now: a rename

    assert "rename  Carol Else → Carol Placeholder" in again.out
    assert world.labels() == {CAROL: ("Carol Placeholder", "contacts")}
    assert len(carol_cards(book)) == 1 and len(writer.saves) == 1


def test_a_gate_that_cannot_be_written_after_the_card_leaves_the_card_and_the_next_run_follows_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(ELLA_CARD)
    writer = FakeWriter(book)
    with monkeypatch.context() as broken:

        def refuse(self: Access, *args: object) -> None:
            raise sqlite3.OperationalError("attempt to write a readonly database")

        broken.setattr(Access, "apply_reconciliation", refuse)
        result = world.write_cards(book, writer, typed="y\n")

    assert result.status == 1 and "the gate database could not be written" in result.err
    assert "the cards that were added stay in Contacts" in result.out
    assert "readonly" not in result.err and world.labels() == {CAROL: ("Carol Placeholder", "gate")}

    again = world.write_cards(book, writer, typed="y\n")

    assert "1 more follow their card" in again.out and again.status == 0
    assert world.labels() == {CAROL: ("Carol Placeholder", "contacts")}
    assert len(carol_cards(book)) == 1 and len(writer.saves) == 1
