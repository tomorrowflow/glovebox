"""The new cards of GLB-3.07 over the fake writer and the fake book: what a card holds, what is
asked of Contacts, and what a run does when a save fails at each point.

The unit under test is `contacts/newcards.py`, which decides everything the writer only executes.
Nothing here touches Contacts; every name, number and address is fictional. The commands that use
it, and what they write to the gate afterwards, are tested in `tests/test_reconcile_cards.py` and
`tests/test_suggest_cards.py`.
"""

import dataclasses
import itertools
from datetime import date
from pathlib import Path

import pytest

from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.card import Card, card_label
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.newcards import (
    CardMaker,
    CardsNotAdded,
    Failure,
    Wish,
    new_card,
)
from glovebox.contacts.writer_api import GROUP_NAME, AddCard, AddGroup, Marker, NewCard
from glovebox.formats import is_label
from glovebox.label_import import E164
from glovebox.labels import is_mailbox
from tests.fake_book import FakeBook
from tests.fake_writer import (
    INTERRUPTED,
    INTERRUPTED_BEFORE,
    LOST,
    OUTSIDE,
    PARTIAL,
    PIN,
    RAISES,
    REFUSED,
    SILENT,
    FakeWriter,
)
from tests.hostile import CORPUS

TODAY = date(2026, 12, 23)
BOB = "+4915550101"
CARA = "+4915550102"
DAVE = "dave@example.test"
BOB_WISH = Wish("Bob Sample", (BOB,), ())
CARA_WISH = Wish("Cara Stone", (CARA,), ())
DAVE_WISH = Wish("Dave Fixture", (), (DAVE,))


def config(marker: str = "date_field", *, test: bool = False) -> ContactsConfig:
    return ContactsConfig(
        gate_db=Path("unused.db"), container=PIN, test=test, default_region="DE", marker=marker
    )


def maker(
    book: FakeBook, writer: FakeWriter, marker: str = "date_field", *, test: bool = False
) -> CardMaker:
    return CardMaker(config(marker, test=test), book, lambda: writer)


def add(
    book: FakeBook,
    writer: FakeWriter,
    *wishes: Wish,
    marker: str = "date_field",
) -> tuple[bool, ...]:
    return maker(book, writer, marker).add(wishes, day=TODAY, country_code="49").made


# -- the name of a card is its label, character for character


def labels_the_rule_admits() -> list[str]:
    """Every label of up to five characters over an alphabet of a letter, an accented letter, a
    combining mark's base, a digit, a space and each punctuation mark the rule allows, and the
    labels of the hostile corpus the rule happens to admit."""
    alphabet = ["a", "é", "9", " ", "-", ".", "'", "_"]
    found = [
        "".join(letters)
        for length in range(1, 6)
        for letters in itertools.product(alphabet, repeat=length)
        if is_label("".join(letters))
    ]
    found += [text for text in CORPUS if is_label(text)]
    found += ["A" * 40, "Anna Maria  von der Heide", "Åsa Öberg", "Ng\u0303 Văn", "李 小龍", "Zoë"]
    return [text for text in found if is_label(text)]


def test_the_name_of_a_new_card_reads_back_as_the_label_for_every_label_the_rule_admits() -> None:
    labels = labels_the_rule_admits()
    assert len(labels) > 1000  # the rule's own space, not a handful

    for label in labels:
        card = new_card(Wish(label, (BOB,), ()), TODAY, "date_field")
        read = Card(given_name=card.given, family_name=card.family)
        assert card_label(read) == label, label


def test_a_label_splits_at_its_first_space_and_one_with_no_space_is_the_given_name() -> None:
    one = new_card(Wish("Zoë", (BOB,), ()), TODAY, "note")
    several = new_card(Wish("Anna Maria von Heide", (BOB,), ()), TODAY, "note")

    assert (one.given, one.family) == ("Zoë", "")
    assert (several.given, several.family) == ("Anna", "Maria von Heide")


def test_the_mark_is_a_note_line_or_a_labeled_date_by_the_config_and_never_both() -> None:
    assert new_card(BOB_WISH, TODAY, "note").marker == Marker(note="added by Glovebox 2026-12-23")
    assert new_card(BOB_WISH, TODAY, "date_field").marker == Marker(day=TODAY)


