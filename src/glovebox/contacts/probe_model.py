"""What the Contacts probe is made of: plain records, the `Backend` it talks to, the lines it
prints, and the marker (GLB-3.01).

The records carry no framework object. The probe's decisions (`probe.py`, `probe_commands.py`)
are made over a `Backend`, so that a fake proves what is printed; the real one is
`probe_framework.py`.

What the probe prints is one `key: value` line each, the value a fixed word, yes or no, or a
count: never a name, a number, an identifier or an error message (`Report`). The only text of a
card outside the backend is the fictional cast's, and it is never printed. The identifier of a
container is the one exception, on a terminal, with `read --ids`: the operator needs one to name
the test container.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol, TextIO

from glovebox.contacts.guard import ContainerRecord

MARKER_WORDS = "added by Glovebox"
PROBE_WORDS = "Glovebox probe"

_OWNER = re.compile(r"Glovebox probe ([0-9a-f]{8})\Z")
_GROUP = re.compile(r"Glovebox probe ([0-9a-f]{8}) [0-9]+\Z")
_MARKER_LINE = re.compile(r"added by Glovebox ([0-9]{4})-([0-9]{2})-([0-9]{2})\Z")
_WORD = re.compile(r"[a-z][a-z0-9_]*\Z")


@dataclass(frozen=True)
class Failure:
    """How a framework call failed: a fixed word, and the framework's error code if it gave one."""

    word: str
    code: int | None = None


class BackendFailure(Exception):
    def __init__(self, failure: Failure) -> None:
        super().__init__(failure.word)
        self.failure = failure


class FrameworkUnavailable(Exception):
    """The Contacts framework cannot be loaded here (not macOS, or the extra is not installed)."""


@dataclass(frozen=True)
class DateField:
    label: str
    year: int
    month: int
    day: int


@dataclass(frozen=True)
class CardRecord:
    identifier: str
    given: str
    family: str
    note: str | None = None
    dates: tuple[DateField, ...] = ()
    organization: str = ""  # always fetched, like the name: it carries the probe's ownership


@dataclass(frozen=True)
class GroupRecord:
    identifier: str
    name: str
    member_ids: tuple[str, ...] = ()

    @property
    def members(self) -> int:
        return len(self.member_ids)


@dataclass(frozen=True)
class CardKeys:
    """Keys fetched on top of the identifier and the name. A key that is not fetched is absent."""

    note: bool = False
    dates: bool = False


@dataclass(frozen=True)
class AccessAnswer:
    returned: bool  # the framework called back before the timeout
    granted: bool
    failure: Failure | None = None


@dataclass(frozen=True)
class AddCard:
    given: str
    family: str
    note: str | None = None
    dates: tuple[DateField, ...] = ()
    phone: str | None = None
    email: str | None = None
    organization: str | None = None


@dataclass(frozen=True)
class AddGroup:
    name: str


@dataclass(frozen=True)
class AddMember:
    """A card and a group named by position: the nth `AddCard` and the nth `AddGroup` of the
    request. `None` names an object the request never adds, which is how a part is made to fail."""

    card: int | None
    group: int | None


@dataclass(frozen=True)
class DeleteGroup:
    identifier: str


@dataclass(frozen=True)
class DeleteCard:
    identifier: str


Operation = AddCard | AddGroup | AddMember | DeleteGroup | DeleteCard


@dataclass(frozen=True)
class SaveRequest:
    container: str  # always named: the framework's default container is never used
    operations: tuple[Operation, ...]


@dataclass(frozen=True)
class SaveOutcome:
    ok: bool
    failure: Failure | None = None


class Backend(Protocol):
    """The framework as plain records. Failures are raised as `BackendFailure`."""

    def authorization_status(self) -> str:
        """`not_determined`, `restricted`, `denied`, `authorized`, `limited` or `unknown`."""
        ...

    def request_access(self, timeout: float) -> AccessAnswer: ...

    def containers(self) -> Sequence[ContainerRecord]: ...

    def cards(self, container: str, *, unified: bool, keys: CardKeys) -> Sequence[CardRecord]: ...

    def groups(self, container: str) -> Sequence[GroupRecord]: ...

    def containers_of_card(self, identifier: str) -> Sequence[str]: ...

    def save(self, request: SaveRequest) -> SaveOutcome: ...


@dataclass
class Context:
    """Everything the probe takes from outside, so that a test supplies all of it."""

    backend_factory: Callable[[], Backend]
    out: TextIO
    interactive: bool  # standard input and output are both a terminal
    ask: Callable[[str], str]
    today: date  # the run's date, UTC, which the marker carries
    session: str  # "ssh" or "local"
    macos_major: int
    cast: Path


class Report:
    """Writes `key: value` lines. A value is yes or no, a count, or a lower-case word."""

    def __init__(self, out: TextIO) -> None:
        self._out = out

    def line(self, key: str, value: bool | int | str) -> None:
        if isinstance(value, bool):
            text = "yes" if value else "no"
        elif isinstance(value, int):
            text = str(value)
        elif _WORD.match(value):
            text = value
        else:
            raise ValueError(f"not a fixed word: {key}")
        self._write(key, text)

    def failure(self, prefix: str, failure: Failure | None) -> None:
        self.line(f"{prefix}_failure", failure.word if failure else "unknown")
        if failure is not None and failure.code is not None:
            self.line(f"{prefix}_error_code", failure.code)

    def identifier(self, key: str, value: str) -> None:
        """A container identifier. The caller shows it on a terminal only."""
        self._write(key, value)

    def _write(self, key: str, text: str) -> None:
        self._out.write(f"{key}: {text}\n")
        self._out.flush()


def owner_name(token: str) -> str:
    """The organization name of a card the probe made: its proof of ownership. The shared marker
    is no proof, since anyone can write it, and the probe's own note and date are what it
    measures, so ownership rides on a field the probe does not test."""
    return f"{PROBE_WORDS} {token}"


def group_name(token: str, number: int) -> str:
    return f"{PROBE_WORDS} {token} {number}"


def owner_token(organization: str) -> str | None:
    found = _OWNER.match(organization)
    return found[1] if found else None


def group_token(name: str) -> str | None:
    found = _GROUP.match(name)
    return found[1] if found else None


def marker_line(day: date) -> str:
    return f"{MARKER_WORDS} {day.isoformat()}"


def real_date(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def is_marker_line(line: str) -> bool:
    found = _MARKER_LINE.match(line)
    return found is not None and real_date(int(found[1]), int(found[2]), int(found[3]))


def note_markers(note: str | None) -> int:
    """How many lines of a note are the marker. The rest of the note is never kept."""
    return sum(is_marker_line(line) for line in (note or "").splitlines())


def date_markers(card: CardRecord) -> int:
    return sum(
        found.label == MARKER_WORDS and real_date(found.year, found.month, found.day)
        for found in card.dates
    )


@dataclass(frozen=True)
class Person:
    given: str
    family: str
    phone: str
    email: str


def load_cast(path: Path) -> list[Person]:
    """The fictional cast, with the name split at its first space."""
    people = json.loads(path.read_text(encoding="utf-8"))["people"]
    cast = []
    for person in people:
        given, _, family = str(person["name"]).partition(" ")
        cast.append(Person(given, family, str(person["phone"]), str(person["email"])))
    return cast
