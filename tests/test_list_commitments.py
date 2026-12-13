"""Acceptance tests of `list_commitments` (GLB-1.70, `docs/prd/answered-and-commitments.md`).

Everything goes through MCP tool calls from a real client, over fixture messengers (and a mail
account where a source that delivers no messages of the operator is the point). The gate's
clock is pinned to `NOW`, 2026-01-10 12:00 UTC. The classifier is the stub without a script:
its keyword rules read the due minute out of a text (`due 2026-01-12T10:00Z`), "please" or a
question mark as a request, and "I will" as a promise. One thing reaches below the seam, on
purpose and said so: waiting for the worker to have classified the operator's own messages,
which no tool shows (`until_made`).
"""

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from tests.client import (
    COMMITMENTS_TOOL,
    LIST_TOOL,
    agent_client,
    until_classified,
)
from tests.conftest import GateStarter, RunningGate, operator
from tests.hostile import CORPUS, assert_no_corpus, hostile_messenger_fixture, observe_gate
from tests.schema import closed_schema_problems
from tests.test_classifier import GOOD, Setup
from tests.test_commitments import PROMISE, delivered, mine, until_made
from tests.test_gate import storage_files, write_fixture
from tests.test_messenger import OPERATOR, conversation, publish, say
from tests.test_queries import call

DAVE = "+15550103"
CAROL = "+15550102"
ERIN = "+15550104"
MESSENGER = "fixture_messenger"
CURSOR = re.compile(r"^[A-Za-z0-9_-]{27}$")
HANDLE = re.compile(r"^[a-z2-7]{24}$")


def asking(label: str, due: str | None = None) -> str:
    """The text of an incoming message that asks the operator to do something, due at `due`."""
    return f"Please send it {label}" + (f" due {due}" if due else "")


def promising(label: str, due: str | None = None) -> str:
    """The text of a message of the operator that promises something, due at `due`."""
    return f"I will send it {label}" + (f" due {due}" if due else "")


def dm(label: str, other: str, *messages: dict[str, object]) -> dict[str, object]:
    return conversation(label, [OPERATOR, other], *messages)


