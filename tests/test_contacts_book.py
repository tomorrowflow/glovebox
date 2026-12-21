"""The `Book` seam, the card record, the label of a card and its gate keys (GLB-3.02).

Everything above the seam is proved over a fake `Book` (`tests/fake_book.py`) and cards of the
fictional cast; the vCard reader is the one provider that ships, and `label import` and
`label suggest` read their people through it with no change in what they do (the rest of the
suite, unchanged, is that proof). Every name, address and number is fictional; the hostile
strings are those of `tests/hostile.py`.
"""

import io
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts.book import Book, BookEmpty, BookUnreadable
from glovebox.contacts.card import Card, card_label, card_name
from glovebox.contacts.identities import CardIdentity, card_identities
from glovebox.contacts.vcard_book import VCardBook
from glovebox.formats import LABEL_MAX_LENGTH, is_label
from glovebox.label_import import NO_NAME, NOT_A_LABEL, plan_import
from glovebox.suggest import command
from glovebox.suggest.events import SuggestError
from glovebox.suggest.people import card_names, people_of
from tests.fake_book import FakeBook
from tests.hostile import CORPUS
from tests.suggest_fixtures import NOW_AT, address_book, card, converse
from tests.test_suggest import ELLA, setup

CAST = (
    Card(given_name="Ella", family_name="Aaltonen", emails=("Ella@Example.test",)),
    Card(given_name="Tom", family_name="Berg", numbers=("+49 170 5551234",)),
    Card(organization="Kurz GmbH", numbers=("030 123456",)),
)
FIELDS = ("given_name", "family_name", "organization")


def test_a_label_is_the_given_and_the_family_name_joined_by_one_space() -> None:
    assert card_label(Card(given_name="Ella", family_name="Aaltonen")) == "Ella Aaltonen"
    assert card_label(Card(given_name="Ella")) == "Ella"
    assert card_label(Card(family_name="Aaltonen")) == "Aaltonen"


def test_the_company_is_the_label_only_if_both_names_are_empty() -> None:
    assert card_label(Card(organization="Kurz GmbH")) == "Kurz GmbH"
    assert card_label(Card(given_name="Ella", organization="Kurz GmbH")) == "Ella"
    assert card_label(Card(family_name="Aaltonen", organization="Kurz GmbH")) == "Aaltonen"
    assert card_label(Card()) is None


def test_the_nickname_is_never_part_of_a_label() -> None:
    assert card_label(Card(nickname="Ellie")) is None
    assert card_label(Card(given_name="Ella", nickname="Ellie")) == "Ella"
    assert card_label(Card(organization="Kurz GmbH", nickname="Ellie")) == "Kurz GmbH"


def test_nothing_is_trimmed_and_a_field_of_spaces_is_not_passed_over() -> None:
    padded = Card(given_name=" Ella ", family_name="Aaltonen")
    assert card_name(padded) == " Ella  Aaltonen"
    assert not is_label(card_label(padded) or "")
    spaces = Card(given_name="  ", organization="Kurz GmbH")
    assert card_name(spaces) == "  "  # the company is for empty names, and this one is not
    assert not is_label(card_label(spaces) or "")


def test_the_label_is_in_normal_form_c() -> None:
    decomposed = unicodedata.normalize("NFD", "Amélie")
    assert decomposed != "Amélie"
    assert card_label(Card(given_name=decomposed)) == "Amélie"
    assert card_name(Card(given_name=decomposed)) == decomposed


@pytest.mark.parametrize(
    "name",
    ["Ella/Aal", "Ella [work]", "Ella \U0001f600", "Ella ", "x" * (LABEL_MAX_LENGTH + 1)],
)
def test_a_name_that_breaks_the_label_rule_is_skipped_as_it_is(name: str) -> None:
    book = FakeBook(Card(given_name=name, emails=("ella@example.test",)))
    plan = plan_import(book.cards(), {})
    assert plan.entries == ()
    assert [skipped.reason for skipped in plan.skipped] == [NOT_A_LABEL]
    assert people_of(book.cards(), None) == ([], 1)


def test_a_name_of_the_longest_valid_length_is_labeled() -> None:
    name = "x" * LABEL_MAX_LENGTH
    plan = plan_import(FakeBook(Card(given_name=name, emails=("a@example.test",))).cards(), {})
    assert [entry.label for entry in plan.entries] == [name]


