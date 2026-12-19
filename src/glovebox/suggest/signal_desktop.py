"""Signal events from Signal Desktop's encrypted database, for the operator's manual run only.

This source is opt-in: it runs only when the config lists it, and `docs/signal.md` still rejects
Signal Desktop for continuous reading. The database holds every message text, so what is read is
narrowed in four ways:

- the key is the Keychain's "Signal Safe Storage" password opened onto `config.json`'s
  `encryptedKey` (Chromium's macOS scheme, `database_key`), and lives in this process's memory
  only: the tools get it on stdin, never in an argument, the environment or a file;
- the database is read as a copy in a fresh `0700` folder, removed in a `finally`;
- the `sqlcipher` command line is asked, after a schema check, for the chat, its number and
  `serviceId`, the direction and the time of each one-to-one message, and for no other column:
  `body` and `json` are never named;
- a schema that is not the expected one fails closed: the source fails, and the run goes on
  without it, like any source that cannot be read.

The names a conversation holds (GLB-2.04) are a second, optional question over the same copy: the
columns of `NAME_KINDS` that the schema has, for the private conversations with a message in the
window, and no key of `json`. Without `reveal` (no terminal) it asks for a flag in each column's
place, so the name never leaves the database. A schema with none of the columns, or a question that
fails, leaves the events as they are and the source line says `names not available`.
"""

import csv
import hashlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from glovebox.label_import import E164
from glovebox.labels import sender_identity
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import Event, Links, SourceRead, SuggestError
from glovebox.suggest.names import Author, Held, Kind, held

KIND = "signal_desktop"
CHANNEL = "signal"
HIDDEN_NUMBER = "number hidden"
# A `serviceId` that stands for a phone number (a PNI), in the spelling of `sender_identity`.
PNI_PREFIX = "pni:"
KEYCHAIN_ITEM = "Signal Safe Storage"
SCHEMA_NOT_RECOGNIZED = "Signal Desktop schema not recognized, skipped"
# Chromium's macOS safeStorage: v10 + AES-128-CBC, key = PBKDF2-HMAC-SHA1(password, "saltysalt",
# 1003 iterations, 16 bytes), IV = 16 spaces, PKCS7 padding.
ENCRYPTED_PREFIX = b"v10"
SALT = b"saltysalt"
ITERATIONS = 1003
KEY_HEX = re.compile(r"[0-9a-fA-F]{64}")
MAX_CONFIG_BYTES = 64 * 1024
TOOL_TIMEOUT_SECONDS = 300  # the Keychain waits for the operator to press Allow
# The columns the source needs; with any missing, the schema is not the one this was written for.
REQUIRED_COLUMNS = {
    "messages": {"conversationId", "type", "sent_at"},
    "conversations": {"id", "type", "e164", "serviceId"},
}
SCHEMA_QUERY = (
    "select 'messages', name from pragma_table_info('messages') "
    "union all select 'conversations', name from pragma_table_info('conversations');"
)
# Only the columns that name a chat, its number and `serviceId`, the direction and the time.
# `sent_at` is milliseconds; incoming and outgoing are the only message types that are a message.
EVENTS_QUERY = """
select m.conversationId, m.type, m.sent_at, c.e164, c.serviceId
from messages m join conversations c on c.id = m.conversationId
where c.type = 'private' and m.type in ('incoming', 'outgoing') and m.sent_at >= {since};
"""
# The columns of `conversations` that hold a name (`docs/contact-labels.md`, "Names the messengers
# hold"). `name` is what the phone's address book gave Signal, the operator's own; the three profile
# columns are what the contact set in their Signal profile. The names that live only in `json` (a
# nickname, the system parts) are not columns and are not read.
PROFILE_NAME = Kind("Signal profile name", Author.CONTACT)
NAME_KINDS: dict[str, Kind] = {
    "name": Kind("Signal contact name", Author.OPERATOR),
    "profileName": PROFILE_NAME,
    "profileFamilyName": PROFILE_NAME,
    "profileFullName": PROFILE_NAME,
}
NAMES_NOT_AVAILABLE = "names not available"
# `PRAGMA key` may print a line of its own (`ok`); the rows follow this one.
MARKER = "glovebox-rows"
DIRECTIONS: dict[str, Literal["sent", "received"]] = {"incoming": "received", "outgoing": "sent"}
DATABASE_FILES = ("db.sqlite", "db.sqlite-wal", "db.sqlite-shm")


