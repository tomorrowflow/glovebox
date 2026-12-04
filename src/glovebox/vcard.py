"""Reading an exported vCard file (versions 3.0 and 4.0, RFC 2426 and RFC 6350).

Only what a contact label needs is kept: a card's name, its mail addresses and its phone
numbers. Every other property (photos, notes, URLs, organizations) is read past and dropped,
never stored. A card that cannot be read with confidence (another version, no END line) is
returned with a `problem` and nothing else, so that a cut-off value is never taken for an
address.
"""

import re
from dataclasses import dataclass

READ_VERSIONS = ("3.0", "4.0")
LINE_BREAK = re.compile(r"\r\n|\n|\r")
ESCAPE = re.compile(r"\\(.)", re.DOTALL)
# One component of a structured value (`N`): up to the next `;` that is not escaped.
COMPONENT = re.compile(r"((?:\\.|[^\\;])*)(?:;|$)", re.DOTALL)


@dataclass(frozen=True)
class Card:
    name: str | None = None
    emails: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    problem: str | None = None  # why the card was not read; nothing else is set then


def parse_cards(text: str) -> list[Card]:
    """Every card in `text`, in order. Text with no `BEGIN:VCARD` has none."""
    cards: list[Card] = []
    open_card: list[tuple[str, str]] | None = None
    for line in _unfolded(text):
        parsed = _property(line)
        if parsed is None:
            continue
        name, value = parsed
        if name == "BEGIN" and value.strip().upper() == "VCARD":
            if open_card is not None:
                cards.append(Card(problem="the card has no END:VCARD line"))
            open_card = []
        elif name == "END" and value.strip().upper() == "VCARD" and open_card is not None:
            cards.append(_card(open_card))
            open_card = None
        elif open_card is not None and name in ("VERSION", "FN", "N", "EMAIL", "TEL"):
            open_card.append((name, value))
    if open_card is not None:
        cards.append(Card(problem="the card has no END:VCARD line"))
    return cards


def _unfolded(text: str) -> list[str]:
    """The content lines: a line that starts with a space or a tab continues the one before."""
    lines: list[str] = []
    for line in LINE_BREAK.split(text):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        elif line:
            lines.append(line)
    return lines


def _property(line: str) -> tuple[str, str] | None:
    """The name (upper case, without a group prefix such as `item1.`) and the raw value of a
    content line; the parameters are dropped. A colon inside a quoted parameter is no split."""
    quoted = False
    for index, character in enumerate(line):
        if character == '"':
            quoted = not quoted
        elif character == ":" and not quoted:
            name = line[:index].split(";", 1)[0]
            return name.rsplit(".", 1)[-1].strip().upper(), line[index + 1 :]
    return None


def _card(properties: list[tuple[str, str]]) -> Card:
    if next((value for name, value in properties if name == "VERSION"), "").strip() not in (
        READ_VERSIONS
    ):
        return Card(problem="the vCard version is not 3.0 or 4.0")
    formatted = next(
        (_unescaped(value) for name, value in properties if name == "FN" and value.strip()), ""
    )
    structured = next((value for name, value in properties if name == "N"), "")
    return Card(
        name=_name(formatted, structured),
        emails=tuple(_unescaped(value) for name, value in properties if name == "EMAIL"),
        numbers=tuple(_unescaped(value) for name, value in properties if name == "TEL"),
    )


def _name(formatted: str, structured: str) -> str | None:
    """The formatted name, else the given name and the family name of `N` as given."""
    if " ".join(formatted.split()):
        return " ".join(formatted.split())
    family, given = (_unescaped(part) for part in [*COMPONENT.findall(structured), "", ""][:2])
    return " ".join(f"{given} {family}".split()) or None


def _unescaped(value: str) -> str:
    return ESCAPE.sub(lambda match: "\n" if match[1] in "nN" else match[1], value)
