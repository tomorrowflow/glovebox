"""Acceptance tests of `answered` for the messenger sources (ADR 0001, 0006, GLB-1.67).

Everything goes through MCP tool calls from a real client. The operator's own messages are read
as metadata (the thread and the sent minute, never text) and only derive `answered`: `yes` when
the operator wrote in the item's thread in a later minute, `no` when not, `unknown` when the
source does not deliver outgoing messages. They are never items. Tests that read the database
say so: what is stored is not visible through a tool call.
"""

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from glovebox import chatdb, whatsappdb
from glovebox.access import Access
from glovebox.classification import PENDING
from glovebox.query import Filters
from glovebox.sources import IMessageSource
from glovebox.store import Store
from tests.client import COUNT_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate, operator
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_imessage import BOB, OPERATOR_ID, MessagesDb
from tests.test_messenger import OPERATOR, conversation, messenger, publish, say
from tests.test_queries import call
from tests.test_signal import SIGNAL
from tests.test_signal_bridge import (
    Running,
    add_account,
    millis,
    running_bridge,
    sync,
    wait_for,
)
from tests.test_signal_bridge import message as signal_message
from tests.test_wacli import WacliStore
from tests.test_whatsapp import BOB_CHAT, CAROL_CHAT, GROUP_CHAT, BridgeStore

DAVE = "+15550103"
CAROL = "+15550102"
NOW_TIME = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
SINCE = datetime(2025, 12, 11, 12, 0, tzinfo=UTC)
MESSENGER = "fixture_messenger"
IMESSAGE = "imessage"
# One time before and one after, inside the window of the gate's clock (see tests/conftest.py).
SENT_BEFORE = "2026-01-08T08:00:00Z"
SENT_AFTER = "2026-01-08T09:00:00Z"
NO_SILENCE = {"GLOVEBOX_IMESSAGE_MAX_SILENCE_HOURS": "0"}
WHATSAPP_NO_SILENCE = {"GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS": "0"}
TAPBACK = 2000


def mine(label: str, sent: str, *, text: str | None = None) -> dict[str, object]:
    """One message of the operator, as a document that delivers outgoing messages says it."""
    message: dict[str, object] = {"id": label, "from_me": True, "sent": sent}
    if text is not None:
        message["text"] = text
    return message


def covered(document: dict[str, object]) -> dict[str, object]:
    """The document as a source that delivers the operator's own messages serves it."""
    return {**document, "outgoing_included": True}


def served(structured: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = structured["items"]
    return items


def answered_by_received(structured: dict[str, Any]) -> dict[str, str]:
    return {item["received"]: item["answered"] for item in served(structured)}


def triage() -> dict[str, object]:
    """A reply after one item and before another, a thread nobody replied in, and a group."""
    return covered(
        messenger(
            conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                say("d1", DAVE, "2026-01-05T09:00:00Z"),
                mine("r1", "2026-01-05T09:30:00Z"),
                say("d2", DAVE, "2026-01-05T10:00:00Z"),
            ),
            conversation("dm-carol", [OPERATOR, CAROL], say("c1", CAROL, "2026-01-06T07:10:00Z")),
            conversation(
                "club",
                [OPERATOR, DAVE, CAROL],
                say("g1", CAROL, "2026-01-07T20:00:00Z"),
                say("g2", DAVE, "2026-01-07T20:05:00Z"),
                mine("g3", "2026-01-07T20:02:00Z"),
                group=True,
            ),
        )
    )


