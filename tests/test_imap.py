"""Acceptance tests of the generic `imap` source and of reading iCloud mail (GLB-1.39).

The `imap` kind is the reader of `mailbox_org_mail` under another name, so the reading tests
run for both kinds, through MCP tool calls against the IMAP stand-in of `tests/imap_standin.py`.
The stand-in can announce a literal smaller than what it sends, which is what iCloud does for
a message it has added an `Original-recipient` header to. What iCloud itself does is checked
by the operator (docs/imap.md).
"""

import imaplib
import json
import socket
import subprocess
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from glovebox import imapmail
from glovebox.credentials import Secret
from tests.client import ACCOUNTS_TOOL, COUNT_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate, operator
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.imap_standin import (
    BODY_ITEM,
    PASSWORD,
    PEEKING_ITEM,
    READ_COMMANDS,
    USER,
    ImapStandIn,
    Mail,
    fetch_items,
    hostile_inbox,
    imap_serving,
    mail,
)
from tests.test_failures import account_of
from tests.test_queries import call

ACCOUNT = "mail"
KINDS = ["imap", "mailbox_org_mail"]
LOGIN = f"{USER}\n{PASSWORD}\n"
ICLOUD_HEADER = b"Original-recipient: rfc822;operator@icloud.test\r\n"


def add_account(
    tmp_path: Path, kind: str, url: str, login: str = LOGIN
) -> subprocess.CompletedProcess[str]:
    credentials = tmp_path / "imap-login"
    credentials.write_text(login)
    credentials.chmod(0o600)
    return operator(
        tmp_path / "glovebox.db",
        *("account", "add", ACCOUNT, "--kind", kind, "--source", url),
        *("--credentials", str(credentials)),
    )


def serving_gate(
    start_gate: GateStarter, tmp_path: Path, kind: str, standin: ImapStandIn
) -> AbstractContextManager[RunningGate]:
    added = add_account(tmp_path, kind, standin.url)
    assert added.returncode == 0, added.stderr
    return start_gate(accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: kind})


def icloud_inbox() -> list[Mail]:
    """Three messages, the middle one with the header iCloud adds and does not size."""
    mails = [
        mail(1, "Ann <ann@example.test>", "2026-01-05T18:00:00Z", subject="One", body="First."),
        mail(2, "Bob <bob@example.test>", "2026-01-05T18:05:00Z", subject="Two", body="Second."),
        mail(3, "Cy <cy@example.test>", "2026-01-05T18:10:00Z", subject="Three", body="Third."),
    ]
    mails[1].added_header = ICLOUD_HEADER
    return mails


def long_text_mail(uid: int, tail: str) -> Mail:
    """A message of about 200 KiB whose last line is `tail`."""
    filler = ("A line of filler text, long enough to fill the message.\n" * 4000)[:200_000]
    return mail(uid, "long@example.test", "2026-01-05T18:00:00Z", body=f"{filler}\n{tail}")


def read_standin(standin: ImapStandIn) -> imapmail.InboxRead:
    """One read of the stand-in's window, straight through the adapter."""
    location = imapmail.location_of(standin.url)
    login = imapmail.Login(USER, Secret(PASSWORD))
    return imapmail.read_inbox(location, login, datetime(2025, 12, 11, tzinfo=UTC))


def assert_read_only(standin: ImapStandIn, before: dict[int, set[str]]) -> None:
    assert set(standin.commands) <= READ_COMMANDS, standin.commands
    assert standin.fetches
    for line in standin.fetches:
        assert all(PEEKING_ITEM.fullmatch(item) for item in fetch_items(line)), line
    assert standin.flags() == before


