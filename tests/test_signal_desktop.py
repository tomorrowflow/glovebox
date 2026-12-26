"""The `signal_desktop` source of `glovebox label suggest` (GLB-1.56).

The source reads the metadata of one-to-one chats from Signal Desktop's encrypted database, for
the operator's manual run only. These tests run it over a synthetic data folder
(`tests/signal_desktop_fixtures.py`) with made-up secrets, with `security` and `sqlcipher` in front
of `PATH`: recorders (`tests/fake_desktop_tools.py`) that pass `sqlcipher` on to the real CLI. The
database is a real SQLCipher one, so every test that reads it is skipped, with the reason shown,
where `sqlcipher` is not installed; CI installs it. The Keychain read and the real 8.36 schema are
the operator's acceptance on the Mac mini.
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from glovebox.suggest import signal_desktop
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import SourceRead, SuggestError
from glovebox.suggest.names import Held
from tests.conftest import operator
from tests.fake_book import FakeBook
from tests.hostile import CORPUS
from tests.signal_desktop_fixtures import (
    ENCRYPTED_KEY,
    KEY,
    OTHER_KEY,
    PASSWORD,
    SCHEMA,
    SignalDesktop,
    requires_sqlcipher,
)
from tests.suggest_fixtures import (
    SENTINEL,
    Messages,
    Run,
    address_book,
    at_age,
    card,
    converse,
    sidecar_config,
    suggest_cli,
)

ELLA = "+491701111111"
TOM = "+491702222222"
SERVICE_ID = "0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"
SCHEMA_NOT_RECOGNIZED = "Signal Desktop schema not recognized, skipped"


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the source makes its temporary folder: an empty directory to look into afterwards."""
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def read(
    desktop: SignalDesktop, monkeypatch: pytest.MonkeyPatch, *, reveal: bool = False
) -> SourceRead:
    for name, value in desktop.environment().items():
        monkeypatch.setenv(name, value)
    return signal_desktop.read_events(
        SourceConfig("signal_desktop", {"path": str(desktop.home)}), at_age(2000), reveal=reveal
    )


def test_the_database_key_is_what_chromium_safe_storage_sealed_under_the_keychain_password() -> (
    None
):
    assert signal_desktop.database_key(PASSWORD, ENCRYPTED_KEY) == KEY


@pytest.mark.parametrize(
    ("password", "encrypted"),
    [
        ("another password", ENCRYPTED_KEY),
        (PASSWORD, "763131" + ENCRYPTED_KEY[6:]),  # `v11`, not `v10`
        (PASSWORD, ENCRYPTED_KEY[:-2]),  # not a whole number of blocks
        (PASSWORD, "763130"),  # no block at all
        (PASSWORD, "not hex"),
    ],
)
def test_a_key_that_does_not_open_under_the_password_is_refused(
    password: str, encrypted: str
) -> None:
    with pytest.raises(SuggestError):
        signal_desktop.database_key(password, encrypted)


@requires_sqlcipher
def test_the_fixture_is_a_real_sqlcipher_database_that_the_key_opens(tmp_path: Path) -> None:
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("ella", e164=ELLA)
    desktop.message("ella", type="outgoing", age=1)
    image = (desktop.home / "sql" / "db.sqlite").read_bytes()
    environment = desktop.environment()
    real = shutil.which("sqlcipher", path=environment["FAKE_TOOLS_REAL_PATH"])
    assert real is not None

    def ask(*statements: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [real, str(desktop.home / "sql" / "db.sqlite")],
            input="\n".join((".bail on", *statements)) + "\n",
            capture_output=True,
            text=True,
            check=False,
        )

    assert not image.startswith(b"SQLite format 3\0") and SENTINEL.encode() not in image
    assert ask("select count(*) from messages;").returncode != 0  # no key
    assert (
        ask(f"PRAGMA key = \"x'{OTHER_KEY}'\";", "select count(*) from messages;").returncode != 0
    )
    opened = ask(f"PRAGMA key = \"x'{KEY}'\";", "select count(*) from messages;")
    assert opened.returncode == 0 and opened.stdout.split()[-1] == "1"
    assert ask("PRAGMA cipher_version;").stdout.strip()