@pytest.mark.anyio
async def test_an_item_is_answered_only_by_a_later_message_of_the_operator_in_its_thread(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with publish(start_gate, tmp_path, triage()) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")

    # Reply after the item (d1), before it (d2), no reply (c1), and in a group: any later
    # message of the operator counts, whoever the item came from (g1 yes, g2 no).
    assert answered_by_received(listing) == {
        "2026-01-05T09:00Z": "yes",
        "2026-01-05T10:00Z": "no",
        "2026-01-06T07:10Z": "no",
        "2026-01-07T20:00Z": "yes",
        "2026-01-07T20:05Z": "no",
    }


@pytest.mark.anyio
async def test_the_list_and_the_count_filter_on_answered_alike(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with publish(start_gate, tmp_path, triage()) as gate:
        async with agent_client(gate) as client:
            counts: dict[str, str] = {}
            listed: dict[str, str] = {}
            for value in ("yes", "no", "unknown"):
                counts[value] = (await call(client, COUNT_TOOL, answered=value))["count"]
                listed[value] = str(len(served(await call(client, LIST_TOOL, answered=value))))
            narrowed = await call(client, COUNT_TOOL, answered="no", read_status="unknown")
            refused = await client.call_tool(LIST_TOOL, {"answered": "maybe"})

    assert counts == {"yes": "2", "no": "3", "unknown": "0"}
    assert listed == counts
    assert narrowed["count"] == "3"  # combined with the other filters, by AND
    assert refused.is_error


@pytest.mark.anyio
async def test_a_source_that_does_not_deliver_outgoing_messages_leaves_items_unknown(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    document = triage()
    del document["outgoing_included"]  # the same messages, but nothing says all are delivered
    with publish(start_gate, tmp_path, document) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
            unknown = await call(client, COUNT_TOOL, answered="unknown")
            answered = await call(client, COUNT_TOOL, answered="yes")

    assert {item["answered"] for item in served(listing)} == {"unknown"}
    assert (unknown["count"], answered["count"]) == ("5", "0")


@pytest.mark.anyio
async def test_a_covered_source_with_no_reply_at_all_is_no_not_unknown(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    document = covered(
        messenger(
            conversation("dm-dave", [OPERATOR, DAVE], say("d1", DAVE, "2026-01-05T09:00:00Z"))
        )
    )
    with publish(start_gate, tmp_path, document) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert [item["answered"] for item in served(listing)] == ["no"]


# --- iMessage: the Messages database -----------------------------------------------------------


@pytest.fixture
def messages_db(tmp_path: Path) -> MessagesDb:
    return MessagesDb(tmp_path / "chat.db")


def converse(db: MessagesDb) -> None:
    """Before, after and no reply, and two groups: one the operator only reacted in."""
    db.receive("i1", BOB, "2026-01-05T18:00:00Z", chat="iMessage;-;bob")
    db.receive("o1", OPERATOR_ID, "2026-01-05T18:30:00Z", chat="iMessage;-;bob", sent_by_me=True)
    db.receive("i2", BOB, "2026-01-05T19:00:00Z", chat="iMessage;-;bob")
    db.receive("i3", BOB, "2026-01-06T07:10:00Z", chat="iMessage;-;carol")
    db.receive("i4", BOB, "2026-01-07T20:00:00Z", chat="chat-reacted", group=True)
    db.receive(
        "o2",
        OPERATOR_ID,
        "2026-01-07T20:10:00Z",
        chat="chat-reacted",
        group=True,
        sent_by_me=True,
        reaction=TAPBACK,
    )
    db.receive("i5", BOB, "2026-01-08T20:00:00Z", chat="chat-wrote", group=True)
    db.receive(
        "o3", OPERATOR_ID, "2026-01-08T20:20:00Z", chat="chat-wrote", group=True, sent_by_me=True
    )
    # Not messages of a conversation any more: they answer nothing.
    db.receive(
        "o4",
        OPERATOR_ID,
        "2026-01-06T09:00:00Z",
        chat="iMessage;-;carol",
        sent_by_me=True,
        in_conversation=False,
    )
    db.receive(
        "o5",
        OPERATOR_ID,
        "2026-01-06T09:00:00Z",
        chat="iMessage;-;carol",
        sent_by_me=True,
        recently_deleted=True,
    )


@pytest.mark.anyio
async def test_the_operators_own_imessages_answer_items_and_are_never_items(
    start_gate: GateStarter, messages_db: MessagesDb
) -> None:
    converse(messages_db)
    before = messages_db.rows()
    with start_gate(
        accounts={"chat": messages_db.path}, kinds={"chat": IMESSAGE}, extra_env=NO_SILENCE
    ) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")
            answered = await call(client, COUNT_TOOL, answered="yes")
            unanswered = await call(client, COUNT_TOOL, answered="no")

    assert answered_by_received(listing) == {
        "2026-01-05T18:00Z": "yes",
        "2026-01-05T19:00Z": "no",
        "2026-01-06T07:10Z": "no",
        "2026-01-07T20:00Z": "no",
        "2026-01-08T20:00Z": "yes",
    }
    assert len(served(listing)) == 5  # none of the six messages of the operator is an item
    assert (answered["count"], unanswered["count"]) == ("2", "3")
    assert messages_db.rows() == before


# --- what is stored, and for how long (these tests read the database file) ------------------------


def stored_coverage(db: Path) -> list[int]:
    """Whether each synced account's source delivers the operator's messages (1) or not (0)."""
    with closing(sqlite3.connect(db)) as database:
        rows = database.execute("select outgoing_covered from sync_state").fetchall()
    return [int(covered) for (covered,) in rows]


def stored_gaps(db: Path) -> list[tuple[str, str]]:
    """The spans, as minutes, in which the stored messages of the operator are in doubt."""
    with closing(sqlite3.connect(db)) as database:
        rows = database.execute(
            "select gap_start, gap_end from outgoing_gaps order by gap_start"
        ).fetchall()
    return [(str(start), str(end)) for start, end in rows]


def stored_outgoing(db: Path) -> list[tuple[str, str]]:
    """The thread and the sent minute of every stored message of the operator, and the columns
    of the table: nothing else is kept of them."""
    with closing(sqlite3.connect(db)) as database:
        columns = [row[1] for row in database.execute("pragma table_info(outgoing)")]
        assert columns == ["account_handle", "thread_handle", "sent"]
        rows = database.execute("select thread_handle, sent from outgoing order by sent").fetchall()
    return [(str(thread), str(sent)) for thread, sent in rows]


@pytest.mark.anyio
async def test_only_the_thread_and_the_sent_minute_of_a_message_of_the_operator_are_stored(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    document = covered(
        messenger(
            conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                say("d1", DAVE, "2026-01-05T09:00:00Z"),
                mine("r1", "2026-01-05T09:30:41Z", text="words that must not rest anywhere"),
                mine("r2", "2026-01-05T09:30:12Z"),  # the same minute: one row
            ),
        )
    )
    with publish(start_gate, tmp_path, document) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
        stored = stored_outgoing(gate.db)
        files = storage_files(gate.db)

    (item,) = served(listing)
    assert stored == [(item["thread_handle"], "2026-01-05T09:30Z")]
    assert b"words that must not rest" not in b"".join(files.values())


@pytest.mark.anyio
async def test_messages_of_the_operator_expire_with_the_window(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    document = covered(
        messenger(
            conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                say("d1", DAVE, "2026-01-05T09:00:00Z"),
                mine("old", "2025-12-05T09:00:00Z"),  # 36 days before the gate's clock
                mine("r1", "2026-01-05T09:30:00Z"),
                mine("future", "2026-01-11T09:00:00Z"),  # a clock that was ahead
            ),
        )
    )
    source = tmp_path / "messenger.json"
    source.write_text(json.dumps(document))
    with publish(start_gate, tmp_path, document) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        first = stored_outgoing(gate.db)
    # Thirty-one days later the gate reads the same source again: what it stored has aged out.
    with start_gate(
        accounts={"chat": source}, kinds={"chat": MESSENGER}, now="2026-02-10T09:45:00Z"
    ) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
        later = stored_outgoing(gate.db)

    assert [sent for _, sent in first] == ["2026-01-05T09:30Z"]
    assert later == [] and served(listing) == []


@pytest.mark.anyio
async def test_a_source_that_stops_delivering_outgoing_leaves_none_behind(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    source = tmp_path / "messenger.json"
    source.write_text(json.dumps(triage()))
    with start_gate(accounts={"chat": source}, kinds={"chat": MESSENGER}) as gate:
        async with agent_client(gate) as client:
            first = await call(client, COUNT_TOOL, answered="yes")
        before = stored_outgoing(gate.db)
        source.write_text(json.dumps({**triage(), "outgoing_included": False}))
        async with agent_client(gate) as client:
            second = await call(client, COUNT_TOOL, answered="unknown")
        after = stored_outgoing(gate.db)

    assert (first["count"], len(before)) == ("2", 2)
    assert (second["count"], after) == ("5", [])


@pytest.mark.anyio
async def test_removing_an_account_removes_its_messages_of_the_operator(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with publish(start_gate, tmp_path, triage()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        assert stored_outgoing(gate.db) != []
        assert operator(gate.db, "account", "remove", "chat").returncode == 0
        assert stored_outgoing(gate.db) == []


@pytest.mark.anyio
async def test_repointing_an_account_drops_what_the_old_source_said_of_the_operator(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    other = tmp_path / "other.json"
    other.write_text(
        json.dumps(
            messenger(conversation("dm-dave", [OPERATOR, DAVE], say("d1", DAVE, SENT_BEFORE)))
        )
    )
    with publish(start_gate, tmp_path, triage()) as gate:
        async with agent_client(gate) as client:
            before = await call(client, COUNT_TOOL, answered="yes")
        assert stored_outgoing(gate.db) != [] and stored_coverage(gate.db) == [1]
        Access(gate.db).set_source("chat", str(other))
        # Nothing of the old source stands until the new one has been read.
        assert (stored_outgoing(gate.db), stored_gaps(gate.db), stored_coverage(gate.db)) == (
            [],
            [],
            [0],
        )
        async with agent_client(gate) as client:
            after = await call(client, LIST_TOOL)

    assert before["count"] == "2"
    assert [item["answered"] for item in served(after)] == ["unknown"]


@pytest.mark.anyio
async def test_no_reply_is_not_known_where_the_source_says_it_may_be_missing_messages(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    document = covered(
        messenger(
            conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                say("a", DAVE, "2026-01-05T06:00:00Z"),  # a reply came in the gap: known
                mine("r1", "2026-01-05T06:30:00Z"),
                say("b", DAVE, "2026-01-05T07:00:00Z"),  # nothing known, in the gap
                say("c", DAVE, "2026-01-05T09:00:00Z"),  # after it: nothing, and that is known
            ),
        )
    )
    # The source was not listening before 08:00 on the 5th (it was set up then, say).
    document["outgoing_gaps"] = [{"from": "2025-12-11T12:00:00Z", "to": "2026-01-05T08:00:00Z"}]
    with publish(start_gate, tmp_path, document) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")
            counts = {
                value: (await call(client, COUNT_TOOL, answered=value))["count"]
                for value in ("yes", "no", "unknown")
            }

    assert answered_by_received(listing) == {
        "2026-01-05T06:00Z": "yes",
        "2026-01-05T07:00Z": "unknown",
        "2026-01-05T09:00Z": "no",
    }
    assert counts == {"yes": "1", "no": "1", "unknown": "1"}


@pytest.mark.anyio
async def test_a_list_of_gaps_that_cannot_be_read_puts_the_whole_window_in_doubt(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    bad: list[object] = [
        "not a list",
        [{"from": "2026-01-05T08:00:00Z"}],
        [{"from": CORPUS["injection"], "to": CORPUS["tool_call"]}],
        ["not an entry"],
        [{"from": "2026-01-05T08:00:00Z", "to": "2026-01-05T08:01:00Z"}] * 101,
    ]
    for index, gaps in enumerate(bad):
        document = covered(
            messenger(
                conversation(
                    "dm-dave",
                    [OPERATOR, DAVE],
                    say("a", DAVE, "2026-01-05T06:00:00Z"),
                    mine("r1", "2026-01-05T06:30:00Z"),
                    say("b", DAVE, "2026-01-05T09:00:00Z"),
                )
            )
        )
        document["outgoing_gaps"] = gaps
        with publish(start_gate, tmp_path, document, db=f"gaps-{index}.db") as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
            channels = {"listing": json.dumps(listing), "log": gate.log.read_text(errors="replace")}

        # The reply that is there still counts; nothing is said to be none.
        assert [item["answered"] for item in served(listing)] == ["yes", "unknown"], gaps
        assert_no_corpus(channels)


@pytest.mark.anyio
async def test_what_a_document_could_not_say_of_whose_it_was_puts_the_window_in_doubt(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    placeholders: list[object] = [{}, "not a message", None]
    for index, placeholder in enumerate([*placeholders, "conversation"]):
        conversations = [
            conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                say("a", DAVE, "2026-01-05T06:00:00Z"),
                mine("r1", "2026-01-05T06:30:00Z"),
                say("b", DAVE, "2026-01-05T09:00:00Z"),
            )
        ]
        if placeholder == "conversation":
            conversations.append({"id": None, "messages": [say("x", DAVE, SENT_AFTER)]})
        else:
            conversations[0]["messages"].append(placeholder)  # type: ignore[attr-defined]
        document = covered(messenger(*conversations))
        with publish(start_gate, tmp_path, document, db=f"unsaid-{index}.db") as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")

        # What is shown to be an answer still is one; the rest is not known to be none.
        assert [item["answered"] for item in served(listing)] == ["yes", "unknown"], placeholder


def test_the_imessage_reader_puts_what_it_could_not_fit_in_doubt(
    messages_db: MessagesDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index, hour in enumerate((8, 9, 10)):
        messages_db.receive(
            f"o{index}",
            OPERATOR_ID,
            f"2026-01-05T{hour:02d}:30:00Z",
            chat=f"chat{index}",
            sent_by_me=True,
        )
    monkeypatch.setattr(chatdb, "MAX_MESSAGES", 2)

    found = chatdb.read_messages(messages_db.path, SINCE, now=NOW_TIME, max_silence=None)

    # The two newest are kept; before the older of them the operator's messages are not all known.
    assert [message.sent.hour for message in found.sent] == [10, 9]
    assert found.sent_gap_end == datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    assert found.skipped == 1


def store_in_seconds(db: MessagesDb, guid: str) -> None:
    """Rewrite one message's date as older macOS stored it, in seconds and not nanoseconds."""
    with closing(sqlite3.connect(db.path, isolation_level=None)) as database:
        database.execute(
            "update message set date = date / 1000000000 where guid = ?",
            (guid,),
        )


def test_the_imessage_cap_keeps_the_newest_whichever_unit_a_date_is_in(
    messages_db: MessagesDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index, hour in enumerate((8, 9, 10)):
        messages_db.receive(
            f"o{index}",
            OPERATOR_ID,
            f"2026-01-05T{hour:02d}:30:00Z",
            chat=f"chat{index}",
            sent_by_me=True,
        )
        messages_db.receive(f"i{index}", BOB, f"2026-01-05T{hour:02d}:00:00Z", chat=f"chat{index}")
    # The newest of each kind is in seconds, the older ones in nanoseconds: a raw date puts the
    # nanoseconds first, however old they are.
    store_in_seconds(messages_db, "o2")
    store_in_seconds(messages_db, "i2")
    monkeypatch.setattr(chatdb, "MAX_MESSAGES", 2)

    found = chatdb.read_messages(messages_db.path, SINCE, now=NOW_TIME, max_silence=None)

    assert [message.sent.hour for message in found.sent] == [10, 9]
    assert [message.received.hour for message in found.messages] == [10, 9]
    assert found.sent_gap_end == datetime(2026, 1, 5, 9, 30, tzinfo=UTC)


def test_a_capped_mixed_unit_database_is_never_answered_no_for_want_of_the_newest_reply(
    tmp_path: Path, messages_db: MessagesDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In process, because the cap is a constant: the store is fed what the source reads, as a
    read does, and asked for the items."""
    messages_db.receive("a", BOB, "2026-01-05T10:00:00Z", chat="chat-x")
    messages_db.receive("b", BOB, "2026-01-05T09:00:00Z", chat="chat-z")
    for guid, hour, chat in (("o0", 8, "chat-a"), ("o1", 9, "chat-b"), ("o2", 10, "chat-x")):
        messages_db.receive(
            guid, OPERATOR_ID, f"2026-01-05T{hour:02d}:30:00Z", chat=chat, sent_by_me=True
        )
    store_in_seconds(messages_db, "o2")  # the reply to the item in chat-x is the newest
    monkeypatch.setattr(chatdb, "MAX_MESSAGES", 2)
    access, store = Access(tmp_path / "glovebox.db"), Store(tmp_path / "glovebox.db")
    account = access.add_account("chat", IMESSAGE, str(messages_db.path))

    mailbox = IMessageSource(messages_db.path).fetch(SINCE, NOW_TIME)
    prepared = store.prepare_mailbox(account.handle, mailbox, NOW_TIME)
    store.commit_mailbox(IMESSAGE, prepared, "digest", NOW_TIME, PENDING)
    items = store.list_items([account.handle], NOW_TIME, Filters(), "received_asc", 10, 0)

    # The newest reply was kept, so the item it answers is `yes`; the oldest was dropped, and
    # what it might have answered is `unknown`. Neither is `no`, which would be said by a cap
    # that kept the oldest.
    assert [(item["received"], item["answered"]) for item in items] == [
        ("2026-01-05T09:00Z", "unknown"),
        ("2026-01-05T10:00Z", "yes"),
    ]


@pytest.mark.anyio
async def test_a_reply_dated_in_seconds_answers_an_item_dated_in_nanoseconds(
    start_gate: GateStarter, messages_db: MessagesDb
) -> None:
    messages_db.receive("i1", BOB, "2026-01-05T10:00:00Z", chat="iMessage;-;bob")
    messages_db.receive(
        "o1", OPERATOR_ID, "2026-01-05T10:30:00Z", chat="iMessage;-;bob", sent_by_me=True
    )
    store_in_seconds(messages_db, "o1")
    with start_gate(
        accounts={"chat": messages_db.path}, kinds={"chat": IMESSAGE}, extra_env=NO_SILENCE
    ) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert [item["answered"] for item in served(listing)] == ["yes"]


def test_the_whatsapp_reader_puts_what_it_could_not_fit_in_doubt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = WacliStore(tmp_path / "store")
    for index, hour in enumerate((8, 9, 10)):
        store.receive(
            f"o{index}",
            "15550100",
            f"2026-01-05T{hour:02d}:30:00Z",
            chat=f"chat{index}@s.whatsapp.net",
            sent_by_me=True,
        )
    monkeypatch.setattr(whatsappdb, "MAX_MESSAGES", 2)

    found = whatsappdb.read_messages(store.path, SINCE, now=NOW_TIME, max_silence=None)

    assert [message.sent.hour for message in found.sent] == [10, 9]
    assert found.sent_gap_end == datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    assert found.skipped == 1


# --- hostile text and metadata in the operator's own messages ------------------------------------


def hostile_outgoing_document() -> dict[str, object]:
    """One group per corpus string, with a harmless message from someone else and the operator's
    own message carrying the string in its text, caption, names, quote, media and reactions."""
    conversations: list[dict[str, object]] = []
    for index, text in enumerate(CORPUS.values()):
        conversations.append(
            {
                "id": f"conv-{text}",
                "group": True,
                "name": text,
                "participants": [f"+{text}"],
                "messages": [
                    {"id": f"in-{index}", "from": f"+1555000{index:04d}", "sent": SENT_BEFORE},
                    {
                        "id": f"out-{text}",
                        "from_me": True,
                        "sent": SENT_AFTER,
                        "from": f"+{text}",
                        "sender_name": text,
                        "text": text,
                        "caption": text,
                        "quote": {"id": text, "text": text, "author": text},
                        "preview": {"url": f"https://evil.test/{text}", "title": text},
                        "reactions": [{"emoji": text, "from": text}],
                        "media": [{"filename": text, "mime": text}],
                    },
                ],
            }
        )
    return covered({"account": f"+{CORPUS['marker']}", "conversations": conversations})


async def assert_outgoing_is_invisible(
    gate: RunningGate, incoming: int, **extra: str | bytes
) -> None:
    """Every incoming item is answered, none of the operator's own messages is an item, and no
    corpus string is in any channel, in the database or in whatever else the test names."""
    channels = await observe_gate(gate)
    async with agent_client(gate) as client:
        listing = await call(client, LIST_TOOL)
        counted = await call(client, COUNT_TOOL)
    channels["listing"] = json.dumps(listing)
    channels["log"] = gate.log.read_text(errors="replace")
    assert len(served(listing)) == incoming and counted["count"] == str(incoming)
    assert {item["answered"] for item in served(listing)} == {"yes"}
    assert_no_corpus(channels)
    assert_no_corpus(storage_files(gate.db))
    if extra:
        assert_no_corpus(extra)


@pytest.mark.anyio
async def test_hostile_outgoing_messages_of_a_fixture_messenger_reach_no_channel(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with publish(start_gate, tmp_path, hostile_outgoing_document()) as gate:
        await assert_outgoing_is_invisible(gate, len(CORPUS))


@pytest.mark.anyio
async def test_a_flag_that_does_not_establish_who_wrote_a_message_makes_it_neither_item_nor_answer(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    flags: list[object] = [None, 1, 0, "true", "no", [True], {"me": True}, *CORPUS.values()]
    document = covered(
        messenger(
            conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                say("d1", DAVE, SENT_BEFORE),
                *[
                    {"id": f"x{index}", "from": DAVE, "sent": SENT_AFTER, "from_me": flag}
                    for index, flag in enumerate(flags)
                ],
            )
        )
    )
    with publish(start_gate, tmp_path, document) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
        channels = {"listing": json.dumps(listing), "log": gate.log.read_text(errors="replace")}

    (item,) = served(listing)
    # The flags are unreadable messages: counted, so the account is incomplete, and not answers.
    # Any of them might have been the operator's, so no reply is not known to be none.
    assert item["answered"] == "unknown"
    assert account_of(listing)["status"] == "incomplete"
    assert_no_corpus(channels)


@pytest.mark.anyio
async def test_hostile_outgoing_imessages_reach_no_channel(
    start_gate: GateStarter, messages_db: MessagesDb
) -> None:
    for index, text in enumerate(CORPUS.values()):
        chat = f"chat-{index}"
        messages_db.receive(f"in-{index}", BOB, SENT_BEFORE, chat=chat, group=True, text="Hello")
        messages_db.receive(
            f"out-{index}",
            OPERATOR_ID,
            SENT_AFTER,
            chat=chat,
            group=True,
            text=text,
            sent_by_me=True,
            display_name=text,
            attachment=text,
        )
    with start_gate(
        accounts={"chat": messages_db.path}, kinds={"chat": IMESSAGE}, extra_env=NO_SILENCE
    ) as gate:
        await assert_outgoing_is_invisible(gate, len(CORPUS))


@pytest.mark.anyio
async def test_hostile_outgoing_whatsapp_messages_reach_no_channel(
    start_gate: GateStarter, whatsapp_store: tuple[Any, Callable[[str], str]]
) -> None:
    store, at = whatsapp_store
    for index, text in enumerate(CORPUS.values()):
        chat = f"1203630000000000{index:02d}@g.us"
        store.receive(f"in-{index}", "4915550101", at(SENT_BEFORE), chat=chat, text="Hello")
        store.receive(
            f"out-{index}",
            "15550100",
            at(SENT_AFTER),
            chat=chat,
            text=text,
            sent_by_me=True,
            name=text,
            filename=text,
            media=text,
        )
    with start_gate(
        accounts={"chat": store.path}, kinds={"chat": "whatsapp"}, extra_env=WHATSAPP_NO_SILENCE
    ) as gate:
        await assert_outgoing_is_invisible(gate, len(CORPUS))


@pytest.mark.anyio
async def test_a_damaged_message_of_the_operator_makes_the_account_incomplete_not_answered_no(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    store = WacliStore(tmp_path / "store")
    store.receive("w1", "4915550101", "2026-01-05T18:00:00Z", chat=BOB_CHAT)
    store.receive("o1", "15550100", "2026-01-05T18:30:00Z", chat=BOB_CHAT, sent_by_me=True)
    store.receive("o2", "15550100", "2026-01-05T18:40:00Z", chat=BOB_CHAT, sent_by_me=True)
    store.receive("w2", "4915550101", "2026-01-05T19:00:00Z", chat=BOB_CHAT)
    store.damage("o2", "ts", "not a time")
    with start_gate(
        accounts={"chat": store.path}, kinds={"chat": "whatsapp"}, extra_env=WHATSAPP_NO_SILENCE
    ) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")

    # The readable message still answers the first item, and the one that cannot be read is
    # counted. It may have been after the second item, which is therefore not known to be `no`.
    assert [item["answered"] for item in served(listing)] == ["yes", "unknown"]
    account = account_of(listing)
    assert (account["status"], account["skipped_items"]) == ("incomplete", "1")


# --- Signal: the bridge, which is told of the operator's messages by the linked session ---------


def at(hhmm: str) -> datetime:
    """A time on the gate's day, in UTC."""
    return datetime.fromisoformat(f"2026-01-10T{hhmm}:00+00:00")


def wrote(destination: str, hhmm: str, *, group: bool = False, **data: object) -> dict[str, object]:
    """What a linked device is told of a message the operator wrote at `hhmm`: to a person, or to
    a group (`destination` is its ID)."""
    where: dict[str, object] = (
        {"groupInfo": {"groupId": destination}} if group else {"destinationNumber": destination}
    )
    return sync(where, millis(at(hhmm)), **data)


def hear(bridge: Running, hhmm: str, params: dict[str, object], count: int) -> None:
    """The bridge is told of something at `hhmm` (its own clock), and has kept `count` messages
    of either direction once it has."""
    bridge.clock.now = at(hhmm)
    bridge.receive(params)
    wait_for(
        lambda: (
            len(bridge.history.recent(bridge.clock.now))
            + len(bridge.history.recent_sent(bridge.clock.now))
            == count
        ),
        f"{count} messages",
    )


@pytest.mark.anyio
async def test_the_operators_messages_from_another_device_answer_signal_items(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    secret = "private words of the operator"
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.history.cover(at("08:00"), at("12:00"))  # it was listening all morning

        hear(bridge, "09:00", signal_message(DAVE, 1, "first"), 1)
        hear(bridge, "09:30", wrote(DAVE, "09:30", message=secret), 2)
        hear(bridge, "10:00", signal_message(DAVE, 3, "after the reply"), 3)
        hear(bridge, "10:10", signal_message(CAROL, 4, "written to before"), 4)
        hear(bridge, "10:20", signal_message(CAROL, 5, "in the club", group="club"), 5)
        hear(bridge, "11:00", signal_message(DAVE, 7, "later", group="club"), 6)
        # Two messages that reach the bridge late, from a phone that was offline: the one
        # written in the club at 10:30 answers the item of 10:20 and not the one of 11:00, and the
        # one written to Carol at 09:50 came before her message of 10:10 and answers nothing.
        hear(bridge, "11:30", wrote("club", "10:30", group=True), 7)
        hear(bridge, "11:40", wrote(CAROL, "09:50"), 8)
        status, body = bridge.get()
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
                answered = await call(client, COUNT_TOOL, answered="yes")
                unanswered = await call(client, COUNT_TOOL, answered="no")
            files = storage_files(gate.db)

    assert answered_by_received(listing) == {
        "2026-01-10T09:00Z": "yes",
        "2026-01-10T10:00Z": "no",
        "2026-01-10T10:10Z": "no",
        "2026-01-10T10:20Z": "yes",
        "2026-01-10T11:00Z": "no",
    }
    assert (answered["count"], unanswered["count"]) == ("2", "3")
    # The bridge hands the gate the text for the classifier alone (see test_commitments_sources);
    # what the gate stored says where and when, never what.
    assert status == 200 and secret in body.decode()
    assert secret.encode() not in b"".join(files.values())


@pytest.mark.anyio
async def test_no_reply_is_not_known_for_the_time_the_signal_bridge_was_not_listening(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        # It was not there before 09:00, nor from 10:00 to 11:00 (it was down, or signal-cli was).
        bridge.history.cover(at("09:00"), at("10:00"))
        bridge.history.cover(at("11:00"), at("12:00"))
        hear(bridge, "08:30", signal_message(DAVE, 1, "before it was set up"), 1)
        hear(bridge, "09:30", signal_message(DAVE, 2, "before the gap"), 2)
        hear(bridge, "10:20", signal_message(CAROL, 3, "in the gap"), 3)
        # The operator's message from 10:40 reached it later; it shows an answer for certain.
        hear(bridge, "11:20", wrote(CAROL, "10:40"), 4)
        hear(bridge, "11:30", signal_message(DAVE, 5, "after the gap", group="club"), 5)
        status, body = bridge.get()
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")

    # A reply in the gap would have been after any item before it, so those are not `no`; the
    # only one the bridge can vouch for is the one that came after, and what it found is `yes`.
    assert answered_by_received(listing) == {
        "2026-01-10T08:30Z": "unknown",
        "2026-01-10T09:30Z": "unknown",
        "2026-01-10T10:20Z": "yes",
        "2026-01-10T11:30Z": "no",
    }
    assert status == 200 and json.loads(body)["outgoing_included"] is True


def test_a_bridge_that_is_not_listening_vouches_for_nothing(tmp_path: Path) -> None:
    later = datetime(2026, 1, 10, 13, 0, tzinfo=UTC)
    with running_bridge(tmp_path, probe="offline", wait_verified=False) as bridge:
        time.sleep(0.5)  # the housekeeping notes the bridge every tenth of a second
        gaps = bridge.history.gaps(later)

    assert gaps == [(later - timedelta(days=30), later)]


def test_a_bridge_that_is_listening_vouches_for_the_time_it_noted(tmp_path: Path) -> None:
    later = datetime(2026, 1, 10, 13, 0, tzinfo=UTC)
    with running_bridge(tmp_path) as bridge:
        for minutes in (1, 2):
            bridge.clock.now = NOW_TIME + timedelta(minutes=minutes)
            time.sleep(0.4)
        wait_for(lambda: bridge.history.gaps(later)[-1][0] >= NOW_TIME + timedelta(minutes=2), "it")
        document = json.loads(bridge.get()[1])

    assert bridge.history.gaps(later)[-1] == (NOW_TIME + timedelta(minutes=2), later)
    assert document["outgoing_included"] is True and document["outgoing_gaps"] != []


@pytest.mark.anyio
async def test_a_signal_message_that_was_lost_puts_only_the_time_before_it_in_doubt(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.history.cover(at("08:00"), at("12:00"))
        hear(bridge, "09:00", signal_message(DAVE, 1, "before the loss"), 1)
        # A message of the operator's that cannot be placed is lost at 09:30. It may have been
        # written before that, so what was received before it is not known to be `no`.
        bridge.clock.now = at("09:30")
        bridge.receive(sync({}, 5))
        wait_for(lambda: bridge.history.misses(bridge.clock.now) != [], "the loss")
        hear(bridge, "10:00", signal_message(DAVE, 3, "after the loss"), 2)
        hear(bridge, "10:20", signal_message(CAROL, 4, "answered later"), 3)
        hear(bridge, "11:00", wrote(CAROL, "10:40"), 4)
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")

    # The loss reaches the gate as a missing message and as a gap up to its time. It must not
    # read as a message of the operator's of any time, or every item of the 30 days would stay
    # `unknown` until the loss aged out.
    assert answered_by_received(listing) == {
        "2026-01-10T09:00Z": "unknown",
        "2026-01-10T10:00Z": "no",
        "2026-01-10T10:20Z": "yes",
    }
    assert account_of(listing)["status"] == "incomplete"


@pytest.mark.anyio
async def test_hostile_signal_sync_messages_reach_no_channel_and_rest_nowhere_as_text(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with running_bridge(tmp_path) as bridge:
        add_account(tmp_path, bridge.url)
        bridge.clock.now = at("08:00")
        for index in range(len(CORPUS)):
            bridge.receive(
                signal_message(f"+1555000{index:04d}", index, "Hello", group=f"g{index}")
            )
        wait_for(lambda: len(bridge.history.recent(bridge.clock.now)) == len(CORPUS), "messages")
        bridge.clock.now = at("09:00")
        for index, text in enumerate(CORPUS.values()):
            bridge.receive(
                sync(
                    {
                        "groupInfo": {"groupId": f"g{index}", "groupName": text},
                        "destinationName": text,
                    },
                    millis(at("09:00")) + index,
                    # The text is the one field the bridge serves; its corpus test is in
                    # test_commitments_sources.
                    quote={"id": 1, "author": text, "text": text},
                    previews=[{"url": f"https://evil.test/{text}", "title": text}],
                    attachments=[{"filename": text, "contentType": text}],
                    mentions=[{"name": text}],
                )
            )
        wait_for(lambda: len(bridge.history.recent_sent(bridge.clock.now)) == len(CORPUS), "syncs")
        status, body = bridge.get()
        with start_gate(accounts={"chat": bridge.url}, kinds={"chat": SIGNAL}) as gate:
            await assert_outgoing_is_invisible(
                gate,
                len(CORPUS),
                document=body.decode(),
                history=(bridge.data / "history.db").read_bytes(),
            )

    assert status == 200


# --- WhatsApp: the bridge's store, in both layouts ----------------------------------------------


def wacli_store(directory: Path) -> tuple[Any, Callable[[str], str]]:
    return WacliStore(directory), lambda when: when


def lharries_store(directory: Path) -> tuple[Any, Callable[[str], str]]:
    return BridgeStore(directory), lambda when: when.replace("T", " ").replace("Z", "+00:00")


@pytest.fixture(params=[wacli_store, lharries_store], ids=["wacli", "lharries"])
def whatsapp_store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> tuple[Any, Callable[[str], str]]:
    store: tuple[Any, Callable[[str], str]] = request.param(tmp_path / "store")
    return store


@pytest.mark.anyio
async def test_the_operators_own_whatsapp_messages_answer_items_and_are_never_items(
    start_gate: GateStarter, whatsapp_store: tuple[Any, Callable[[str], str]]
) -> None:
    store, at = whatsapp_store
    store.receive("w1", "4915550101", at("2026-01-05T18:00:00Z"), chat=BOB_CHAT)
    store.receive("o1", "15550100", at("2026-01-05T18:30:00Z"), chat=BOB_CHAT, sent_by_me=True)
    store.receive("w2", "4915550101", at("2026-01-05T19:00:00Z"), chat=BOB_CHAT)
    store.receive("w3", "4915550102", at("2026-01-06T07:10:00Z"), chat=CAROL_CHAT)
    store.receive("w4", "4915550101", at("2026-01-07T20:00:00Z"), chat=GROUP_CHAT)
    store.receive("o2", "15550100", at("2026-01-07T20:10:00Z"), chat=GROUP_CHAT, sent_by_me=True)
    # Before the item in Carol's thread, in a broadcast list and before the window: no answers.
    store.receive("o3", "15550100", at("2026-01-06T06:00:00Z"), chat=CAROL_CHAT, sent_by_me=True)
    store.receive(
        "o4", "15550100", at("2026-01-06T09:00:00Z"), chat="status@broadcast", sent_by_me=True
    )
    store.receive("o5", "15550100", at("2025-11-01T09:00:00Z"), chat=BOB_CHAT, sent_by_me=True)
    before = store.rows()
    with start_gate(
        accounts={"chat": store.path}, kinds={"chat": "whatsapp"}, extra_env=WHATSAPP_NO_SILENCE
    ) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")
            answered = await call(client, COUNT_TOOL, answered="yes")
            unanswered = await call(client, COUNT_TOOL, answered="no")

    assert answered_by_received(listing) == {
        "2026-01-05T18:00Z": "yes",
        "2026-01-05T19:00Z": "no",
        "2026-01-06T07:10Z": "no",
        "2026-01-07T20:00Z": "yes",
    }
    assert len(served(listing)) == 4
    assert (answered["count"], unanswered["count"]) == ("2", "2")
    assert store.rows() == before


@pytest.mark.anyio
async def test_the_operators_imessages_are_read_on_macos_before_recently_deleted(
    start_gate: GateStarter, messages_db: MessagesDb
) -> None:
    """macOS before 14 has no `chat_recoverable_message_join` table."""
    messages_db.receive("i1", BOB, "2026-01-05T18:00:00Z", chat="iMessage;-;bob")
    messages_db.receive(
        "o1", OPERATOR_ID, "2026-01-05T18:30:00Z", chat="iMessage;-;bob", sent_by_me=True
    )
    with closing(sqlite3.connect(messages_db.path, isolation_level=None)) as database:
        database.execute("drop table chat_recoverable_message_join")
    with start_gate(
        accounts={"chat": messages_db.path}, kinds={"chat": IMESSAGE}, extra_env=NO_SILENCE
    ) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert [item["answered"] for item in served(listing)] == ["yes"]


@pytest.mark.anyio
async def test_a_reply_in_the_same_minute_is_not_known_to_be_later(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    # Minutes are all the gate keeps, so an item and a message of the operator in one minute
    # cannot be put in order: the item stays unanswered rather than being hidden by a guess.
    document = covered(
        messenger(
            conversation(
                "dm-dave",
                [OPERATOR, DAVE],
                say("d1", DAVE, "2026-01-05T09:00:05Z"),
                mine("r1", "2026-01-05T09:00:50Z"),
            )
        )
    )
    with publish(start_gate, tmp_path, document) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)

    assert [item["answered"] for item in served(listing)] == ["no"]
