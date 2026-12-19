"""The names a messenger holds for a contact, as `glovebox label suggest` takes them in (GLB-2.04):
the label rule first, the author beside the name, and nothing of a name that fails the rule.

All names are fictional; the hostile strings are those of `tests/hostile.py`.
"""

import unicodedata

import pytest

from glovebox.formats import is_label
from glovebox.suggest.names import Author, Held, Hint, Kind, held, hints_of
from tests.hostile import CORPUS, fragments_of

PHONE = Kind("WhatsApp contact name", Author.OPERATOR)
SIGNAL_PHONE = Kind("Signal contact name", Author.OPERATOR)
PUSH = Kind("WhatsApp push name", Author.CONTACT)
PROFILE = Kind("Signal profile name", Author.CONTACT)

FAILING = {key: text for key, text in CORPUS.items() if not is_label(text)}


def test_a_name_that_passes_the_label_rule_is_kept_in_normal_form_c() -> None:
    assert held(PUSH, "Bobby", reveal=True) == Held(PUSH, "Bobby")
    decomposed = unicodedata.normalize("NFD", "Zoë")
    assert decomposed != "Zoë"
    assert held(PUSH, decomposed, reveal=True) == Held(PUSH, "Zoë")


def test_a_name_that_fails_the_label_rule_is_held_without_its_text() -> None:
    for text in ("Bob ", " Bob", "Bobby 😀", "Bob\x1b[2J", "x" * 41, "Bob‮evil", "a/b"):
        assert held(PUSH, text, reveal=True) == Held(PUSH, None), repr(text)


@pytest.mark.parametrize("key", sorted(FAILING))
def test_no_hostile_string_that_fails_the_rule_survives_the_check(key: str) -> None:
    result = held(PUSH, FAILING[key], reveal=True)

    assert result == Held(PUSH, None)
    assert not any(fragment in repr(result).lower() for fragment in fragments_of([FAILING[key]]))


def test_a_column_with_no_name_in_it_holds_none() -> None:
    for empty in (None, "", 0, b"Bob"):
        assert held(PUSH, empty, reveal=True) is None
    assert held(PUSH, 0, reveal=False) is None
    assert held(PUSH, None, reveal=False) is None


def test_without_a_terminal_only_that_a_name_is_held_is_known() -> None:
    # The query then asks the database for a flag and never for the name: whatever comes back
    # is a 0 or a 1, and a string in its place is no flag.
    assert held(PUSH, 1, reveal=False) == Held(PUSH, None, unread=True)
    assert held(PUSH, "1", reveal=False) == Held(PUSH, None, unread=True)
    assert held(PUSH, "Bobby", reveal=False) is None
    assert held(PUSH, "2", reveal=False) is None


def test_the_operators_own_names_come_before_the_contacts_and_each_is_offered_once() -> None:
    hints = hints_of(
        [
            Held(PUSH, "Bobby"),
            Held(PHONE, "Bob Sample"),
            Held(SIGNAL_PHONE, "Bob Sample"),
            Held(PUSH, "Bobby"),
            Held(PROFILE, "Bobby"),
        ]
    )

    assert hints.offered == (
        Hint("Bob Sample", Author.OPERATOR, ("WhatsApp contact name", "Signal contact name")),
        Hint("Bobby", Author.CONTACT, ("WhatsApp push name", "Signal profile name")),
    )
    assert not hints.refused and not hints.unread


def test_a_name_both_the_operator_and_the_contact_hold_is_the_operators() -> None:
    hints = hints_of([Held(PUSH, "Bob Sample"), Held(PHONE, "Bob Sample")])

    assert hints.offered == (Hint("Bob Sample", Author.OPERATOR, ("WhatsApp contact name",)),)


def test_a_name_that_is_refused_or_unread_is_only_a_mark_on_the_hints() -> None:
    assert hints_of([Held(PUSH, None)]).refused is True
    assert hints_of([Held(PUSH, None, unread=True)]).unread is True
    both = hints_of([Held(PUSH, None), Held(PHONE, "Bob Sample")])
    assert both.refused and [hint.text for hint in both.offered] == ["Bob Sample"]
    assert hints_of([]) == hints_of([])
    assert not hints_of([]).offered and not hints_of([]).refused and not hints_of([]).unread
