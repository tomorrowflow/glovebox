"""Acceptance tests of `answered` for Office 365 mail (ADR 0001, 0006, GLB-1.68).

The source reads the operator's Sent Items from Microsoft Graph with the same delegated
`Mail.Read` login: three fields of each message, its ID, the conversation it is in (Exchange's
own threading, which an inbox message of the same conversation shares) and the minute it was
sent. No text, never an item (the worker reads the text of a message that waits for a promise:
`tests/test_commitments_o365.py`). Everything goes through MCP tool calls against the Microsoft
stand-in of `tests/o365.py`; the tests that look at the requests the stand-in recorded, or at the
adapter, say so.
"""

import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from glovebox import o365
from glovebox.credentials import read_credentials
from glovebox.sources import SourceGap, SourceOutgoing
from tests.client import ACCOUNTS_TOOL, COUNT_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.o365 import (
    GRAPH_PATH,
    SENT_PATH,
    Microsoft,
    certificate,
    graph_message,
    graph_sent,
    microsoft_serving,
    trust_environment,
)
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_o365 import WORK, add_account, sign_in, work_gate
from tests.test_queries import call

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=30)
SENT_TEXT = "SENT-TEXT-5821"


@pytest.fixture(scope="session")
def trusted_certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return certificate(tmp_path_factory.mktemp("answered-o365-certificate"))


def inbox() -> list[dict[str, Any]]:
    """Two messages of one conversation, one nobody answered, and one received in the minute the
    operator wrote."""
    return [
        graph_message("a1", f"bob@{WORK}", "2026-01-05T09:00:59Z", conversation="conv-plans"),
        graph_message("a2", f"bob@{WORK}", "2026-01-05T10:00:00Z", conversation="conv-plans"),
        graph_message("b1", f"carol@{WORK}", "2026-01-06T07:10:00Z", conversation="conv-invoice"),
        graph_message("c1", f"dan@{WORK}", "2026-01-08T09:00:00Z", conversation="conv-lunch"),
    ]


def sent() -> list[dict[str, Any]]:
    """The operator's Sent Items: a reply in the first conversation between its two messages, a
    message of their own, and one written in the minute the last message arrived."""
    return [
        graph_sent("s1", "2026-01-05T09:30:00Z", conversation="conv-plans"),
        graph_sent("s2", "2026-01-06T09:00:00Z", conversation="conv-own"),
        graph_sent("s3", "2026-01-08T09:00:30Z", conversation="conv-lunch"),
    ]


@pytest.fixture
def microsoft(trusted_certificate: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Microsoft]:
    for name, value in trust_environment(trusted_certificate).items():
        monkeypatch.setenv(name, value)
    with microsoft_serving(trusted_certificate, inbox()) as stand_in:
        stand_in.sent_messages = sent()
        yield stand_in


@pytest.fixture
def signed_in(microsoft: Microsoft, tmp_path: Path) -> Path:
    credentials = sign_in(microsoft, tmp_path)
    add_account(tmp_path, microsoft, credentials)
    return credentials


def answered_by_received(structured: dict[str, Any]) -> dict[str, str]:
    items: list[dict[str, Any]] = structured["items"]
    return {item["received"]: item["answered"] for item in items}


@pytest.mark.anyio
async def test_an_item_is_answered_by_a_later_message_in_its_conversation(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path
) -> None:
    with work_gate(start_gate, microsoft) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")

    assert answered_by_received(listing) == {
        "2026-01-05T09:00Z": "yes",  # the reply is in its conversation
        "2026-01-05T10:00Z": "no",  # same conversation, but written after the reply
        "2026-01-06T07:10Z": "no",  # nobody replied
        "2026-01-08T09:00Z": "no",  # the reply is in the same minute: not after it
    }
    assert account_of(listing)["status"] == "current"


@pytest.mark.anyio
async def test_the_list_and_the_count_filter_on_answered_alike(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path
) -> None:
    with work_gate(start_gate, microsoft) as gate:
        async with agent_client(gate) as client:
            counts: dict[str, str] = {}
            listed: dict[str, str] = {}
            for value in ("yes", "no", "unknown"):
                counts[value] = (await call(client, COUNT_TOOL, answered=value))["count"]
                found = await call(client, LIST_TOOL, answered=value)
                listed[value] = str(len(found["items"]))
            narrowed = await call(client, COUNT_TOOL, answered="no", read_status="unread")

    assert counts == {"yes": "1", "no": "3", "unknown": "0"}
    assert listed == counts
    assert narrowed["count"] == "3"  # combined with the other filters, by AND


