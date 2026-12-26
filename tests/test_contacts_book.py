"""The card record, the label of a card and its gate keys (GLB-3.02).

Everything above the live book is proved over a fake (`tests/fake_book.py`) and cards of the
fictional cast. Every name, address and number is fictional; the hostile strings are those of
`tests/hostile.py`.
"""

import importlib
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts.card import Card, card_label, card_name
from glovebox.contacts.identities import CardIdentity, card_identities
from glovebox.formats import LABEL_MAX_LENGTH, is_label
from glovebox.label_import import (
    NO_COUNTRY_CODE,
    NOT_A_NUMBER,
    NOT_AN_ADDRESS,
    address_identity,
    number_identity,
)
from glovebox.labels import contact_identity
from glovebox.suggest.people import card_names, people_of
from tests.fake_book import FakeBook
from tests.hostile import CORPUS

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
    assert people_of(book.cards(), None) == ([], 1)


def test_a_name_of_the_longest_valid_length_is_labeled() -> None:
    name = "x" * LABEL_MAX_LENGTH
    people, skipped = people_of(
        FakeBook(Card(given_name=name, emails=("a@example.test",))).cards(), None
    )
    assert [person.label for person in people] == [name]
    assert skipped == 0


def test_a_card_with_no_name_is_skipped_and_one_with_a_company_only_is_labeled() -> None:
    people, skipped = people_of(
        FakeBook(
            Card(nickname="Ellie", emails=("ella@example.test",)),
            Card(organization="Kurz GmbH", emails=("info@example.test",)),
        ).cards(),
        None,
    )
    assert [person.label for person in people] == ["Kurz GmbH"]
    assert skipped == 1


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
    people, skipped = people_of([hostile], None)
    if label is not None and is_label(label):
        assert [person.label for person in people] == [label]
    else:
        assert (people, skipped) == ([], 1)


@pytest.mark.parametrize("text", CORPUS.values(), ids=CORPUS.keys())
def test_a_hostile_string_in_both_names_is_joined_and_judged_as_one_label(text: str) -> None:
    hostile = Card(given_name=text, family_name=text, emails=("ella@example.test",))
    assert card_label(hostile) == unicodedata.normalize("NFC", f"{text} {text}")
    assert people_of([hostile], None) == ([], 1)  # no corpus string is a label of that length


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


MALFORMED_ADDRESSES = [
    "@example.test",
    "ella@",
    "@",
    "ella@@example.test",
    "ella@example@test",
    "ella@.example.test",
    "ella@example..test",
    "ella@example.test.",
    ".ella@example.test",
    "ella.@example.test",
    "ella..fitz@example.test",
    "ella fitz@example.test",
    '""@example.test',
    "<@example.test>",
    "Ella <ella@>",
    "ella@exa mple.test",
    "ella@[192.0.2.999]",
    "ella@[192.0.2]",
    "ella@[192.0.2.1.5]",
    "ella@[192.000.2.1]",
    "ella@[IPv6:invalid]",
    "ella@[IPv6:2001:db8::1::2]",
    "ella@[IPv6:2001:db8::g]",
    "ella@[IPv6:fe80::1%eth0]",
    "ella@[IPv6:192.0.2.1]",
    "ella@[2001:db8::1]",
    "ella@[]",
    "ella@[IPv6:]",
    "ella@[IPv6:1:2:3:4:5:6:7:8:9]",
    "ella@[192.0.2.01]",
    "ella@[x]",
    "ella@[tag:content]",
    "ella@[192.0.2.1",
    "ella@192.0.2.1]",
]
# As the operator types them for `label add`: each keeps the key `label add` gives it.
TYPED_ADDRESSES = [
    "ELLA.Fitz+news@Example.TEST",
    '"a\\ b"@example.test',
    "Ella Fitz <fitz@example.test>",
    "ella@localhost",
    "o'neil@example.test",
    "ella@[192.0.2.1]",
    "ella@[IPv6:2001:db8::1]",
    "ella@[IPV6:2001:DB8::2]",
    "ella@[IPv6:::ffff:192.0.2.1]",
    "ella@[IPv6:1:2:3:4:5:6:7:8]",
    '"a b"@[192.0.2.1]',
]


