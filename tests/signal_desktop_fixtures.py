"""A synthetic Signal Desktop data folder for the `signal_desktop` source of `label suggest`.

Everything is made up: the Keychain password, the `encryptedKey` of `config.json` and the database
key it holds. `ENCRYPTED_KEY` was made once, apart from the code under test, from `PASSWORD` and
`KEY`: PBKDF2-HMAC-SHA1 (`saltysalt`, 1003 iterations, 16 bytes) gives
`5d67761bd0924e753f9fbdd0d0cc6b10`, AES-128-CBC with an IV of 16 spaces and PKCS7 padding
encrypts `KEY` under it, and `v10` goes in front.

The database is a real SQLCipher database, written and read through the `sqlcipher` command, which
`tests/fake_desktop_tools.py` records and passes on to the real one. There is no substitute format:
a test that needs a database is marked `requires_sqlcipher` and is skipped, with the reason shown,
where the command is not installed. Every `messages` row holds `SENTINEL` in `body` and in `json`,
the columns the source must never select.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from glovebox.suggest import signal_desktop
from tests.suggest_fixtures import SENTINEL, at_age

requires_sqlcipher = pytest.mark.skipif(
    shutil.which("sqlcipher") is None,
    reason="the sqlcipher CLI is not installed (brew install sqlcipher, apt-get install sqlcipher)",
)

PASSWORD = "made-up-signal-password"
KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
ENCRYPTED_KEY = (
    "76313002f9028e83a093e9b9dde4898d8d329edf0ac2d46768246a324a9674a27942d6c908e8a9e6098f9bacb454"
    "f179cfa27b7bf1584bb5cf9c46a419f4bbbf54de816f2f7f1e8aec885135af29d5378bc3bb"
)
OTHER_KEY = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

SCHEMA = """
create table conversations (
    id text primary key, type text, e164 text, serviceId text, name text, profileName text
);
create table messages (
    id text primary key, conversationId text, type text, sent_at integer, body text, json text
);
"""
REPO = Path(__file__).resolve().parent.parent


CANNED_SIGNAL = ("signal_desktop", {"path": "/nowhere"})  # `SourceConfig` arguments


def canned_signal(monkeypatch: pytest.MonkeyPatch, rows: list[list[str]]) -> None:
    """Make the `signal_desktop` source read `rows` (conversation, message type, `sent_at` in
    milliseconds, `e164`, `serviceId`) instead of a database: no Keychain, no `sqlcipher`. The
    tests of the real database, which need the tool, are those that use `SignalDesktop`."""
    schema = [["messages", column] for column in signal_desktop.REQUIRED_COLUMNS["messages"]] + [
        ["conversations", column] for column in signal_desktop.REQUIRED_COLUMNS["conversations"]
    ]
    monkeypatch.setattr(signal_desktop, "_key_of", lambda home: "k")
    monkeypatch.setattr(signal_desktop, "_copy_database", lambda folder, scratch: scratch / "db")
    monkeypatch.setattr(
        signal_desktop,
        "_sqlcipher",
        lambda database, key, sql: schema if "pragma_table_info" in sql else rows,
    )


def millis(age: int) -> str:
    """`sent_at` of a message `age` days before the pinned clock."""
    return str(int(at_age(age).timestamp() * 1000))


def sql_text(value: str | None) -> str:
    return "null" if value is None else "'" + value.replace("'", "''") + "'"


class SignalDesktop:
    """A Signal Desktop data folder (`Signal/config.json`, `Signal/sql/db.sqlite`) and the tools
    that read it, in `tools/`: put `environment()` in front of the code under test."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        password: str | None = PASSWORD,
        encrypted_key: str = ENCRYPTED_KEY,
        database_key: str = KEY,
        schema: str = SCHEMA,
    ) -> None:
        self.home = tmp_path / "Signal"
        self.log = tmp_path / "tools.log"
        self._tools = tmp_path / "tools"
        self._password = tmp_path / "keychain-password"
        self._key = database_key
        self._schema = schema
        self._built = False
        self._count = 0
        (self.home / "sql").mkdir(parents=True)
        (self.home / "config.json").write_text(
            json.dumps({"encryptedKey": encrypted_key}), encoding="utf-8"
        )
        if password is not None:
            self._password.write_text(password, encoding="utf-8")
        self._tools.mkdir()
        for tool, main in (("security", "security_main"), ("sqlcipher", "sqlcipher_main")):
            script = self._tools / tool
            script.write_text(
                f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(REPO)!r})\n"
                f"from tests.fake_desktop_tools import {main}\n{main}()\n",
                encoding="utf-8",
            )
            script.chmod(0o755)

    def environment(self, **extra: str) -> dict[str, str]:
        """What the tools need, and `PATH` with them first."""
        # Without the tools' own folder, which an earlier call may have put on `PATH` already: the
        # recorder looks for the real `sqlcipher` there, and must not find itself.
        path = os.pathsep.join(
            folder for folder in os.environ["PATH"].split(os.pathsep) if folder != str(self._tools)
        )
        return {
            "PATH": f"{self._tools}{os.pathsep}{path}",
            "FAKE_TOOLS_REAL_PATH": path,
            "FAKE_TOOLS_PASSWORD_FILE": str(self._password),
            "FAKE_TOOLS_LOG": str(self.log),
            "FAKE_TOOLS_SENTINEL": SENTINEL,
            **extra,
        }

    def calls(self, tool: str) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        entries = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [entry for entry in entries if entry["tool"] == tool]

    def conversation(
        self,
        name: str,
        *,
        type: str = "private",
        e164: str | None = None,
        service_id: str | None = None,
    ) -> None:
        self._run(
            "insert into conversations (id, type, e164, serviceId, name, profileName) values "
            f"({sql_text(name)}, {sql_text(type)}, {sql_text(e164)}, {sql_text(service_id)}, "
            f"{sql_text(SENTINEL)}, {sql_text(SENTINEL)});"
        )

    def message(self, conversation: str, *, type: str, age: int) -> None:
        """One message, `age` days before the pinned clock; `type` is Signal's own."""
        self._count += 1
        sent_at = int(at_age(age).timestamp() * 1000)
        self._run(
            "insert into messages (id, conversationId, type, sent_at, body, json) values "
            f"('m{self._count}', {sql_text(conversation)}, {sql_text(type)}, {sent_at}, "
            f"{sql_text(SENTINEL)}, {sql_text(SENTINEL)});"
        )

    def without_content_columns(self) -> None:
        """Drop the columns a message's text lives in: a query that names one fails."""
        self._run("alter table messages drop column body;\nalter table messages drop column json;")

    def build(self) -> None:
        """Make the database now, with the schema the fixture was given and the real `sqlcipher`.
        A statement that needs the database does it first, if nothing has."""
        if not self._built:
            self._built = True
            self._execute(self._schema)

    def _run(self, sql: str) -> None:
        """Run `sql` on the database as the operator's tool would, with no log of the call."""
        self.build()
        self._execute(sql)

    def _execute(self, sql: str) -> None:
        env = {key: value for key, value in self.environment().items() if key != "FAKE_TOOLS_LOG"}
        subprocess.run(
            [str(self._tools / "sqlcipher"), str(self.home / "sql" / "db.sqlite")],
            input=f"PRAGMA key = \"x'{self._key}'\";\n.bail on\n.mode csv\n.headers off\n{sql}\n",
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            check=True,
        )
