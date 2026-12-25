"""Synthetic inputs of `glovebox label suggest`: a fake address book, a Messages database and a
wacli store.

Everything is fictional. The databases hold a sentinel in every column that carries message
content, and in the name columns no reader takes, so that a test can prove no reader ever takes
one. The name columns a reader takes hold no name unless a test gives one. The message `text`
columns of the real databases are the ones named in `CONTENT_COLUMNS`.
"""

import io
import json
import os
import sqlite3
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from glovebox import cli
from glovebox.chatdb import APPLE_EPOCH
from glovebox.contacts.card import Card
from tests.conftest import NOW, clean_environment
from tests.fake_book import FakeBook

SENTINEL = "SENTINEL-MESSAGE-TEXT-7f3a"
NOW_AT = datetime.fromisoformat(NOW)

CHAT_SCHEMA = """
create table handle (ROWID integer primary key autoincrement, id text, service text);
create table chat (ROWID integer primary key autoincrement, guid text, style integer,
    display_name text);
create table message (
    ROWID integer primary key autoincrement, guid text, text text, attributedBody blob,
    handle_id integer default 0, date integer, is_from_me integer default 0,
    item_type integer default 0, associated_message_type integer default 0
);
create table chat_message_join (chat_id integer, message_id integer);
create table chat_handle_join (chat_id integer, handle_id integer);
"""
WACLI_SCHEMA = """
create table messages (
    rowid integer primary key autoincrement,
    chat_jid text not null, chat_name text, msg_id text not null, sender_jid text,
    sender_name text, ts integer not null, from_me integer not null, text text,
    display_text text, media_type text, media_caption text, filename text, mime_type text
);
create table contacts (
    jid text primary key, phone text, push_name text, full_name text, first_name text,
    business_name text, system_name text, updated_at integer not null
);
"""
# `contacts` is the pinned wacli v0.26.1 DDL (`docs/whatsapp.md`, "The names the stores hold"); the
# live `session.db` tables below are as the operator reported their schema.
SESSION_SCHEMA = """
create table whatsmeow_device (jid text primary key, noise_key text, identity_key text);
create table whatsmeow_contacts (
    our_jid text, their_jid text, first_name text, full_name text, push_name text,
    business_name text, redacted_phone text,
    primary key (our_jid, their_jid),
    foreign key (our_jid) references whatsmeow_device(jid) on delete cascade on update cascade
);
create table whatsmeow_lid_map (lid text primary key, pn text unique not null);
"""
# What the readers must never select.
CHAT_CONTENT_COLUMNS = ("text", "attributedBody")
WACLI_CONTENT_COLUMNS = ("text", "display_text", "media_caption", "sender_name", "chat_name")
# The names a contact has in `wacli.db`, and the one of them whose author is not established, which
# no reader selects (`docs/whatsapp.md`, "The names the stores hold").
WACLI_NAME_COLUMNS = ("push_name", "full_name", "first_name", "business_name", "system_name")
WACLI_UNREAD_NAME_COLUMNS = ("system_name",)


def at_age(days: int) -> datetime:
    """The morning of the day `days` before the pinned clock's day."""
    return (NOW_AT - timedelta(days=days)).replace(hour=8, minute=0)


class Messages:
    """A `chat.db` written the way Messages writes it, one chat per set of handles."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handles: dict[str, int] = {}
        self._chats: dict[tuple[str, ...], int] = {}
        with self._open() as database:
            database.executescript(CHAT_SCHEMA)

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, isolation_level=None)

    def message(self, *handles: str, age: int, sent: bool, reaction: int = 0) -> None:
        """One message in the chat with exactly these handles, `age` days before the clock."""
        with self._open() as database:
            ids = [self._handle(database, handle) for handle in handles]
            chat = self._chats.get(handles)
            if chat is None:
                cursor = database.execute(
                    "insert into chat (guid, style, display_name) values (?, ?, ?)",
                    (f"chat{len(self._chats)}", 45 if len(handles) == 1 else 43, SENTINEL),
                )
                chat = self._chats[handles] = int(cursor.lastrowid or 0)
                database.executemany(
                    "insert into chat_handle_join values (?, ?)", [(chat, one) for one in ids]
                )
            nanoseconds = int((at_age(age) - APPLE_EPOCH).total_seconds()) * 1_000_000_000
            cursor = database.execute(
                "insert into message (guid, text, attributedBody, handle_id, date, is_from_me,"
                " associated_message_type) values (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"m{age}-{handles}-{sent}",
                    SENTINEL,
                    SENTINEL.encode(),
                    0 if sent or len(ids) != 1 else ids[0],
                    nanoseconds,
                    int(sent),
                    reaction,
                ),
            )
            database.execute(
                "insert into chat_message_join values (?, ?)", (chat, cursor.lastrowid)
            )

    def _handle(self, database: sqlite3.Connection, handle: str) -> int:
        if handle not in self._handles:
            cursor = database.execute(
                "insert into handle (id, service) values (?, 'iMessage')", (handle,)
            )
            self._handles[handle] = int(cursor.lastrowid or 0)
        return self._handles[handle]

    def without_content_columns(self) -> None:
        """Drop every column a message's text lives in: a query that names one fails."""
        with self._open() as database:
            for column in CHAT_CONTENT_COLUMNS:
                database.execute(f"alter table message drop column {column}")


