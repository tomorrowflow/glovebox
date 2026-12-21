"""`glovebox label suggest` reading mail: the `imap` source (GLB-1.55; `o365` is in
`tests/test_suggest_o365.py`).

The `imap` source runs against the fake server of `tests/suggest_imap.py`, which records every
command it is sent; the command line is driven as the operator drives it. All names and
addresses are fictional, and the clock is the pinned `tests.conftest.NOW`.
"""

import subprocess
from pathlib import Path

from tests.conftest import operator
from tests.imap_standin import self_signed_certificate
from tests.suggest_fixtures import (
    Messages,
    address_book,
    at_age,
    card,
    converse,
    sidecar_config,
)
from tests.suggest_imap import (
    BODY_SENTINEL,
    PASSWORD,
    USER,
    FakeImap,
    Folder,
    Message,
    imap_serving,
    message,
)

ELLA = "ella@example.test"
TOM = "tom@example.test"
ANNA = "anna@example.test"
SENT = "\\Sent"


def suggest(
    db: Path, contacts: Path, config: Path, *args: str, **env: str
) -> subprocess.CompletedProcess[str]:
    return operator(db, "label", "suggest", str(contacts), "--config", str(config), *args, **env)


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
        *("LOGIN", "CAPABILITY", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH"),
        *("EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"),
    ]
    assert fake.examined == ["Sent Messages", "INBOX"]


def sent_folder_found(tmp_path: Path, fake: FakeImap, *, expected: str) -> None:
    """Runs the sidecar against `fake`, whose Sent folder holds the mail of Ella's replies, and
    checks that the folder it read is `expected`."""
    db = gate_db(tmp_path)
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

    result = suggest(db, contacts, config, "--yes")

    assert result.returncode == 0, result.stderr
    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    assert fake.examined == [expected, "INBOX"]


def sent_mail() -> list[Message]:
    return [message(uid, at_age(age), to=[ELLA]) for uid, age in enumerate((0, 1, 2), start=1)]


def test_mailbox_org_names_sent_with_an_unmarked_flag_and_an_unquoted_name(tmp_path: Path) -> None:
    # `LIST (SPECIAL-USE) "" "*"` on imap.mailbox.org answers `(\UnMarked \Sent) "/" Sent`.
    def special(name: str, use: str, messages: list[Message] | None = None) -> Folder:
        return Folder(
            name, messages or [], special_use=use, flags=f"\\UnMarked {use}", quoted=False
        )

    folders = [
        special("Junk", "\\Junk"),
        special("Sent", SENT, sent_mail()),
        special("Trash", "\\Trash"),
        special("Drafts", "\\Drafts"),
        Folder("INBOX", [message(1, at_age(3), sender=ELLA)]),
    ]
    with imap_serving(folders) as fake:
        fake.capabilities = "IMAP4rev1 SPECIAL-USE LIST-EXTENDED"

        sent_folder_found(tmp_path, fake, expected="Sent")

    assert fake.listed == ['(SPECIAL-USE) "" "*"']


def test_icloud_refuses_the_special_use_list_and_a_plain_list_names_sent(tmp_path: Path) -> None:
    # iCloud answers `LIST (SPECIAL-USE) "" "*"` with `BAD Parse Error` and a plain list with
    # `(\Sent) "/" "Sent Messages"`.
    folders = [
        Folder("INBOX", [message(1, at_age(3), sender=ELLA)], flags="\\HasNoChildren"),
        Folder("Sent Messages", sent_mail(), flags="\\Sent"),
        Folder("Trash", flags="\\Trash"),
    ]
    with imap_serving(folders) as fake:
        fake.refuse_selection = True

        sent_folder_found(tmp_path, fake, expected="Sent Messages")

    assert fake.listed == ['(SPECIAL-USE) "" "*"', '"" "*"']


def test_a_server_without_special_use_is_not_asked_for_it(tmp_path: Path) -> None:
    folders = [
        Folder("INBOX", [message(1, at_age(3), sender=ELLA)], flags="\\HasNoChildren"),
        Folder("Sent Messages", sent_mail(), flags="\\Sent"),
    ]
    with imap_serving(folders) as fake:
        fake.capabilities = "IMAP4rev1 UIDPLUS IDLE"
        fake.refuse_selection = True

        sent_folder_found(tmp_path, fake, expected="Sent Messages")

    assert fake.listed == ['"" "*"']
    assert fake.commands[:3] == ["LOGIN", "CAPABILITY", "LIST"]


