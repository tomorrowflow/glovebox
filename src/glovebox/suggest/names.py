"""The names a messenger holds for a contact: hints for the operator's terminal (GLB-2.04).

A held name is never a label by itself. It is taken in once, at the edge: read in Unicode normal
form C and checked with the label rule (`formats.is_label`), and only a name that passes is kept,
with the field it came from and who wrote that field. A name that fails is held without its text,
so that nothing of it can be printed, found by, offered or logged, whatever the text was. Without a
terminal the name is not read at all: the query asks the database whether the column holds one.

Two authors, and no third: the operator's own (their phone's contacts, which a messenger copies),
and the contact's (a push, business or profile name, attacker-writable text that the label rule
does not make safe). The caller offers the first by a letter and the second by a key of its own, on
the one line of that contact, and the operator's answer is what makes either a label.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from glovebox.formats import is_label
from glovebox.labels import normalized_label

NAMES_NOT_AVAILABLE = "names not available"  # on a source line: the store gave no names


class Author(Enum):
    """Whose words a field holds, in the words the plan shows beside the name."""

    OPERATOR = "your phone's contacts"
    CONTACT = "chosen by the contact"


@dataclass(frozen=True)
class Kind:
    """A field a messenger holds a name in: `source` is how the plan names it."""

    source: str  # `WhatsApp push name`
    author: Author


@dataclass(frozen=True)
class Held:
    """A name a store holds under one field of one contact."""

    kind: Kind
    text: str | None  # the name, if it passes the label rule; never any other text
    unread: bool = False  # a name is held, and there was no terminal to show it on


@dataclass(frozen=True)
class Hint:
    """One name to offer: each distinct text once, with every field that holds it."""

    text: str
    author: Author
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Hints:
    offered: tuple[Hint, ...] = ()  # the operator's own names first, then the contact's
    refused: bool = False  # a name is held that is no valid label: not shown
    unread: bool = False  # a name is held, and shown on a terminal only


def asked_for(column: str, *, reveal: bool) -> str:
    """What a query selects in place of the name column `column` (written as the query names it):
    the column on a terminal, and otherwise the flag that `held` reads, 1 where it holds a name."""
    return column if reveal else f"({column} is not null and {column} <> '')"


def held(kind: Kind, value: object, *, reveal: bool) -> Held | None:
    """What a name column of a store holds, or None where it holds no name. With `reveal`, `value`
    is the column; without, it is the flag the query asked for in its place (1 if there is a
    name), and a value that is no flag is no name."""
    if not reveal:
        return Held(kind, None, unread=True) if value in (1, "1") else None
    if not isinstance(value, str) or not value:
        return None
    text = normalized_label(value)
    return Held(kind, text if is_label(text) else None)


def hints_of(names: Iterable[Held]) -> Hints:
    """The names to offer for one contact, from every field that holds one. A text is offered
    once; where the operator's own field and the contact's hold the same text it is the operator's,
    since the contact can only have copied what the operator already called them."""
    operator: dict[str, list[str]] = {}
    contact: dict[str, list[str]] = {}
    refused = unread = False
    for name in names:
        refused |= name.text is None and not name.unread
        unread |= name.unread
        if name.text is not None:
            into = operator if name.kind.author is Author.OPERATOR else contact
            sources = into.setdefault(name.text, [])
            if name.kind.source not in sources:
                sources.append(name.kind.source)
    offered = [Hint(text, Author.OPERATOR, tuple(sources)) for text, sources in operator.items()]
    offered += [
        Hint(text, Author.CONTACT, tuple(sources))
        for text, sources in contact.items()
        if text not in operator
    ]
    return Hints(tuple(offered), refused, unread)
