"""What the two messenger readers of `glovebox label suggest` take of a contact's names (GLB-2.04):
the verified columns only, for the chats of the window only, and with no terminal not the name
itself. All names, IDs and numbers are fictional; the hostile strings are those of
`tests/hostile.py`.
"""

import sqlite3
from pathlib import Path

import pytest

from glovebox.suggest import signal_desktop, whatsapp
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import SourceRead
from glovebox.suggest.names import Author, Held, Kind
from tests.hostile import CORPUS
from tests.signal_desktop_fixtures import (
    CANNED_SIGNAL,
    canned_signal,
    in_memory_signal,
    millis,
)
from tests.suggest_fixtures import SENTINEL, Session, Wacli, at_age

BOB = "4915550101@s.whatsapp.net"
LID = "98765432101234@lid"
SERVICE_ID = "0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"

CONTACT_NAME = Kind("WhatsApp contact name", Author.OPERATOR)
PUSH_NAME = Kind("WhatsApp push name", Author.CONTACT)
BUSINESS_NAME = Kind("WhatsApp business name", Author.CONTACT)


def read_whatsapp(wacli: Wacli, *, reveal: bool = True) -> SourceRead:
    return whatsapp.read_events(
        SourceConfig("whatsapp", {"path": str(wacli.path)}), at_age(2000), reveal=reveal
    )


def chat_with(wacli: Wacli, jid: str) -> None:
    wacli.message(jid, age=1, sent=True)
    wacli.message(jid, age=2, sent=False)


def test_each_verified_whatsapp_column_is_a_name_of_its_kind_and_system_name_is_not() -> None:
    assert whatsapp.NAME_KINDS == {
        "full_name": CONTACT_NAME,
        "first_name": CONTACT_NAME,
        "push_name": PUSH_NAME,
        "business_name": BUSINESS_NAME,
    }
    assert "system_name" not in whatsapp.NAME_KINDS