@pytest.mark.anyio
@pytest.mark.parametrize("kind", KINDS)
async def test_mail_whose_literal_is_mis_sized_is_read_and_nothing_is_marked_read(
    start_gate: GateStarter, tmp_path: Path, kind: str
) -> None:
    with imap_serving(icloud_inbox()) as standin:
        before = standin.flags()
        with serving_gate(start_gate, tmp_path, kind, standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
                unread = await call(client, COUNT_TOOL, read_status="unread")

    assert [item["received"] for item in listing["items"]] == [
        "2026-01-05T18:00Z",
        "2026-01-05T18:05Z",
        "2026-01-05T18:10Z",
    ]
    assert {item["read_status"] for item in listing["items"]} == {"unread"}
    assert unread["count"] == "3"
    entry = account_of(listing)
    assert (entry["status"], entry["skipped_items"]) == ("current", "0")
    assert_read_only(standin, before)


@pytest.mark.anyio
@pytest.mark.parametrize("kind", KINDS)
async def test_a_message_the_server_cannot_size_is_one_skip_and_not_a_failed_read(
    start_gate: GateStarter, tmp_path: Path, kind: str
) -> None:
    mails = icloud_inbox()
    mails[1].unsizable = True
    with imap_serving(mails) as standin:
        before = standin.flags()
        with serving_gate(start_gate, tmp_path, kind, standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
                mails[1].unsizable = False
                fixed = await call(client, LIST_TOOL)

    assert [item["received"] for item in listing["items"]] == [
        "2026-01-05T18:00Z",
        "2026-01-05T18:10Z",
    ]
    entry = account_of(listing)
    assert (entry["status"], entry["skipped_items"]) == ("incomplete", "1")
    assert len(fixed["items"]) == 3
    assert (account_of(fixed)["status"], account_of(fixed)["skipped_items"]) == ("current", "0")
    assert_read_only(standin, before)


@pytest.mark.anyio
@pytest.mark.parametrize("kind", KINDS)
async def test_a_mailbox_whose_only_message_cannot_be_sized_is_one_skip_and_not_an_outage(
    start_gate: GateStarter, tmp_path: Path, kind: str
) -> None:
    only = icloud_inbox()[1]
    only.unsizable = True
    with imap_serving([only]) as standin:
        before = standin.flags()
        with serving_gate(start_gate, tmp_path, kind, standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)

    assert listing["items"] == []
    entry = account_of(listing)
    assert (entry["status"], entry["skipped_items"]) == ("incomplete", "1")
    assert listing["error"] != "source_unavailable"
    assert_read_only(standin, before)


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["garbage", "fetch_drop", "text_drop"])
async def test_a_server_that_breaks_every_fetch_is_an_outage_and_not_skipped_mail(
    start_gate: GateStarter, tmp_path: Path, fault: str
) -> None:
    with imap_serving(icloud_inbox()) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                standin.fault = fault
                down = await call(client, LIST_TOOL)

    assert down["error"] == "source_unavailable"
    assert account_of(down)["status"] == "stale"


def test_a_connection_that_dies_while_the_text_is_fetched_is_an_outage() -> None:
    """The metadata is answered first, so this is the body stage failing, not the first fetch."""
    with imap_serving(icloud_inbox()) as standin:
        standin.fault = "text_drop"
        with pytest.raises(imapmail.MailboxError):
            read_standin(standin)

    metadata = " ".join(imapmail.META_ITEMS)
    assert standin.fetches[0] == metadata
    assert any(BODY_ITEM.match(item) for item in fetch_items(standin.fetches[1]))
    assert not any(BODY_ITEM.match(item) for item in fetch_items(metadata))
    assert standin.connections == 1  # no new connection: the drop was not taken for a skip


@pytest.mark.parametrize("claimed", [100, 1_000_000_000])
def test_the_text_read_of_a_message_is_cut_at_the_cap_whatever_its_size_metadata_says(
    claimed: int,
) -> None:
    big = long_text_mail(1, "TAIL-MARKER")
    big.claimed_size = claimed
    small = mail(2, "small@example.test", "2026-01-05T18:01:00Z", body="Short.")
    small.claimed_size = claimed
    with imap_serving([big, small]) as standin:
        found = read_standin(standin)

    texts = {message.key.split(":")[1]: message.text for message in found.messages}
    assert found.skipped == 0
    assert "TAIL-MARKER" not in texts["1"] and len(texts["1"]) <= imapmail.MAX_MESSAGE_BYTES
    assert "Short." in texts["2"]


def test_no_literal_larger_than_the_cap_is_taken_in_whatever_the_size_metadata_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bound is on what the connection receives, not on what is kept afterwards."""
    asked: list[int] = []
    read = imaplib.IMAP4.read
    received = [0]
    recv = socket.socket.recv

    def recording_read(self: imaplib.IMAP4, size: int) -> bytes:
        asked.append(size)  # what the library goes on to take in from the socket
        return read(self, size)

    def counting_recv(self: socket.socket, *args: Any) -> bytes:
        data: bytes = recv(self, *args)
        received[0] += len(data)  # every byte that arrives, the stand-in's side included
        return data

    monkeypatch.setattr(imaplib.IMAP4, "read", recording_read)
    monkeypatch.setattr(socket.socket, "recv", counting_recv)
    big = long_text_mail(1, "TAIL-MARKER")
    big.claimed_size = 100
    small = mail(2, "small@example.test", "2026-01-05T18:01:00Z", body="Short.")
    with imap_serving([big, small]) as standin:
        found = read_standin(standin)

    assert len(big.raw) > 3 * imapmail.MAX_MESSAGE_BYTES  # the test would see it if it came in
    assert max(asked) <= imapmail.MAX_MESSAGE_BYTES
    # The whole read, the retry of the message as a range included, takes in less than the
    # message itself: the oversize literal is not received, only dropped.
    assert received[0] < len(big.raw)
    assert standin.connections == 3  # the batch is dropped, then the message alone is
    assert found.skipped == 0
    texts = {message.key.split(":")[1]: message.text for message in found.messages}
    assert texts["1"].startswith("\n\nA line of filler text") and "TAIL-MARKER" not in texts["1"]
    assert "Short." in texts["2"]
    assert imapmail.CAPPED_BODY[0] in standin.fetches  # the message that does not fit: a range


def test_a_message_longer_than_its_size_says_does_not_cost_the_messages_around_it() -> None:
    liar = long_text_mail(2, "TAIL-MARKER")
    liar.claimed_size = 100
    around = icloud_inbox()
    with imap_serving([around[0], liar, around[2]]) as standin:
        found = read_standin(standin)

    texts = {message.key.split(":")[1]: message.text for message in found.messages}
    assert sorted(texts) == ["1", "2", "3"]
    assert found.skipped == 0
    assert "TAIL-MARKER" not in texts["2"] and "First." in texts["1"] and "Third." in texts["3"]
    # The batch fails on the liar (a new connection), then each message is fetched alone and
    # the liar again fails whole (another one), so the messages around it are read whole.
    assert standin.connections == 3


def test_a_message_that_overstates_its_size_and_is_mis_sized_by_the_server_is_one_skip() -> None:
    """With size metadata that is wrong, the text is asked for as a range reaching past the
    end of the message: the form the server mis-sizes. The one message is lost, not the read."""
    liar = icloud_inbox()[1]
    liar.claimed_size = 1_000_000
    with imap_serving([icloud_inbox()[0], liar, icloud_inbox()[2]]) as standin:
        found = read_standin(standin)

    assert sorted(message.key.split(":")[1] for message in found.messages) == ["1", "3"]
    assert found.skipped == 1
    assert any(item == imapmail.CAPPED_BODY[0] for item in standin.fetches)


@pytest.mark.anyio
async def test_several_messages_the_server_cannot_size_are_each_one_skip_among_good_ones(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    mails = [
        mail(uid, f"s{uid}@example.test", f"2026-01-05T18:{uid:02d}:00Z", body=f"Text {uid}.")
        for uid in range(1, 8)
    ]
    for index in (0, 3, 4):
        mails[index].added_header = ICLOUD_HEADER
        mails[index].unsizable = True
    with imap_serving(mails) as standin:
        before = standin.flags()
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")

    assert [item["received"] for item in listing["items"]] == [
        "2026-01-05T18:02Z",
        "2026-01-05T18:03Z",
        "2026-01-05T18:06Z",
        "2026-01-05T18:07Z",
    ]
    entry = account_of(listing)
    assert (entry["status"], entry["skipped_items"]) == ("incomplete", "3")
    assert_read_only(standin, before)


@pytest.mark.anyio
async def test_no_corpus_string_reaches_any_channel_from_a_hostile_imap_mailbox(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    mails = hostile_inbox()
    mails[0].added_header = ICLOUD_HEADER  # one of them is also one the server mis-sizes
    mails[0].unsizable = True
    with imap_serving(mails) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
                channels["accounts"] = json.dumps(await call(client, ACCOUNTS_TOOL))
            channels["log"] = gate.log.read_text(errors="replace")

    assert len(listing["items"]) == 2 * len(CORPUS) - 1
    assert (account_of(listing)["status"], account_of(listing)["skipped_items"]) == (
        "incomplete",
        "1",
    )
    assert_no_corpus(channels)


@pytest.mark.anyio
async def test_the_imap_account_is_served_as_its_own_kind_with_the_gateway_enforcing_read_only(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(icloud_inbox()) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                accounts = await call(client, ACCOUNTS_TOOL)
                listing = await call(client, LIST_TOOL)

    for result in (accounts, listing):
        (entry,) = result["accounts"]
        assert (entry["source_kind"], entry["read_only_enforcement"]) == ("imap", "gateway")
    assert {item["source_kind"] for item in listing["items"]} == {"imap"}


def test_an_imap_account_needs_a_credentials_file(tmp_path: Path) -> None:
    added = operator(
        tmp_path / "glovebox.db",
        *("account", "add", ACCOUNT, "--kind", "imap", "--source", "imaps://imap.mail.me.com"),
    )

    assert added.returncode == 1 and "needs a credentials file" in added.stderr


@pytest.mark.parametrize(
    "url", ["imaps://imap.mail.me.com", "imaps://imap.gmail.com:993", "imap://127.0.0.1:1143"]
)
def test_any_imaps_server_and_the_stand_in_can_be_added(tmp_path: Path, url: str) -> None:
    added = add_account(tmp_path, "imap", url)

    assert added.returncode == 0, added.stderr
    (line,) = operator(tmp_path / "glovebox.db", "account", "list").stdout.splitlines()
    assert line.split("\t")[2:4] == ["imap", url]


@pytest.mark.parametrize(
    "url", ["imap://imap.mail.me.com", "https://imap.mail.me.com", "imaps://imap.mail.me.com/INBOX"]
)
def test_an_imap_source_that_would_send_the_login_in_clear_or_is_not_a_server_is_refused(
    tmp_path: Path, url: str
) -> None:
    added = add_account(tmp_path, "imap", url)

    assert added.returncode == 1


def test_an_imap_source_belongs_to_the_imap_kinds_alone(tmp_path: Path) -> None:
    added = operator(
        tmp_path / "glovebox.db",
        *("account", "add", "other", "--kind", "fixture_mail", "--source", "imaps://a.test"),
    )

    assert added.returncode == 1 and "imap" in added.stderr


def test_the_stand_in_announces_a_literal_that_is_too_small_only_when_asked_to() -> None:
    """The tests above can fail: the stand-in's mis-sized literal breaks a read that asks for
    a range past the end of the message."""
    with imap_serving(icloud_inbox()) as standin:
        client = imapmail.MailClient(
            imapmail.location_of(standin.url),
            None,
            imapmail.Budget(imapmail.DEFAULT_READ_DEADLINE),
        )
        with client:
            client.login(USER, PASSWORD)
            client.select_folder("INBOX", readonly=True)
            sized: dict[Any, Any] = client.fetch([1], imapmail.CAPPED_BODY)
            with pytest.raises(imaplib.IMAP4.abort, match="unexpected response"):
                client.fetch([2], imapmail.CAPPED_BODY)

    assert sized[1][b"BODY[]<0>"].startswith(b"From:")
