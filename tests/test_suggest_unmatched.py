"""`glovebox label suggest`: the messenger identities that are on no card (GLB-2.01).

What a source records for a one-to-one chat is read whole: a WhatsApp `@lid` chat, a Signal chat
that hides its number under its `serviceId`, the other IDs a chat records, and the LID map of
whatsmeow's `session.db`, which is read for those two columns and nothing else. All names, IDs
and numbers are fictional; the databases come from `tests/suggest_fixtures.py`.
"""

import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from glovebox.suggest import lid_map, signal_desktop, whatsapp
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import Links, SourceRead, merged
from tests.signal_desktop_fixtures import CANNED_SIGNAL, canned_signal, millis
from tests.suggest_fixtures import SENTINEL, Session, Wacli, at_age, snapshot

BOB = "4915550101@s.whatsapp.net"
BOB_NUMBER = "+4915550101"
LID = "98765432101234@lid"
OTHER_LID = "55555555555555@lid"


def read_whatsapp(wacli: Wacli) -> SourceRead:
    return whatsapp.read_events(SourceConfig("whatsapp", {"path": str(wacli.path)}), at_age(2000))


def test_a_lid_chat_gives_events_under_its_lid_and_has_no_number_without_a_map(
    tmp_path: Path,
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    wacli.message(LID, age=1, sent=True)
    wacli.message(LID, age=2, sent=False)

    read = read_whatsapp(wacli)

    assert [(e.identity, e.channel, e.direction) for e in read.events] == [
        (LID, "whatsapp", "sent"),
        (LID, "whatsapp", "received"),
    ]
    assert read.links.numbers == {}
    assert read.links.hidden == {LID: "number hidden (LID)"}
    assert read.note == (
        "LID map unavailable (session.db not found beside wacli.db): "
        "1 LID chat not joined to a number"
    )


def test_the_lid_map_of_session_db_joins_a_lid_chat_to_its_number(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    session = Session(tmp_path / "session.db")
    session.link("98765432101234", "4915550101")
    session.link("55555555555555", "4915550102")
    wacli.message(LID, age=1, sent=True)
    wacli.message(OTHER_LID, age=2, sent=False)
    wacli.message("77777777777777@lid", age=3, sent=True)  # no row in the map

    read = read_whatsapp(wacli)

    assert read.links.numbers == {LID: BOB_NUMBER, OTHER_LID: "+4915550102"}
    assert read.links.hidden == {"77777777777777@lid": "number hidden (LID)"}
    assert read.note == "LID map joined 2 of 3 LID chats to a number"


def test_a_row_of_the_map_that_is_no_number_is_left_out(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    session = Session(tmp_path / "session.db")
    session.link("98765432101234", "not-a-number")
    session.link("55555555555555", "12")  # too short for any number
    session.link("11111111111111", "4915550103@s.whatsapp.net")  # a spelling with its suffix
    for lid in ("98765432101234", "55555555555555", "11111111111111"):
        wacli.message(f"{lid}@lid", age=1, sent=True)

    read = read_whatsapp(wacli)

    assert read.links.numbers == {"11111111111111@lid": "+4915550103"}
    assert set(read.links.hidden) == {"98765432101234@lid", "55555555555555@lid"}


def test_a_value_of_the_phone_column_that_is_a_lid_or_another_id_is_no_number(
    tmp_path: Path,
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    session = Session(tmp_path / "session.db")
    session.link("98765432101234", "4915550101@lid")  # a LID in the `pn` column
    session.link("55555555555555", "4915550102@g.us")
    session.link("11111111111111", "+4915550103")  # not a spelling the map uses
    session.link("22222222222222", "4915550104@s.whatsapp.net")  # the valid number ID
    session.link("44444444444444", "4915550107@sXwhatsappXnet")  # the dots are dots
    session.link("33333333333333", "4915550105")  # and the bare digits
    session.link("12345678901234@s.whatsapp.net", "4915550106")  # a number ID in the `lid` column
    for lid in ("98765432101234", "55555555555555", "11111111111111", "44444444444444"):
        wacli.message(f"{lid}@lid", age=1, sent=True)
    wacli.message("22222222222222@lid", age=1, sent=True)
    wacli.message("33333333333333@lid", age=1, sent=True)
    wacli.message("12345678901234@lid", age=1, sent=True)

    read = read_whatsapp(wacli)

    assert read.links.numbers == {
        "22222222222222@lid": "+4915550104",
        "33333333333333@lid": "+4915550105",
    }
    assert set(read.links.hidden) == {
        "98765432101234@lid",
        "55555555555555@lid",
        "11111111111111@lid",
        "44444444444444@lid",
        "12345678901234@lid",
    }


def test_a_lid_that_the_map_gives_two_numbers_joins_nothing(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    with sqlite3.connect(tmp_path / "session.db") as database:
        database.execute("create table whatsmeow_lid_map (lid text, pn text)")
        database.executemany(
            "insert into whatsmeow_lid_map values (?, ?)",
            [("98765432101234", "4915550101"), ("98765432101234", "4915550102")],
        )
    wacli.message(LID, age=1, sent=True)

    read = read_whatsapp(wacli)

    assert read.links.numbers == {}
    assert read.links.hidden == {LID: "number hidden (LID)"}
    assert read.links.conflicting == {LID}  # kept, so that no other store can join it


def test_a_read_during_which_the_file_changed_joins_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    session = Session(tmp_path / "session.db")
    session.link("98765432101234", "4915550101")
    wacli.message(LID, age=1, sent=True)
    original = lid_map.authorize

    def touching(action: int, first: str | None, second: str | None, *rest: str | None) -> int:
        os.utime(session.path, ns=(1, 1))  # the live bridge checkpoints while we read
        return original(action, first, second, *rest)

    monkeypatch.setattr(lid_map, "authorize", touching)

    read = read_whatsapp(wacli)

    assert read.links.numbers == {}
    assert read.note == (
        "LID map unavailable (session.db changed while it was read): "
        "1 LID chat not joined to a number"
    )


def test_a_lid_that_two_stores_tie_to_different_numbers_has_no_number_in_either_order() -> None:
    first = Links({LID: "+4915550101", OTHER_LID: "+4915550103"}, hidden={})
    second = Links({LID: "+4915550102", OTHER_LID: "+4915550103"}, hidden={})

    for order in ((first, second), (second, first)):
        both = merged(order)
        assert both.numbers == {OTHER_LID: "+4915550103"}  # the stores that agree still join
        assert both.conflicting == {LID}
        assert both.number_of(LID) is None
        assert both.hidden == {LID: "number hidden (conflicting numbers)"}


def test_a_sender_id_takes_the_number_of_its_chat_only_if_that_number_survives_the_merge() -> None:
    recording = Links({LID: "+4915550101"}, {LID: frozenset({OTHER_LID})}, chats=frozenset({LID}))
    disputing = Links({LID: "+4915550102"}, chats=frozenset({LID}))

    assert merged([recording]).numbers == {LID: "+4915550101", OTHER_LID: "+4915550101"}
    for order in ((recording, disputing), (disputing, recording)):
        both = merged(order)
        assert both.numbers == {}  # neither the chat nor its sender ID has a number
        assert both.conflicting == {LID}
        assert both.number_of(OTHER_LID) is None


def test_an_id_that_is_a_chat_of_its_own_in_any_source_takes_no_number_from_another() -> None:
    recording = Links({LID: "+4915550101"}, {LID: frozenset({OTHER_LID})}, chats=frozenset({LID}))
    own_chat = Links(chats=frozenset({OTHER_LID}))

    for order in ((recording, own_chat), (own_chat, recording)):
        assert merged(order).number_of(OTHER_LID) is None
        assert merged(order).numbers == {LID: "+4915550101"}


def test_two_chats_that_record_one_id_under_different_numbers_leave_it_without_a_number(
    tmp_path: Path,
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    wacli.message(BOB, age=1, sent=False, sender=OTHER_LID)
    wacli.message("4915550102@s.whatsapp.net", age=2, sent=False, sender=OTHER_LID)

    links = merged([read_whatsapp(wacli).links])

    assert links.numbers == {}
    assert links.conflicting == {OTHER_LID}


def test_a_session_that_is_not_a_file_joins_nothing(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    (tmp_path / "session.db").mkdir()
    wacli.message(LID, age=1, sent=True)

    read = read_whatsapp(wacli)

    assert read.links.numbers == {}
    assert read.note == (
        "LID map unavailable (session.db could not be read): 1 LID chat not joined to a number"
    )


@pytest.mark.parametrize("damage", ["missing", "no map", "not a database", "wrong columns"])
def test_a_map_that_cannot_be_read_in_the_expected_form_joins_nothing(
    tmp_path: Path, damage: str
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    wacli.message(LID, age=1, sent=True)
    session = tmp_path / "session.db"
    if damage == "no map":
        Session(session).forget_the_map()
    elif damage == "not a database":
        session.write_bytes(SENTINEL.encode() * 100)
    elif damage == "wrong columns":
        with sqlite3.connect(session) as database:
            database.execute("create table whatsmeow_lid_map (lid text, number text)")
            database.execute("insert into whatsmeow_lid_map values ('98765432101234', '49')")

    read = read_whatsapp(wacli)

    assert [e.identity for e in read.events] == [LID]  # the candidate is kept, unresolved
    assert read.links.numbers == {}
    assert read.links.hidden == {LID: "number hidden (LID)"}
    assert read.note is not None and read.note.startswith("LID map unavailable (")
    assert SENTINEL not in read.note


def test_the_session_is_opened_only_for_a_lid_chat_and_nothing_but_the_map_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    session = Session(tmp_path / "session.db")
    session.link("98765432101234", "4915550101")
    opened: list[Path] = []
    monkeypatch.setattr(lid_map, "read_lid_map", lambda path, lids: opened.append(path))
    wacli.message(BOB, age=1, sent=True)

    read_whatsapp(wacli)

    assert opened == []  # a store with no LID chat never touches session.db

    monkeypatch.undo()
    actions: list[tuple[int, str | None, str | None]] = []
    original = lid_map.authorize

    def recording(action: int, first: str | None, second: str | None, *rest: str | None) -> int:
        actions.append((action, first, second))
        return original(action, first, second, *rest)

    monkeypatch.setattr(lid_map, "authorize", recording)
    wacli.message(LID, age=2, sent=True)

    read = read_whatsapp(wacli)

    assert read.links.numbers == {LID: BOB_NUMBER}
    reads = {(first, second) for action, first, second in actions if action == sqlite3.SQLITE_READ}
    assert reads == {("whatsmeow_lid_map", "lid"), ("whatsmeow_lid_map", "pn")}
    assert SENTINEL not in repr(read)


def test_the_map_is_read_with_nothing_written_and_nothing_left_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_process(*args: object, **kwargs: object) -> None:
        raise AssertionError("no wacli, whatsmeow or other client is ever started")

    monkeypatch.setattr(subprocess, "Popen", no_process)
    wacli = Wacli(tmp_path / "wacli.db")
    session = Session(tmp_path / "session.db")
    session.link("98765432101234", "4915550101")
    with sqlite3.connect(session.path) as database:
        database.execute("pragma journal_mode = wal")  # the live bridge's mode, with its files
        database.execute("insert into whatsmeow_lid_map values ('55555555555555', '4915550102')")
        database.commit()
        wal_snapshot = snapshot(tmp_path)
        wacli.message(LID, age=1, sent=True)
        before = snapshot(tmp_path)
        read = read_whatsapp(wacli)
        after = snapshot(tmp_path)

    assert read.links.numbers == {LID: BOB_NUMBER}
    assert after == before  # no byte, no modification time, no new file (journal, wal, shm)
    assert set(wal_snapshot) <= set(after)


def test_the_received_sender_ids_of_a_chat_are_the_other_ids_it_records(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    wacli.message(BOB, age=1, sent=False, sender="4915550101:12@s.whatsapp.net")  # a device
    wacli.message(BOB, age=2, sent=False, sender=LID)
    wacli.message(BOB, age=3, sent=False)  # the chat itself: not an "other"
    wacli.message(BOB, age=4, sent=True, sender="4915550999@s.whatsapp.net")  # the operator's own
    wacli.message(BOB, age=5, sent=False, sender="120363000000000001@g.us")  # no person
    wacli.message(BOB, age=6, sent=False, sender="x\x1b[31my@s.whatsapp.net")  # not printable

    read = read_whatsapp(wacli)

    assert read.links.same_chat == {BOB: frozenset({"4915550101:12@s.whatsapp.net", LID})}
    # The LID of a number chat is that chat's number; the device spells its own.
    assert merged([read.links]).numbers == {LID: BOB_NUMBER}


def test_a_sender_id_that_is_a_chat_of_its_own_is_not_taken_for_the_number_of_this_one(
    tmp_path: Path,
) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    session = Session(tmp_path / "session.db")
    session.link("98765432101234", "4915550102")  # another number than the chat's
    wacli.message(BOB, age=1, sent=False, sender=LID)
    wacli.message(BOB, age=2, sent=False, sender=OTHER_LID)
    wacli.message(LID, age=3, sent=True)  # its own chat: the map says what it is

    read = read_whatsapp(wacli)

    assert merged([read.links]).numbers == {LID: "+4915550102", OTHER_LID: BOB_NUMBER}


def test_a_chat_under_an_id_of_no_person_is_skipped_and_counted(tmp_path: Path) -> None:
    wacli = Wacli(tmp_path / "wacli.db")
    wacli.message("120363000000000001@g.us", age=1, sent=True)
    wacli.message("status@broadcast", age=1, sent=True)
    wacli.message("1203630000@newsletter", age=1, sent=True)
    wacli.message("1234@bot", age=1, sent=True)
    wacli.message("1234@hosted", age=1, sent=True)
    wacli.message(BOB, age=1, sent=True)

    read = read_whatsapp(wacli)

    assert [e.identity for e in read.events] == [BOB]
    assert read.note == "2 chats under another kind of ID skipped"


def read_canned_signal(monkeypatch: pytest.MonkeyPatch, rows: list[list[str]]) -> SourceRead:
    canned_signal(monkeypatch, rows)
    return signal_desktop.read_events(SourceConfig(*CANNED_SIGNAL), at_age(2000))


def test_a_signal_chat_with_a_hidden_number_gives_events_under_its_service_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hidden = "0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"
    read = read_canned_signal(
        monkeypatch,
        [
            ["hidden", "outgoing", millis(1), "", hidden.upper()],  # Signal's spelling is not ours
            ["hidden", "incoming", millis(2), "", hidden.upper()],
            ["bob", "outgoing", millis(3), BOB_NUMBER, ""],
        ],
    )

    assert [(e.identity, e.direction) for e in read.events] == [
        (hidden, "sent"),
        (hidden, "received"),
        (BOB_NUMBER, "sent"),
    ]
    assert read.links.hidden == {hidden: "number hidden"}
    assert read.note == "1 conversations with a number, 1 with the number hidden"


def test_both_keys_of_a_signal_conversation_are_one_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service_id = "0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"
    read = read_canned_signal(
        monkeypatch, [["bob", "incoming", millis(1), BOB_NUMBER, service_id.upper()]]
    )

    assert [e.identity for e in read.events] == [BOB_NUMBER]
    assert read.links.same_chat == {BOB_NUMBER: frozenset({service_id})}
    assert merged([read.links]).numbers == {service_id: BOB_NUMBER}
    assert read.links.hidden == {}


def test_a_pni_row_is_skipped_and_counted_and_a_pni_beside_a_number_is_not_a_second_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read = read_canned_signal(
        monkeypatch,
        [
            ["pni", "outgoing", millis(1), "", "PNI:0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"],
            ["pni", "incoming", millis(2), "", "PNI:0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"],
            ["bob", "outgoing", millis(3), BOB_NUMBER, "pni:0c0ffee0-aaaa-4bbb-8ccc-012345678"],
            ["nothing", "outgoing", millis(3), "", ""],
        ],
    )

    assert [e.identity for e in read.events] == [BOB_NUMBER]
    assert read.links.same_chat == {}
    assert read.note == (
        "1 conversations with a number, 0 with the number hidden, 2 skipped (PNI or no usable ID)"
    )