def test_a_server_that_refuses_capability_is_read_as_one_without_special_use(
    tmp_path: Path,
) -> None:
    folders = [
        Folder("INBOX", [message(1, at_age(3), sender=ELLA)], flags="\\HasNoChildren"),
        Folder("Sent Messages", sent_mail(), flags="\\Sent"),
    ]
    with imap_serving(folders) as fake:
        fake.capabilities = None

        sent_folder_found(tmp_path, fake, expected="Sent Messages")

    assert fake.listed == ['"" "*"']


def test_a_plain_list_that_flags_no_sent_folder_fails_the_source(tmp_path: Path) -> None:
    db = gate_db(tmp_path)
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([Folder("INBOX"), Folder("Sent Items", flags="\\HasNoChildren")]) as fake:
        fake.capabilities = "IMAP4rev1"
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert "the server names no Sent folder: set `sent_folder` in the config" in result.stdout
    assert fake.examined == []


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
    good: dict[str, object] = {
        "kind": "imap",
        "source": "imaps://imap.example.test",
        "credentials": login,
    }
    bad_entries: list[dict[str, object]] = [
        {"kind": "imessage"},
        {**good, "source": ""},
        {"kind": "imap", "source": good["source"]},
        {**good, "source": "imap://imap.example.test"},  # the login would cross a network
        {**good, "source": "imaps://imap.example.test/INBOX"},
        {**good, "sent_folder": 7},
        {**good, "name": 7},
        # An o365 source reads Microsoft Graph and nothing else: no entry names another host.
        {"kind": "o365", "credentials": login, "source": "https://graph.example.test/v1.0"},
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


def test_only_header_fields_and_dates_are_fetched_and_no_body_is_ever_taken_in(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    sent = Folder("Sent", [message(1, at_age(0), to=[ELLA])], special_use=SENT)
    inbox = Folder("INBOX", [message(1, at_age(3), sender=ELLA)])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([sent, inbox]) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    allowed = {"LOGIN", "CAPABILITY", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"}
    assert set(fake.commands) <= allowed
    assert fake.listed == ['(SPECIAL-USE) "" "*"']
    assert sorted(set(fake.fetch_items)) == [
        "BODY.PEEK[HEADER.FIELDS (From)]",
        "BODY.PEEK[HEADER.FIELDS (To Cc)]",
        "INTERNALDATE",
    ]
    assert BODY_SENTINEL not in result.stdout + result.stderr


def test_the_server_is_read_in_batches_of_a_thousand_and_progress_is_shown_per_folder(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    strangers = [
        message(uid, at_age(10), to=[f"stranger{uid}@example.test"]) for uid in range(1, 2301)
    ]
    mine = [message(2300 + age, at_age(age), to=[ELLA]) for age in (1, 2, 3)]
    sent = Folder("Sent", [*strangers, *mine], special_use=SENT)
    inbox = Folder("INBOX", [message(1, at_age(5), sender=ELLA)])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([sent, inbox]) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    assert fake.fetches == [("Sent", 1000), ("Sent", 1000), ("Sent", 303), ("INBOX", 1)]
    assert [line for line in result.stderr.splitlines() if "Sent folder" in line] == [
        "imap mailbox.org, Sent folder: 1000 of 2303 messages",
        "imap mailbox.org, Sent folder: 2000 of 2303 messages",
        "imap mailbox.org, Sent folder: 2303 of 2303 messages",
    ]
    assert "imap mailbox.org, INBOX: 1 of 1 messages" in result.stderr.splitlines()


def test_the_events_of_every_address_are_kept_and_dated_by_the_server(tmp_path: Path) -> None:
    # An address on no card is kept too (GLB-2.11: `tests/test_suggest_mail_senders.py`).
    db = gate_db(tmp_path)
    sent = Folder(
        "Sent",
        [
            message(1, at_age(0), to=[ELLA, "stranger@example.test"]),
            message(2, at_age(1), to=["other@example.test"]),
            message(3, at_age(2), to=[f"Ella Aaltonen <{ELLA.upper()}>"]),
        ],
        special_use=SENT,
    )
    inbox = Folder(
        "INBOX",
        [
            message(1, at_age(3), sender=ELLA),
            message(2, at_age(4), sender="newsletter@example.test"),
        ],
    )
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([sent, inbox]) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert any(
        line.startswith("source 1 (imap mailbox.org): 6 events dated 2026-01-06 to 2026-01-10,")
        for line in result.stdout.splitlines()
    )


def test_a_server_that_answers_the_date_after_the_header_block_is_read_all_the_same(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    sent = Folder(
        "Sent",
        [message(uid, at_age(uid), to=[ELLA]) for uid in range(1, 4)],
        special_use=SENT,
    )
    inbox = Folder("INBOX", [message(1, at_age(5), sender=ELLA), message(2, at_age(6), sender=TOM)])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([sent, inbox]) as fake:
        fake.date_last = True
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    assert "5 events dated 2026-01-04 to 2026-01-09," in result.stdout


def test_an_imaps_source_is_read_over_tls_with_the_same_commands(tmp_path: Path) -> None:
    db = gate_db(tmp_path)
    sent = Folder(
        "Sent",
        [message(uid, at_age(uid), to=[ELLA]) for uid in range(1, 4)],
        special_use=SENT,
    )
    inbox = Folder("INBOX", [message(1, at_age(5), sender=ELLA)])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    certificate, key = self_signed_certificate(tmp_path)
    with imap_serving([sent, inbox], (certificate, key)) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes", SSL_CERT_FILE=str(certificate))

    assert fake.url.startswith("imaps://")
    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    assert fake.commands == [
        *("LOGIN", "CAPABILITY", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH"),
        *("EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"),
    ]


def test_a_signal_desktop_source_that_cannot_be_read_fails_alone_like_any_other(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(
        tmp_path,
        db,
        {"kind": "signal_desktop", "path": str(tmp_path / "no-signal-here")},
        {"kind": "imessage", "path": str(messages.path)},
    )

    result = suggest(db, contacts, config, "--yes")

    assert result.returncode == 0, result.stderr
    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    failed = [line for line in result.stdout.splitlines() if line.startswith("source 1 ")]
    assert len(failed) == 1 and failed[0].startswith("source 1 (signal_desktop): FAILED, ")


def test_with_every_source_failing_nothing_is_written_and_the_run_says_so(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    with imap_serving([Folder("INBOX")]) as fake:
        config = sidecar_config(tmp_path, db, imap_source(fake, imap_login(tmp_path)))

        result = suggest(db, contacts, config, "--yes")

    assert result.returncode == 1
    assert "source 1 (imap mailbox.org): FAILED, " in result.stdout
    assert "no source could be read: nothing written" in result.stdout
    assert (
        result.stdout.splitlines()[-1] == f"to delete the address book you exported: rm {contacts}"
    )
    assert operator(db, "label", "list").stdout == ""


def test_a_refused_login_fails_that_source_only_and_the_password_is_never_shown(
    tmp_path: Path,
) -> None:
    db = gate_db(tmp_path)
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    wrong = tmp_path / "wrong.credentials"
    wrong.write_text(f"{USER}\nnot-the-password-4711\n", encoding="utf-8")
    wrong.chmod(0o600)
    with imap_serving([Folder("Sent", special_use=SENT), Folder("INBOX")]) as fake:
        config = sidecar_config(
            tmp_path,
            db,
            imap_source(fake, wrong),
            {"kind": "imessage", "path": str(messages.path)},
        )

        result = suggest(db, contacts, config, "--yes")

    assert result.returncode == 0, result.stderr
    assert [row[1] for row in plan_rows(result)] == ["Ella Aaltonen"]
    failed = [line for line in result.stdout.splitlines() if line.startswith("source 1 ")]
    assert failed == ["source 1 (imap mailbox.org): FAILED, the server refused the login"]
    assert fake.commands == ["LOGIN", "LOGOUT"]
    assert "not-the-password-4711" not in result.stdout + result.stderr
    assert PASSWORD not in result.stdout + result.stderr
