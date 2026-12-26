"""A world for the tests of `glovebox label suggest` that run the command in this process: a gate
database, a Messages database, a wacli store and a config that lists the last two, and the helpers
that run the command over fake streams, so that a test can be a terminal or not. The people come
from a `FakeBook`, as the live book gives them. Everything is fictional.
"""

import io
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from glovebox.contacts.card import Card
from glovebox.db import meta_key
from glovebox.labels import contact_digest, contact_identity
from glovebox.suggest import command
from tests.conftest import operator
from tests.fake_book import FakeBook
from tests.suggest_fixtures import (
    NOW_AT,
    Messages,
    Wacli,
    address_book,
    card,
    sidecar_config,
)

ELLA = "ella@example.test"
ITEM_SENTINEL = "SENTINEL-ITEM-TOPIC-91c4"


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@dataclass
class World:
    tmp_path: Path
    db: Path
    messages: Messages
    wacli: Wacli
    config: Path

    def contacts(self, *cards: Card) -> FakeBook:
        return address_book(*(cards or (card("Ella Aaltonen", emails=(ELLA,)),)))

    def labels(self) -> list[str]:
        return operator(self.db, "label", "list").stdout.splitlines()

    def store_items(self, identity: str, count: int = 1) -> None:
        """`count` stored items whose sender is `identity`, as the gate keeps one: below the seam
        on purpose, the row the gate writes for a read, with the keyed digest of the identity
        (`items.contact_digest`) and a topic that is a sentinel."""
        with closing(sqlite3.connect(self.db)) as database, database:
            key = meta_key(database, "handle_key")
            insert_items(database, contact_digest(key, contact_identity(identity)), count)


def insert_items(
    database: sqlite3.Connection, digest: str, count: int, kind: str = "fixture_messenger"
) -> None:
    """`count` stored items of source kind `kind` under `digest`: the row the gate writes for a
    read, below the seam, with a sentinel in the topic."""
    for _ in range(count):
        database.execute(
            "insert into items (item_handle, account_handle, source_kind, sender_handle,"
            " thread_handle, received, read_status, has_attachments, topic, reply_needed,"
            " action_requested, item_kind, urgency, classification_status, content_digest,"
            " config_digest, contact_digest) values (?, 'acct', ?, 's',"
            " 't', '2026-12-01T10:00Z', 'unread', 0, ?, 'no', 'no', 'other', 'low',"
            " 'done', '', '', ?)",
            (f"item-{uuid.uuid4().hex}", kind, ITEM_SENTINEL, digest),
        )


def make_world(tmp_path: Path) -> World:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")  # makes the gate's database
    messages = Messages(tmp_path / "chat.db")
    wacli = Wacli(tmp_path / "wacli.db")
    config = sidecar_config(
        tmp_path,
        db,
        {"kind": "imessage", "path": str(messages.path)},
        {"kind": "whatsapp", "path": str(wacli.path)},
    )
    return World(tmp_path, db, messages, wacli, config)


def suggest(
    world: World,
    book: FakeBook,
    *,
    typed: str = "",
    terminal: bool = False,
    out: io.StringIO | None = None,
    stdin: io.StringIO | None = None,
    more: int = command.DEFAULT_MORE,
    find: str | None = None,
    region: str | None = None,
    top: int = command.DEFAULT_TOP,
) -> tuple[int, str]:
    """Run the command as `command.run`, on a terminal or not, and return its status and what it
    printed. Off a terminal the bulk question is answered from `typed` (`"y\\n"` confirms)."""
    out = out or (Terminal() if terminal else io.StringIO())
    stdin = stdin or (Terminal(typed) if terminal else io.StringIO(typed))
    status = run_over_book(
        book,
        world.config,
        top=top,
        region=region,
        out=out,
        stdin=stdin,
        more=more,
        find=find,
    )
    return status, out.getvalue()


def run_over_book(
    book: FakeBook,
    config: Path,
    *,
    out: io.StringIO,
    stdin: io.StringIO,
    top: int = command.DEFAULT_TOP,
    region: str | None = None,
    more: int = command.DEFAULT_MORE,
    find: str | None = None,
    include_bulk: bool = False,
) -> int:
    """`command.run` over the `FakeBook` `book`, with the clock pinned."""
    return command.run(
        config,
        top=top,
        region=region,
        now=NOW_AT,
        out=out,
        stdin=stdin,
        more=more,
        find=find,
        include_bulk=include_bulk,
        live=book,
    )


def own_plan(output: str) -> str:
    """What the command printed from its own plan on: the counts of the reconciliation come
    first, ending with the line about numbers in national form and, where the plan is not empty,
    the hint to run `label import`."""
    rest = output.partition("numbers in national form: ")[2].partition("\n")[2].lstrip("\n")
    if rest.startswith("run `glovebox label import"):
        rest = rest.partition("\n")[2].lstrip("\n")
    return rest


def section(output: str, title: str = "not on a card") -> list[str]:
    """The lines of a section of the plan, its heading first."""
    lines = output.splitlines()
    start = next(place for place, line in enumerate(lines) if line.startswith(title))
    end = next(
        (place for place in range(start + 1, len(lines)) if lines[place][:1] not in ("", " ")),
        len(lines),
    )
    return lines[start:end]
