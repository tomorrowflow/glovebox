"""Acceptance tests of the incremental IMAP read (GLB-1.53).

A read fetches the text only of the messages the gate has not stored yet and refreshes the
read state of the others with flags-only fetches. Everything is observed through tool calls from
a real client; the IMAP stand-in records what it was asked, by UID. Most tests turn the
classifier off: with a classifier to ask, the background classifier reads the source too.
"""

import dataclasses
from collections.abc import Callable, Mapping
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
from tests.test_imap import (
    ACCOUNT,
    ICLOUD_HEADER,
    KINDS,
    add_account,
    assert_read_only,
    long_text_mail,
)
from tests.test_queries import call, call_at_once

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


def text_fetches(
    standin: ImapStandIn, since: int = 0, until: int | None = None, only_one: bool = False
) -> list[int]:
    """The UIDs whose text was asked for by the requests from the `since`-th to the
    `until`-th, or the last; with `only_one`, by requests for one message alone."""
    return [
        uid
        for uids, items in standin.requests[since:until]
        if any(BODY_ITEM.match(item) for item in fetch_items(items))
        and (len(uids) == 1 or not only_one)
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
        standin.cut_texts_after = 1  # each read gets the text of one batch of a hundred
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                answers = []
                for _ in range(8):
                    answers.append(await call_at_once(client, COUNT_TOOL))
                    if answers[-1]["error"] == "none":
                        break

    assert len(answers) == 3  # batches of 100, 100 and 50: two reads are cut off, the third ends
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


def malformed_batch(mails: list[Mail]) -> int:
    """Make the batch one the library cannot parse. The message is lost: one skip."""
    mails[0] = dataclasses.replace(mails[0], structure=b"(((((")
    return 1


def oversized_literal(mails: list[Mail]) -> int:
    """Make a message longer than its `RFC822.SIZE` says, which the connection will not take
    in with the batch. The message is read alone, as a range: no skip."""
    mails[0] = long_text_mail(1, "TAIL")
    mails[0].claimed_size = 100
    return 0


def mis_sized_literal(mails: list[Mail]) -> int:
    """Make a message that iCloud's mis-sized literal breaks the connection on. The message
    is lost: one skip."""
    mails[0].added_header = ICLOUD_HEADER
    mails[0].unsizable = True
    return 1


FALLBACKS = {
    "a response the library cannot parse": malformed_batch,
    "a literal longer than its size says": oversized_literal,
    "iCloud's mis-sized literal": mis_sized_literal,
}


@pytest.mark.anyio
@pytest.mark.parametrize("breaker", FALLBACKS.values(), ids=FALLBACKS.keys())
async def test_a_read_that_runs_out_of_time_in_a_retry_keeps_what_it_got(
    start_gate: GateStarter,
    tmp_path: Path,
    classifier_off: dict[str, str],
    breaker: Callable[[list[Mail]], int],
) -> None:
    """A batch that breaks is read again a message at a time. The messages that retry has read
    when the read is cut off are kept like those of a finished batch, so the next read does not
    fetch their text again. The oldest message is the one that breaks the batch, so every
    read goes through the retry until it has come to it. The stand-in cuts each read off after
    three messages have been fetched alone, where the time limit would cut it off somewhere
    that depends on the speed of the machine: the connection goes, as the time limit's does."""
    mails = inbox(12)
    skips = breaker(mails)
    with imap_serving(mails) as standin:
        standin.cut_texts_after = 3
        standin.cut_texts_of = 1
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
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
    assert answers[-1]["count"] == str(12 - skips)
    assert account_of(answers[-1])["skipped_items"] == str(skips)
    spans = list(zip(ends, ends[1:], strict=False))
    alone = [text_fetches(standin, start, end, only_one=True) for start, end in spans]
    asked = [text_fetches(standin, start, end) for start, end in spans]
    assert len(spans) > 1  # the first read was cut off inside the retry, after it had read some
    assert len(alone[0]) == 4  # three served, and the fourth, which the cut-off came at
    # A message fetched alone and followed by another is read in full and kept (the one fetched
    # twice in a row is the long one, asked for whole and then as a range); only the one the
    # read was cut off at may be asked for again by the next read.
    for before, after in zip(alone, asked[1:], strict=False):
        kept = [uid for uid, following in zip(before, before[1:], strict=False) if uid != following]
        assert not set(kept) & set(after)


@pytest.mark.anyio
async def test_a_text_that_breaks_the_connection_after_the_others_were_read_costs_only_itself(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    """The messages that fit the cap are read whole before the one that is fetched as a range,
    which iCloud mis-sizes. Its failure is retried for itself: the messages already read are
    not fetched again."""
    mails = inbox(12)
    mails[0].claimed_size = 1_000_000  # too large to be fetched whole: a range reaches past its end
    mails[0].added_header = ICLOUD_HEADER
    with imap_serving(mails) as standin:
        with serving(start_gate, tmp_path, standin, classifier_off) as gate:
            async with agent_client(gate) as client:
                answer = await call_at_once(client, COUNT_TOOL)

    assert answer["count"] == "11"
    assert account_of(answer)["skipped_items"] == "1"
    asked = text_fetches(standin)
    assert [asked.count(uid) for uid in range(2, 13)] == [1] * 11
    assert asked.count(1) == 2  # as a range with the others, and alone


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
    """The classifier's own fetch of the text that waits is cut off too, and keeps what it got:
    it is never stuck at the same newest messages. Every read, the classifier's included, is
    cut off after the text of one batch of a hundred."""
    setup = Setup(tmp_path)
    setup.rule("Body", GOOD)
    with imap_serving(inbox(250)) as standin:
        standin.cut_texts_after = 1
        with serving(start_gate, tmp_path, standin, setup.env()) as gate:
            async with agent_client(gate) as client:
                for _ in range(40):
                    answer = await call_at_once(client, COUNT_TOOL, classification_status="pending")
                    if answer["error"] == "none" and answer["count"] == "0":
                        break
                    await anyio.sleep(0.5)
                listing = await call_at_once(client, COUNT_TOOL, classification_status="classified")

    assert listing["count"] == "250"