def test_a_wish_needs_a_number_or_an_address() -> None:
    with pytest.raises(ValueError):
        Wish("Nobody", (), ())


# -- exactly the permitted fields, and a save that names its container


def test_a_card_has_exactly_the_permitted_fields() -> None:
    assert {field.name for field in dataclasses.fields(NewCard)} == {
        "given",
        "family",
        "numbers",
        "emails",
        "marker",
        "hint",  # GLB-4.04: a candidate card's one related name, None on every card of GLB-3.07
    }
    assert new_card(BOB_WISH, TODAY, "date_field").hint is None
    assert {field.name for field in dataclasses.fields(Marker)} == {"note", "day"}
    assert {field.name for field in dataclasses.fields(AddCard)} == {"card", "group"}


@pytest.mark.parametrize("marker", ["date_field", "note"])
def test_what_is_asked_of_contacts_is_the_group_and_the_cards_with_the_container_named_each_time(
    marker: str,
) -> None:
    book = FakeBook()
    writer = FakeWriter(book, groups_named=[])

    add(book, writer, BOB_WISH, DAVE_WISH, marker=marker)

    assert [type(save.operations[0]) for save in writer.saves] == [AddGroup, AddCard, AddCard]
    assert {save.container for save in writer.saves} == {PIN}
    assert all(len(save.operations) == 1 for save in writer.saves)  # one thing to a save
    group = writer.saves[0].operations[0]
    assert isinstance(group, AddGroup) and group.name == GROUP_NAME
    for made in writer.made:
        assert E164.fullmatch("".join(made.numbers)) or not made.numbers
        assert all(is_mailbox(address) for address in made.emails)
        assert (made.marker.note is None) == (marker == "date_field")
    assert [(made.given, made.family) for made in writer.made] == [
        ("Bob", "Sample"),
        ("Dave", "Fixture"),
    ]


def test_the_cards_are_made_in_the_group_that_exists_without_making_another() -> None:
    book = FakeBook()
    writer = FakeWriter(book)

    made = add(book, writer, BOB_WISH, CARA_WISH)

    assert made == (True, True)
    assert writer.group_count() == 1 and writer.member_count() == 2
    assert [type(save.operations[0]) for save in writer.saves] == [AddCard, AddCard]
    assert [card.marked for card in book.holds()] == [True, True]


# -- no card twice


def test_a_person_on_a_card_already_gets_no_card_and_a_second_run_creates_nothing() -> None:
    book = FakeBook(Card(given_name="Bob", family_name="Sample", numbers=(BOB,)))
    writer = FakeWriter(book)

    assert add(book, writer, BOB_WISH, CARA_WISH) == (False, True)
    assert add(book, writer, BOB_WISH, CARA_WISH) == (False, False)

    assert len(book.holds()) == 2 and len(writer.saves) == 1


def test_a_number_the_card_holds_in_national_form_is_on_a_card_too() -> None:
    book = FakeBook(Card(given_name="Bob", numbers=("0155 50101",)))
    writer = FakeWriter(book)

    # "0155 50101" is read in region DE as +4915550101, which is Bob's number.
    made = maker(book, writer).add([BOB_WISH], day=TODAY, country_code="49").made

    assert made == (False,) and writer.saves == []


def test_two_wishes_with_an_identity_in_common_make_one_card() -> None:
    book = FakeBook()
    writer = FakeWriter(book)

    made = add(book, writer, BOB_WISH, Wish("Robert Sample", (BOB,), ()))

    assert made == (True, False) and len(book.holds()) == 1


def test_nothing_is_asked_of_contacts_when_nothing_is_to_be_made() -> None:
    book = FakeBook(Card(given_name="Bob", numbers=(BOB,)))
    writer = FakeWriter(book)

    assert add(book, writer, BOB_WISH) == (False,)
    assert maker(book, writer).add([], day=TODAY, country_code=None).count == 0
    assert writer.calls == []  # not even a listing


# -- the recovery table: a failure at each point, and the run after it