def test_a_card_with_no_name_is_skipped_and_one_with_a_company_only_is_labeled() -> None:
    plan = plan_import(
        FakeBook(
            Card(nickname="Ellie", emails=("ella@example.test",)),
            Card(organization="Kurz GmbH", emails=("info@example.test",)),
        ).cards(),
        {},
    )
    assert [(entry.identity, entry.label) for entry in plan.entries] == [
        ("info@example.test", "Kurz GmbH")
    ]
    assert [skipped.reason for skipped in plan.skipped] == [NO_NAME]


@pytest.mark.parametrize("field", [*FIELDS, "nickname"])
@pytest.mark.parametrize("text", CORPUS.values(), ids=CORPUS.keys())
def test_a_hostile_string_in_any_name_field_is_labeled_whole_or_skipped_never_rewritten(
    field: str, text: str
) -> None:
    fields: dict[str, Any] = {"emails": ("ella@example.test",), field: text}
    hostile = Card(**fields)
    label = card_label(hostile)
    if field == "nickname":
        assert label is None
    else:
        assert label == unicodedata.normalize("NFC", text)
    plan = plan_import([hostile], {})
    if label is not None and is_label(label):
        assert [(entry.label) for entry in plan.entries] == [label]
    else:
        assert plan.entries == ()
        assert len(plan.skipped) == 1
    # A control character of the card is escaped on the terminal; the tabs are the plan's own.
    assert all(line.replace("\t", "").isprintable() for line in plan.lines())


@pytest.mark.parametrize("text", CORPUS.values(), ids=CORPUS.keys())
def test_a_hostile_string_in_both_names_is_joined_and_judged_as_one_label(text: str) -> None:
    hostile = Card(given_name=text, family_name=text, emails=("ella@example.test",))
    assert card_label(hostile) == unicodedata.normalize("NFC", f"{text} {text}")
    assert not plan_import([hostile], {}).entries  # no corpus string is a label of that length


@pytest.mark.parametrize("field", ["emails", "numbers"])
@pytest.mark.parametrize("text", CORPUS.values(), ids=CORPUS.keys())
def test_a_hostile_string_in_an_address_or_a_number_yields_no_identity(
    field: str, text: str
) -> None:
    fields: dict[str, Any] = {"given_name": "Ella", field: (text,)}
    hostile = Card(**fields)
    assert card_identities(hostile, "49") == ()
    assert people_of([hostile], "49") == ([], 0)
    assert card_names([hostile], "49") == {}
    assert plan_import([hostile], {}).entries == ()


def test_the_identities_of_a_card_are_its_addresses_then_its_numbers_in_gate_spelling() -> None:
    ella = CAST[0]
    assert card_identities(ella, None) == (CardIdentity("ella@example.test", False),)
    tom = CAST[1]
    assert card_identities(tom, None) == (CardIdentity("+491705551234", False),)
    both = Card(given_name="Ella", numbers=("+49 170 5551234",), emails=("A@Example.test",))
    assert [identity.value for identity in card_identities(both, None)] == [
        "a@example.test",
        "+491705551234",
    ]


def test_an_address_is_taken_as_label_import_takes_it() -> None:
    card_ = Card(emails=("mailto:Ella@Example.test?subject=hi", "not an address"))
    assert card_identities(card_, None) == (CardIdentity("ella@example.test", False),)


def test_a_number_in_national_form_is_a_guess_only_with_a_region() -> None:
    kurz = CAST[2]
    assert card_identities(kurz, None) == ()
    assert card_identities(kurz, "49") == (CardIdentity("+4930123456", True),)
    assert card_identities(Card(numbers=("0049 30 123456",)), "49") == (
        CardIdentity("+4930123456", True),
    )


def test_a_number_the_card_also_holds_in_international_form_is_not_a_guess() -> None:
    both = Card(numbers=("030 123456", "+49 30 123456"))
    assert card_identities(both, "49") == (CardIdentity("+4930123456", False),)
    again = Card(numbers=("+49 30 123456", "030 123456"))
    assert card_identities(again, "49") == (CardIdentity("+4930123456", False),)


def test_one_identity_written_twice_is_one_identity() -> None:
    twice = Card(emails=("ella@example.test", "ELLA@example.test"))
    assert card_identities(twice, None) == (CardIdentity("ella@example.test", False),)


def test_people_and_names_are_derived_from_the_cards_of_any_book() -> None:
    cards = FakeBook(*CAST, Card(nickname="Ellie", emails=("ellie@example.test",))).cards()
    people, skipped = people_of(cards, "49")
    assert [
        (person.label, [identity.value for identity in person.identities]) for person in people
    ] == [
        ("Ella Aaltonen", ["ella@example.test"]),
        ("Tom Berg", ["+491705551234"]),
        ("Kurz GmbH", ["+4930123456"]),
    ]
    assert skipped == 1
    assert card_names(cards, "49") == {
        "ella@example.test": ("Ella Aaltonen",),
        "+491705551234": ("Tom Berg",),
        "+4930123456": ("Kurz GmbH",),
    }


