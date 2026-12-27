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
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol, TextIO

from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.marker import MARKER_WORDS, is_marker_line, real_date

PROBE_WORDS = "Glovebox probe"
# The label of the hint, exactly (docs/prd/contacts-sync.md, "The hint").
HINT_LABEL = "name chosen by sender (Glovebox hint)"
HINT_NAME = "Probe Hint"  # a fictional name: what the probe writes as the hint

_OWNER = re.compile(rf"{PROBE_WORDS} ([0-9a-f]{{8}})\Z")
_GROUP = re.compile(rf"{PROBE_WORDS} ([0-9a-f]{{8}}) [0-9]+\Z")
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
class RelationField:
    """A related name of a card (`contactRelations`): a label and the name."""

    label: str
    name: str


@dataclass(frozen=True)
class CardRecord:
    identifier: str
    given: str
    family: str
    note: str | None = None
    dates: tuple[DateField, ...] = ()
    # Always fetched, like the name: they carry the probe's ownership. A card with no name has
    # no organization either, so its proof is the department (`find_owned`).
    organization: str = ""
    department: str = ""
    # Only with `CardKeys(contacts=True)` (GLB-4.04): the numbers and addresses the card holds,
    # which the cleanup of the sync's nameless candidate cards proves ownership with, against the
    # gate's written record. Never reported, never printed.
    numbers: tuple[str, ...] = ()
    addresses: tuple[str, ...] = ()


@dataclass(frozen=True)
class FieldCounts:
    """How many of each field a card holds, never what is in them. `hints` is the part of
    `relations` that carries the hint's label, `hints_named` the part of those that also carries
    the name the probe wrote (a read-back of the name, as a count). The image is 1 if the card
    has a photo."""

    phones: int = 0
    emails: int = 0
    dates: int = 0
    relations: int = 0
    hints: int = 0
    hints_named: int = 0
    postal_addresses: int = 0
    images: int = 0

    def minus(self, before: "FieldCounts") -> dict[str, int]:
        """The fields that changed, each with its difference."""
        return {
            name: value - getattr(before, name)
            for name, value in vars(self).items()
            if value != getattr(before, name)
        }


@dataclass(frozen=True)
class GroupRecord:
    identifier: str
    name: str
    member_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class CardKeys:
    """Keys fetched on top of the identifier and the name. A key that is not fetched is absent."""

    note: bool = False
    dates: bool = False
    contacts: bool = False  # the numbers and addresses (GLB-4.04's cleanup of candidate cards)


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
    department: str | None = None
    relations: tuple[RelationField, ...] = ()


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


@dataclass(frozen=True)
class AppendPhone:
    """Add one number to a card that exists. The backend fetches the phone numbers and nothing
    else of the card, and removes and reorders none."""

    identifier: str
    number: str


@dataclass(frozen=True)
class AppendDate:
    """Add one labeled date to a card that exists. It fetches the dates and nothing else."""

    identifier: str
    field: DateField


@dataclass(frozen=True)
class AddRelation:
    """Add one related name to a card that exists. It fetches the related names and nothing
    else."""

    identifier: str
    relation: RelationField


@dataclass(frozen=True)
class RemoveRelations:
    """Remove the related names of a card that carry exactly this label, and no other. It
    fetches the related names and nothing else."""

    identifier: str
    label: str


@dataclass(frozen=True)
class RemoveMember:
    """Take one card out of one group. It changes no card and deletes nothing."""

    card: str
    group: str


Operation = (
    AddCard
    | AddGroup
    | AddMember
    | DeleteGroup
    | DeleteCard
    | AppendPhone
    | AppendDate
    | AddRelation
    | RemoveRelations
    | RemoveMember
)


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

    def field_counts(self, container: str, identifier: str) -> FieldCounts | None:
        """The counts of one card's fields, or None if the container does not hold the card."""
        ...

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
    clock: Callable[[], float] = time.time
    launchd_label: str | None = None  # `XPC_SERVICE_NAME`: the job's label when launchd started it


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