def fails(
    wishes: tuple[Wish, ...], book: FakeBook, writer: FakeWriter, failure: Failure
) -> CardsNotAdded:
    with pytest.raises(CardsNotAdded) as raised:
        maker(book, writer).add(wishes, day=TODAY, country_code="49")
    assert raised.value.failure is failure
    return raised.value


def labels_in(book: FakeBook) -> list[str | None]:
    return [card_label(card) for card in book.holds()]


def test_a_refused_save_stops_the_run_and_the_first_card_is_all_there_is() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={2: REFUSED})

    stopped = fails((BOB_WISH, CARA_WISH, DAVE_WISH), book, writer, Failure.REFUSED)

    assert (stopped.added, stopped.wanted) == (1, 3)
    assert labels_in(book) == ["Bob Sample"]
    assert len(writer.saves) == 2  # the third card was never tried


def test_a_save_that_raises_before_doing_anything_leaves_the_book_as_it_was() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={1: RAISES})

    stopped = fails((BOB_WISH, CARA_WISH), book, writer, Failure.UNAVAILABLE)

    assert stopped.added == 0 and book.holds() == ()


def test_a_save_that_did_part_of_it_leaves_a_marked_card_outside_the_group_and_stops() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={1: PARTIAL})

    stopped = fails((BOB_WISH, CARA_WISH), book, writer, Failure.REFUSED)

    assert stopped.added == 1  # the card is there, whatever the answer said
    assert [card.marked for card in book.holds()] == [True]
    assert writer.member_count() == 0
    assert len(writer.saves) == 1


def test_a_save_that_did_everything_and_answered_no_is_still_a_failure_with_its_card_there() -> (
    None
):
    book = FakeBook()
    writer = FakeWriter(book, fails={1: LOST})

    stopped = fails((BOB_WISH, CARA_WISH), book, writer, Failure.REFUSED)

    assert stopped.added == 1 and labels_in(book) == ["Bob Sample"]


def test_a_save_that_answered_yes_and_did_nothing_is_found_out_by_reading_back() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={1: SILENT})

    stopped = fails((BOB_WISH,), book, writer, Failure.NOT_READ_BACK)

    assert stopped.added == 0


def test_a_card_in_the_container_and_outside_the_group_is_counted_and_not_repaired() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={1: OUTSIDE})

    result = maker(book, writer).add([BOB_WISH, CARA_WISH], day=TODAY, country_code="49")

    assert result.made == (True, True) and result.outside_group == 1
    assert len(writer.saves) == 2  # nothing was saved again to put it right


def test_a_book_that_cannot_be_read_after_the_save_is_a_failure_with_no_count() -> None:
    book = FakeBook()
    writer = FakeWriter(book)
    book.before_read(2, lambda: setattr(book, "refuses", Refusal.ENUMERATION))

    stopped = fails((BOB_WISH,), book, writer, Failure.READ_FAILED)

    assert stopped.added is None
    assert stopped.lines()[0] == "the cards could not be read back after the save"


def test_a_failed_run_counts_the_cards_that_are_there_and_outside_the_group() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={1: PARTIAL})

    stopped = fails((BOB_WISH, CARA_WISH), book, writer, Failure.REFUSED)

    assert (stopped.added, stopped.outside) == (1, 1)
    assert stopped.lines()[0] == (
        "Contacts did not accept a card: 1 of 2 cards are there, 1 not confirmed in the group"
    )


def test_a_book_with_a_card_that_could_not_be_read_makes_no_card() -> None:
    # Whoever is on that card is invisible: nobody is known to be on no card.
    book = FakeBook(Card(problem="a field of the card could not be read"))
    writer = FakeWriter(book)

    stopped = fails((BOB_WISH,), book, writer, Failure.UNREADABLE_CARD)

    assert stopped.added == 0 and writer.calls == []


def test_an_interrupt_in_a_save_is_not_swallowed_and_what_was_saved_stays() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={2: INTERRUPTED})

    with pytest.raises(KeyboardInterrupt):
        add(book, writer, BOB_WISH, CARA_WISH, DAVE_WISH)

    assert labels_in(book) == ["Bob Sample", "Cara Stone"]


