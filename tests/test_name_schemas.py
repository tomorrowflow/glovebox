"""The tables the guides record for the name columns of the messenger stores (GLB-2.03) are the
tables the synthetic builders create: a builder that drifts from the recorded schema, or a guide
whose DDL is edited without the builder, fails here. Plain SQLite is enough, since the DDL is
ordinary SQL."""

import json
import re
import sqlite3
from pathlib import Path

import pytest

from tests.signal_desktop_fixtures import JSON_NAME_KEYS, NAME_COLUMNS, SignalDesktop
from tests.signal_desktop_fixtures import SCHEMA as SIGNAL_SCHEMA
from tests.suggest_fixtures import SENTINEL, Session, Wacli

DOCS = Path(__file__).resolve().parent.parent / "docs"
SQL_BLOCK = re.compile(r"```sql\n(.*?)```", re.DOTALL)

Table = list[tuple[str, str, int, int]]  # name, declared type, not null, primary key position


def shape(database: sqlite3.Connection, table: str) -> Table:
    return [
        (name, kind.upper(), notnull, pk)
        for _, name, kind, notnull, _, pk in database.execute(f"pragma table_info({table})")
    ]


def recorded(guide: str, table: str) -> Table:
    """`table` as the SQL blocks of `docs/<guide>` create it."""
    database = sqlite3.connect(":memory:")
    for block in SQL_BLOCK.findall((DOCS / guide).read_text(encoding="utf-8")):
        database.executescript(block)
    found = shape(database, table)
    assert found, f"docs/{guide} records no table {table}"
    return found


def built(path: Path, table: str) -> Table:
    with sqlite3.connect(path) as database:
        return shape(database, table)


def test_the_wacli_builder_has_the_contacts_table_the_guide_records(tmp_path: Path) -> None:
    Wacli(tmp_path / "wacli.db")

    assert built(tmp_path / "wacli.db", "contacts") == recorded("whatsapp.md", "contacts")


@pytest.mark.parametrize("table", ["whatsmeow_lid_map", "whatsmeow_contacts"])
def test_the_session_builder_has_the_tables_the_guide_records(tmp_path: Path, table: str) -> None:
    Session(tmp_path / "session.db")

    assert built(tmp_path / "session.db", table) == recorded("whatsapp.md", table)


def test_the_signal_builder_has_the_conversations_table_the_guide_records() -> None:
    database = sqlite3.connect(":memory:")
    database.executescript(SIGNAL_SCHEMA)

    assert shape(database, "conversations") == recorded("contact-labels.md", "conversations")


def in_memory_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SignalDesktop, sqlite3.Connection]:
    """The builder's statements, run in memory: they need no SQLCipher."""
    database = sqlite3.connect(":memory:")
    database.executescript(SIGNAL_SCHEMA)
    desktop = SignalDesktop(tmp_path)
    monkeypatch.setattr(desktop, "_run", database.executescript)
    return desktop, database


def test_a_signal_profile_name_is_in_its_column_and_in_the_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop, database = in_memory_signal(tmp_path, monkeypatch)
    desktop.conversation("bob", names={"profileName": "Bobby P"})

    column, document = database.execute(
        "select profileName, json from conversations where id = 'bob'"
    ).fetchone()
    assert column == "Bobby P"
    assert json.loads(document)["profileName"] == "Bobby P"


def test_a_signal_conversation_has_the_sentinel_in_every_name_and_the_names_it_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop, database = in_memory_signal(tmp_path, monkeypatch)
    desktop.conversation("ella", e164="+4915550101")
    desktop.conversation("bob", names={"profileName": "O'Neil", "nicknameGivenName": "Bobby"})

    ella, bob = (
        database.execute(
            "select name, profileName, profileFamilyName, profileFullName, json from conversations"
            " where id = ?",
            (one,),
        ).fetchone()
        for one in ("ella", "bob")
    )
    assert ella[:4] == (SENTINEL,) * 4
    assert json.loads(ella[4]) == {
        **dict.fromkeys(JSON_NAME_KEYS, SENTINEL),
        "serviceId": None,
        "pni": None,
        "e164": "+4915550101",
    }
    assert bob[1] == "O'Neil" and bob[0] == SENTINEL
    assert json.loads(bob[4])["nicknameGivenName"] == "Bobby"

    desktop.without_name_columns()
    left = {row[1] for row in database.execute("pragma table_info(conversations)")}
    assert left.isdisjoint({"json", *NAME_COLUMNS}) and {"id", "type", "e164", "serviceId"} <= left


def test_a_wacli_contact_has_the_sentinel_in_every_name_column(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    wacli.contact("491701111111@s.whatsapp.net")

    with sqlite3.connect(wacli.path) as database:
        row = database.execute(
            "select push_name, full_name, first_name, business_name, system_name from contacts"
        ).fetchone()
    assert row == (SENTINEL,) * 5


def test_a_wacli_contact_takes_the_names_a_test_gives_it(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    wacli.contact("491701111111@s.whatsapp.net", push_name="Ella P", first_name="Ella")

    with sqlite3.connect(wacli.path) as database:
        row = database.execute("select push_name, first_name, full_name from contacts").fetchone()
    assert row == ("Ella P", "Ella", SENTINEL)