def database_key(password: str, encrypted_key: str) -> str:
    """The SQLCipher key (hex) that `encrypted_key` (hex, from `config.json`) holds under the
    Keychain `password`."""
    try:
        sealed = bytes.fromhex(encrypted_key)
    except ValueError:
        raise SuggestError("the Signal Desktop key is not hex") from None
    body = sealed[len(ENCRYPTED_PREFIX) :]
    if not sealed.startswith(ENCRYPTED_PREFIX) or not body or len(body) % 16:
        raise SuggestError("the Signal Desktop key is not in the form this source reads")
    derived = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), SALT, ITERATIONS, 16)
    reader = Cipher(algorithms.AES(derived), modes.CBC(b" " * 16)).decryptor()
    unpadder = padding.PKCS7(128).unpadder()
    try:
        plain = unpadder.update(reader.update(body) + reader.finalize()) + unpadder.finalize()
        key = plain.decode("ascii")
    except ValueError:
        key = ""
    if KEY_HEX.fullmatch(key) is None:
        raise SuggestError("the Signal Desktop key does not open under the Keychain password")
    return key.lower()


def names_query(columns: Sequence[str], since: int, *, reveal: bool) -> str:
    """The question for the names of the private conversations that have a message since `since`
    (milliseconds): the number and `serviceId` of each, and `columns`, which are keys of
    `NAME_KINDS`. Without `reveal`, each is a flag that says whether the column holds a name."""
    shown = [
        f"c.{one}" if reveal else f"(c.{one} is not null and c.{one} <> '')" for one in columns
    ]
    return (
        f"select c.e164, c.serviceId, {', '.join(shown)}\n"
        "from conversations c\n"
        "where c.type = 'private' and exists (select 1 from messages m "
        "where m.conversationId = c.id and m.type in ('incoming', 'outgoing') "
        f"and m.sent_at >= {since});\n"
    )