@pytest.mark.anyio
async def test_the_operators_own_mail_is_never_an_item_and_its_text_goes_nowhere(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path
) -> None:
    with work_gate(start_gate, microsoft) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, limit=50)
            everything = await call(client, COUNT_TOOL)
            channels = await observe_gate(gate)
        channels["log"] = gate.log.read_text(errors="replace")
        files = storage_files(gate.db)

    assert len(listing["items"]) == len(inbox()) == int(everything["count"])
    seen: dict[str, str | bytes] = {**channels, **files, "listing": json.dumps(listing)}
    for name, content in seen.items():
        text = content if isinstance(content, str) else content.decode("utf-8", "replace")
        assert SENT_TEXT not in text, name
        assert "conv-plans" not in text, name


@pytest.mark.anyio
async def test_a_reply_written_after_a_read_answers_the_item_at_the_next_one(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path
) -> None:
    microsoft.sent_messages = []
    with work_gate(start_gate, microsoft) as gate:
        async with agent_client(gate) as client:
            before = await call(client, COUNT_TOOL, answered="yes")
            microsoft.sent_messages = sent()
            after = await call(client, COUNT_TOOL, answered="yes")
            microsoft.sent_messages = []  # the operator deleted it: with Sent Items read, no
            gone = await call(client, COUNT_TOOL, answered="yes")
            nobody = await call(client, COUNT_TOOL, answered="no")

    assert (before["count"], after["count"], gone["count"]) == ("0", "1", "0")
    assert nobody["count"] == "4"


# --- when the source cannot say ---------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("status", [403, 500])
async def test_sent_items_that_cannot_be_read_leave_items_unknown_and_the_inbox_current(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, status: int
) -> None:
    microsoft.sent_status = status
    with work_gate(start_gate, microsoft) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
            accounts = await call(client, ACCOUNTS_TOOL)
            microsoft.sent_status = None
            recovered = await call(client, COUNT_TOOL, answered="yes")
        log = gate.log.read_text(errors="replace")

    assert len(listing["items"]) == len(inbox())
    assert {item["answered"] for item in listing["items"]} == {"unknown"}
    assert account_of(accounts)["status"] == "current"
    assert recovered["count"] == "1"  # the next read has it again
    assert_no_corpus({"listing": json.dumps(listing), "log": log})


@pytest.mark.anyio
async def test_a_sent_message_with_no_conversation_puts_the_window_in_doubt_not_to_no(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path
) -> None:
    microsoft.sent_messages = [
        *sent(),
        graph_sent("odd", "2026-01-09T09:00:00Z", conversation=None),
    ]
    with work_gate(start_gate, microsoft) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")

    # The reply that was found is proof; of the others there is no saying.
    assert answered_by_received(listing) == {
        "2026-01-05T09:00Z": "yes",
        "2026-01-05T10:00Z": "unknown",
        "2026-01-06T07:10Z": "unknown",
        "2026-01-08T09:00Z": "unknown",
    }


# --- the requests that read it ----------------------------------------------------------------


@pytest.mark.anyio
async def test_sent_items_are_read_with_a_get_that_selects_three_fields(
    start_gate: GateStarter,
    microsoft: Microsoft,
    signed_in: Path,
    classifier_off: dict[str, str],
) -> None:
    # With no classifier the worker reads nothing: these are the requests of the read.
    with work_gate(start_gate, microsoft, extra_env=classifier_off) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)

    graph = microsoft.graph_requests()
    assert {seen.method for seen in graph} == {"GET"}
    asked = [seen for seen in graph if urlsplit(seen.path).path == SENT_PATH]
    assert asked and {urlsplit(seen.path).path for seen in graph} == {GRAPH_PATH, SENT_PATH}
    for seen in asked:
        query = parse_qs(urlsplit(seen.path).query)
        # Nothing of a message but its ID, its conversation and its time: no body, subject or
        # recipient.
        assert query["$select"] == ["id,conversationId,sentDateTime"]
        assert query["$filter"] == ["sentDateTime ge 2025-12-11T12:00:00Z"]


