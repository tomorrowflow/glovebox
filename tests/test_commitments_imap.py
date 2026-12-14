"""`by_me` commitments from the operator's sent IMAP mail (GLB-1.74, `docs/imap.md`).

A read lists the Sent folder's messages as headers only and stores each as a commitment that
waits. The background worker then reads the text of those that wait, with `EXAMINE` and
`BODY.PEEK`, after every incoming item, hands it to the classifier and keeps a closed value and a
due minute; no text rests (`tests/test_commitments.py` has the rest of the contract). The
stand-in of `tests/imap_standin.py` records every command and every fetch and keeps flags; the
classifier is the scripted stub. The Sent messages here are numbered from 101, so that a fetch of
them is told from one of the inbox.
"""

import json
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import anyio
import pytest

from glovebox.access import Access
from tests.client import COMMITMENTS_TOOL, LIST_TOOL, agent_client, until_classified
from tests.conftest import GateStarter, RunningGate
from tests.hostile import CORPUS, assert_no_corpus, observe_gate
from tests.imap_standin import (
    BODY_ITEM,
    PEEKING_ITEM,
    READ_COMMANDS,
    ImapStandIn,
    Mail,
    bodystructure,
    fetch_items,
    hostile_inbox,
    hostile_sent,
    imap_serving,
    mail,
)
from tests.test_answered_imap import OPERATOR, inbox
from tests.test_classifier import Setup, digest
from tests.test_commitments import PROMISE, asked, hostile_proposals, stored, until_made
from tests.test_gate import storage_files
from tests.test_imap import ACCOUNT, KINDS, add_account
from tests.test_queries import call

DUE = "2026-01-14T16:00Z"
FIRST_SENT_UID = 101
WRITTEN = [
    ("Re: Plans", "I will book the table on Wednesday"),
    ("Report", "I will send the report"),
    ("Re: Budget", "Thanks, noted."),
]


def sent_mail() -> list[Mail]:
    """What the operator wrote: a reply that promises, a new mail that promises, and a reply
    that does not."""
    return [
        mail(
            101,
            OPERATOR,
            "2026-01-05T09:30:00Z",
            subject=WRITTEN[0][0],
            body=WRITTEN[0][1],
            message_id="<reply-1@mailbox.test>",
            references="<plans@example.test>",
            in_reply_to="<plans@example.test>",
        ),
        mail(
            102,
            OPERATOR,
            "2026-01-06T09:00:00Z",
            subject=WRITTEN[1][0],
            body=WRITTEN[1][1],
            message_id="<own@mailbox.test>",
        ),
        mail(
            103,
            OPERATOR,
            "2026-01-07T09:00:00Z",
            subject=WRITTEN[2][0],
            body=WRITTEN[2][1],
            message_id="<reply-3@mailbox.test>",
            references="<budget-1@example.test>",
            in_reply_to="<budget-1@example.test>",
        ),
    ]


def sent_text(subject: str, body: str) -> str:
    """What the classifier is shown of a message: its subject and its body, which the stand-in
    writes with the line ends of SMTP."""
    return f"{subject}\n\n{body}\r\n"


@contextmanager
def serving(
    start_gate: GateStarter,
    tmp_path: Path,
    standin: ImapStandIn,
    setup: Setup,
    kind: str = "imap",
    **options: Any,
) -> Iterator[RunningGate]:
    added = add_account(tmp_path, kind, standin.url)
    assert added.returncode == 0, added.stderr
    extra_env = {**setup.env(), **options.pop("extra_env", {})}
    with start_gate(
        accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: kind}, extra_env=extra_env, **options
    ) as gate:
        yield gate