def read_events(source: SourceConfig, since: datetime, *, reveal: bool = False) -> SourceRead:
    started = time.monotonic()
    home = source.path()
    key = _key_of(home)
    scratch = Path(tempfile.mkdtemp(prefix="glovebox-signal-"))  # mode 0700
    try:
        database = _copy_database(home / "sql", scratch)
        columns = _columns(_sqlcipher(database, key, SCHEMA_QUERY))
        if any(
            not needed <= columns.get(table, set()) for table, needed in REQUIRED_COLUMNS.items()
        ):
            raise SuggestError(SCHEMA_NOT_RECOGNIZED)
        milliseconds = int(since.timestamp() * 1000)
        rows = _sqlcipher(database, key, EVENTS_QUERY.format(since=milliseconds))
        present = [one for one in NAME_KINDS if one in columns["conversations"]]
        name_rows = (
            _names_rows(database, key, names_query(present, milliseconds, reveal=reveal))
            if present
            else None
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    read = _read_of(rows, time.monotonic() - started)
    if name_rows is None:
        return replace(read, note=f"{read.note}, {NAMES_NOT_AVAILABLE}")
    return replace(read, names=_names_of(name_rows, present, reveal))


def _names_rows(database: Path, key: str, sql: str) -> list[list[str]] | None:
    """The rows of the question for the names, or None if it could not be asked: the events do
    not depend on it, and the failure says nothing of what it would have returned."""
    try:
        return _sqlcipher(database, key, sql)
    except SuggestError:
        return None


def _names_of(
    rows: list[list[str]], columns: Sequence[str], reveal: bool
) -> dict[str, tuple[Held, ...]]:
    """The names of each conversation, under its number and its `serviceId` (a `PNI:` is no key
    and no number is a key where Signal hides it)."""
    found: dict[str, tuple[Held, ...]] = {}
    for number, service, *values in rows:
        if len(values) != len(columns):
            continue
        names = tuple(
            name
            for column, value in zip(columns, values, strict=True)
            if (name := held(NAME_KINDS[column], value, reveal=reveal)) is not None
        )
        identity = sender_identity(number) if E164.fullmatch(number) else None
        keys = [one for one in (identity, _service_id(service)) if one is not None]
        if names:
            found.update(dict.fromkeys(keys, names))
    return found


def _key_of(home: Path) -> str:
    """Reads `config.json` before the Keychain, so a wrong `path` fails before the Allow dialog."""
    try:
        with (home / "config.json").open("rb") as handle:
            document = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        raise SuggestError("Signal Desktop's `config.json` cannot be read: check `path`") from None
    return database_key(_keychain_password(), _encrypted_key_of(document))


def _encrypted_key_of(document: bytes) -> str:
    try:
        value = json.loads(document).get("encryptedKey")
    except (ValueError, AttributeError):
        value = None
    if not isinstance(value, str):
        raise SuggestError("Signal Desktop's `config.json` holds no `encryptedKey`")
    return value


def _keychain_password() -> str:
    try:
        done = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-w"],
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise SuggestError("the Keychain could not be asked for the Signal Desktop key") from None
    password = done.stdout.rstrip("\n")
    if done.returncode != 0 or not password:
        raise SuggestError(
            f'the Keychain gave no "{KEYCHAIN_ITEM}" password: allow the access when it asks'
        )
    return password


def _copy_database(sql_folder: Path, scratch: Path) -> Path:
    try:
        for name in DATABASE_FILES:
            if (sql_folder / name).exists() or name == DATABASE_FILES[0]:
                shutil.copyfile(sql_folder / name, scratch / name)
    except OSError:
        raise SuggestError("Signal Desktop's database cannot be copied: check `path`") from None
    return scratch / DATABASE_FILES[0]


def _sqlcipher(database: Path, key: str, sql: str) -> list[list[str]]:
    """The rows `sql` gives as CSV. The key and the SQL go in on stdin, so no argument holds the
    key; whatever the tool prints on stderr is dropped, since it could quote a row."""
    script = (
        f"PRAGMA key = \"x'{key}'\";\n.bail on\n.mode csv\n.headers off\n"
        f"select '{MARKER}';\n{sql}\n"
    )
    try:
        done = subprocess.run(
            ["sqlcipher", str(database)],
            input=script,
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        raise SuggestError("`sqlcipher` is not installed: brew install sqlcipher") from None
    except (OSError, subprocess.TimeoutExpired):
        raise SuggestError("`sqlcipher` could not be run on Signal Desktop's database") from None
    lines = done.stdout.splitlines()
    if done.returncode != 0 or MARKER not in lines:
        raise SuggestError("Signal Desktop's database could not be opened with its key")
    return list(csv.reader(io.StringIO("\n".join(lines[lines.index(MARKER) + 1 :]))))


def _columns(rows: list[list[str]]) -> dict[str, set[str]]:
    columns: dict[str, set[str]] = {}
    for row in rows:
        if len(row) == 2:
            columns.setdefault(row[0], set()).add(row[1])
    return columns


def _read_of(rows: list[list[str]], seconds: float) -> SourceRead:
    """The events of the one-to-one chats. A chat with a number is that number (E.164), and its
    `serviceId` is the other key Signal records for it. A chat whose `e164` is empty (Signal hides
    the number) is its `serviceId`, with no number to join it by. A `PNI:` ID stands for a number
    and never for a sender, so a chat that has only one is skipped and counted, as is one with no
    usable ID at all. A row whose time cannot be read counts for nothing."""
    events: list[Event] = []
    same_chat: dict[str, frozenset[str]] = {}
    hidden: dict[str, str] = {}
    with_number: set[str] = set()
    hidden_chats: set[str] = set()
    skipped: set[str] = set()
    for row in rows:
        if len(row) != 5:
            continue
        chat, kind, sent_at, number, service = row
        try:
            when = datetime.fromtimestamp(int(sent_at) / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            continue
        service_id = _service_id(service)
        if E164.fullmatch(number) and (identity := sender_identity(number)) is not None:
            with_number.add(chat)
            if service_id is not None and service_id != identity:
                same_chat[identity] = same_chat.get(identity, frozenset()) | {service_id}
        elif service_id is not None:
            identity = service_id
            hidden_chats.add(chat)
            hidden[identity] = HIDDEN_NUMBER
        else:
            skipped.add(chat)
            continue
        events.append(Event(identity, CHANNEL, DIRECTIONS[kind], when))
    note = (
        f"{len(with_number)} conversations with a number, "
        f"{len(hidden_chats)} with the number hidden"
    )
    if skipped:
        note += f", {len(skipped)} skipped (PNI or no usable ID)"
    links = Links(same_chat=same_chat, chats=frozenset(e.identity for e in events), hidden=hidden)
    return SourceRead(KIND, events, seconds, links=links, note=note)


def _service_id(value: str) -> str | None:
    """The `serviceId` of a conversation as the sidecar spells an identity, if it is one that
    can stand for a sender: not empty, not a `PNI:`."""
    identity = sender_identity(value) if value else None
    return None if identity is None or identity.startswith(PNI_PREFIX) else identity
