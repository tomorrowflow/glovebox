"""`glovebox label suggest` reading Office 365: the `o365` source (GLB-1.55).

The source talks to the Microsoft stand-in of `tests/o365.py` (the authority and Graph, which
records every request). The sidecar signs in with its own `glovebox o365-login` into its own file,
and a second sign-in plays the gate's account. These tests call the command in-process, as the
last test of `tests/test_suggest.py` does: they trust the stand-in's certificate through the
environment and replace the pause that honors `Retry-After`, so that none of them waits.
"""

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from glovebox.suggest import command
from glovebox.suggest import o365 as suggest_o365
from tests.conftest import operator
from tests.o365 import (
    CLIENT_ID,
    GRAPH_PATH,
    SENT_PATH,
    Microsoft,
    certificate,
    graph_message,
    microsoft_serving,
    trust_environment,
)
from tests.suggest_fixtures import (
    NOW_AT,
    Messages,
    address_book,
    at_age,
    card,
    converse,
    sidecar_config,
)
from tests.test_suggest_mail import ANNA, ELLA, TOM, gate_db

SELECT_SENT = "toRecipients,ccRecipients,sentDateTime"
SELECT_INBOX = "from,receivedDateTime"


@pytest.fixture(scope="session")
def trusted_certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return certificate(tmp_path_factory.mktemp("suggest-o365-certificate"))


