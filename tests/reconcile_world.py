"""A world for the tests of `glovebox label import` (GLB-3.04): a gate database, a
`FakeBook` of the fictional cast, and the command run in this process over streams that are a
terminal or not. Nothing here touches Contacts; every name, address and number is fictional.
"""

import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from glovebox import cli
from glovebox.access import GATE_ORIGIN, Access, LabelChange, LabelTie, Reconciled
from glovebox.contacts.card import Card
from glovebox.contacts.live import FrameworkFactory
from glovebox.contacts.marking import UpdaterFactory
from glovebox.contacts.newcards import WriterFactory
from tests.conftest import clean_environment
from tests.fake_book import FakeBook
from tests.fake_writer import PIN, FakeWriter

NOW = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
EARLIER = Reconciled(datetime(2026, 12, 20, 18, 4, tzinfo=UTC), 1, 1)

BOB = "+4915550101"
BOB_JID = "4915550101@s.whatsapp.net"
BOB_DEVICE = "4915550101:12@s.whatsapp.net"
BOB_LID = "98765432101234@lid"
ELLA = "ella@example.test"
CARA = "+4915550102"
CARA_JID = "4915550102@s.whatsapp.net"
CARA_LID = "98765432105678@lid"
HIDDEN_LID = "98765432109999@lid"
DAVE = "dave@example.test"
DAVE_PHONE = "+4915550103"
ERIN = "erin@example.test"
CAROL = "carol@example.test"
LANDLINE = "+4930555000"


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class Interrupted(Terminal):
    """A terminal whose operator presses Ctrl-C at the first question."""

    def readline(self, size: int | None = -1, /) -> str:  # type: ignore[override]
        raise KeyboardInterrupt


@dataclass
class Result:
    status: int
    out: str
    err: str


@dataclass
class World:
    db: Path
    access: Access

    def run(
        self,
        book: FakeBook | None,
        *args: str,
        typed: str = "",
        terminal: bool = True,
        stdin: io.StringIO | None = None,
        out_is_terminal: bool | None = None,
    ) -> Result:
        """`label import` over `book`, typing `typed`, on a terminal or not (`stdin`
        and `out_is_terminal` choose one stream apart)."""
        out_terminal = terminal if out_is_terminal is None else out_is_terminal
        out = Terminal() if out_terminal else io.StringIO()
        return self.cli(
            ["label", "import", *args],
            book=book,
            stdin=stdin or (Terminal(typed) if terminal else io.StringIO(typed)),
            out=out,
        )

    def cli(
        self,
        argv: list[str],
        *,
        book: FakeBook | None = None,
        stdin: io.StringIO | None = None,
        out: io.StringIO | None = None,
        framework: FrameworkFactory | None = None,
        writer: WriterFactory | None = None,
        updater: UpdaterFactory | None = None,
        environment: dict[str, str] | None = None,
        now: datetime = NOW,
    ) -> Result:
        """Any command over the world's database. `book` replaces the live reader of Contacts,
        `framework` the framework under the real one (GLB-3.05), `writer` the writer of new
        cards (GLB-3.07), `updater` the updater that marks a card (GLB-4.03), `environment` adds
        to the variables the command sees and `now` is the clock."""
        out = out or io.StringIO()
        err = io.StringIO()
        status = cli.run(
            argv,
            clean_environment(self.db, **(environment or {})),
            out,
            err,
            stdin or io.StringIO(),
            book=book,
            framework=framework,
            writer=writer,
            updater=updater,
            now=now,
        )
        return Result(status, out.getvalue(), err.getvalue())

    def write_cards(
        self,
        book: FakeBook,
        writer: FakeWriter,
        *args: str,
        typed: str,
        marker: str = "date_field",
        terminal: bool = True,
    ) -> Result:
        """`label import --config` over `book`, on a terminal or not, with `writer` to
        make the cards of the confirmed `new card` lines: the config names the writer's
        container."""
        config = self.db.parent / "sidecar.json"
        document = {
            "gate_db": str(self.db),
            "contacts": {"container": PIN, "marker": marker, "default_region": "DE"},
        }
        config.write_text(json.dumps(document), encoding="utf-8")
        config.chmod(0o600)
        return self.cli(
            ["label", "import", "--config", str(config), *args],
            book=book,
            stdin=Terminal(typed) if terminal else io.StringIO(typed),
            out=Terminal() if terminal else io.StringIO(),
            writer=lambda: writer,
        )

    def labels(self) -> dict[str, tuple[str, str]]:
        """Identity to (label, origin), as the gate holds them."""
        return {i: (label, origin) for i, label, origin in self.access.contact_label_origins()}

    def label(self, identity: str, label: str, origin: str = GATE_ORIGIN) -> None:
        """A label as `label add` writes it (origin `gate`), or, for the origin `contacts`, as a
        confirmed reconciliation left it, so that a test starts from a stated state."""
        self.access.set_contact_label(identity, label)
        if origin != GATE_ORIGIN:
            self.access.apply_reconciliation(
                [LabelChange(identity, label, label, origin)],
                [],
                self.access.last_reconciliation() or EARLIER,
            )

    def tie(self, identity: str, card_identity: str, label: str) -> None:
        """A tie as a confirmed `label suggest` leaves it, for `identity` already labeled."""
        reconciled = self.access.last_reconciliation() or EARLIER
        self.access.apply_reconciliation([], [LabelTie(identity, card_identity, label)], reconciled)

    def stamp(self, containers: int, cards: int) -> None:
        """What the last confirmed reconciliation saw: a number of containers and of cards."""
        self.access.apply_reconciliation([], [], Reconciled(EARLIER.at, containers, cards))


def make_world(tmp_path: Path) -> World:
    db = tmp_path / "glovebox.db"
    access = Access(db)
    access.contact_labels()  # makes the database
    return World(db, access)


def person(
    given: str,
    family: str = "",
    *,
    emails: tuple[str, ...] = (),
    numbers: tuple[str, ...] = (),
    marked: bool = False,
) -> Card:
    return Card(given_name=given, family_name=family, emails=emails, numbers=numbers, marked=marked)


def fillers(count: int) -> list[Card]:
    """`count` cards of nobody the gate has labeled: they only make the book as large as a test
    needs."""
    return [person(f"Filler{number}") for number in range(count)]