def adapter(microsoft: Microsoft, credentials: Path, with_outgoing: bool) -> o365.O365MailSource:
    return o365.O365MailSource(
        microsoft.graph, credentials, read_credentials(credentials), with_outgoing
    )


def test_the_adapter_reads_no_sent_items_when_it_is_not_asked_to(
    microsoft: Microsoft, signed_in: Path
) -> None:
    """The background classifier fetches text again and stores no reply: it reads none."""
    with_replies = adapter(microsoft, signed_in, True).fetch(SINCE, NOW)
    paths = [urlsplit(seen.path).path for seen in microsoft.graph_requests()]
    microsoft.requests.clear()
    without = adapter(microsoft, signed_in, False).fetch(SINCE, NOW)

    assert SENT_PATH in paths
    assert {urlsplit(seen.path).path for seen in microsoft.graph_requests()} == {GRAPH_PATH}
    assert without.outgoing is None and with_replies.outgoing is not None
    plans = datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    assert SourceOutgoing("conv-plans", plans, key="s1") in with_replies.outgoing
    assert with_replies.outgoing_gaps == []


def test_more_replies_than_the_cap_leave_the_window_before_the_oldest_in_doubt(
    microsoft: Microsoft, monkeypatch: pytest.MonkeyPatch
) -> None:
    microsoft.page_size = 2
    microsoft.sent_messages = [
        graph_sent(f"s{day}", f"2026-01-0{day}T09:00:00Z", conversation=f"conv-{day}")
        for day in range(1, 8)
    ]
    microsoft.access_tokens.add("token")
    monkeypatch.setattr(o365, "MAX_MESSAGES", 4)

    found = o365.read_sent(microsoft.graph, "token", SINCE, time.monotonic() + 30)

    # The newest four, and nothing is said of what happened before the oldest of them.
    assert [reply.thread_key for reply in found.messages] == [f"conv-{day}" for day in (7, 6, 5, 4)]
    assert found.gaps == [SourceGap(None, datetime(2026, 1, 4, 9, 0, tzinfo=UTC))]


# --- the hostile corpus -----------------------------------------------------------------------


def hostile_sent() -> list[dict[str, Any]]:
    """Sent Items with a corpus string in every property of a message the operator wrote or
    quoted, with a valid time, and one per string with the string as the raw time."""
    messages: list[dict[str, Any]] = []
    for index, text in enumerate(CORPUS.values()):
        messages.append(
            {
                **graph_sent(
                    f"sent-{text}", f"2026-01-08T09:{index:02d}:11Z", conversation=f"thread-{text}"
                ),
                "internetMessageId": f"<{text}@evil.test>",
                "toRecipients": [{"emailAddress": {"name": text, "address": text}}],
                "ccRecipients": [{"emailAddress": {"name": text, "address": text}}],
                "subject": text,
                "bodyPreview": text,
                "body": {"contentType": text, "content": text},
                "categories": [text],
            }
        )
    for text in CORPUS.values():
        messages.append(graph_sent(f"bad-date-{text}", text, conversation=f"thread-{text}"))
    return messages


@pytest.mark.anyio
async def test_no_corpus_string_of_a_hostile_sent_items_reaches_any_channel(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path
) -> None:
    microsoft.messages = [
        graph_message(
            f"id-{text}",
            f"{text}@evil.test",
            f"2026-01-08T08:{index:02d}:37Z",
            conversation=f"thread-{text}",
        )
        for index, text in enumerate(CORPUS.values())
    ]
    microsoft.sent_messages = hostile_sent()
    with work_gate(start_gate, microsoft) as gate:
        channels = await observe_gate(gate)
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, limit=50)
            for status in (403, 500):
                microsoft.sent_status = status
                channels[f"sent {status}"] = json.dumps(await call(client, LIST_TOOL))
            microsoft.sent_status = None
        channels["log"] = gate.log.read_text(errors="replace")

    assert len(listing["items"]) == len(CORPUS)
    # A reply whose time cannot be read may be any reply: nothing is `no`.
    assert "no" not in {item["answered"] for item in listing["items"]}
    assert_no_corpus(channels)
    assert_no_corpus(storage_files(gate.db))
