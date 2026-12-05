"""Acceptance tests of the incremental IMAP read (GLB-1.53).

A read fetches the text only of the messages the gate has not stored yet and refreshes the
read state of the others with one `FLAGS` fetch. Everything is observed through tool calls from
a real client; the IMAP stand-in records what it was asked, by UID. Most tests turn the
classifier off: with a classifier to ask, the background classifier reads the source too.
"""

import dataclasses
from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client

from tests.client import COUNT_TOOL, LIST_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate
from tests.imap_standin import BODY_ITEM, ImapStandIn, Mail, fetch_items, imap_serving, mail
from tests.test_classifier import GOOD, Setup
from tests.test_failures import account_of
from tests.test_imap import ACCOUNT, KINDS, add_account, assert_read_only
from tests.test_queries import call, call_at_once

DEADLINE_VAR = "GLOVEBOX_MAILBOX_READ_DEADLINE_SECONDS"
FLAGS_ONLY = "FLAGS"


def inbox(count: int = 3) -> list[Mail]:
    return [
        mail(
            uid,
            f"Sender {uid} <s{uid}@example.test>",
            f"2026-01-05T{uid // 60:02d}:{uid % 60:02d}:00Z",  # a minute later for each UID
            subject=f"Subject {uid}",
            body=f"Body {uid}.",
        )
        for uid in range(1, count + 1)
    ]


def serving(
    start_gate: GateStarter,
    tmp_path: Path,
    standin: ImapStandIn,
    env: Mapping[str, str],
    kind: str = "imap",
) -> AbstractContextManager[RunningGate]:
    added = add_account(tmp_path, kind, standin.url)
    assert added.returncode == 0, added.stderr
    return start_gate(accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: kind}, extra_env=env)


def text_fetches(standin: ImapStandIn, since: int = 0, until: int | None = None) -> list[int]:
    """The UIDs whose text was asked for by the requests from the `since`-th to the
    `until`-th, or the last."""
    return [
        uid
        for uids, items in standin.requests[since:until]
        if any(BODY_ITEM.match(item) for item in fetch_items(items))
        for uid in uids
    ]


async def read(client: Client) -> dict[str, Any]:
    return await call(client, LIST_TOOL, sort="received_asc")


@pytest.mark.anyio
@pytest.mark.parametrize("kind", KINDS)
async def test_a_second_read_asks_for_no_text_and_only_the_flags_of_what_is_stored(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str], kind: str
) -> None:
    with imap_serving(inbox()) as standin:
        before = standin.flags()
        with serving(start_gate, tmp_path, standin, classifier_off, kind) as gate:
            async with agent_client(gate) as client:
                first = await read(client)
                asked = len(standin.requests)
                second = await read(client)

    assert text_fetches(standin) == [1, 2, 3]  # by the first read alone
    assert standin.requests[asked:] == [([1, 2, 3], FLAGS_ONLY)]
    assert [item["item_handle"] for item in second["items"]] == [
        item["item_handle"] for item in first["items"]
    ]
    assert (account_of(second)["status"], account_of(second)["skipped_items"]) == ("current", "0")
    assert_read_only(standin, before)


