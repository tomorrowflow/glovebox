"""The marker the live reader looks for (GLB-3.05): the words `added by Glovebox` and a real date,
in a line of a note or as the label of a date field. It is no authority; the reader hands on
whether it is there and nothing else of the note."""

import pytest

from glovebox.contacts.marker import has_date_marker, has_note_marker
from tests.hostile import CORPUS

# What the framework holds for a date component that is not set (NSDateComponentUndefined).
NSDATE_UNDEFINED = 2**63 - 1


def test_a_note_line_of_the_words_and_a_real_date_is_the_marker() -> None:
    assert has_note_marker("added by Glovebox 2026-12-21")


def test_the_rest_of_the_note_does_not_matter() -> None:
    note = "Bob's sister\nadded by Glovebox 2026-12-21\nmet at the fair"

    assert has_note_marker(note)


@pytest.mark.parametrize(
    "note",
    [
        "",
        "added by Glovebox",
        "added by Glovebox soon",
        "added by Glovebox 2026-13-01",
        "added by Glovebox 2026-02-30",
        "added by Glovebox 2026-12-21 ",
        " added by Glovebox 2026-12-21",
        "added by  Glovebox 2026-12-21",
        "Added by Glovebox 2026-12-21",
        "added by Glovebox 2026-12-21, thanks",
        "added by Glovebox ٢٠٢٦-١٢-٢١",
    ],
)
def test_anything_but_that_line_is_no_marker(note: str) -> None:
    assert not has_note_marker(note)


@pytest.mark.parametrize("separator", ["\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\u2029"])
def test_only_a_line_end_of_a_note_ends_a_marker_line(separator: str) -> None:
    # `str.splitlines` would break at these; a note has no line end there.
    assert not has_note_marker(f"added by Glovebox 2026-12-21{separator}more")
    assert has_note_marker("x\r\nadded by Glovebox 2026-12-21\r\ny")
    assert has_note_marker("x\radded by Glovebox 2026-12-21")


@pytest.mark.parametrize("text", list(CORPUS.values()), ids=list(CORPUS))
def test_a_hostile_string_is_no_marker_in_a_note_or_as_a_label(text: str) -> None:
    assert not has_note_marker(text)
    assert not has_note_marker(f"{text}\n{text}")
    assert not has_date_marker(text, 2026, 12, 21)


def test_a_date_field_labeled_with_the_words_and_a_real_date_is_the_marker() -> None:
    assert has_date_marker("added by Glovebox", 2026, 12, 21)


@pytest.mark.parametrize(
    ("label", "year", "month", "day"),
    [
        ("birthday", 2026, 12, 21),
        ("added by Glovebox ", 2026, 12, 21),
        ("added by Glovebox", 2026, 2, 30),
        ("added by Glovebox", 2026, 0, 1),
        ("added by Glovebox", NSDATE_UNDEFINED, 12, 21),
        ("", 2026, 12, 21),
    ],
)
def test_any_other_date_field_is_no_marker(label: str, year: int, month: int, day: int) -> None:
    assert not has_date_marker(label, year, month, day)