def test_the_names_of_a_chat_are_read_from_its_contact_row(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    chat_with(wacli, BOB)
    wacli.contact(BOB, full_name="Bob Sample", push_name="Bobby", business_name="Bob and Sons")

    read = read_whatsapp(wacli)

    assert sorted(read.names[BOB], key=lambda one: one.kind.source) == [
        Held(BUSINESS_NAME, "Bob and Sons"),
        Held(CONTACT_NAME, "Bob Sample"),
        Held(PUSH_NAME, "Bobby"),
    ]
    assert len(read.events) == 2 and read.note is None


def test_the_unverified_column_and_the_rendered_names_of_a_message_are_never_read(
    tmp_path: Path,
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    chat_with(wacli, BOB)  # every message holds the sentinel in chat_name and sender_name
    wacli.contact(BOB, push_name="Bobby")  # system_name holds the sentinel

    read = read_whatsapp(wacli)

    assert read.names == {BOB: (Held(PUSH_NAME, "Bobby"),)}
    assert SENTINEL not in repr(read)


def test_only_the_chats_of_the_window_have_their_names_read(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    chat_with(wacli, BOB)
    wacli.contact("4915550102@s.whatsapp.net", push_name="Carol C")  # no message at all
    wacli.contact("120363000000000000@g.us", push_name="The Group")
    wacli.message("4915550103@s.whatsapp.net", age=400, sent=True)  # outside the read's window
    wacli.contact("4915550103@s.whatsapp.net", push_name="Dave D")

    read = whatsapp.read_events(
        SourceConfig("whatsapp", {"path": str(wacli.path)}), at_age(100), reveal=True
    )

    assert read.names == {}


def test_a_lid_chat_takes_the_names_held_for_the_number_the_session_joins_it_to(
    tmp_path: Path,
) -> None:
    Session(tmp_path / "session.db").link("98765432101234", "4915550101")
    wacli = Wacli(tmp_path / "wacli.db")
    chat_with(wacli, LID)
    wacli.contact(BOB, full_name="Bob Sample")
    wacli.contact(LID, push_name="Bobby")

    read = read_whatsapp(wacli)

    assert sorted(held.text or "" for held in read.names[LID]) == ["Bob Sample", "Bobby"]


def test_without_a_terminal_the_reader_learns_only_that_a_name_is_held(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    chat_with(wacli, BOB)
    chat_with(wacli, "4915550102@s.whatsapp.net")
    wacli.contact(BOB, full_name="Bob Sample", push_name="Bobby")
    wacli.contact("4915550102@s.whatsapp.net", full_name="")

    read = read_whatsapp(wacli, reveal=False)

    assert sorted(read.names) == [BOB]
    assert sorted(read.names[BOB], key=lambda one: one.kind.source) == [
        Held(CONTACT_NAME, None, unread=True),
        Held(PUSH_NAME, None, unread=True),
    ]
    assert "Bob" not in repr(read)


@pytest.mark.parametrize("column", sorted(whatsapp.NAME_KINDS))
def test_a_hostile_name_in_any_column_is_held_without_its_text_unless_it_passes(
    tmp_path: Path, column: str
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    for index, text in enumerate(CORPUS.values()):
        jid = f"4915550{index:03d}@s.whatsapp.net"
        chat_with(wacli, jid)
        wacli.contact(jid, **{column: text})

    read = read_whatsapp(wacli)

    texts = {one.text for held in read.names.values() for one in held if one.text}
    assert texts == {CORPUS["marker"]}  # the only one of the corpus that is a valid label
    refused = [one for held in read.names.values() for one in held if one.text is None]
    assert len(refused) == len(CORPUS) - 1


def test_a_store_with_no_contacts_table_still_gives_its_events(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    chat_with(wacli, BOB)
    wacli.without_content_columns()  # drops the table of names too

    read = read_whatsapp(wacli)

    assert len(read.events) == 2 and read.names == {} and read.failure is None
    assert read.note == "names not available"


def test_a_contacts_table_of_another_shape_is_names_not_available_and_leaks_no_value(
    tmp_path: Path,
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    chat_with(wacli, BOB)
    with sqlite3.connect(wacli.path) as database:
        database.execute("drop table contacts")
        database.execute("create table contacts (id text, name text)")
        database.execute("insert into contacts values (?, ?)", (BOB, "Bobby"))

    read = read_whatsapp(wacli)

    assert read.names == {} and read.note == "names not available"
    assert "Bobby" not in repr(read)


# Signal Desktop: the rows of the canned database are (e164, serviceId, then the name columns that
# the schema has, in the order of `signal_desktop.NAME_KINDS`).
SIGNAL_CONTACT = Kind("Signal contact name", Author.OPERATOR)
SIGNAL_PROFILE = Kind("Signal profile name", Author.CONTACT)


def test_each_verified_signal_column_is_a_name_of_its_kind() -> None:
    assert signal_desktop.NAME_KINDS == {
        "name": SIGNAL_CONTACT,
        "profileName": SIGNAL_PROFILE,
        "profileFamilyName": SIGNAL_PROFILE,
        "profileFullName": SIGNAL_PROFILE,
    }


def read_signal(
    monkeypatch: pytest.MonkeyPatch,
    events: list[list[str]],
    names: list[list[str]],
    *,
    reveal: bool = True,
) -> SourceRead:
    canned_signal(monkeypatch, events, names=names)
    return signal_desktop.read_events(SourceConfig(*CANNED_SIGNAL), at_age(2000), reveal=reveal)


def test_the_names_of_a_conversation_are_held_under_both_of_its_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read = read_signal(
        monkeypatch,
        [["bob", "outgoing", millis(1), "+4915550101", SERVICE_ID]],
        [["+4915550101", SERVICE_ID, "Bob Sample", "Bobby", "", "Bobby Tables"]],
    )

    expected = (
        Held(SIGNAL_CONTACT, "Bob Sample"),
        Held(SIGNAL_PROFILE, "Bobby"),
        Held(SIGNAL_PROFILE, "Bobby Tables"),
    )
    assert read.names == {"+4915550101": expected, SERVICE_ID: expected}


def test_a_conversation_that_hides_its_number_has_its_names_under_its_service_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read = read_signal(
        monkeypatch,
        [["hidden", "incoming", millis(1), "", SERVICE_ID]],
        [["", SERVICE_ID, "", "Tobi", "", ""]],
    )

    assert read.names == {SERVICE_ID: (Held(SIGNAL_PROFILE, "Tobi"),)}


def test_a_pni_is_no_key_for_a_name(monkeypatch: pytest.MonkeyPatch) -> None:
    read = read_signal(
        monkeypatch,
        [["pni", "outgoing", millis(1), "", "PNI:0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"]],
        [["", "PNI:0c0ffee0-aaaa-4bbb-8ccc-0123456789ab", "Pat", "", "", ""]],
    )

    assert read.names == {}


def test_without_a_terminal_a_signal_name_is_only_a_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    read = read_signal(
        monkeypatch,
        [["bob", "outgoing", millis(1), "+4915550101", ""]],
        [["+4915550101", "", "Bob Sample", "", "", "Bobby"]],  # the canned database answers flags
        reveal=False,
    )

    assert read.names == {
        "+4915550101": (Held(SIGNAL_CONTACT, None, unread=True), Held(SIGNAL_PROFILE, None, True))
    }


def test_the_question_for_the_names_asks_for_the_columns_and_for_nothing_else() -> None:
    columns = tuple(signal_desktop.NAME_KINDS)
    shown = signal_desktop.names_query(columns, 1_000, reveal=True)
    flagged = signal_desktop.names_query(columns, 1_000, reveal=False)

    assert "c.name" in shown and "c.profileName" in shown
    assert "body" not in shown and "json" not in shown and "messages m" in shown
    assert "select c.e164, c.serviceId, (c.name is not null and c.name <> '')" in flagged
    assert "select c.e164, c.serviceId, c.name" not in flagged


def test_the_question_for_the_names_runs_and_returns_the_conversations_of_the_window_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop, database = in_memory_signal(tmp_path, monkeypatch)
    desktop.conversation("bob", e164="+4915550101", service_id=SERVICE_ID, names=None)
    desktop.conversation("old", e164="+4915550102")
    desktop.conversation("group", type="group")
    for conversation, age in (("bob", 1), ("old", 400), ("group", 1)):
        desktop.message(conversation, type="outgoing", age=age)
    database.execute("update conversations set name = 'Bob Sample' where id = 'bob'")
    database.execute("update conversations set name = 'Old Sample' where id = 'old'")
    database.execute("update conversations set name = 'Group Sample' where id = 'group'")
    columns = tuple(signal_desktop.NAME_KINDS)
    since = int(at_age(30).timestamp() * 1000)

    rows = database.execute(signal_desktop.names_query(columns, since, reveal=True)).fetchall()
    flags = database.execute(signal_desktop.names_query(columns, since, reveal=False)).fetchall()

    assert rows == [("+4915550101", SERVICE_ID, "Bob Sample", None, None, None)]
    assert flags == [("+4915550101", SERVICE_ID, 1, 0, 0, 0)]


def test_a_signal_database_with_no_name_column_still_gives_its_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned_signal(
        monkeypatch,
        [["bob", "outgoing", millis(1), "+4915550101", ""]],
        names=[["+4915550101", "", "Bob Sample"]],
        name_columns=(),
    )

    read = signal_desktop.read_events(SourceConfig(*CANNED_SIGNAL), at_age(2000), reveal=True)

    assert len(read.events) == 1 and read.names == {}
    assert read.note is not None and read.note.endswith(", names not available")


def test_the_signal_reader_asks_for_a_name_column_the_schema_has_and_for_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    canned_signal(
        monkeypatch,
        [["bob", "outgoing", millis(1), "+4915550101", ""]],
        names=[["+4915550101", "", "Bob Sample"]],
        name_columns=("name",),
        asked=asked,
    )

    read = signal_desktop.read_events(SourceConfig(*CANNED_SIGNAL), at_age(2000), reveal=True)

    assert read.names == {"+4915550101": (Held(SIGNAL_CONTACT, "Bob Sample"),)}
    assert any("c.name" in sql and "profileName" not in sql for sql in asked)