@requires_sqlcipher
def test_one_to_one_chats_give_events_with_the_direction_of_each_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("ella", e164=ELLA, service_id="aci-ella")
    desktop.message("ella", type="outgoing", age=1)
    desktop.message("ella", type="incoming", age=2)
    desktop.message("ella", type="keychange", age=3)
    desktop.message("ella", type="call-history", age=4)

    result = read(desktop, monkeypatch)

    assert [(e.identity, e.channel, e.direction, e.when) for e in result.events] == [
        (ELLA, "signal", "sent", at_age(1)),
        (ELLA, "signal", "received", at_age(2)),
    ]
    assert result.kind == "signal_desktop"
    assert result.note == "1 conversations with a number, 0 with the number hidden"
    assert result.links.same_chat == {ELLA: frozenset({"aci-ella"})}


@requires_sqlcipher
def test_a_group_never_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("family", type="group", e164=ELLA)
    desktop.message("family", type="outgoing", age=1)
    desktop.message("family", type="incoming", age=2)

    result = read(desktop, monkeypatch)

    assert result.events == []
    assert result.note == "0 conversations with a number, 0 with the number hidden"


@requires_sqlcipher
def test_a_chat_with_a_hidden_number_gives_events_under_its_service_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("hidden", service_id="aci-hidden")
    desktop.conversation("tom", e164=TOM)
    for age in (1, 2, 3):
        desktop.message("hidden", type="incoming", age=age)
    desktop.message("tom", type="incoming", age=1)

    result = read(desktop, monkeypatch)

    assert sorted(event.identity for event in result.events) == [TOM] + ["aci-hidden"] * 3
    assert result.links.hidden == {"aci-hidden": "number hidden"}
    assert result.note == "1 conversations with a number, 1 with the number hidden"


@requires_sqlcipher
def test_a_message_before_the_window_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("ella", e164=ELLA)
    desktop.message("ella", type="outgoing", age=3000)
    desktop.message("ella", type="outgoing", age=1)

    assert [e.when for e in read(desktop, monkeypatch).events] == [at_age(1)]


def run_beside_a_working_source(tmp_path: Path, desktop: SignalDesktop, scratch: Path) -> Run:
    """`suggest` over the Signal Desktop source, listed first, and an iMessage source that works."""
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    config = sidecar_config(
        tmp_path,
        db,
        {"kind": "signal_desktop", "path": str(desktop.home)},
        {"kind": "imessage", "path": str(messages.path)},
    )
    contacts = address_book(card("Ella Aaltonen", numbers=(ELLA,)))
    return suggest(db, contacts, config, desktop, scratch)


def assert_failed_alone(result: Run, message: str) -> None:
    """The plan names the source and why it failed, the other source still proposes, and no key,
    password or message text is anywhere in what was printed."""
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert not any(secret in output for secret in (KEY, OTHER_KEY, PASSWORD, ENCRYPTED_KEY))
    assert SENTINEL not in output
    assert f"source 1 (signal_desktop): FAILED, {message}" in result.stdout.splitlines()
    rows = [line.split("\t") for line in result.stdout.splitlines() if line[:1].isdigit()]
    assert [row[1] for row in rows] == ["Ella Aaltonen"]


@requires_sqlcipher
def test_an_unrecognized_schema_fails_closed_and_the_run_goes_on_without_it(
    tmp_path: Path, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path, schema=SCHEMA.replace("sent_at", "sentAt"))
    desktop.build()  # a database with the altered schema, for the source to find and refuse

    result = run_beside_a_working_source(tmp_path, desktop, scratch)

    assert_failed_alone(result, SCHEMA_NOT_RECOGNIZED)
    assert list(scratch.iterdir()) == []


def test_a_schema_with_a_missing_column_is_refused_before_any_event_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    """The same refusal without `sqlcipher`: the tool is replaced by a schema with no `sent_at`."""
    desktop = SignalDesktop(tmp_path)
    asked: list[str] = []

    def sqlcipher(database: Path, key: str, sql: str) -> list[list[str]]:
        asked.append(sql)
        return [["messages", "conversationId"], ["messages", "type"], ["conversations", "id"]]

    monkeypatch.setattr(signal_desktop, "_copy_database", lambda *_: tmp_path / "db.sqlite")
    monkeypatch.setattr(signal_desktop, "_sqlcipher", sqlcipher)

    with pytest.raises(SuggestError, match=SCHEMA_NOT_RECOGNIZED):
        read(desktop, monkeypatch)

    assert asked == [signal_desktop.SCHEMA_QUERY]
    assert list(scratch.iterdir()) == []