class Wacli:
    """A `wacli.db` with fictional content."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._count = 0
        with self._open() as database:
            database.executescript(WACLI_SCHEMA)

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, isolation_level=None)

    def message(self, chat_jid: str, *, age: int, sent: bool, sender: str | None = None) -> None:
        """One message in the chat; its sender is the chat itself unless `sender` says otherwise."""
        self._count += 1
        with self._open() as database:
            database.execute(
                "insert into messages (chat_jid, chat_name, msg_id, sender_jid, sender_name, ts,"
                " from_me, text, display_text, media_caption)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chat_jid,
                    SENTINEL,
                    f"w{self._count}",
                    sender or chat_jid,
                    SENTINEL,
                    int(at_age(age).timestamp()),
                    int(sent),
                    SENTINEL,
                    SENTINEL,
                    SENTINEL,
                ),
            )

    def contact(self, jid: str, **names: str) -> None:
        """A row of `contacts` for `jid`. A name column a reader takes holds no name unless `names`
        gives one (`push_name="Ella P"`); `system_name`, which no reader takes, holds the
        sentinel, so that a test can tell a reader that selects it."""
        row = {
            column: names.pop(column, SENTINEL if column in WACLI_UNREAD_NAME_COLUMNS else None)
            for column in WACLI_NAME_COLUMNS
        }
        assert not names, f"not name columns of contacts: {sorted(names)}"
        with self._open() as database:
            database.execute(
                f"insert into contacts (jid, phone, {', '.join(row)}, updated_at)"
                f" values (?, ?, {', '.join('?' * len(row))}, ?)",
                (jid, jid.split("@")[0], *row.values(), int(NOW_AT.timestamp())),
            )

    def without_content_columns(self) -> None:
        """Drop every column a message's text lives in, and the table of names: a query that
        names one fails."""
        with self._open() as database:
            for column in WACLI_CONTENT_COLUMNS:
                database.execute(f"alter table messages drop column {column}")
            database.execute("drop table contacts")


class Session:
    """A whatsmeow `session.db`, with fictional content: the LID map the sidecar may read, and
    tables that hold the session itself, whose every column carries the sentinel, so that a test
    can prove none of them is ever read. The tables are as the operator reported the schema of a
    live file (`docs/whatsapp.md`, "The names the stores hold")."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with self._open() as database:
            database.executescript(SESSION_SCHEMA)
            database.execute("insert into whatsmeow_device values (?, ?, ?)", (SENTINEL,) * 3)
            database.execute(
                "insert into whatsmeow_contacts values (?, ?, ?, ?, ?, ?, ?)", (SENTINEL,) * 7
            )

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, isolation_level=None)

    def link(self, lid: str, number: str) -> None:
        """The LID `lid` (without its `@lid`) is the phone `number` (digits, no `+`)."""
        with self._open() as database:
            database.execute("insert into whatsmeow_lid_map values (?, ?)", (lid, number))

    def forget_the_map(self) -> None:
        with self._open() as database:
            database.execute("drop table whatsmeow_lid_map")


def snapshot(folder: Path) -> dict[str, tuple[bytes, int]]:
    """Every file of `folder` with its bytes and modification time: equal before and after a
    read means the read changed nothing and left nothing beside it."""
    return {
        entry.name: (entry.read_bytes(), entry.stat().st_mtime_ns)
        for entry in sorted(folder.iterdir())
        if entry.is_file()
    }


def card(name: str, *, emails: tuple[str, ...] = (), numbers: tuple[str, ...] = ()) -> Card:
    """A card whose whole name is `name` (the given name, as a book that holds one formatted name
    hands it over: the label is the name as it stands)."""
    return Card(given_name=name, emails=emails, numbers=numbers)


def address_book(*cards: Card) -> FakeBook:
    """The address book of a test: a fake book of `cards`, read as the live book is."""
    return FakeBook(*cards)


@dataclass(frozen=True)
class Run:
    """What the command line printed and answered, as `subprocess.CompletedProcess` has it."""

    stdout: str
    stderr: str
    returncode: int


def suggest_cli(
    db: Path, book: FakeBook, config: Path, *args: str, stdin: str = "", **env: str
) -> Run:
    """`glovebox label suggest --config CONFIG ARGS` through `cli.run` in this process, over the
    fake `book`, with `stdin` typed (not a terminal) and the clock pinned. `env` is set for the
    libraries the sources use (the process environment) and given to the command as well; the
    temporary folder is looked up again, so that a `TMPDIR` among them is the one used."""
    out, err = io.StringIO(), io.StringIO()
    with patch.dict(os.environ, env), patch.object(tempfile, "tempdir", None):
        status = cli.run(
            ["label", "suggest", "--config", str(config), *args],
            clean_environment(db, **env),
            out,
            err,
            io.StringIO(stdin),
            book=book,
            now=NOW_AT,
        )
    return Run(out.getvalue(), err.getvalue(), status)


def sidecar_config(
    tmp_path: Path, db: Path, *sources: Mapping[str, object], mode: int = 0o600
) -> Path:
    path = tmp_path / "sidecar.json"
    path.write_text(json.dumps({"gate_db": str(db), "sources": list(sources)}), encoding="utf-8")
    path.chmod(mode)
    return path


def converse(messages: Messages, handle: str, *, sent: list[int], received: list[int]) -> None:
    """Messages to and from one person in their 1:1 chat, one per listed age in days."""
    for age in sent:
        messages.message(handle, age=age, sent=True)
    for age in received:
        messages.message(handle, age=age, sent=False)
