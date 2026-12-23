"""The marker on a card the sidecar created (GLB-3.00, "The marker").

Its words are `added by Glovebox` and the date of the run. In a note it is a line of that form;
as a date field it is a field labeled with the words and holding the date. It says where a card
came from and gives it no trust: anyone who shares a card can write the same words. The reader
asks only whether it is there, and the rest of a note is never kept.
"""

import re
from datetime import date

MARKER_WORDS = "added by Glovebox"

# Where the mark is looked for: a date field with the words as its label, or a note line.
DATE_FIELD = "date_field"
NOTE = "note"
MARKER_FORMS = (DATE_FIELD, NOTE)

_MARKER_LINE = re.compile(rf"{MARKER_WORDS} ([0-9]{{4}})-([0-9]{{2}})-([0-9]{{2}})\Z")
# The line ends of a note: not `str.splitlines`, which also breaks at control characters and at
# U+2028, where a note has no line end.
_LINE_END = re.compile(r"\r\n|\n|\r")


def marker_line(day: date) -> str:
    """The marker as a note line: the words and the date of the run (UTC)."""
    return f"{MARKER_WORDS} {day.isoformat()}"


def real_date(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except (ValueError, OverflowError):
        # A date field with no year holds the framework's "undefined" component, a huge integer.
        return False
    return True


def is_marker_line(line: str) -> bool:
    found = _MARKER_LINE.match(line)
    return found is not None and real_date(int(found[1]), int(found[2]), int(found[3]))


def has_note_marker(note: str) -> bool:
    """Whether a line of the note is the marker. Nothing else of the note is looked at."""
    return any(is_marker_line(line) for line in _LINE_END.split(note))


def has_date_marker(label: str, year: int, month: int, day: int) -> bool:
    """Whether a date field is the marker: the words as its label and a real date."""
    return label == MARKER_WORDS and real_date(year, month, day)