@requires_sqlcipher
def test_the_temporary_folder_is_private_holds_no_text_in_clear_and_is_gone_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("ella", e164=ELLA)
    desktop.message("ella", type="outgoing", age=1)

    read(desktop, monkeypatch)

    calls = desktop.calls("sqlcipher")
    assert calls
    for call in calls:
        assert Path(str(call["folder"])).parent == scratch
        assert call["folder_mode"] == "0o700"
        assert call["sentinel_in_folder"] is False
    assert list(scratch.iterdir()) == []


@requires_sqlcipher
def test_a_key_that_does_not_open_the_database_fails_that_source_and_leaves_no_folder_or_key(
    tmp_path: Path, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path, database_key=OTHER_KEY)  # the key in `config.json` is not its
    desktop.conversation("ella", e164=ELLA)

    result = run_beside_a_working_source(tmp_path, desktop, scratch)

    assert_failed_alone(result, "Signal Desktop's database could not be opened with its key")
    assert desktop.calls("sqlcipher")  # the folder was made and used
    assert list(scratch.iterdir()) == []


def test_a_keychain_that_gives_no_password_fails_that_source_before_any_copy(
    tmp_path: Path, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path, password=None)

    result = run_beside_a_working_source(tmp_path, desktop, scratch)

    assert_failed_alone(
        result, 'the Keychain gave no "Signal Safe Storage" password: allow the access when it asks'
    )
    assert desktop.calls("sqlcipher") == [] and list(scratch.iterdir()) == []
    [call] = desktop.calls("security")
    assert call["argv"] == ["find-generic-password", "-s", "Signal Safe Storage", "-w"]


def test_a_wrong_path_fails_that_source_before_the_keychain_is_asked(
    tmp_path: Path, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path)
    (desktop.home / "config.json").unlink()

    result = run_beside_a_working_source(tmp_path, desktop, scratch)

    assert_failed_alone(result, "Signal Desktop's `config.json` cannot be read: check `path`")
    assert desktop.calls("security") == []


@requires_sqlcipher
def test_the_key_is_never_in_an_argument_the_environment_or_the_output(
    tmp_path: Path, scratch: Path
) -> None:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("ella", e164=ELLA)
    for age in (0, 1, 2):
        desktop.message("ella", type="outgoing", age=age)
    desktop.message("ella", type="incoming", age=3)
    config = sidecar_config(tmp_path, db, {"kind": "signal_desktop", "path": str(desktop.home)})
    contacts = address_book(card("Ella Aaltonen", numbers=(ELLA,)))

    result = suggest(db, contacts, config, desktop, scratch)

    assert result.returncode == 0, result.stderr
    assert "Ella Aaltonen" in result.stdout
    calls = desktop.calls("sqlcipher") + desktop.calls("security")
    assert len(calls) >= 3
    secrets = (KEY, KEY.upper(), PASSWORD, ENCRYPTED_KEY)
    for call in calls:
        assert not any(secret in argument for secret in secrets for argument in call["argv"])
        assert call.get("key_in_environment", False) is False
    assert not any(secret in result.stdout + result.stderr for secret in secrets)
    assert not any(secret in desktop.log.read_text(encoding="utf-8") for secret in secrets)


@requires_sqlcipher
def test_no_message_text_is_in_the_events_the_output_or_the_temporary_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("ella", e164=ELLA)
    for age in (0, 1, 2):
        desktop.message("ella", type="outgoing", age=age)
    desktop.message("ella", type="incoming", age=3)
    config = sidecar_config(tmp_path, db, {"kind": "signal_desktop", "path": str(desktop.home)})
    contacts = address_book(card("Ella Aaltonen", numbers=(ELLA,)))

    events = read(desktop, monkeypatch)
    assert len(events.events) == 4 and SENTINEL not in repr(events)
    result = suggest(db, contacts, config, desktop, scratch)
    assert result.returncode == 0, result.stderr
    assert SENTINEL not in result.stdout + result.stderr
    assert not any(call["sentinel_in_folder"] for call in desktop.calls("sqlcipher"))

    # The same run over a database with no column a message's text or a name could be read from.
    desktop.without_content_columns()
    desktop.without_name_columns()
    without = read(desktop, monkeypatch)
    assert len(without.events) == 4 and without.names == {}
    assert (without.note or "").endswith(", names not available")
    assert suggest(db, contacts, config, desktop, scratch).returncode == 0