def text_fetches_of_sent(standin: ImapStandIn) -> list[tuple[list[int], str]]:
    """The fetches that asked for the text of a Sent message."""
    return [
        (uids, items)
        for uids, items in standin.requests
        if all(uid >= FIRST_SENT_UID for uid in uids)
        and any(BODY_ITEM.match(item) and "HEADER" not in item.upper() for item in items.split())
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("kind", KINDS)
async def test_a_promise_in_a_sent_mail_is_stored_as_a_commitment_with_its_due_minute(
    start_gate: GateStarter, tmp_path: Path, kind: str
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        with serving(start_gate, tmp_path, standin, setup, kind) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL, sort="received_asc")
                rows = await until_made(gate.db, 3)
                listed = await call(client, COMMITMENTS_TOOL)

    assert [(row["sent"], row["commitment"], row["due"], row["status"]) for row in rows] == [
        ("2026-01-05T09:30Z", "yes", DUE, "classified"),
        ("2026-01-06T09:00Z", "yes", DUE, "classified"),
        ("2026-01-07T09:00Z", "no", None, "classified"),
    ]
    # A reply is in the thread of the message it answers, so that the other side is known; a
    # new mail starts a thread of its own.
    plans = listing["items"][0]["thread_handle"]
    assert [row["thread_handle"] for row in rows][0] == plans
    assert len({row["thread_handle"] for row in rows}) == 3
    by_me = [row for row in listed["commitments"] if row["direction"] == "by_me"]
    assert [row["due"] for row in by_me] == [DUE, DUE]
    (reply,) = [row for row in by_me if row["thread_handle"] == plans]
    assert reply["sender_handle"] == listing["items"][0]["sender_handle"]


@pytest.mark.anyio
async def test_the_text_is_read_with_examine_and_peek_and_no_flag_changes(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        before = standin.flags()
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
            await until_made(gate.db, 3)

    assert text_fetches_of_sent(standin), "the text of the Sent folder was never asked for"
    assert set(standin.commands) <= READ_COMMANDS, standin.commands
    assert all(
        PEEKING_ITEM.fullmatch(item) for line in standin.fetches for item in fetch_items(line)
    )
    assert standin.flags() == before


@pytest.mark.anyio
async def test_a_read_asks_the_sent_folder_for_no_text(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    """With the classifier off the worker reads nothing, so what the standin saw is the read's."""
    setup = Setup(tmp_path)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        with serving(start_gate, tmp_path, standin, setup, extra_env=classifier_off) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
            rows = stored(gate.db)

    assert len(rows) == 3  # each message is known, and waits for the text
    assert {row["status"] for row in rows} == {"unavailable"}
    assert text_fetches_of_sent(standin) == []
    asked_of_sent = {
        items for uids, items in standin.requests if all(uid >= FIRST_SENT_UID for uid in uids)
    }
    assert asked_of_sent == {
        "INTERNALDATE BODY.PEEK[HEADER.FIELDS (REFERENCES IN-REPLY-TO MESSAGE-ID)]"
    }


@pytest.mark.anyio
async def test_incoming_items_are_classified_before_any_sent_mail(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                await until_classified(client)
            await until_made(gate.db, 3)

    assert [direction for direction, _ in asked(setup)] == ["in"] * len(inbox()) + ["out"] * 3


@pytest.mark.anyio
async def test_the_window_of_sent_mail_is_read_once_and_a_restart_reads_none_again(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        added = add_account(tmp_path, "imap", standin.url)
        assert added.returncode == 0, added.stderr
        options: dict[str, Any] = {
            "accounts": {ACCOUNT: standin.url},
            "kinds": {ACCOUNT: "imap"},
            "extra_env": setup.env(),
        }
        with start_gate(**options) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                await until_made(gate.db, 3)
                fetched = len(text_fetches_of_sent(standin))
                for _ in range(3):  # reads after the pass ask for nothing more
                    await call(client, LIST_TOOL)
                    await anyio.sleep(0.1)
                assert len(text_fetches_of_sent(standin)) == fetched
                # A message the operator writes later is the only one whose text is fetched.
                assert standin.sent is not None
                standin.sent.append(
                    mail(104, OPERATOR, "2026-01-09T09:00:00Z", subject="More", body="I will call")
                )
                await call(client, LIST_TOOL)
                await until_made(gate.db, 4)
                later = text_fetches_of_sent(standin)[fetched:]
        with start_gate(**options) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                await anyio.sleep(0.5)

    assert fetched > 0
    assert {uid for uids, _ in later for uid in uids} == {104}
    assert len(text_fetches_of_sent(standin)) == fetched + len(later)
    outgoing = [text for direction, text in asked(setup) if direction == "out"]
    assert sorted(outgoing) == sorted(
        digest(sent_text(*written)) for written in [*WRITTEN, ("More", "I will call")]
    )


@pytest.mark.anyio
async def test_a_mail_that_starts_a_thread_answers_no_item_that_was_received_before_it_was_filed(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    """A reply to the operator's new mail names it as its root: the item is in the new mail's
    thread. The copy in Sent is dated after the reply (a server that files it late), and the
    new mail is a message of the operator in that thread all the same: it answers nothing, and
    the item is not `answered`."""
    items = [
        mail(
            1,
            "Ann <ann@example.test>",
            "2026-01-06T08:00:00Z",
            subject="Re: Report",
            body="Thanks!",
            message_id="<thanks@example.test>",
            references="<own@mailbox.test>",
            in_reply_to="<own@mailbox.test>",
        )
    ]
    setup = Setup(tmp_path)
    with imap_serving(items, sent=sent_mail()) as standin:
        with serving(start_gate, tmp_path, standin, setup, extra_env=classifier_off) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
            rows = stored(gate.db)

    assert [item["answered"] for item in listing["items"]] == ["no"]
    # Its thread is the item's all the same, which is how the other side of a promise is found.
    assert rows[1]["thread_handle"] == listing["items"][0]["thread_handle"]


def nothing_to_read() -> Mail:
    """A message of the operator with no subject and an empty text part, besides a file."""
    message = EmailMessage()
    message["From"] = OPERATOR
    message["To"] = "someone@example.test"
    message["Message-ID"] = "<blank@mailbox.test>"
    message.set_content("")
    message.add_attachment(b"%PDF-1.4 fictional", maintype="application", subtype="pdf")
    return Mail(
        uid=104,
        raw=message.as_bytes(),
        structure=bodystructure(message),
        received=datetime(2026, 1, 8, 9, 0, tzinfo=UTC),
    )


@pytest.mark.anyio
async def test_a_sent_mail_with_nothing_to_read_is_unknown_and_never_asked_about(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=[nothing_to_read()]) as standin:
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
            rows = await until_made(gate.db, 1)

    assert [(row["commitment"], row["due"], row["status"]) for row in rows] == [
        ("unknown", None, "invalid")
    ]
    assert [direction for direction, _ in asked(setup) if direction == "out"] == []


@pytest.mark.anyio
async def test_a_sent_folder_that_cannot_be_read_makes_no_commitment_and_leaves_items_unknown(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        standin.fault = "sent_no"
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                listing = await call(client, LIST_TOOL)
                await until_classified(client)
                await anyio.sleep(0.3)
                listed = await call(client, COMMITMENTS_TOOL)
            log = gate.log.read_text(errors="replace")

    assert {item["answered"] for item in listing["items"]} == {"unknown"}
    assert listed["commitments"] == []
    assert stored(gate.db) == []
    assert [direction for direction, _ in asked(setup) if direction == "out"] == []
    assert_no_corpus({"log": log})


@pytest.mark.anyio
async def test_a_sent_folder_that_fails_once_the_commitments_are_made_does_not_have_them_read_again(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                made = await until_made(gate.db, 3)
                fetched = len(text_fetches_of_sent(standin))
                standin.fault = "sent_no"
                await call(client, LIST_TOOL)  # a read that cannot see the Sent folder
                during = stored(gate.db)
                standin.fault = None
                await call(client, LIST_TOOL)
                await anyio.sleep(0.5)
                after = stored(gate.db)

    assert during == after == made  # a failed read drops none, and the next reads none again
    assert len(text_fetches_of_sent(standin)) == fetched
    assert len([direction for direction, _ in asked(setup) if direction == "out"]) == 3


@pytest.mark.anyio
async def test_a_sent_folder_the_worker_cannot_read_is_not_tried_for_each_message(
    start_gate: GateStarter, tmp_path: Path, classifier_off: dict[str, str]
) -> None:
    setup = Setup(tmp_path)
    many = [
        mail(
            FIRST_SENT_UID + n,
            OPERATOR,
            f"2026-01-06T09:{n:02d}:00Z",
            subject=f"Note {n}",
            body="I will call",
        )
        for n in range(12)
    ]
    with imap_serving(inbox(), sent=many) as standin:
        with serving(start_gate, tmp_path, standin, setup, extra_env=classifier_off) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
        assert len(stored(gate.db)) == 12  # known, and waiting for a classifier that is off
        standin.fault = "sent_no"
        logins = standin.commands.count("LOGIN")
        with start_gate(
            accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: "imap"}, extra_env=setup.env()
        ) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                await anyio.sleep(1)

    # A few connections for the reads and the worker's looks at what waits, whose number does
    # not follow the twelve messages that wait.
    assert standin.commands.count("LOGIN") - logins <= 8


@pytest.mark.anyio
async def test_a_read_of_incoming_mail_is_not_held_up_by_a_slow_sent_folder(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """The worker reads the text of the Sent folder with no lock of the gate held: a read that
    comes in while the server is slow to answer for it is answered at once, and sees the mail
    that arrived meanwhile."""
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    with imap_serving(inbox(), sent=sent_mail()) as standin:
        standin.hold_sent_text = True
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                await until_classified(client)
                assert await anyio.to_thread.run_sync(standin.sent_text_held.wait, 20)
                standin.mails.append(
                    mail(6, "Eve <eve@example.test>", "2026-01-09T09:00:00Z", subject="Hello")
                )
                # The tool is called as it is, not through `call`, which waits for the worker to
                # have classified every item: the worker is with the slow server.
                with anyio.fail_after(10):
                    answer = await client.call_tool(LIST_TOOL, {"limit": 50})
                during = answer.structured_content
                assert during is not None and during["error"] == "none"
                still_held = not standin.released.is_set()
                standin.released.set()  # the server answers
                rows = await until_made(gate.db, 3)

    assert still_held and len(during["items"]) == len(inbox()) + 1
    assert [row["status"] for row in rows] == ["classified"] * 3


@pytest.mark.anyio
async def test_what_was_read_from_a_source_the_account_has_left_is_not_stored(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """The account is pointed at another server while the first is slow to answer. The messages
    of the second are numbered as the first's were, so that a commitment made of the text of the
    first would be taken for the second's: it is not stored, and the second is read."""
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    quiet = [
        mail(
            FIRST_SENT_UID + n,
            OPERATOR,
            f"2026-01-0{5 + n}T09:00:00Z",
            subject=f"Quiet {n}",
            body="Nothing promised.",
        )
        for n in range(3)
    ]
    with (
        imap_serving(inbox(), sent=sent_mail()) as slow,
        imap_serving(inbox(), sent=quiet) as other,
    ):
        slow.hold_sent_text = True
        with serving(start_gate, tmp_path, slow, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
                await until_classified(client)
                assert await anyio.to_thread.run_sync(slow.sent_text_held.wait, 20)
                Access(gate.db).set_source(ACCOUNT, other.url)
                await client.call_tool(LIST_TOOL, {"limit": 50})  # reads the other server
                slow.released.set()  # the first server answers, for an account that has left it
                rows = await until_made(gate.db, 3)

    assert {row["commitment"] for row in rows} == {"no"}


@pytest.mark.anyio
async def test_a_backlog_of_sent_mail_is_read_in_pieces_each_message_once(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    backlog = [
        mail(
            FIRST_SENT_UID + n,
            OPERATOR,
            f"2026-01-06T{8 + n // 60:02d}:{n % 60:02d}:00Z",
            subject=f"Note {n}",
            body="Nothing promised.",
        )
        for n in range(130)
    ]
    with imap_serving(inbox(), sent=backlog) as standin:
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
            rows = await until_made(gate.db, 130)

    assert {row["commitment"] for row in rows} == {"no"}
    fetched = Counter(uid for uids, _ in text_fetches_of_sent(standin) for uid in uids)
    assert set(fetched.values()) == {1}  # none twice, whatever the pieces
    metadata = [
        len(uids)
        for uids, items in standin.requests
        if "BODYSTRUCTURE" in items and all(uid >= FIRST_SENT_UID for uid in uids)
    ]
    assert metadata == [100, 30]  # the newest hundred first, then the rest


@pytest.mark.anyio
async def test_a_sent_message_the_server_cannot_deliver_leaves_the_others_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("I will", PROMISE)
    sent = sent_mail()
    sent[1].added_header = b"Original-recipient: rfc822;operator@icloud.test\r\n"
    sent[1].unsizable = True  # iCloud's response the library cannot read, for this message alone
    with imap_serving(inbox(), sent=sent) as standin:
        with serving(start_gate, tmp_path, standin, setup) as gate:
            async with agent_client(gate) as client:
                await call(client, LIST_TOOL)
            deadline = anyio.current_time() + 20
            while len([row for row in stored(gate.db) if row["status"] == "classified"]) < 2:
                assert anyio.current_time() < deadline, stored(gate.db)
                await anyio.sleep(0.05)
            rows = stored(gate.db)

    by_sent = {row["sent"]: (row["commitment"], row["status"]) for row in rows}
    assert by_sent["2026-01-05T09:30Z"] == ("yes", "classified")
    assert by_sent["2026-01-07T09:00Z"] == ("no", "classified")
    # The one that was not delivered is no promise, and waits to be read at another time.
    assert by_sent["2026-01-06T09:00Z"] == ("unknown", "pending")


@pytest.mark.anyio
async def test_a_hostile_sent_folder_reaches_no_channel_and_no_file(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    for text, output in hostile_proposals():
        setup.rule(text, output)
    with imap_serving(hostile_inbox(), sent=hostile_sent()) as standin:
        with serving(start_gate, tmp_path, standin, setup) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                await until_classified(client)
                channels["list"] = json.dumps(await call(client, LIST_TOOL, limit=50))
                rows = await until_made(gate.db, 2 * len(CORPUS))
                channels["commitments"] = json.dumps(await call(client, COMMITMENTS_TOOL, limit=50))
    observed: dict[str, str | bytes] = {**channels}
    observed["log"] = gate.log.read_text(errors="replace")
    observed["probe"] = setup.probe.read_text()
    observed.update({f"stored {name}": data for name, data in storage_files(gate.db).items()})

    assert {row["commitment"] for row in rows} <= {"yes", "no", "unknown"}
    assert {row["status"] for row in rows} <= {"classified", "partial", "invalid"}
    assert {row["due"] for row in rows} <= {None, DUE}
    assert all(re.fullmatch(r"[a-z2-7]{24}", row["thread_handle"]) for row in rows)
    # Every message was read by the classifier, and so the corpus did reach it, below the seam.
    assert len([entry for entry in setup.calls() if entry.get("outgoing")]) == 2 * len(CORPUS)
    assert_no_corpus(observed)