@pytest.mark.parametrize("address", MALFORMED_ADDRESSES)
def test_a_malformed_address_is_no_identity(address: str) -> None:
    assert address_identity(address) == (None, NOT_AN_ADDRESS)
    assert card_identities(Card(given_name="Ella", emails=(address,)), None) == ()


@pytest.mark.parametrize("typed", TYPED_ADDRESSES)
def test_a_valid_address_keeps_the_key_that_label_add_gives_it(typed: str) -> None:
    identity = contact_identity(typed)
    assert identity is not None
    assert address_identity(typed) == (identity, "")


def test_a_mailto_address_is_read_without_its_header_fields() -> None:
    typed = "mailto:mailto@example.test?subject=Hi%20there&cc=x@example.test"
    assert address_identity(typed) == (contact_identity("mailto@example.test"), "")


@pytest.mark.parametrize(
    ("number", "reason"),
    [
        ("0049 170 1234567", NO_COUNTRY_CODE),
        ("0170 1234567", NO_COUNTRY_CODE),
        ("call me\x1b[31m", NOT_A_NUMBER),
        ("+12", NOT_A_NUMBER),
        ("+0049301234567", NOT_A_NUMBER),
    ],
)
def test_a_number_that_is_not_in_international_form_is_no_identity_and_none_is_guessed(
    number: str, reason: str
) -> None:
    assert number_identity(number) == (None, reason)


def test_a_number_is_read_without_its_uri_wrapper_extension_and_trunk_digit() -> None:
    assert number_identity("tel:+49-170-7654321;ext=12") == ("+491707654321", "")
    assert number_identity("+49 (0) 30 1234567") == ("+49301234567", "")


def test_the_gate_does_not_import_the_book() -> None:
    probe = (
        "import sys, glovebox.server;"
        "print(sorted(m for m in sys.modules if m.startswith('glovebox.contacts')"
        " or m == 'glovebox.label_import'))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_no_module_reads_a_vcard_file() -> None:
    """GLB-3.10: the vCard workflow is gone. Nothing in the service, the commands or the scripts
    names a vCard or a `.vcf` file, and the reader module no longer exists."""
    root = Path(__file__).resolve().parent.parent
    sources = [
        path
        for folder in ("src", "scripts", "deploy")
        for path in (root / folder).rglob("*.py")
        if ".egg-info" not in path.parts
    ]
    assert len(sources) > 50  # the scan finds the code, not an empty folder
    named = [
        str(path.relative_to(root))
        for path in sources
        if re.search(r"vcf|vcard", path.read_text(encoding="utf-8"), re.IGNORECASE)
    ]
    assert named == []
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("glovebox.vcard")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("glovebox.contacts.vcard_book")


def test_the_documents_name_a_vcard_only_where_they_are_marked_historical() -> None:
    """GLB-3.10: a search of the documents for `vcf` and `vCard` finds only what is marked
    historical: the two specs and the old addenda of ADR 0001 (each says so in its status note)
    and the removal note of AGENTS.md. The guide and the glossary name neither."""
    root = Path(__file__).resolve().parent.parent
    documents = [*(root / "docs").rglob("*.md"), root / "CONTEXT.md", root / "AGENTS.md"]
    assert len(documents) > 10
    named = {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in documents
        if re.search(r"vcf|vcard", path.read_text(encoding="utf-8"), re.IGNORECASE)
    }
    assert sorted(named) == [
        "AGENTS.md",
        "docs/adr/0001-guarantee-and-non-claims.md",
        "docs/prd/contacts-source-of-truth.md",
        "docs/prd/label-suggestions-unmatched.md",
    ]
    for path, text in named.items():
        assert "historical" in text.lower() or "was removed in GLB-3.10" in text, path
