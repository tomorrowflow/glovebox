"""`by_me` commitments from the operator's Office 365 Sent Items (GLB-1.74, `docs/o365.md`).

A read lists the Sent Items as three fields of each message and stores each as a commitment that
waits. The background worker then reads the subject and body of those that wait with the same
`Mail.Read` login, after every incoming item, hands it to the classifier and keeps a closed value
and a due minute; no text rests (`tests/test_commitments.py` has the rest of the contract). The
Microsoft stand-in of `tests/o365.py` records every request; the classifier is the scripted stub.
"""

import json
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import anyio
import pytest

from glovebox import o365
from glovebox.sources import SourceError
from tests.client import COMMITMENTS_TOOL, LIST_TOOL, agent_client, until_classified
from tests.conftest import GateStarter
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.o365 import (
    GRAPH_PATH,
    MESSAGE_PREFIX,
    SENT_PATH,
    Microsoft,
    certificate,
    graph_message,
    graph_sent,
    microsoft_serving,
    trust_environment,
)
from tests.test_answered_o365 import NOW, SINCE, hostile_sent, inbox
from tests.test_classifier import Setup, digest
from tests.test_commitments import PROMISE, asked, hostile_proposals, stored, until_made
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_o365 import WORK, add_account, sign_in, work_gate
from tests.test_queries import call

DUE = "2026-01-14T16:00Z"
WRITTEN = {
    "s1": "I will book the table on Wednesday",
    "s2": "I will send the report",
    "s3": "Thanks, noted.",
}


@pytest.fixture(scope="session")
def trusted_certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return certificate(tmp_path_factory.mktemp("commitments-o365-certificate"))


