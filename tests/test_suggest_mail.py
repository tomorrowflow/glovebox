"""`glovebox label suggest` reading mail: the `imap` and `o365` sources (GLB-1.55).

The `imap` source runs against the fake server of `tests/suggest_imap.py`, which records every
command it is sent; the command line is driven as the operator drives it. All names and
addresses are fictional, and the clock is the pinned `tests.conftest.NOW`.
"""

import subprocess
from pathlib import Path

from tests.conftest import operator
from tests.suggest_fixtures import (
    address_book,
    at_age,
    card,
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