def test_the_vcard_reader_is_a_book_that_gives_the_one_formatted_name_whole(
    tmp_path: Path,
) -> None:
    path = tmp_path / "contacts.vcf"
    path.write_text(
        "BEGIN:VCARD\nVERSION:3.0\nN:Aaltonen;Ella;;;\nFN:Dr. Ella Aaltonen\n"
        "ORG:Kurz GmbH\nNICKNAME:Ellie\nEMAIL:ella@example.test\nEND:VCARD\n"
        "BEGIN:VCARD\nVERSION:4.0\nN:Berg;Tom;;;\nTEL:+49 170 5551234\nEND:VCARD\n"
        "BEGIN:VCARD\nVERSION:4.0\nORG:Kurz GmbH\nTEL:+49 30 123456\nEND:VCARD\n",
        encoding="utf-8",
    )
    book: Book = VCardBook(path)
    ella, tom, kurz = book.cards()
    assert (ella.given_name, ella.family_name) == ("Dr. Ella Aaltonen", "")
    assert card_label(ella) == "Dr. Ella Aaltonen"
    assert (tom.given_name, tom.family_name) == ("Tom", "Berg")
    assert card_label(tom) == "Tom Berg"
    # The file's organization and nickname are read past, as they always were.
    assert card_label(kurz) is None
    assert (ella.organization, ella.nickname) == ("", "")


def test_the_vcard_reader_says_why_it_has_no_cards(tmp_path: Path) -> None:
    with pytest.raises(BookUnreadable):
        VCardBook(tmp_path / "missing.vcf").cards()
    binary = tmp_path / "binary.vcf"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(BookUnreadable):
        VCardBook(binary).cards()
    empty = tmp_path / "empty.vcf"
    empty.write_text("no card here\n", encoding="utf-8")
    with pytest.raises(BookEmpty):
        VCardBook(empty).cards()


class Unreadable:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def cards(self) -> list[Card]:
        raise self.error


def run_suggest(work: Path, contacts: Path, book: Book | None) -> tuple[int, str]:
    """`label suggest` over one iMessage conversation with Ella, in its own directory."""
    work.mkdir(exist_ok=True)
    _, messages, config = setup(work)
    converse(messages, ELLA, sent=[0, 3], received=[1])
    out = io.StringIO()
    status = command.run(
        contacts,
        config,
        top=command.DEFAULT_TOP,
        region=None,
        yes=False,
        now=NOW_AT,
        out=out,
        stdin=io.StringIO(),
        book=book,
    )
    return status, out.getvalue()


def test_label_suggest_over_a_fake_book_is_what_it_is_over_the_same_cards_in_a_file(
    tmp_path: Path,
) -> None:
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    from_file = run_suggest(tmp_path / "file", contacts, None)
    fake = FakeBook(Card(given_name="Ella Aaltonen", emails=(ELLA,)))
    assert run_suggest(tmp_path / "fake", contacts, fake) == from_file
    assert fake.reads == 1
    assert "Ella Aaltonen" in from_file[1]


def test_label_suggest_reads_its_people_through_the_book_and_not_the_file(
    tmp_path: Path,
) -> None:
    fake = FakeBook(Card(given_name="Ella", family_name="Aaltonen", emails=(ELLA,)))
    status, output = run_suggest(tmp_path, tmp_path / "no-such-file.vcf", fake)
    assert status == 0
    assert "Ella Aaltonen" in output


def test_label_suggest_names_a_book_that_cannot_be_read_without_its_reason(
    tmp_path: Path,
) -> None:
    secret = "SECRET-REASON-7731"
    with pytest.raises(SuggestError, match="cannot be read as a UTF-8 text file") as read:
        run_suggest(tmp_path, tmp_path / "x.vcf", Unreadable(BookUnreadable(secret)))
    assert secret not in str(read.value)
    with pytest.raises(SuggestError, match="holds no vCard"):
        run_suggest(tmp_path / "second", tmp_path / "x.vcf", Unreadable(BookEmpty()))


def test_the_gate_does_not_import_the_book() -> None:
    probe = (
        "import sys, glovebox.server;"
        "print(sorted(m for m in sys.modules if m.startswith('glovebox.contacts')"
        " or m in ('glovebox.vcard', 'glovebox.label_import')))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"