def sent() -> list[dict[str, Any]]:
    """What the operator wrote: a reply that promises, a new mail that promises, and a reply
    that does not."""
    return [
        graph_sent("s1", "2026-01-05T09:30:00Z", conversation="conv-plans", text=WRITTEN["s1"]),
        graph_sent("s2", "2026-01-06T09:00:00Z", conversation="conv-own", text=WRITTEN["s2"]),
        graph_sent("s3", "2026-01-08T09:00:30Z", conversation="conv-lunch", text=WRITTEN["s3"]),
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


def sent_requests(microsoft: Microsoft) -> list[dict[str, list[str]]]:
    """The query of every request for Sent Items the stand-in saw."""
    return [
        parse_qs(urlsplit(seen.path).query)
        for seen in microsoft.graph_requests()
        if urlsplit(seen.path).path == SENT_PATH
    ]


def text_requests(microsoft: Microsoft) -> list[tuple[str, dict[str, list[str]]]]:
    """The requests for the text of one message, by its ID: the ID and the query."""
    requests = []
    for seen in microsoft.graph_requests():
        parts = urlsplit(seen.path)
        if parts.path.startswith(MESSAGE_PREFIX):
            requests.append(
                (unquote(parts.path.removeprefix(MESSAGE_PREFIX)), parse_qs(parts.query))
            )
    return requests


def text_ids(microsoft: Microsoft) -> list[str]:
    """The IDs of the messages whose text was asked for, in the order it was."""
    return [identifier for identifier, _ in text_requests(microsoft)]


@pytest.mark.anyio
async def test_a_promise_in_a_sent_item_is_stored_as_a_commitment_with_its_due_minute(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL, sort="received_asc")
            rows = await until_made(gate.db, 3)
            listed = await call(client, COMMITMENTS_TOOL)

    assert [(row["sent"], row["commitment"], row["due"], row["status"]) for row in rows] == [
        ("2026-01-05T09:30Z", "yes", DUE, "classified"),
        ("2026-01-06T09:00Z", "yes", DUE, "classified"),
        ("2026-01-08T09:00Z", "no", None, "classified"),
    ]
    # The reply is in the conversation of the message it answers, so that the other side is known.
    plans = listing["items"][0]["thread_handle"]
    assert rows[0]["thread_handle"] == plans
    by_me = [row for row in listed["commitments"] if row["direction"] == "by_me"]
    assert [row["due"] for row in by_me] == [DUE, DUE]
    (reply,) = [row for row in by_me if row["thread_handle"] == plans]
    assert reply["sender_handle"] == listing["items"][0]["sender_handle"]


@pytest.mark.anyio
async def test_the_text_is_read_with_gets_only_and_the_inbox_is_not_read_again(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await until_classified(client)
            await until_made(gate.db, 3)
            inbox_reads = len(microsoft.inbox_requests())

    assert {seen.method for seen in microsoft.requests if seen.path.startswith("/v1.0/")} == {"GET"}
    # Each message of Sent Items is asked for by its ID, for its subject and body alone.
    assert sorted(text_ids(microsoft)) == ["s1", "s2", "s3"]
    assert {tuple(query["$select"]) for _, query in text_requests(microsoft)} == {("subject,body",)}
    # The inbox was read by the reads of the test and by the worker's pass over the items, and
    # by nothing that read the Sent Items for their text.
    assert inbox_reads >= 1
    assert all(
        urlsplit(seen.path).path in (GRAPH_PATH, SENT_PATH)
        or urlsplit(seen.path).path.startswith(MESSAGE_PREFIX)
        for seen in microsoft.graph_requests()
    )


@pytest.mark.anyio
async def test_a_read_asks_sent_items_for_no_text(
    start_gate: GateStarter,
    microsoft: Microsoft,
    signed_in: Path,
    tmp_path: Path,
    classifier_off: dict[str, str],
) -> None:
    """With the classifier off the worker reads nothing, so what the stand-in saw is the read's."""
    with work_gate(start_gate, microsoft, extra_env=classifier_off) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        rows = stored(gate.db)

    assert len(rows) == 3
    assert {row["status"] for row in rows} == {"unavailable"}
    assert text_requests(microsoft) == []
    assert {tuple(query["$select"]) for query in sent_requests(microsoft)} == {
        ("id,conversationId,sentDateTime",)
    }


@pytest.mark.anyio
async def test_incoming_items_are_classified_before_any_sent_item(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await until_classified(client)
        await until_made(gate.db, 3)

    assert [direction for direction, _ in asked(setup)] == ["in"] * len(inbox()) + ["out"] * 3


@pytest.mark.anyio
async def test_the_window_of_sent_items_is_read_once_and_a_restart_reads_none_again(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await until_made(gate.db, 3)
            fetched = len(text_ids(microsoft))
            for _ in range(3):  # reads after the pass ask for nothing more
                await call(client, LIST_TOOL)
                await anyio.sleep(0.1)
            assert len(text_ids(microsoft)) == fetched
            # A message that turns up in Sent Items, dated between two that are settled, is the
            # only one the classifier is asked about and the only one whose text is fetched.
            microsoft.sent_messages.append(
                graph_sent(
                    "s4", "2026-01-07T09:00:00Z", conversation="conv-more", text="I will call"
                )
            )
            await call(client, LIST_TOOL)
            await until_made(gate.db, 4)
            before_restart = len(text_ids(microsoft))
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await anyio.sleep(0.5)

    assert sorted(text_ids(microsoft)[:fetched]) == ["s1", "s2", "s3"]
    assert text_ids(microsoft)[fetched:] == ["s4"]  # the one written later, and nothing again
    assert len(text_ids(microsoft)) == before_restart  # no one is waiting: no text is asked
    outgoing = [text for direction, text in asked(setup) if direction == "out"]
    assert sorted(outgoing) == sorted(
        digest(f"{text}\n\n{text}") for text in [*WRITTEN.values(), "I will call"]
    )


@pytest.mark.anyio
async def test_a_sent_item_with_nothing_to_read_is_unknown_and_never_asked_about(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    microsoft.sent_messages = [
        graph_sent("s9", "2026-01-08T09:00:00Z", conversation="conv-lunch", text="")
    ]
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        rows = await until_made(gate.db, 1)

    assert [(row["commitment"], row["due"], row["status"]) for row in rows] == [
        ("unknown", None, "invalid")
    ]
    assert [direction for direction, _ in asked(setup) if direction == "out"] == []


@pytest.mark.anyio
@pytest.mark.parametrize("status", [403, 500])
async def test_sent_items_that_cannot_be_read_make_no_commitment_and_leave_items_unknown(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path, status: int
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    microsoft.sent_status = status
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
            await until_classified(client)
            await anyio.sleep(0.3)
            listed = await call(client, COMMITMENTS_TOOL)

    assert {item["answered"] for item in listing["items"]} == {"unknown"}
    assert listed["commitments"] == []
    assert stored(gate.db) == []
    assert [direction for direction, _ in asked(setup) if direction == "out"] == []


@pytest.mark.anyio
async def test_sent_items_that_fail_once_the_commitments_are_made_do_not_have_them_read_again(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            made = await until_made(gate.db, 3)
            fetched = len(text_ids(microsoft))
            microsoft.sent_status = 500
            await call(client, LIST_TOOL)  # a read that cannot see Sent Items
            during = stored(gate.db)
            microsoft.sent_status = None
            await call(client, LIST_TOOL)
            await anyio.sleep(0.5)
            after = stored(gate.db)

    assert during == after == made  # a failed read drops none, and the next reads none again
    assert len(text_ids(microsoft)) == fetched
    assert len([direction for direction, _ in asked(setup) if direction == "out"]) == 3


@pytest.mark.anyio
async def test_a_read_of_incoming_mail_is_not_held_up_by_a_slow_sent_items(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    """The worker reads the text of Sent Items with no lock of the gate held: a read that comes
    in while Graph is slow to answer for it is answered at once, with a token of its own, and
    sees the mail that arrived meanwhile."""
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    microsoft.hold_sent_text = True
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
            await until_classified(client)
            assert await anyio.to_thread.run_sync(microsoft.sent_text_held.wait, 20)
            microsoft.messages.append(
                graph_message("a9", f"eve@{WORK}", "2026-01-09T09:00:00Z", conversation="conv-new")
            )
            # The tool is called as it is, not through `call`, which waits for the worker to
            # have classified every item: the worker is with the slow service.
            with anyio.fail_after(10):
                answer = await client.call_tool(LIST_TOOL, {"limit": 50})
            during = answer.structured_content
            assert during is not None and during["error"] == "none"
            still_held = not microsoft.sent_text_release.is_set()
            microsoft.sent_text_release.set()  # Graph answers
            rows = await until_made(gate.db, 3)

    assert still_held and len(during["items"]) == len(inbox()) + 1
    assert [row["status"] for row in rows] == ["classified"] * 3


@pytest.mark.anyio
async def test_a_backlog_of_sent_items_is_read_in_pieces_each_message_once(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    microsoft.sent_messages = [
        graph_sent(
            f"s{n}",
            f"2026-01-06T{8 + n // 60:02d}:{n % 60:02d}:00Z",
            conversation=f"conv-{n}",
            text=f"Nothing promised {n}",
        )
        for n in range(130)
    ]
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        rows = await until_made(gate.db, 130)

    assert {row["commitment"] for row in rows} == {"no"}
    # The newest hundred, then the thirty that are left: each message was asked for once.
    assert sorted(text_ids(microsoft)) == sorted(f"s{n}" for n in range(130))
    outgoing = [text for direction, text in asked(setup) if direction == "out"]
    assert len(outgoing) == len(set(outgoing)) == 130


@pytest.mark.anyio
async def test_a_sent_item_that_is_gone_is_unknown_and_the_others_are_made(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    microsoft.unreadable_texts = {"s3"}  # the newest, so the first one the worker asks for
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            await call(client, LIST_TOOL)
        rows = await until_made(gate.db, 3)

    assert [(row["sent"], row["commitment"], row["status"]) for row in rows] == [
        ("2026-01-05T09:30Z", "yes", "classified"),
        ("2026-01-06T09:00Z", "yes", "classified"),
        ("2026-01-08T09:00Z", "unknown", "invalid"),  # the one that is gone, and never asked
    ]
    assert len([direction for direction, _ in asked(setup) if direction == "out"]) == 2


@pytest.mark.anyio
async def test_sent_items_that_stop_answering_for_the_text_leave_the_commitments_waiting(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    """The read of the text fails where the read of the three fields did not: the account is
    not at fault, and what waits is read when it answers."""
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    microsoft.sent_text_status = 500
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        async with agent_client(gate) as client:
            listing = await call(client, LIST_TOOL)
            await until_classified(client)
            await anyio.sleep(0.5)
            waiting = stored(gate.db)
            microsoft.sent_text_status = None
            await call(client, LIST_TOOL)  # a read that leaves commitments waiting wakes the worker
        rows = await until_made(gate.db, 3)

    assert account_of(listing)["status"] == "current"
    assert {row["status"] for row in waiting} == {"pending"}
    assert [row["commitment"] for row in rows] == ["yes", "yes", "no"]


def test_a_read_that_fails_after_some_text_returns_what_it_has(
    microsoft: Microsoft, monkeypatch: pytest.MonkeyPatch
) -> None:
    microsoft.access_tokens.add("token")
    real = o365.get_page
    texts = 0

    def get_page(url: str, token: str, deadline: float, prefer: str = o365.PREFER) -> Any:
        nonlocal texts
        if o365.MESSAGE_PATH in url:
            texts += 1
            if texts > 2:
                raise SourceError
        return real(url, token, deadline, prefer)

    monkeypatch.setattr(o365, "get_page", get_page)

    found = o365.read_sent_texts(
        microsoft.graph, "token", SINCE, time.monotonic() + 30, lambda keys: ()
    )

    assert not found.complete
    assert [reply.key for reply in found.messages] == ["s3", "s2"]  # the newest first
    assert found.gaps == []


def test_messages_that_are_settled_are_not_returned_and_the_rest_carry_their_text(
    microsoft: Microsoft,
) -> None:
    microsoft.access_tokens.add("token")

    found = o365.read_sent_texts(
        microsoft.graph, "token", SINCE, time.monotonic() + 30, lambda keys: {"s2"} & set(keys)
    )

    assert found.complete
    assert [(reply.key, reply.text) for reply in found.messages] == [
        ("s3", f"{WRITTEN['s3']}\n\n{WRITTEN['s3']}"),
        ("s1", f"{WRITTEN['s1']}\n\n{WRITTEN['s1']}"),
    ]


def test_the_text_of_a_settled_message_is_never_asked_for_whatever_times_lie_around_it(
    microsoft: Microsoft,
) -> None:
    """The settled message was sent between two that are wanted, so that a request over the span
    of the wanted ones would have downloaded its body."""
    microsoft.access_tokens.add("token")

    found = o365.read_sent_texts(
        microsoft.graph, "token", SINCE, time.monotonic() + 30, lambda keys: {"s2"}
    )

    assert [reply.key for reply in found.messages] == ["s3", "s1"]
    assert text_ids(microsoft) == ["s3", "s1"]
    # Nor was a list asked to hand over bodies: the lists select the three small fields.
    assert {tuple(query["$select"]) for query in sent_requests(microsoft)} == {
        ("id,conversationId,sentDateTime",)
    }


def test_a_message_that_is_gone_has_no_text_and_the_others_are_read(
    microsoft: Microsoft,
) -> None:
    microsoft.access_tokens.add("token")
    microsoft.unreadable_texts = {"s3"}  # the first of the three to be asked for: the newest

    found = o365.read_sent_texts(
        microsoft.graph, "token", SINCE, time.monotonic() + 30, lambda keys: ()
    )

    assert found.complete
    assert text_ids(microsoft) == ["s3", "s2", "s1"]  # the others were asked for after it
    assert [(reply.key, reply.text) for reply in found.messages] == [
        ("s3", None),
        ("s2", f"{WRITTEN['s2']}\n\n{WRITTEN['s2']}"),
        ("s1", f"{WRITTEN['s1']}\n\n{WRITTEN['s1']}"),
    ]


def test_a_failure_of_the_read_after_a_message_that_is_gone_still_hands_on_what_there_is(
    microsoft: Microsoft, monkeypatch: pytest.MonkeyPatch
) -> None:
    microsoft.access_tokens.add("token")
    microsoft.unreadable_texts = {"s3"}
    real = o365.get_page
    texts = 0

    def get_page(url: str, token: str, deadline: float, prefer: str = o365.PREFER) -> Any:
        nonlocal texts
        if o365.MESSAGE_PATH in url:
            texts += 1
            if texts > 1:  # the transport fails for the message after the one that is gone
                raise SourceError
        return real(url, token, deadline, prefer)

    monkeypatch.setattr(o365, "get_page", get_page)

    found = o365.read_sent_texts(
        microsoft.graph, "token", SINCE, time.monotonic() + 30, lambda keys: ()
    )

    assert not found.complete
    assert [(reply.key, reply.text) for reply in found.messages] == [("s3", None)]


def test_a_read_takes_the_newest_messages_that_need_text_and_leaves_the_rest_for_the_next(
    microsoft: Microsoft, monkeypatch: pytest.MonkeyPatch
) -> None:
    microsoft.access_tokens.add("token")
    monkeypatch.setattr(o365, "SENT_TEXTS_PER_READ", 2)

    found = o365.read_sent_texts(
        microsoft.graph, "token", SINCE, time.monotonic() + 30, lambda keys: ()
    )

    assert [reply.key for reply in found.messages] == ["s3", "s2"]


def test_two_reads_at_once_do_not_refresh_the_login_from_the_same_refresh_token(
    microsoft: Microsoft, signed_in: Path
) -> None:
    """Microsoft rotates the refresh token, and the stand-in refuses one that was used. The
    worker reads Sent Items beside the reads of the gate, so two sources can sign in at once:
    the second takes the login the first saved, not the one it would have read before."""
    microsoft.delay = 0.3  # long enough that both are at the token endpoint together
    outcomes: list[str] = []

    def read() -> None:
        try:
            o365.O365MailSource(microsoft.graph, signed_in).fetch(SINCE, NOW)
            outcomes.append("read")
        except SourceError as error:
            outcomes.append(type(error).__name__)

    threads = [threading.Thread(target=read) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes == ["read", "read"]


def test_a_source_given_no_settled_keys_hands_over_no_text(
    microsoft: Microsoft, signed_in: Path
) -> None:
    source = o365.O365MailSource(microsoft.graph, signed_in, with_outgoing=True)
    found = source.fetch(SINCE, NOW)

    assert found.outgoing is not None
    assert {reply.text for reply in found.outgoing} == {None}
    assert {reply.key for reply in found.outgoing} == {"s1", "s2", "s3"}


@pytest.mark.anyio
async def test_a_hostile_sent_items_folder_reaches_no_channel_and_no_file(
    start_gate: GateStarter, microsoft: Microsoft, signed_in: Path, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    for text, output in hostile_proposals():
        setup.rule(text, output)
    microsoft.sent_messages = hostile_sent()
    with work_gate(start_gate, microsoft, extra_env=setup.env()) as gate:
        channels = await observe_gate(gate)
        async with agent_client(gate) as client:
            await until_classified(client)
            channels["list"] = json.dumps(await call(client, LIST_TOOL, limit=50))
            rows = await until_made(gate.db, len(CORPUS))
            channels["commitments"] = json.dumps(await call(client, COMMITMENTS_TOOL, limit=50))
    observed: dict[str, str | bytes] = {**channels}
    observed["log"] = gate.log.read_text(errors="replace")
    observed["probe"] = setup.probe.read_text()
    observed.update({f"stored {name}": data for name, data in storage_files(gate.db).items()})

    assert {row["commitment"] for row in rows} <= {"yes", "no", "unknown"}
    assert {row["status"] for row in rows} <= {"classified", "partial", "invalid"}
    assert {row["due"] for row in rows} <= {None, DUE}
    assert all(re.fullmatch(r"[a-z2-7]{24}", row["thread_handle"]) for row in rows)
    # Each message with a time was read by the classifier: the corpus did reach it, below the seam.
    assert len([entry for entry in setup.calls() if entry.get("outgoing")]) == len(CORPUS)
    assert_no_corpus(observed)
