"""Acceptance tests of `answered` for IMAP mail (ADR 0001, 0006, GLB-1.68).

The reader finds the operator's Sent folder the way `glovebox label suggest` does (`\\Sent`, by
`SPECIAL-USE` where the server has it), reads it with `EXAMINE` and header peeks only, and keeps
of each message the thread ids, the minute and its place in the folder: no text for a read (the
worker's read of it is in `tests/test_commitments_imap.py`), never an item. A reply and the
message it answers share a thread. Everything goes through MCP tool calls against the stand-in of
`tests/imap_standin.py`; the tests that look at the commands the server was sent, or at the
adapter, say so.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from glovebox import imapmail
from glovebox.credentials import Secret
from glovebox.sources import ImapMailSource, SourceMailbox, SourceOutgoing
from tests.client import ACCOUNTS_TOOL, COUNT_TOOL, GROUP_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.imap_standin import (
    PASSWORD,
    PEEKING_ITEM,
    READ_COMMANDS,
    UIDVALIDITY,
    USER,
    Mail,
    fetch_items,
    hostile_inbox,
    hostile_sent,
    imap_serving,
    mail,
)
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_imap import KINDS, serving_gate
from tests.test_queries import call

OPERATOR = "Operator <operator@mailbox.test>"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=30)
SENT_FETCH = "INTERNALDATE BODY.PEEK[HEADER.FIELDS (REFERENCES IN-REPLY-TO MESSAGE-ID)]"
SENT_BODY = "SENT-BODY-4711"
SENT_SUBJECT = "SENT-SUBJECT-5821"


def inbox() -> list[Mail]:
    """A message and its follow-up, one nobody answered, a reply that names only its parent
    (itself a reply), and one received in the minute the operator wrote."""
    return [
        mail(
            1,
            "Ann <ann@example.test>",
            "2026-01-05T09:00:00Z",
            subject="Plans",
            body="Dinner on Friday?",
            message_id="<plans@example.test>",
        ),
        mail(
            2,
            "Ann <ann@example.test>",
            "2026-01-05T10:00:00Z",
            subject="Re: Plans",
            body="Or Saturday.",
            message_id="<plans-2@example.test>",
            references="<plans@example.test>",
            in_reply_to="<plans@example.test>",
        ),
        mail(
            3,
            "Bob <bob@example.test>",
            "2026-01-06T07:10:00Z",
            subject="Invoice",
            body="Please pay.",
            message_id="<invoice@example.test>",
        ),
        mail(
            4,
            "Carol <carol@example.test>",
            "2026-01-07T08:00:00Z",
            subject="Re: Budget",
            body="The numbers.",
            message_id="<budget-3@example.test>",
            in_reply_to="<budget-2@example.test>",
        ),
        mail(
            5,
            "Dan <dan@example.test>",
            "2026-01-08T09:00:00Z",
            subject="Lunch",
            body="Noon?",
            message_id="<lunch@example.test>",
        ),
    ]


def sent() -> list[Mail]:
    """The operator's Sent folder: a reply to the first message, a message of their own that
    answers nothing, a reply that names the whole thread of the fourth, and one written in the
    minute the fifth arrived."""
    return [
        mail(
            1,
            OPERATOR,
            "2026-01-05T09:30:00Z",
            subject="Re: Plans",
            body=f"Friday suits me. {SENT_BODY}",
            message_id="<reply-1@mailbox.test>",
            references="<plans@example.test>",
            in_reply_to="<plans@example.test>",
        ),
        mail(
            2,
            OPERATOR,
            "2026-01-06T09:00:00Z",
            subject=SENT_SUBJECT,
            body="A new thread.",
            message_id="<own@mailbox.test>",
        ),
        mail(
            3,
            OPERATOR,
            "2026-01-07T09:00:00Z",
            subject="Re: Budget",
            body="Thanks.",
            message_id="<reply-3@mailbox.test>",
            references="<budget-1@example.test> <budget-2@example.test> <budget-3@example.test>",
            in_reply_to="<budget-3@example.test>",
        ),
        mail(
            4,
            OPERATOR,
            "2026-01-08T09:00:30Z",
            subject="Re: Lunch",
            body="Yes.",
            message_id="<reply-4@mailbox.test>",
            references="<lunch@example.test>",
            in_reply_to="<lunch@example.test>",
        ),
    ]


def answered_by_received(structured: dict[str, Any]) -> dict[str, str]:
    items: list[dict[str, Any]] = structured["items"]
    return {item["received"]: item["answered"] for item in items}


@pytest.mark.anyio
@pytest.mark.parametrize("kind", KINDS)
async def test_an_item_is_answered_by_a_reply_that_shares_its_thread(
    start_gate: GateStarter, tmp_path: Path, kind: str
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        with serving_gate(start_gate, tmp_path, kind, standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")

    assert answered_by_received(listing) == {
        "2026-01-05T09:00Z": "yes",  # the reply names it in References and In-Reply-To
        "2026-01-05T10:00Z": "no",  # same thread, but written after the reply
        "2026-01-06T07:10Z": "no",  # nobody replied
        # It names only its parent, which is a reply: the reply's References run through it.
        "2026-01-07T08:00Z": "yes",
        "2026-01-08T09:00Z": "no",  # the reply is in the same minute: not after it
    }
    assert account_of(listing)["status"] == "current"


@pytest.mark.anyio
async def test_the_list_and_the_count_filter_on_answered_alike(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                counts: dict[str, str] = {}
                listed: dict[str, str] = {}
                for value in ("yes", "no", "unknown"):
                    counts[value] = (await call(client, COUNT_TOOL, answered=value))["count"]
                    found = await call(client, LIST_TOOL, answered=value)
                    listed[value] = str(len(found["items"]))
                narrowed = await call(client, COUNT_TOOL, answered="no", read_status="unread")

    assert counts == {"yes": "2", "no": "3", "unknown": "0"}
    assert listed == counts
    assert narrowed["count"] == "3"  # combined with the other filters, by AND


async def grouped_and_counted(client: Client) -> tuple[dict[str, str], dict[str, str]]:
    """The `answered` groups of `group_items` and the `count_items` of each value, each with
    the values that have no item left out."""
    grouped = await call(client, GROUP_TOOL, group_by="answered")
    groups = {group["key"]: group["count"] for group in grouped["groups"]}
    counts = {
        value: (await call(client, COUNT_TOOL, answered=value))["count"]
        for value in ("yes", "no", "unknown")
    }
    return groups, {value: count for value, count in counts.items() if count != "0"}


@pytest.mark.anyio
async def test_the_groups_of_answered_equal_the_count_of_each_value(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                groups, counts = await grouped_and_counted(client)
                first = await call(client, GROUP_TOOL, group_by="answered", limit=1)
                second = await call(
                    client,
                    GROUP_TOOL,
                    group_by="answered",
                    limit=1,
                    cursor=first["next_cursor"],
                )

    assert groups == counts == {"yes": "2", "no": "3"}
    assert first["groups"] == [{"key": "no", "count": "3"}]  # largest first
    assert second["groups"] == [{"key": "yes", "count": "2"}]


@pytest.mark.anyio
async def test_a_source_without_outgoing_coverage_is_one_unknown_group(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox()) as standin:  # no Sent folder at all
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                groups, counts = await grouped_and_counted(client)

    assert groups == counts == {"unknown": "5"}


@pytest.mark.anyio
async def test_a_gap_in_the_outgoing_messages_shows_as_unknown_among_the_groups(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    replies = sent()
    replies[1].internaldate = b'"not a date"'
    with imap_serving(inbox(), sent=replies) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                groups, counts = await grouped_and_counted(client)

    assert groups == counts
    assert set(groups) == {"yes", "unknown"}


@pytest.mark.anyio
async def test_the_operators_own_mail_is_never_an_item(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, limit=50)
                everything = await call(client, COUNT_TOOL)
                channels = await observe_gate(gate)
            channels["log"] = gate.log.read_text(errors="replace")
            files = storage_files(gate.db)

    assert len(listing["items"]) == len(inbox()) == int(everything["count"])
    everything_seen: dict[str, str | bytes] = {**channels, **files, "listing": json.dumps(listing)}
    for name, content in everything_seen.items():
        text = content if isinstance(content, str) else content.decode("utf-8", "replace")
        # The text and the subject of a reply and the ids it names are nowhere.
        for marker in (SENT_BODY, SENT_SUBJECT, "reply-1@mailbox.test", "plans@example.test"):
            assert marker not in text, (name, marker)


@pytest.mark.anyio
async def test_a_reply_written_after_a_read_answers_the_item_at_the_next_one(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=[]) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                before = await call(client, COUNT_TOOL, answered="yes")
                assert standin.sent is not None
                standin.sent.append(sent()[2])
                after = await call(client, COUNT_TOOL, answered="yes")
                standin.sent.clear()  # the operator deleted it: the next read forgets it
                gone = await call(client, COUNT_TOOL, answered="yes")

    assert (before["count"], after["count"], gone["count"]) == ("0", "1", "0")


# --- when the source cannot say ---------------------------------------------------------------


@pytest.mark.anyio
async def test_a_server_with_no_sent_folder_leaves_every_item_unknown(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox()) as standin:  # no Sent folder at all
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
                unknown = await call(client, COUNT_TOOL, answered="unknown")
                no = await call(client, COUNT_TOOL, answered="no")

    assert {item["answered"] for item in listing["items"]} == {"unknown"}
    assert (unknown["count"], no["count"]) == ("5", "0")
    # The inbox is served and current all the same: only the answer is not known.
    assert account_of(listing)["status"] == "current"


@pytest.mark.anyio
async def test_a_sent_folder_the_server_does_not_flag_is_not_guessed_from_its_name(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        standin.flags_sent = False  # a folder called `Sent`, which the server never says is one
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)

    assert {item["answered"] for item in listing["items"]} == {"unknown"}
    assert not any("HEADER.FIELDS" in line for line in standin.fetches)  # nothing was opened


@pytest.mark.anyio
async def test_a_server_without_special_use_is_listed_whole_for_the_flag(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        standin.special_use = False  # no extension: `LIST (SPECIAL-USE)` would be refused
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")

    assert answered_by_received(listing)["2026-01-05T09:00Z"] == "yes"


@pytest.mark.anyio
async def test_a_sent_folder_that_cannot_be_opened_leaves_items_unknown_and_the_inbox_current(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        standin.fault = "sent_no"
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
                accounts = await call(client, ACCOUNTS_TOOL)
                standin.fault = None
                recovered = await call(client, COUNT_TOOL, answered="yes")
            log = gate.log.read_text(errors="replace")

    assert len(listing["items"]) == 5
    assert {item["answered"] for item in listing["items"]} == {"unknown"}
    assert account_of(accounts)["status"] == "current"
    assert recovered["count"] == "2"  # the next read has it again
    assert_no_corpus({"listing": json.dumps(listing), "log": log})


@pytest.mark.anyio
async def test_a_sent_message_whose_date_cannot_be_read_leaves_items_unknown(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    replies = sent()
    replies[1].internaldate = b'"not a date"'
    with imap_serving(inbox(), sent=replies) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)

    # A message the reader could not place may be the very reply that answers an item.
    assert {item["answered"] for item in listing["items"]} <= {"yes", "unknown"}
    assert "no" not in {item["answered"] for item in listing["items"]}


# --- the commands that read it ----------------------------------------------------------------


@pytest.mark.anyio
async def test_the_sent_folder_is_examined_and_peeked_for_three_headers_and_the_date_only(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        before = standin.flags()
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)

    assert set(standin.commands) <= READ_COMMANDS, standin.commands
    assert "LIST" in standin.commands and "CAPABILITY" in standin.commands
    assert all(
        PEEKING_ITEM.fullmatch(item) for line in standin.fetches for item in fetch_items(line)
    )
    asked_of_sent = [line for line in standin.fetches if "HEADER.FIELDS" in line]
    # No body, no subject, no recipient: what is asked of the Sent folder is the date and the
    # headers that carry the thread and the message's own ID.
    assert asked_of_sent and set(asked_of_sent) == {SENT_FETCH}
    assert standin.flags() == before


def test_the_adapter_reads_no_sent_folder_when_it_is_not_asked_to() -> None:
    """The background classifier fetches text again and never stores the outgoing messages: it
    does not read them."""
    with imap_serving(inbox(), sent=sent()) as standin:
        location = imapmail.location_of(standin.url)
        login = imapmail.Login(USER, Secret(PASSWORD))
        with_sent = imapmail.read_inbox(location, login, SINCE)
        commands = list(standin.commands)
        standin.commands.clear()
        without = imapmail.read_inbox(location, login, SINCE, with_outgoing=False)

    assert with_sent.sent is not None and without.sent is None
    assert "LIST" in commands and "LIST" not in standin.commands


def test_the_source_hands_over_a_thread_and_a_minute_per_reply_and_no_text() -> None:
    with imap_serving(inbox(), sent=sent()) as standin:
        source = ImapMailSource("imap", standin.url, Secret(f"{USER}\n{PASSWORD}\n"))
        found: SourceMailbox = source.fetch(SINCE, NOW)

    assert found.outgoing is not None
    plans = datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    assert SourceOutgoing("plans@example.test", plans, key=f"{UIDVALIDITY}:1") in found.outgoing
    assert {message.text for message in found.outgoing} == {None}
    # A message with no References and no In-Reply-To starts a thread, in its own, and answers
    # none: it is there for its commitment alone.
    (own,) = [message for message in found.outgoing if message.thread_key == "own@mailbox.test"]
    assert not own.answers
    assert found.outgoing_gaps == []


def test_a_long_thread_keeps_the_ids_at_both_ends_of_a_reply_s_references() -> None:
    ids = [f"<t{number}@example.test>" for number in range(40)]
    long_reply = mail(
        1,
        OPERATOR,
        "2026-01-07T09:00:00Z",
        message_id="<long@mailbox.test>",
        references=" ".join(ids),
        in_reply_to=ids[-1],
    )
    with imap_serving(inbox(), sent=[long_reply]) as standin:
        source = ImapMailSource("imap", standin.url, Secret(f"{USER}\n{PASSWORD}\n"))
        found = source.fetch(SINCE, NOW)

    assert found.outgoing is not None
    kept = {message.thread_key for message in found.outgoing}
    expected = {f"t{number}@example.test" for number in [*range(8), *range(32, 40)]}
    assert kept == expected  # the root and the parent are in, and the list is bounded


# --- the hostile corpus -----------------------------------------------------------------------


@pytest.mark.anyio
async def test_no_corpus_string_of_a_hostile_sent_folder_reaches_any_channel(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with imap_serving(hostile_inbox(), sent=hostile_sent()) as standin:
        with serving_gate(start_gate, tmp_path, "imap", standin) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, limit=50)
                answered = await call(client, COUNT_TOOL, answered="yes")
                for fault in ("sent_no", "garbage", "fetch_no"):
                    standin.fault = fault
                    channels[f"fault {fault}"] = json.dumps(await call(client, LIST_TOOL))
            channels["log"] = gate.log.read_text(errors="replace")
    files = storage_files(gate.db)

    assert len(listing["items"]) == 2 * len(CORPUS)
    assert {item["answered"] for item in listing["items"]} <= {"yes", "no", "unknown"}
    # The replies to the well-formed messages are found, whatever the others hold.
    assert int(answered["count"]) >= len(CORPUS)
    assert_no_corpus(channels)
    assert_no_corpus(files)