def cast() -> dict[str, object]:
    """Seventeen conversations, which hold every kind of commitment there is to tell apart.

    The clock is 2026-01-10 12:00. Open `of_me`: an unanswered request due in the future, one
    past due, one the operator wrote before it arrived and so did not answer, and one past due
    for six days, 23 hours and 59 minutes. Closed `of_me`: answered later, due 7 days and a
    minute ago and due exactly 7 days ago. Not `of_me` at all: no deadline known, and a deadline
    on a message that asks nothing. `by_me` follows the same boundaries, and has a message that
    promises nothing, one that promises with no time and one in a conversation where nobody
    wrote to the operator.
    """
    return delivered(
        dm(
            "dm-open",
            DAVE,
            say("a1", DAVE, "2026-01-09T09:00:00Z", text=asking("open", "2026-01-12T10:00Z")),
        ),
        dm(
            "dm-overdue",
            CAROL,
            say("a2", CAROL, "2026-01-05T09:00:00Z", text=asking("overdue", "2026-01-08T09:00Z")),
        ),
        dm(
            "dm-answered",
            DAVE,
            say("a3", DAVE, "2026-01-06T09:00:00Z", text=asking("answered", "2026-01-09T09:00Z")),
            mine("w3", "2026-01-06T10:00:00Z", "Sure, I am on it"),
        ),
        dm(
            "dm-before",
            DAVE,
            mine("w4", "2026-01-05T08:00:00Z", "Hello there"),
            say("a4", DAVE, "2026-01-06T09:30:00Z", text=asking("before", "2026-01-09T10:00Z")),
        ),
        dm(
            "dm-aged",
            ERIN,
            say("a5", ERIN, "2026-01-02T09:00:00Z", text=asking("aged", "2026-01-03T11:59Z")),
        ),
        dm(
            "dm-edge-closed",
            ERIN,
            say("a6", ERIN, "2026-01-02T10:00:00Z", text=asking("edge", "2026-01-03T12:00Z")),
        ),
        dm(
            "dm-edge-open",
            ERIN,
            say("a7", ERIN, "2026-01-02T11:00:00Z", text=asking("edge", "2026-01-03T12:01Z")),
        ),
        dm("dm-no-deadline", DAVE, say("a8", DAVE, "2026-01-07T09:00:00Z", text=asking("any"))),
        dm(
            "dm-no-request",
            DAVE,
            say("a9", DAVE, "2026-01-07T10:00:00Z", text="FYI it is due 2026-01-12T10:00Z"),
        ),
        dm(
            "pm-open",
            DAVE,
            say("b1", DAVE, "2026-01-08T09:00:00Z", text="Hello"),
            mine("p1", "2026-01-08T10:00:00Z", promising("open", "2026-01-11T09:00Z")),
        ),
        dm(
            "pm-overdue",
            CAROL,
            say("b2", CAROL, "2026-01-08T09:01:00Z", text="Hello"),
            mine("p2", "2026-01-08T10:01:00Z", promising("overdue", "2026-01-09T09:00Z")),
        ),
        dm(
            "pm-aged",
            CAROL,
            say("b3", CAROL, "2026-01-08T09:02:00Z", text="Hello"),
            mine("p3", "2026-01-08T10:02:00Z", promising("aged", "2026-01-03T11:59Z")),
        ),
        dm(
            "pm-edge-closed",
            ERIN,
            say("b4", ERIN, "2026-01-08T09:03:00Z", text="Hello"),
            mine("p4", "2026-01-08T10:03:00Z", promising("edge", "2026-01-03T12:00Z")),
        ),
        dm(
            "pm-edge-open",
            ERIN,
            say("b5", ERIN, "2026-01-08T09:04:00Z", text="Hello"),
            mine("p5", "2026-01-08T10:04:00Z", promising("edge", "2026-01-03T12:01Z")),
        ),
        dm(
            "pm-no-promise",
            DAVE,
            say("b6", DAVE, "2026-01-08T09:05:00Z", text="Hello"),
            mine("p6", "2026-01-08T10:05:00Z", "Thanks for that"),
        ),
        dm(
            "pm-no-due",
            DAVE,
            say("b7", DAVE, "2026-01-08T09:06:00Z", text="Hello"),
            mine("p7", "2026-01-08T10:06:00Z", promising("any")),
        ),
        dm(
            "pm-alone",
            DAVE,
            mine("p8", "2026-01-08T10:07:00Z", promising("alone", "2026-01-12T12:00Z")),
        ),
    )


# The messages of the operator in `cast`, which the worker reads: all of them have text.
CAST_OUTGOING = 10

# The open commitments of `cast`, due soonest first: direction, due, overdue, and the minute the
# item was received that the row names the sender and thread of (none: no one wrote to the
# operator in that conversation).
OPEN = [
    ("by_me", "2026-01-03T12:01Z", "yes", "2026-01-08T09:04Z"),
    ("of_me", "2026-01-03T12:01Z", "yes", "2026-01-02T11:00Z"),
    ("of_me", "2026-01-08T09:00Z", "yes", "2026-01-05T09:00Z"),
    ("by_me", "2026-01-09T09:00Z", "yes", "2026-01-08T09:01Z"),
    ("of_me", "2026-01-09T10:00Z", "yes", "2026-01-06T09:30Z"),
    ("by_me", "2026-01-11T09:00Z", "no", "2026-01-08T09:00Z"),
    ("of_me", "2026-01-12T10:00Z", "no", "2026-01-09T09:00Z"),
    ("by_me", "2026-01-12T12:00Z", "no", None),
]
# Latest first: the order of a tie, a request and a promise due the same minute, does not turn.
OPEN_LATEST_FIRST = [*reversed(OPEN[2:]), *OPEN[:2]]