@pytest.fixture
def microsoft(trusted_certificate: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Microsoft]:
    for name, value in trust_environment(trusted_certificate).items():
        monkeypatch.setenv(name, value)
    with microsoft_serving(trusted_certificate) as stand_in:
        # The config has no endpoint: the source reads Microsoft's Graph, and only a test moves it.
        monkeypatch.setattr(suggest_o365, "GRAPH_BASE", stand_in.graph)
        yield stand_in


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The seconds the source was told to wait, in place of waiting."""
    waited: list[float] = []
    monkeypatch.setattr(suggest_o365, "pause", waited.append)
    return waited


def graph_time(age: int) -> str:
    return at_age(age).strftime("%Y-%m-%dT%H:%M:%SZ")


def recipient(address: str) -> dict[str, Any]:
    return {"emailAddress": {"name": "RECIPIENT-NAME-5821", "address": address}}


def sent_message(
    message_id: str, age: int, to: list[str], cc: list[str] | None = None
) -> dict[str, Any]:
    """A Sent Items message as Graph returns it: whatever `$select` asked for, and a subject and
    a body the sidecar never asks for."""
    return {
        "id": message_id,
        "sentDateTime": graph_time(age),
        "toRecipients": [recipient(address) for address in to],
        "ccRecipients": [recipient(address) for address in cc or []],
        "subject": "SUBJECT-5821",
        "bodyPreview": "BODY-5821",
    }


def received_message(message_id: str, age: int, sender: str) -> dict[str, Any]:
    return graph_message(message_id, sender, graph_time(age))


def sign_in(stand_in: Microsoft, path: Path) -> Path:
    """`glovebox o365-login` against the stand-in, into `path`."""
    result = operator(
        path.parent / "login.db",
        *("o365-login", "--client-id", CLIENT_ID, "--authority", stand_in.authority),
        *("--credentials", str(path)),
    )
    assert result.returncode == 0, result.stderr
    stand_in.requests.clear()
    stand_in.token_forms.clear()
    return path


def o365_source(credentials: Path) -> dict[str, object]:
    return {"kind": "o365", "name": "work", "credentials": str(credentials)}


def suggest(db: Path, contacts: Path, config: Path) -> tuple[int, str]:
    out = io.StringIO()
    status = command.run(
        contacts,
        config,
        top=100,
        region=None,
        yes=True,
        now=NOW_AT,
        out=out,
        stdin=io.StringIO(),
    )
    return status, out.getvalue()


def plan_names(output: str) -> list[str]:
    return [line.split("\t")[1] for line in output.splitlines() if line[:1].isdigit()]


def graph_queries(stand_in: Microsoft) -> list[tuple[str, dict[str, list[str]]]]:
    return [
        (urlsplit(seen.path).path, parse_qs(urlsplit(seen.path).query))
        for seen in stand_in.graph_requests()
    ]


def test_sent_items_and_inbox_give_the_events_and_only_the_allowed_fields_are_asked_for(
    microsoft: Microsoft, tmp_path: Path
) -> None:
    db = gate_db(tmp_path)
    microsoft.sent_messages = [
        sent_message(f"S{age}", age, [ELLA, "stranger@example.test"]) for age in (0, 1, 2)
    ]
    microsoft.messages = [received_message("R1", 3, ELLA)]
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, o365_source(login))

    status, output = suggest(db, contacts, config)

    assert status == 0, output
    assert plan_names(output) == ["Ella Aaltonen"]
    assert "source 1 (o365 work): 4 events dated 2026-01-07 to 2026-01-10," in output
    assert graph_queries(microsoft) == [
        (
            SENT_PATH,
            {
                "$select": [SELECT_SENT],
                "$filter": ["sentDateTime ge 2023-01-11T12:00:00Z"],
                "$top": ["1000"],
            },
        ),
        (
            GRAPH_PATH,
            {
                "$select": [SELECT_INBOX],
                "$filter": ["receivedDateTime ge 2023-01-11T12:00:00Z"],
                "$top": ["1000"],
            },
        ),
    ]
    assert {seen.method for seen in microsoft.graph_requests()} == {"GET"}


def test_a_message_to_more_than_five_people_gives_no_event(
    microsoft: Microsoft, tmp_path: Path
) -> None:
    db = gate_db(tmp_path)
    crowd = [f"guest{number}@example.test" for number in range(4)]
    microsoft.sent_messages = [
        sent_message("S0", 0, [ELLA, *crowd[:2]], crowd[2:]),  # five people
        sent_message("S1", 1, [ELLA, *crowd[:2]], [*crowd[2:], ELLA]),  # five people
        sent_message("S2", 2, [ELLA, *crowd[:2]], [*crowd[2:], TOM]),  # six
        sent_message("S3", 3, [ELLA, *crowd], [TOM]),  # six
    ]
    microsoft.messages = [received_message("R1", 5, ELLA)]
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, o365_source(login))

    _, output = suggest(db, contacts, config)

    assert plan_names(output) == []  # two contact days: the two big mails are no contact
    assert "nothing to write" in output


def test_a_person_who_never_wrote_back_is_not_proposed(
    microsoft: Microsoft, tmp_path: Path
) -> None:
    db = gate_db(tmp_path)
    microsoft.sent_messages = [sent_message(f"S{age}", age, [ELLA, TOM]) for age in range(4)]
    microsoft.messages = [received_message("R1", 5, TOM)]
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(
        tmp_path, card("Ella Aaltonen", emails=(ELLA,)), card("Tom Berg", emails=(TOM,))
    )
    config = sidecar_config(tmp_path, db, o365_source(login))

    _, output = suggest(db, contacts, config)

    assert plan_names(output) == ["Tom Berg"]


def test_next_links_are_followed_to_the_last_page(microsoft: Microsoft, tmp_path: Path) -> None:
    db = gate_db(tmp_path)
    microsoft.page_size = 2
    microsoft.sent_messages = [sent_message(f"S{age}", age, [ELLA]) for age in range(5)]
    microsoft.messages = [received_message("R1", 7, ELLA)]
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, o365_source(login))

    _, output = suggest(db, contacts, config)

    assert [line.split("\t")[3] for line in output.splitlines() if line[:1].isdigit()] == [
        "5 contact days"
    ]
    paths = [path for path, _ in graph_queries(microsoft)]
    assert paths == [SENT_PATH, SENT_PATH, SENT_PATH, GRAPH_PATH]


def test_retry_after_is_honored_on_429_and_503(
    microsoft: Microsoft, tmp_path: Path, pauses: list[float]
) -> None:
    db = gate_db(tmp_path)
    microsoft.sent_messages = [sent_message(f"S{age}", age, [ELLA]) for age in range(3)]
    microsoft.messages = [received_message("R1", 5, ELLA)]
    microsoft.throttle = [(429, "7"), (503, "3")]
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, o365_source(login))

    _, output = suggest(db, contacts, config)

    assert pauses == [7.0, 3.0]
    assert plan_names(output) == ["Ella Aaltonen"]
    assert len(microsoft.graph_requests()) == 4  # two refused, then the Sent and the Inbox read


def test_the_gates_own_login_file_is_refused_and_never_touched(
    microsoft: Microsoft, tmp_path: Path
) -> None:
    db = gate_db(tmp_path)
    gate_login = sign_in(microsoft, tmp_path / "o365-mail.json")
    added = operator(
        db,
        *("account", "add", "work-mail", "--kind", "o365_mail", "--source", microsoft.graph),
        *("--credentials", str(gate_login)),
    )
    assert added.returncode == 0, added.stderr
    link = tmp_path / "link.json"
    link.symlink_to(gate_login)
    before = gate_login.read_bytes()
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(
        tmp_path,
        db,
        o365_source(gate_login),
        o365_source(link),
        {"kind": "imessage", "path": str(messages.path)},
    )

    status, output = suggest(db, contacts, config)

    assert status == 0, output
    assert plan_names(output) == ["Ella Aaltonen"]
    refused = "FAILED, that login file is the gate's: sign in again into a file of its own"
    assert f"source 1 (o365 work): {refused}" in output
    assert f"source 2 (o365 work): {refused}" in output
    assert microsoft.requests == []  # no token was asked for, nothing was read
    assert gate_login.read_bytes() == before
    assert "o365-mail.json" not in output and "link.json" not in output  # no `rm` line for them


def test_the_sidecar_signs_in_for_itself_and_the_gates_login_is_not_rewritten(
    microsoft: Microsoft, tmp_path: Path
) -> None:
    db = gate_db(tmp_path)
    gate_login = sign_in(microsoft, tmp_path / "o365-mail.json")
    added = operator(
        db,
        *("account", "add", "work-mail", "--kind", "o365_mail", "--source", microsoft.graph),
        *("--credentials", str(gate_login)),
    )
    assert added.returncode == 0, added.stderr
    own = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    gate_before, own_before = gate_login.read_bytes(), own.read_bytes()
    microsoft.sent_messages = [sent_message(f"S{age}", age, [ELLA]) for age in range(3)]
    microsoft.messages = [received_message("R1", 5, ELLA)]
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, o365_source(own))

    status, output = suggest(db, contacts, config)

    assert status == 0, output
    assert plan_names(output) == ["Ella Aaltonen"]
    assert gate_login.read_bytes() == gate_before
    assert own.read_bytes() != own_before  # Microsoft rotated its refresh token; it was kept
    assert oct(own.stat().st_mode & 0o777) == "0o600"
    # The stand-in's tokens last a minute, so each page asked for a new one, from the sidecar's
    # login and from the refresh token Microsoft had just issued for it, never the gate's.
    assert [form["refresh_token"] for form in microsoft.token_forms] == ["refresh-2", "refresh-3"]
    assert output.splitlines()[-1] == f"to delete the Office 365 login: rm {own}"


def test_a_login_that_could_write_is_refused_before_anything_is_read(
    microsoft: Microsoft, tmp_path: Path
) -> None:
    db = gate_db(tmp_path)
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ELLA, sent=[0, 1, 2], received=[3])
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    microsoft.scope = "Mail.ReadWrite User.Read openid profile offline_access"
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(
        tmp_path,
        db,
        o365_source(login),
        {"kind": "imessage", "path": str(messages.path)},
    )

    status, output = suggest(db, contacts, config)

    assert status == 0, output
    assert plan_names(output) == ["Ella Aaltonen"]
    assert "source 1 (o365 work): FAILED, Microsoft refused the login: sign in again" in output
    assert microsoft.graph_requests() == []


def test_a_graph_outage_fails_that_source_and_the_others_carry_on(
    microsoft: Microsoft, tmp_path: Path, pauses: list[float]
) -> None:
    db = gate_db(tmp_path)
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ANNA, sent=[0, 1, 2], received=[3])
    microsoft.graph_fault = "unavailable"
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Anna Meyer", emails=(ANNA,)))
    config = sidecar_config(
        tmp_path,
        db,
        o365_source(login),
        {"kind": "imessage", "path": str(messages.path)},
    )

    status, output = suggest(db, contacts, config)

    assert status == 0, output
    assert plan_names(output) == ["Anna Meyer"]
    assert "source 1 (o365 work): FAILED, Microsoft Graph could not be read" in output
    assert "source 2 (imessage): 4 events" in output
    assert pauses == [suggest_o365.DEFAULT_PAUSE_SECONDS] * suggest_o365.MAX_RETRIES


@pytest.mark.parametrize("retry_after", ["301", "1234567890", "99999999999999999999"])
def test_a_retry_after_beyond_the_wait_budget_fails_that_source_at_once_and_never_retries_early(
    microsoft: Microsoft, tmp_path: Path, pauses: list[float], retry_after: str
) -> None:
    db = gate_db(tmp_path)
    messages = Messages(tmp_path / "chat.db")
    converse(messages, ANNA, sent=[0, 1, 2], received=[3])
    microsoft.throttle = [(429, retry_after)]  # 301 is one second more than the sidecar waits
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Anna Meyer", emails=(ANNA,)))
    config = sidecar_config(
        tmp_path,
        db,
        o365_source(login),
        {"kind": "imessage", "path": str(messages.path)},
    )

    status, output = suggest(db, contacts, config)

    assert status == 0, output
    assert plan_names(output) == ["Anna Meyer"]
    assert (
        "source 1 (o365 work): FAILED, Microsoft Graph asked for a longer wait than the sidecar "
        "waits for" in output
    )
    assert pauses == []
    assert len(microsoft.graph_requests()) == 1  # not asked again


def test_a_retry_after_at_the_budget_is_waited_out_in_full(
    microsoft: Microsoft, tmp_path: Path, pauses: list[float]
) -> None:
    db = gate_db(tmp_path)
    microsoft.sent_messages = [sent_message(f"S{age}", age, [ELLA]) for age in range(3)]
    microsoft.messages = [received_message("R1", 5, ELLA)]
    microsoft.throttle = [(503, "300")]
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, o365_source(login))

    _, output = suggest(db, contacts, config)

    assert pauses == [300.0]
    assert plan_names(output) == ["Ella Aaltonen"]


def test_a_retry_after_that_is_not_a_number_of_seconds_is_treated_as_missing(
    microsoft: Microsoft, tmp_path: Path, pauses: list[float]
) -> None:
    db = gate_db(tmp_path)
    microsoft.sent_messages = [sent_message(f"S{age}", age, [ELLA]) for age in range(3)]
    microsoft.messages = [received_message("R1", 5, ELLA)]
    microsoft.throttle = [(429, "Wed, 21 Oct 2026 07:28:00 GMT"), (429, "nan"), (503, "-5")]
    login = sign_in(microsoft, tmp_path / "o365-sidecar.json")
    contacts = address_book(tmp_path, card("Ella Aaltonen", emails=(ELLA,)))
    config = sidecar_config(tmp_path, db, o365_source(login))

    _, output = suggest(db, contacts, config)

    assert pauses == [suggest_o365.DEFAULT_PAUSE_SECONDS] * 3
    assert plan_names(output) == ["Ella Aaltonen"]
