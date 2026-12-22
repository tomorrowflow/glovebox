"""The marker the live reader looks for (GLB-3.05): the words `added by Glovebox` and a real date,
in a line of a note or as the label of a date field. It is no authority; the reader hands on
whether it is there and nothing else of the note."""

import pytest

from glovebox.contacts.marker import has_date_marker, has_note_marker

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