def test_the_run_after_an_interrupt_makes_the_missing_card_and_no_second_one() -> None:
    book = FakeBook()
    writer = FakeWriter(book, fails={3: INTERRUPTED_BEFORE})
    wishes = (BOB_WISH, CARA_WISH, DAVE_WISH)
    with pytest.raises(KeyboardInterrupt):
        add(book, writer, *wishes)
    assert labels_in(book) == ["Bob Sample", "Cara Stone"]

    again = add(book, writer, *wishes)

    assert again == (False, False, True)
    assert sorted(label or "" for label in labels_in(book)) == [
        "Bob Sample",
        "Cara Stone",
        "Dave Fixture",
    ]


@pytest.mark.parametrize("how", [REFUSED, PARTIAL, LOST, RAISES, SILENT, INTERRUPTED])
def test_the_run_after_any_failure_converges_with_one_card_per_person(how: str) -> None:
    for number in (1, 2, 3):
        book = FakeBook()
        writer = FakeWriter(book, fails={number: how})
        wishes = (BOB_WISH, CARA_WISH, DAVE_WISH)
        try:
            maker(book, writer).add(wishes, day=TODAY, country_code="49")
        except (CardsNotAdded, KeyboardInterrupt):
            pass

        writer.fails.clear()
        maker(book, writer).add(wishes, day=TODAY, country_code="49")

        assert sorted(label or "" for label in labels_in(book)) == [
            "Bob Sample",
            "Cara Stone",
            "Dave Fixture",
        ], (how, number)
        assert maker(book, writer).add(wishes, day=TODAY, country_code="49").count == 0


# -- the group


def test_two_groups_of_the_name_stop_the_run_before_any_card_is_saved() -> None:
    book = FakeBook()
    writer = FakeWriter(book, groups_named=[GROUP_NAME, GROUP_NAME])

    stopped = fails((BOB_WISH,), book, writer, Failure.GROUP_AMBIGUOUS)

    assert stopped.added == 0 and writer.saves == []


def test_a_group_save_that_answered_yes_and_did_nothing_stops_the_run() -> None:
    book = FakeBook()
    writer = FakeWriter(book, groups_named=[], fails={1: SILENT})

    stopped = fails((BOB_WISH,), book, writer, Failure.GROUP_NOT_MADE)

    assert stopped.added == 0 and len(writer.saves) == 1


def test_a_group_the_framework_made_though_it_answered_no_is_used_and_not_made_again() -> None:
    book = FakeBook()
    writer = FakeWriter(book, groups_named=[], fails={1: LOST})

    assert add(book, writer, BOB_WISH) == (True,)

    assert writer.group_count() == 1


# -- the pin and the guard


def test_every_save_is_preceded_by_a_fresh_listing_for_the_guard() -> None:
    book = FakeBook()
    writer = FakeWriter(book, groups_named=[])

    add(book, writer, BOB_WISH, CARA_WISH)

    assert writer.calls.count("containers") == 3  # before the group's save and each card's
    assert writer.calls.index("containers") < writer.calls.index("save:1")


def test_a_test_container_that_became_the_default_stops_the_run_at_the_next_save() -> None:
    book = FakeBook()
    writer = FakeWriter(book)
    # The account is switched to the default as the first card is being saved.
    writer.before_save[1] = lambda: setattr(writer, "is_default", True)

    with pytest.raises(CardsNotAdded) as raised:
        maker(book, writer, test=True).add(
            [BOB_WISH, CARA_WISH, DAVE_WISH], day=TODAY, country_code="49"
        )

    assert raised.value.failure is Failure.CONTAINER
    assert labels_in(book) == ["Bob Sample"] and len(writer.saves) == 1


def test_a_test_container_over_the_limit_is_refused_before_the_first_save() -> None:
    book = FakeBook()
    writer = FakeWriter(book, extra_cards=51)

    with pytest.raises(CardsNotAdded) as raised:
        maker(book, writer, test=True).add([BOB_WISH], day=TODAY, country_code="49")

    assert raised.value.failure is Failure.CONTAINER and writer.saves == []


def test_a_book_that_cannot_be_read_before_the_save_makes_nothing() -> None:
    book = FakeBook(refuses=Refusal.CONTAINER_MISSING)
    writer = FakeWriter(book)

    with pytest.raises(BookRefused):
        add(book, writer, BOB_WISH)

    assert writer.calls == []