@requires_sqlcipher
def test_the_names_are_read_from_the_columns_of_the_conversations_of_the_window_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    desktop = SignalDesktop(tmp_path)
    desktop.conversation(
        "ella",
        e164=ELLA,
        service_id=SERVICE_ID,
        names={"name": "Ella Sample", "profileName": "Elli", "nicknameGivenName": "El"},
    )
    desktop.conversation("tom", e164=TOM, names={"name": "Tom Old"})
    desktop.conversation("group", type="group", names={"name": "The Group"})
    desktop.message("ella", type="outgoing", age=1)
    desktop.message("tom", type="outgoing", age=3000)  # before the window of the read
    desktop.message("group", type="outgoing", age=1)

    shown = read(desktop, monkeypatch, reveal=True)
    flagged = read(desktop, monkeypatch)

    expected = (
        Held(signal_desktop.NAME_KINDS["name"], "Ella Sample"),
        Held(signal_desktop.NAME_KINDS["profileName"], "Elli"),
    )
    assert shown.names == {ELLA: expected, SERVICE_ID: expected}
    assert flagged.names == {
        key: (
            Held(signal_desktop.NAME_KINDS["name"], None, unread=True),
            Held(signal_desktop.NAME_KINDS["profileName"], None, unread=True),
        )
        for key in (ELLA, SERVICE_ID)
    }
    assert SENTINEL not in repr(shown) + repr(flagged)  # the nickname and the rest of `json`
    assert "Ella" not in repr(flagged)


@requires_sqlcipher
@pytest.mark.parametrize("column", sorted(signal_desktop.NAME_KINDS))
def test_a_hostile_name_in_any_column_comes_back_whole_and_only_one_that_passes_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path, column: str
) -> None:
    desktop = SignalDesktop(tmp_path)
    for index, text in enumerate(CORPUS.values()):
        desktop.conversation(f"c{index}", e164=f"+4915550{index:03d}", names={column: text})
        desktop.message(f"c{index}", type="outgoing", age=1)

    read_names = read(desktop, monkeypatch, reveal=True).names

    kept = [name.text for held in read_names.values() for name in held if name.text]
    assert kept == [CORPUS["marker"]]
    assert len(read_names) == len(CORPUS)  # one name held for each, the rest with no text


def test_a_config_that_does_not_list_the_source_never_touches_signal_desktop(
    tmp_path: Path, scratch: Path
) -> None:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")
    desktop = SignalDesktop(tmp_path)
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    config = sidecar_config(tmp_path, db, {"kind": "imessage", "path": str(messages.path)})
    contacts = address_book(card("Ella Aaltonen", numbers=(ELLA,)))

    result = suggest(db, contacts, config, desktop, scratch)

    assert result.returncode == 0, result.stderr
    assert desktop.calls("security") == [] and desktop.calls("sqlcipher") == []


@requires_sqlcipher
def test_signal_days_add_to_the_ranking_and_the_summary_reports_the_counts_only(
    tmp_path: Path, scratch: Path
) -> None:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")
    desktop = SignalDesktop(tmp_path)
    desktop.conversation("ella", e164=ELLA)
    desktop.conversation("hidden", service_id="aci-hidden")
    desktop.conversation("tom", e164=TOM)
    for age in (0, 1, 2):
        desktop.message("ella", type="outgoing", age=age)
        desktop.message("tom", type="outgoing", age=age)
    desktop.message("ella", type="incoming", age=3)
    desktop.message("hidden", type="incoming", age=3)
    config = sidecar_config(tmp_path, db, {"kind": "signal_desktop", "path": str(desktop.home)})
    contacts = address_book(
        card("Ella Aaltonen", numbers=(ELLA,)),
        card("Tom Berg", numbers=(TOM,)),
    )

    result = suggest(db, contacts, config, desktop, scratch)

    assert result.returncode == 0, result.stderr
    rows = [line.split("\t") for line in result.stdout.splitlines() if line[:1].isdigit()]
    assert [row[1] for row in rows] == ["Ella Aaltonen"]  # Tom never wrote back
    assert "source 1 (signal_desktop): 8 events dated" in result.stdout
    assert "2 conversations with a number, 1 with the number hidden" in result.stdout
    assert "unmatched messenger IDs: 1" in result.stdout


def suggest(
    db: Path, contacts: FakeBook, config: Path, desktop: SignalDesktop, scratch: Path, *args: str
) -> Run:
    """`suggest` over the fake book with the bulk question answered yes, the tools in front of
    `PATH` and the temporary folder in `scratch`."""
    return suggest_cli(
        db,
        contacts,
        config,
        *args,
        stdin="y\n",
        **desktop.environment(TMPDIR=str(scratch)),
    )