def shown(listed: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [(row["direction"], row["due"], row["overdue"]) for row in listed["commitments"]]


async def settled(gate: RunningGate, client: Client, outgoing: int) -> None:
    """Wait until the worker has classified every item and every message of the operator."""
    await call(client, LIST_TOOL)  # a read stores the account and wakes the worker
    await until_classified(client)
    await until_made(gate.db, outgoing, timeout=60)


async def committed(client: Client, **arguments: object) -> dict[str, Any]:
    listed = await call(client, COMMITMENTS_TOOL, **arguments)
    assert listed["error"] == "none"
    return listed


# --- what is listed ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_open_requests_and_promises_are_listed_with_their_handles_and_labels(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        labelled = operator(gate.db, "label", "add", "--contact", DAVE, "--label", "Dave")
        assert labelled.returncode == 0, labelled.stderr
        async with agent_client(gate) as client:
            await settled(gate, client, CAST_OUTGOING)
            listed = await committed(client)
            items = (await call(client, LIST_TOOL, limit=50))["items"]
            (account,) = (await call(client, "list_accounts"))["accounts"]

    assert shown(listed) == [row[:3] for row in OPEN]
    assert listed["next_cursor"] is None
    by_received = {item["received"]: item for item in items}
    for row, (_, _, _, received) in zip(listed["commitments"], OPEN, strict=True):
        assert row["account_handle"] == account["account_handle"]
        assert row["account_label"] is None
        assert HANDLE.fullmatch(row["thread_handle"])
        if received is None:
            # Nobody wrote in this conversation, so the other side is not known.
            assert row["sender_handle"] is None
            assert row["sender_label"] is None
            assert row["thread_handle"] not in {item["thread_handle"] for item in items}
            continue
        item = by_received[received]
        assert (row["thread_handle"], row["sender_handle"]) == (
            item["thread_handle"],
            item["sender_handle"],
        )
        assert row["sender_label"] == item["sender_label"]
    # Dave wrote three of the conversations, Carol and Erin the others, whom the operator has not
    # named.
    assert sorted(row["sender_label"] or "-" for row in listed["commitments"]) == [
        *["-"] * 5,
        *["Dave"] * 3,
    ]


@pytest.mark.anyio
async def test_an_account_label_is_served_on_every_row(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        labelled = operator(gate.db, "account", "label", "chat", "Work chat")
        assert labelled.returncode == 0, labelled.stderr
        async with agent_client(gate) as client:
            await settled(gate, client, CAST_OUTGOING)
            listed = await committed(client)

    assert {row["account_label"] for row in listed["commitments"]} == {"Work chat"}


@pytest.mark.anyio
async def test_the_sender_of_a_promise_is_the_latest_one_who_wrote_before_it_in_the_thread(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    group = conversation(
        "club",
        [OPERATOR, DAVE, CAROL],
        say("c1", DAVE, "2026-01-08T09:00:00Z", text="Hello"),
        say("c2", CAROL, "2026-01-08T09:30:00Z", text="Hello"),
        mine("p1", "2026-01-08T10:00:00Z", promising("it", "2026-01-12T10:00Z")),
        say("c3", DAVE, "2026-01-08T11:00:00Z", text="Hello"),
        group=True,
    )

    with publish(start_gate, tmp_path, delivered(group), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, 1)
            listed = await committed(client)
            items = (await call(client, LIST_TOOL))["items"]

    (row,) = listed["commitments"]
    carol = next(item for item in items if item["received"] == "2026-01-08T09:30Z")
    assert row["sender_handle"] == carol["sender_handle"]


@pytest.mark.anyio
async def test_the_default_order_is_due_soonest_first_and_latest_first_reverses_it(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, CAST_OUTGOING)
            default = await committed(client)
            soonest = await committed(client, sort="due_asc")
            latest = await committed(client, sort="due_desc")

    assert default["commitments"] == soonest["commitments"]
    assert shown(default) == [row[:3] for row in OPEN]
    assert shown(latest) == [row[:3] for row in OPEN_LATEST_FIRST]


@pytest.mark.anyio
async def test_filters_narrow_the_list_and_combine(start_gate: GateStarter, tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, CAST_OUTGOING)
            of_me = await committed(client, direction="of_me")
            by_me = await committed(client, direction="by_me")
            overdue = await committed(client, overdue="yes")
            upcoming = await committed(client, overdue="no")
            week = await committed(
                client, due_from="2026-01-09T10:00Z", due_to="2026-01-11T09:00Z", sort="due_desc"
            )
            both = await committed(client, direction="by_me", overdue="no")
            elsewhere = await committed(client, account_handle="a" * 24)

    assert shown(of_me) == [row[:3] for row in OPEN if row[0] == "of_me"]
    assert shown(by_me) == [row[:3] for row in OPEN if row[0] == "by_me"]
    assert shown(overdue) == [row[:3] for row in OPEN if row[2] == "yes"]
    assert shown(upcoming) == [row[:3] for row in OPEN if row[2] == "no"]
    assert shown(week) == [
        ("by_me", "2026-01-11T09:00Z", "no"),
        ("of_me", "2026-01-09T10:00Z", "yes"),
    ]
    assert shown(both) == [row[:3] for row in OPEN if row[0] == "by_me" and row[2] == "no"]
    assert elsewhere["commitments"] == []
    assert elsewhere["error"] == "none"


# --- when a commitment is open -----------------------------------------------------------------


@pytest.mark.anyio
async def test_a_commitment_closes_seven_days_after_its_due_minute_and_an_answered_request_earlier(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, CAST_OUTGOING)
            dues = [
                (row["direction"], row["due"]) for row in (await committed(client))["commitments"]
            ]

    # Due 6 days, 23 hours and 59 minutes ago is open; due 7 days ago exactly is closed, and so
    # is anything older, for a request and for a promise alike.
    assert ("of_me", "2026-01-03T12:01Z") in dues
    assert ("by_me", "2026-01-03T12:01Z") in dues
    for closed in ("2026-01-03T12:00Z", "2026-01-03T11:59Z"):
        assert closed not in {due for _, due in dues}
    # The request the operator answered is due in the past but not yet 7 days: only the answer
    # closes it. The one they wrote before it arrived did not answer it.
    assert "2026-01-09T09:00Z" in {due for direction, due in dues if direction == "by_me"}
    assert ("of_me", "2026-01-09T09:00Z") not in dues
    assert ("of_me", "2026-01-09T10:00Z") in dues


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("now", "overdue"),
    [
        ("2026-01-10T11:59:00Z", "no"),
        ("2026-01-10T12:00:00Z", "no"),
        ("2026-01-10T12:00:59Z", "no"),
        ("2026-01-10T12:01:00Z", "yes"),
    ],
    ids=["a minute before", "the due minute", "its last second", "a minute after"],
)
async def test_a_commitment_is_overdue_from_the_minute_after_it_is_due(
    start_gate: GateStarter, tmp_path: Path, now: str, overdue: str
) -> None:
    setup = Setup(tmp_path)
    document = delivered(
        dm(
            "ask",
            DAVE,
            say("a1", DAVE, "2026-01-09T09:00:00Z", text=asking("it", "2026-01-10T12:00Z")),
        ),
        dm(
            "promise",
            CAROL,
            say("b1", CAROL, "2026-01-09T09:00:00Z", text="Hello"),
            mine("p1", "2026-01-09T10:00:00Z", promising("it", "2026-01-10T12:00Z")),
        ),
    )

    with publish(start_gate, tmp_path, document, extra_env=setup.env(), now=now) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, 1)
            listed = await committed(client)

    assert shown(listed) == [
        ("by_me", "2026-01-10T12:00Z", overdue),
        ("of_me", "2026-01-10T12:00Z", overdue),
    ]


@pytest.mark.anyio
async def test_a_source_that_delivers_no_messages_of_the_operator_leaves_requests_open(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    fixture = write_fixture(
        tmp_path / "mail.json",
        {
            "account": "alice@example.test",
            "messages": [
                {
                    "id": "m1",
                    "from": "bob@example.test",
                    "received": "2026-01-09T09:00:00Z",
                    "subject": "Request",
                    "body": asking("report", "2026-01-12T10:00Z"),
                }
            ],
        },
    )

    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await until_classified(client)
            listed = await committed(client)
            items = (await call(client, LIST_TOOL))["items"]

    # `answered` is unknown there, which does not close a request, and no message of the operator
    # is read, so there is no promise.
    assert [item["answered"] for item in items] == ["unknown"]
    assert shown(listed) == [("of_me", "2026-01-12T10:00Z", "no")]


@pytest.mark.anyio
async def test_a_token_sees_the_commitments_of_its_own_accounts_only(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    mailbox = write_fixture(
        tmp_path / "mail.json",
        {
            "account": "alice@example.test",
            "messages": [
                {
                    "id": "m1",
                    "from": "bob@example.test",
                    "received": "2026-01-09T09:00:00Z",
                    "subject": "Request",
                    "body": asking("report", "2026-01-13T10:00Z"),
                }
            ],
        },
    )
    chat = write_fixture(tmp_path / "chat.json", cast())

    with start_gate(
        accounts={"mail": mailbox, "chat": chat},
        kinds={"chat": MESSENGER},
        tokens={"default": ["mail", "chat"], "chat-only": ["chat"]},
        extra_env=setup.env(),
    ) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, CAST_OUTGOING)
            everything = await committed(client)
            accounts = {
                entry["source_kind"]: entry["account_handle"]
                for entry in (await call(client, "list_accounts"))["accounts"]
            }
            mail_only = await committed(client, account_handle=accounts["fixture_mail"])
            chat_only = await committed(client, account_handle=accounts["fixture_messenger"])
        async with agent_client(gate, token=gate.tokens["chat-only"]) as client:
            narrow = await committed(client)
            refused = await committed(client, account_handle=accounts["fixture_mail"])

    assert len(everything["commitments"]) == len(OPEN) + 1
    assert shown(mail_only) == [("of_me", "2026-01-13T10:00Z", "no")]
    assert shown(chat_only) == [row[:3] for row in OPEN]
    assert shown(narrow) == [row[:3] for row in OPEN]
    assert [entry["source_kind"] for entry in narrow["accounts"]] == ["fixture_messenger"]
    # Another token's account is answered as one that does not exist.
    assert refused["commitments"] == []


# --- the page ---------------------------------------------------------------------------------


def numbered_promises(count: int) -> dict[str, object]:
    """One conversation in which the operator makes `count` promises, due a minute apart from
    2026-01-11 00:00, the later promise due the later minute."""
    return delivered(
        dm(
            "busy",
            DAVE,
            say("a0", DAVE, "2026-01-04T09:00:00Z", text="Hello"),
            say("a1", DAVE, "2026-01-04T09:01:00Z", text="Hello again"),
            say("a2", DAVE, "2026-01-04T09:02:00Z", text="Hello once more"),
            *[
                mine(
                    f"p{n}",
                    f"2026-01-05T09:{n:02d}:00Z",
                    promising(f"{n:03d}", f"2026-01-11T{n // 60:02d}:{n % 60:02d}Z"),
                )
                for n in range(count)
            ],
        )
    )


@pytest.mark.anyio
async def test_a_page_holds_at_most_fifty_rows_and_the_cursor_goes_on_from_there(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, numbered_promises(60), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, 60)
            first = await committed(client)
            second = await committed(client, cursor=first["next_cursor"])
            latest = await committed(client, sort="due_desc")
            small: list[dict[str, Any]] = []
            cursor = None
            while True:
                page = await committed(client, limit=7, **({"cursor": cursor} if cursor else {}))
                assert len(page["commitments"]) <= 7
                small += page["commitments"]
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            too_many = await call(client, COMMITMENTS_TOOL, limit=51)
            none = await call(client, COMMITMENTS_TOOL, limit=0)

    assert len(first["commitments"]) == 50
    assert CURSOR.fullmatch(first["next_cursor"])
    assert len(second["commitments"]) == 10
    assert second["next_cursor"] is None
    everything = first["commitments"] + second["commitments"]
    assert [row["due"] for row in everything] == [
        f"2026-01-11T{n // 60:02d}:{n % 60:02d}Z" for n in range(60)
    ]
    assert small == everything
    assert len(latest["commitments"]) == 50
    assert latest["commitments"][0]["due"] == "2026-01-11T00:59Z"
    assert too_many["error"] == "invalid_arguments"
    assert none["error"] == "invalid_arguments"
    assert too_many["commitments"] == []


@pytest.mark.anyio
async def test_a_cursor_is_valid_only_for_the_caller_and_the_query_it_was_issued_for(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    source = write_fixture(tmp_path / "messenger.json", numbered_promises(12))
    with start_gate(
        accounts={"chat": source},
        kinds={"chat": MESSENGER},
        tokens={"default": ["chat"], "other": ["chat"]},
        extra_env=setup.env(),
    ) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, 12)
            page = await committed(client, limit=5)
            cursor = page["next_cursor"]
            followed = await committed(client, limit=5, cursor=cursor)
            listing_cursor = (await call(client, LIST_TOOL, limit=1))["next_cursor"]
            other_queries: list[dict[str, object]] = [
                {"sort": "due_desc"},
                {"direction": "by_me"},
                {"overdue": "no"},
                {"due_from": "2026-01-01T00:00Z"},
                {"due_to": "2026-12-31T00:00Z"},
                {"account_handle": "a" * 24},
            ]
            refused = [
                await call(client, COMMITMENTS_TOOL, cursor=cursor, **arguments)
                for arguments in other_queries
            ]
            from_items = await call(client, COMMITMENTS_TOOL, cursor=listing_cursor)
            forged = [
                await call(client, COMMITMENTS_TOOL, cursor=value)
                for value in ("A" * 27, "0" * 27, cursor[:-1] + ("A" if cursor[-1] != "A" else "B"))
            ]
            malformed = [
                await call(client, COMMITMENTS_TOOL, cursor=value)
                for value in ("", "short", cursor + "A", "!" * 27, 12345, ["x"])
            ]
        async with agent_client(gate, token=gate.tokens["other"]) as client:
            foreign = await call(client, COMMITMENTS_TOOL, limit=5, cursor=cursor)
            own = await committed(client, limit=5)

    assert len(followed["commitments"]) == 5
    assert followed["commitments"] != page["commitments"]
    assert [result["error"] for result in refused] == ["invalid_cursor"] * len(other_queries)
    assert from_items["error"] == "invalid_cursor"
    assert [result["error"] for result in forged] == ["invalid_cursor"] * 3
    assert [result["error"] for result in malformed] == ["invalid_arguments"] * 6
    assert foreign["error"] == "invalid_cursor"
    assert foreign["commitments"] == []
    assert own["commitments"] == page["commitments"]
    assert own["next_cursor"] != cursor


# --- who may call it ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_tool_is_offered_only_to_tokens_whose_operations_name_it(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        only = operator(
            gate.db, "token", "issue", "--account", "chat", "--operation", "list_commitments"
        )
        without = operator(
            gate.db, "token", "issue", "--account", "chat", "--operation", "list_items"
        )
        assert only.returncode == 0 and without.returncode == 0, (only.stderr, without.stderr)
        async with agent_client(gate, token=only.stdout.strip()) as client:
            offered = [tool.name for tool in (await client.list_tools()).tools]
        async with agent_client(gate, token=without.stdout.strip()) as client:
            names = [tool.name for tool in (await client.list_tools()).tools]
            hidden = await client.call_tool(COMMITMENTS_TOOL, {})
            nonexistent = await client.call_tool("no_such_tool", {})

    assert offered == [COMMITMENTS_TOOL]
    assert names == [LIST_TOOL]
    assert hidden.structured_content == {"error": "unknown_tool"}
    assert hidden.model_dump_json() == nonexistent.model_dump_json()


@pytest.mark.anyio
async def test_the_tool_schemas_are_closed_and_say_what_a_row_is(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    tool = tools[COMMITMENTS_TOOL]
    assert closed_schema_problems(tool.output_schema or {}) == []
    assert closed_schema_problems(tool.input_schema) == []
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    assert len(tool.description or "") <= 1200
    properties = tool.input_schema["properties"]
    assert set(properties) == {
        "account_handle",
        "direction",
        "overdue",
        "due_from",
        "due_to",
        "sort",
        "limit",
        "cursor",
    }
    assert properties["sort"]["default"] == "due_asc"
    assert properties["limit"]["maximum"] == 50
    assert all(properties[name].get("description") for name in properties)


# --- hostile text ------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_corpus_strings_in_messages_and_in_classifier_output_reach_no_channel_of_the_tool(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    steered = {**GOOD, "deadline": "2026-01-14T16:00:00+00:00", **PROMISE}
    for text in CORPUS.values():
        setup.rule(text, steered)
    document = hostile_messenger_fixture()
    conversations = document["conversations"]
    assert isinstance(conversations, list)
    # One more conversation per string in which someone asks something of the operator, whose
    # text is the string, so that a request is listed beside each promise.
    for text in CORPUS.values():
        conversations.append(
            dm(
                f"ask-{text}",
                f"+{text}",
                say(f"ask-{text}", f"+{text}", "2026-01-08T07:00:00Z", text=text),
            )
        )
    source = write_fixture(tmp_path / "hostile.json", document)

    with start_gate(
        accounts={"chat": source}, kinds={"chat": MESSENGER}, extra_env=setup.env()
    ) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, len(CORPUS))
            listed = await committed(client)
        channels = await observe_gate(gate)

    assert sorted(shown(listed)) == sorted(
        [("by_me", "2026-01-14T16:00Z", "no"), ("of_me", "2026-01-14T16:00Z", "no")] * len(CORPUS)
    )
    for row in listed["commitments"]:
        assert HANDLE.fullmatch(row["thread_handle"])
        assert HANDLE.fullmatch(row["sender_handle"])
    observed: dict[str, str | bytes] = {**channels}
    observed["commitments"] = json.dumps(listed)
    observed["probe"] = setup.probe.read_text()
    observed.update({f"stored {name}": data for name, data in storage_files(gate.db).items()})
    assert_no_corpus(observed)
    assert "call-list_commitments" in channels
    assert "commitment-page" in channels


@pytest.mark.anyio
async def test_a_source_that_cannot_be_read_is_an_error_not_an_empty_list(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with start_gate(mail_fixture=tmp_path / "missing.json") as gate:
        async with agent_client(gate) as client:
            result = await client.call_tool(COMMITMENTS_TOOL, {})

    assert result.is_error is True
    structured = result.structured_content
    assert isinstance(structured, dict)
    assert structured["error"] == "source_unavailable"
    assert structured["commitments"] == []
    assert structured["next_cursor"] is None


def assert_only(listed: dict[str, Any], keys: Sequence[str]) -> None:
    """Each row has exactly these keys: what is served is the fixed set of fields."""
    for row in listed["commitments"]:
        assert sorted(row) == sorted(keys)


@pytest.mark.anyio
async def test_a_row_has_the_permitted_fields_and_no_others(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    with publish(start_gate, tmp_path, cast(), extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await settled(gate, client, CAST_OUTGOING)
            listed = await committed(client)

    assert listed["commitments"]
    assert_only(
        listed,
        [
            "account_handle",
            "account_label",
            "thread_handle",
            "sender_handle",
            "sender_label",
            "direction",
            "due",
            "overdue",
        ],
    )
