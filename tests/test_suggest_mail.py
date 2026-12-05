"""`glovebox label suggest` reading mail: the `imap` and `o365` sources (GLB-1.55).

The `imap` source runs against the fake server of `tests/suggest_imap.py`, which records every
command it is sent; the command line is driven as the operator drives it. All names and
addresses are fictional, and the clock is the pinned `tests.conftest.NOW`.
"""

import subprocess
from pathlib import Path

from tests.conftest import operator
from tests.suggest_fixtures import (
    Messages,
    address_book,
    at_age,
    card,
    converse,
    sidecar_config,
)
from tests.suggest_imap import PASSWORD, USER, FakeImap, Folder, imap_serving, message

ELLA = "ella@example.test"
TOM = "tom@example.test"
ANNA = "anna@example.test"
SENT = "\\Sent"


def suggest(
    db: Path, contacts: Path, config: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    return operator(db, "label", "suggest", str(contacts), "--config", str(config), *args)


def plan_rows(result: subprocess.CompletedProcess[str]) -> list[list[str]]:
    return [line.split("\t") for line in result.stdout.splitlines() if line[:1].isdigit()]


def gate_db(tmp_path: Path) -> Path:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")  # makes the gate's database
    return db


def imap_login(tmp_path: Path, name: str = "imap.credentials") -> Path:
    """A credentials file in the gate's IMAP format: the user name, then the password."""
    path = tmp_path / name
    path.write_text(f"{USER}\n{PASSWORD}\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def imap_source(fake: FakeImap, credentials: Path, **extra: str) -> dict[str, object]:
    return {
        "kind": "imap",
        "name": "mailbox.org",
        "source": fake.url,
        "credentials": str(credentials),
        **extra,
    }


def test_sent_is_found_by_special_use_and_the_replies_come_from_the_inbox(tmp_path: Path) -> None:
    db = gate_db(tmp_path)
    sent = Folder(
        "Sent Messages",
        [message(uid, at_age(age), to=[ELLA]) for uid, age in enumerate((0, 1, 2), start=1)],
        special_use=SENT,
    )
    inbox = Folder("INBOX", [message(1, at_age(3), sender=f"Ella Aaltonen <{ELLA}>")])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([Folder("Drafts", special_use="\\Drafts"), sent, inbox]) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert result.returncode == 0, result.stderr
    assert [(row[1], row[3], row[4]) for row in plan_rows(result)] == [
        ("Ella Aaltonen", "3 contact days", "imap")
    ]
    assert fake.commands == [
        *("LOGIN", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH"),
        *("EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"),
    ]
    assert fake.examined == ["Sent Messages", "INBOX"]


def test_a_configured_sent_folder_replaces_the_special_use_lookup(tmp_path: Path) -> None:
    db = gate_db(tmp_path)
    marked = Folder("Sent Messages", [message(1, at_age(0), to=[TOM])], special_use=SENT)
    named = Folder(
        "Archive/Mine",
        [message(uid, at_age(age), to=[ELLA]) for uid, age in enumerate((0, 1, 2), start=1)],
    )
    inbox = Folder("INBOX", [message(1, at_age(3), sender=ELLA)])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([marked, named, inbox]) as fake:
        source = imap_source(fake, imap_login(tmp_path), sent_folder="Archive/Mine")
        config = sidecar_config(tmp_path, db, source)

        result = suggest(db, contacts, config, "--yes")

    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    assert fake.examined == ["Archive/Mine", "INBOX"]
    assert fake.listed == []


def test_a_server_with_no_sent_folder_fails_alone_and_the_plan_names_it(tmp_path: Path) -> None:
    db = gate_db(tmp_path)
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([Folder("INBOX"), Folder("Archive")]) as fake:
        config = sidecar_config(
            tmp_path,
            db,
            {"kind": "imessage", "path": str(messages.path)},
            imap_source(fake, imap_login(tmp_path)),
        )

        result = suggest(db, contacts, config, "--yes")

    assert result.returncode == 0, result.stderr
    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    lines = result.stdout.splitlines()
    assert any(
        line.startswith("source 2 (imap mailbox.org): FAILED, the server names no Sent folder")
        for line in lines
    )
    assert any(line.startswith("source 1 (imessage): 4 events") for line in lines)
    assert fake.commands[-1] == "LOGOUT"


def test_a_source_entry_that_cannot_be_used_stops_the_run_before_anything_is_read(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    login = str(imap_login(tmp_path))
    good = {"kind": "imap", "source": "imaps://imap.example.test", "credentials": login}
    bad_entries = [
        {"kind": "imessage"},
        {**good, "source": ""},
        {"kind": "imap", "source": good["source"]},
        {**good, "source": "imap://imap.example.test"},  # the login would cross a network
        {**good, "source": "imaps://imap.example.test/INBOX"},
        {**good, "sent_folder": 7},
        {**good, "name": 7},
    ]

    for entry in bad_entries:
        config = sidecar_config(tmp_path, db, entry)
        result = suggest(db, contacts, config, "--yes")
        assert (result.returncode, result.stdout) == (1, ""), entry


def test_a_message_to_more_than_five_people_gives_no_event(tmp_path: Path) -> None:
    db = gate_db(tmp_path)
    crowd = [f"guest{number}@example.test" for number in range(4)]
    sent = Folder(
        "Sent",
        [
            message(1, at_age(0), to=[ELLA, *crowd[:2]], cc=[*crowd[2:], ELLA]),  # five people
            message(2, at_age(1), to=[ELLA, *crowd[:2]], cc=crowd[2:]),  # five people
            message(3, at_age(2), to=[ELLA, *crowd[:2]], cc=[*crowd[2:], TOM]),  # six
            message(4, at_age(3), to=[ELLA, *crowd], cc=[TOM]),  # six
        ],
        special_use=SENT,
    )
    inbox = Folder("INBOX", [message(1, at_age(5), sender=ELLA)])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([sent, inbox]) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert plan_rows(result) == []  # two contact days: the two big mails are no contact
    assert "nothing to write" in result.stdout


def test_a_person_who_never_wrote_back_is_not_proposed_however_often_they_were_written_to(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    sent = Folder(
        "Sent",
        [message(uid, at_age(uid), to=[ELLA, TOM]) for uid in range(1, 5)],
        special_use=SENT,
    )
    inbox = Folder("INBOX", [message(1, at_age(5), sender=f"Tom Berg <{TOM}>")])
    contacts = address_book(
        tmp_path, card("Ella Aaltonen", emails=(ELLA,)), card("Tom Berg", emails=(TOM,))
    )
    with imap_serving([sent, inbox]) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert [row[1] for row in plan_rows(result)] == ["Tom Berg"]