@pytest.mark.anyio
async def test_a_change_of_read_state_on_the_server_is_visible_at_the_next_read(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    mails = inbox()
    mails[2].flags.add("\\Seen")
    with imap_serving(mails) as standin:
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                first = await read(client)
                standin.mails[0].flags.add("\\Seen")  # read on another device
                standin.mails[2].flags.discard("\\Seen")  # and marked unread there
                second = await read(client)

    assert [item["read_status"] for item in first["items"]] == ["unread", "unread", "read"]
    assert [item["read_status"] for item in second["items"]] == ["read", "unread", "unread"]
    assert text_fetches(standin) == [1, 2, 3]  # each text once


@pytest.mark.anyio
async def test_a_new_message_is_fetched_and_the_known_ones_are_not(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    with imap_serving(inbox()) as standin:
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                first = await read(client)
                asked = len(standin.requests)
                standin.mails.append(
                    mail(4, "New <new@example.test>", "2026-01-06T10:00:00Z", body="Fresh.")
                )
                second = await read(client)

    assert text_fetches(standin, asked) == [4]
    assert len(second["items"]) == 4
    assert {item["item_handle"] for item in first["items"]} < {
        item["item_handle"] for item in second["items"]
    }


@pytest.mark.anyio
async def test_a_message_that_is_gone_from_the_server_drops_out_of_the_answer(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    with imap_serving(inbox()) as standin:
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                first = await read(client)
                del standin.mails[1]
                second = await read(client)

    assert [item["item_handle"] for item in second["items"]] == [
        first["items"][0]["item_handle"],
        first["items"][2]["item_handle"],
    ]


@pytest.mark.anyio
async def test_a_message_older_than_the_window_is_not_fetched_in_full(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    """The server search starts a day early; what falls in that day is dropped by its time,
    before its text is asked for, and so is not asked for again at every read."""
    mails = [
        mail(1, "Old <old@example.test>", "2025-12-10T20:00:00Z", body="Too old."),
        *inbox()[1:],
    ]
    with imap_serving(mails) as standin:
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                listing = await read(client)

    assert text_fetches(standin) == [2, 3]
    assert len(listing["items"]) == 2
    assert account_of(listing)["skipped_items"] == "0"


@pytest.mark.anyio
async def test_a_changed_uidvalidity_makes_a_full_read(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    with imap_serving(inbox()) as standin:
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                first = await read(client)
                asked = len(standin.requests)
                standin.uidvalidity += 1  # the server renumbered the mailbox
                second = await read(client)

    assert text_fetches(standin, asked) == [1, 2, 3]
    assert len(second["items"]) == 3
    # Nothing is known across a renumbering: the messages are new items.
    assert not {item["item_handle"] for item in first["items"]} & {
        item["item_handle"] for item in second["items"]
    }


@pytest.mark.anyio
async def test_a_first_read_that_runs_out_of_time_keeps_what_it_fetched_and_the_next_continues(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    with imap_serving(inbox(250)) as standin:
        standin.fetch_delay = 0.2  # a batch of a hundred takes 0.4 s, the read has 1 s
        env = {**classifier_off, DEADLINE_VAR: "1"}
        with serving(start_gate, tmp_path, standin, env) as gate:
            async with agent_client(gate) as client:
                answers = []
                for _ in range(8):
                    answers.append(await call_at_once(client, COUNT_TOOL))
                    if answers[-1]["error"] == "none":
                        break

    assert answers[0]["error"] == "source_unavailable"
    assert account_of(answers[0])["status"] == "stale"
    assert answers[-1]["error"] == "none"
    assert answers[-1]["count"] == "250"
    assert account_of(answers[-1])["status"] == "current"
    # The first batch, the newest messages, was kept by the read that ran out of time: the
    # reads after it did not ask for it again.
    asked = text_fetches(standin)
    assert set(asked[:100]) == set(range(151, 251))
    assert [asked.count(uid) for uid in range(151, 251)] == [1] * 100


@pytest.mark.anyio
async def test_a_read_that_runs_out_of_time_in_the_message_by_message_retry_keeps_what_it_got(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    """A batch the library cannot parse is retried a message at a time. The messages that
    retry has read when the time is up are kept like those of a finished batch, so the next
    read does not fetch their text again."""
    mails = inbox(12)
    mails[0] = dataclasses.replace(mails[0], structure=b"(((((")  # the batch cannot be parsed
    with imap_serving(mails) as standin:
        standin.fetch_delay = 0.1  # a message of the retry takes 0.2 s, the read has 1 s
        env = {**classifier_off, DEADLINE_VAR: "1"}
        with serving(start_gate, tmp_path, standin, env) as gate:
            async with agent_client(gate) as client:
                answers = []
                ends = [0]  # how many requests the stand-in had when each read was over
                for _ in range(10):
                    answers.append(await call_at_once(client, COUNT_TOOL))
                    ends.append(len(standin.requests))
                    if answers[-1]["error"] == "none":
                        break

    assert answers[0]["error"] == "source_unavailable"
    assert answers[-1]["error"] == "none"
    assert answers[-1]["count"] == "11"  # all but the one the library cannot parse
    assert account_of(answers[-1])["skipped_items"] == "1"
    reads = [text_fetches(standin, start, end) for start, end in zip(ends, ends[1:], strict=False)]
    assert len(reads) > 1  # the first read was cut off inside the retry, and had read some
    assert set().union(*reads) == set(range(2, 13))
    # Of the messages one read asked for, all but the last were read in full and kept: only
    # the one the time ran out on may be asked for again by the next read.
    for before, after in zip(reads, reads[1:], strict=False):
        assert not set(before[:-1]) & set(after)


@pytest.mark.anyio
async def test_the_classifier_is_given_the_text_of_the_items_that_wait_and_of_no_others(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """A read leaves the stored items as they are, so the background classifier fetches the
    text of the ones that wait itself: a new message costs one text, and nothing more is
    fetched once it is classified. The scripted stub answers every text that holds "Body"."""
    setup = Setup(tmp_path)
    setup.rule("Body", GOOD)
    with imap_serving(inbox()) as standin:
        with serving(start_gate, tmp_path, standin, setup.env()) as gate:
            async with agent_client(gate) as client:
                first = await read(client)
                asked = len(standin.requests)
                standin.mails.append(
                    mail(4, "New <new@example.test>", "2026-01-06T10:00:00Z", body="Body 4.")
                )
                second = await read(client)

    assert [item["classification_status"] for item in first["items"]] == ["classified"] * 3
    # The read fetches the new message, and so does the classifier, for the one item waiting.
    assert text_fetches(standin, asked) == [4, 4]
    assert [item["classification_status"] for item in second["items"]] == ["classified"] * 4


@pytest.mark.anyio
async def test_a_change_of_classifier_configuration_does_not_make_the_stored_messages_new(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    """The messages stay known: only the classifier, which needs the text to classify them
    again, fetches it, and a read does not."""
    setup = Setup(tmp_path)
    setup.rule("Body", GOOD)
    with imap_serving(inbox()) as standin:
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                first = await read(client)
        asked = len(standin.requests)
        with start_gate(  # the same database, restarted with another classifier configuration
            accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: "imap"}, extra_env=setup.env()
        ) as gate:
            async with agent_client(gate) as client:
                second = await read(client)

    assert [item["classification_status"] for item in first["items"]] == ["unavailable"] * 3
    assert [item["classification_status"] for item in second["items"]] == ["classified"] * 3
    assert text_fetches(standin, asked) == [1, 2, 3]  # once, by the classifier
    assert [item["item_handle"] for item in second["items"]] == [
        item["item_handle"] for item in first["items"]
    ]


@pytest.mark.anyio
async def test_a_mailbox_too_large_for_one_read_is_classified_over_several(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """The classifier's own fetch of the text that waits runs out of time too, and keeps what
    it got: it is never stuck at the same newest messages."""
    setup = Setup(tmp_path)
    setup.rule("Body", GOOD)
    with imap_serving(inbox(250)) as standin:
        standin.fetch_delay = 0.2
        env = {**setup.env(), DEADLINE_VAR: "1"}
        with serving(start_gate, tmp_path, standin, env) as gate:
            async with agent_client(gate) as client:
                for _ in range(40):
                    answer = await call_at_once(client, COUNT_TOOL, classification_status="pending")
                    if answer["error"] == "none" and answer["count"] == "0":
                        break
                    await anyio.sleep(0.5)
                listing = await call_at_once(client, COUNT_TOOL, classification_status="classified")

    assert listing["count"] == "250"
