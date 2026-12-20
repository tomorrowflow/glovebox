"""Operator labels for contacts and accounts (GLB-1.41).

The operator writes a label on the gate host with the command line; the gate serves it next
to the handle it belongs to. These tests drive the command line as the operator does and read
the result through MCP tool calls, as an agent does (ADR 0006).
"""

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import TypeAdapter, ValidationError

from glovebox.fields import Label
from glovebox.formats import LABEL_PATTERN, is_label
from glovebox.labels import contact_identity, label_has_words, sender_identity
from glovebox.output import GROUP_OUTPUTS
from glovebox.query import GroupBy
from glovebox.sources import mailbox_address_of, sender_key_of
from tests import test_classifier as classifier
from tests.client import (
    ACCOUNTS_TOOL,
    ALL_TOOLS,
    COUNT_TOOL,
    EVENTS_TOOL,
    GROUP_TOOL,
    LIST_TOOL,
    agent_client,
)
from tests.conftest import GateStarter, RunningGate, operator
from tests.hostile import CORPUS, assert_no_corpus, hostile_mail_fixture, observe_gate
from tests.test_gate import write_fixture


def text_of(*code_points: int) -> str:
    return "".join(chr(code_point) for code_point in code_points)


# Letters of other scripts, and the characters that are not letters, spelled out by code point
# so that each can be seen and none is lost to an editor.
BACKSLASH = text_of(0x5C)
ZOE = "Zo" + text_of(0xEB)  # a Latin letter with a diaeresis, in normal form C
ZOE_NFD = "Zoe" + text_of(0x308)  # the same name, typed as `e` and a combining mark
DEVANAGARI = text_of(0x928, 0x92E, 0x938, 0x94D, 0x924, 0x947)  # letters with combining marks
COMBINING_MARK = text_of(0x308)
JURGEN = "J" + text_of(0xFC) + "rgen"
CYRILLIC = text_of(0x401, 0x43B, 0x43A, 0x430)
JAPANESE = text_of(0x65E5, 0x672C, 0x8A9E)
ARABIC_INDIC_THREE = text_of(0x663)  # a decimal digit
ZERO_WIDTH_SPACE = text_of(0x200B)
RIGHT_TO_LEFT_OVERRIDE = text_of(0x202E)
IDEOGRAPHIC_SPACE = text_of(0x3000)
EMOJI = text_of(0x1F600)


def mailbox(*messages: dict[str, object]) -> dict[str, object]:
    return {"account": "alice@example.test", "messages": list(messages)}


def message(
    key: str, sender: str, when: str = "2026-01-05T09:00:00Z", thread: str | None = None
) -> dict[str, object]:
    return {
        "id": key,
        "from": sender,
        "thread": thread or key,
        "received": when,
        "read": False,
        "subject": f"Subject {key}",
        "body": f"Body {key}",
    }


async def call(gate: RunningGate, tool: str, **arguments: object) -> dict[str, Any]:
    async with agent_client(gate) as client:
        result = await client.call_tool(tool, arguments)
    structured: dict[str, Any] | None = result.structured_content
    assert structured is not None
    return structured


def labelled(db: Path, *args: str) -> None:
    result = operator(db, *args)
    assert result.returncode == 0, result.stderr


@pytest.mark.anyio
async def test_an_account_label_is_served_in_list_accounts_and_on_items(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "bob@example.test")))
    with start_gate(mail_fixture=fixture) as gate:
        before = await call(gate, ACCOUNTS_TOOL)
        labelled(gate.db, "account", "label", "fixture", "Work mail")
        accounts = await call(gate, ACCOUNTS_TOOL)
        items = await call(gate, LIST_TOOL)

    assert [entry["account_label"] for entry in before["accounts"]] == [None]
    assert [entry["account_label"] for entry in accounts["accounts"]] == ["Work mail"]
    assert [item["account_label"] for item in items["items"]] == ["Work mail"]


@pytest.mark.anyio
async def test_an_account_label_is_served_on_calendar_events(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    source = tmp_path / "calendar.json"
    event = {"id": "e1", "start": "2026-01-12T09:00:00Z", "end": "2026-01-12T09:30:00Z"}
    source.write_text(json.dumps({"account": "alice@example.test", "events": [event]}))
    with start_gate(
        accounts={"cal": source}, kinds={"cal": "fixture_calendar"}, tokens={"default": ["cal"]}
    ) as gate:
        labelled(gate.db, "account", "label", "cal", "Private calendar")
        events = await call(gate, EVENTS_TOOL)

    assert [event["account_label"] for event in events["events"]] == ["Private calendar"]


@pytest.mark.anyio
async def test_a_contact_label_is_served_next_to_the_sender_handle_of_that_contact_only(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            message("m1", "Ella Example <ella@example.test>"),
            message("m2", "ELLA@example.test", "2026-01-05T10:00:00Z"),
            message("m3", "carol@example.test", "2026-01-05T11:00:00Z"),
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        items = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    assert [item["sender_label"] for item in items] == ["Ella", "Ella", None]
    assert items[0]["sender_handle"] == items[1]["sender_handle"] != items[2]["sender_handle"]


@pytest.mark.anyio
async def test_a_phone_number_is_a_contact_however_the_operator_spells_it(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    source = tmp_path / "chat.json"
    chat = {
        "id": "dm",
        "group": False,
        "name": "Ella",
        "participants": ["+15550100", "+15550103"],
        "messages": [
            {"id": "s1", "from": "+15550103", "sent": "2026-01-05T18:00:00Z", "text": "Hi"},
            {"id": "s2", "from": "+15550104", "sent": "2026-01-05T18:05:00Z", "text": "Hi"},
        ],
    }
    source.write_text(json.dumps({"account": "+15550100", "conversations": [chat]}))
    with start_gate(
        accounts={"chat": source}, kinds={"chat": "fixture_messenger"}, tokens={"default": ["chat"]}
    ) as gate:
        labelled(gate.db, "label", "add", "--contact", "+1 (555) 010-3", "--label", "Ella")
        items = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    assert [item["sender_label"] for item in items] == ["Ella", None]


@pytest.mark.anyio
async def test_a_mailbox_with_a_quoted_local_part_can_be_labeled_and_read_back(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    quoted = '"a b"@example.test'
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            message("m1", quoted),
            message("m2", f"Joe <{quoted.upper()}>", "2026-01-05T10:00:00Z"),
            message("m3", "a@example.test", "2026-01-05T11:00:00Z"),
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", quoted, "--label", "Spaced")
        listed = operator(gate.db, "label", "list").stdout.splitlines()
        items = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    assert listed == [f"{quoted}\tSpaced"]
    assert [item["sender_label"] for item in items] == ["Spaced", "Spaced", None]


@pytest.mark.anyio
async def test_equivalent_spellings_of_a_mailbox_are_one_contact_and_distinct_ones_are_not(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    # `"a"@x` is `a@x` (quotes around a plain local part are optional), and `"a\ b"@x` is
    # `"a b"@x` (a backslash before a character that needs none is no difference).
    senders = [
        "a@example.test",
        '"a"@example.test',
        'Ann <"A"@Example.test>',
        '"a.b"@example.test',
        "a.b@example.test",
        '"a b"@example.test',
        f'"a{BACKSLASH} b"@example.test',
        '"a  b"@example.test',
        "b@example.test",
    ]
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            *(
                message(f"m{n}", sender, f"2026-01-05T09:{n:02d}:00Z")
                for n, sender in enumerate(senders)
            )
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        # Entered in any spelling, a contact is the one mailbox.
        labelled(gate.db, "label", "add", "--contact", '"a"@example.test', "--label", "A")
        labelled(gate.db, "label", "add", "--contact", "a.b@example.test", "--label", "AB")
        escaped = f'"a{BACKSLASH} b"@example.test'
        labelled(gate.db, "label", "add", "--contact", escaped, "--label", "Spaced")
        listed = operator(gate.db, "label", "list").stdout.splitlines()
        items = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    assert [item["sender_label"] for item in items] == [
        "A",
        "A",
        "A",
        "AB",
        "AB",
        "Spaced",
        "Spaced",
        None,
        None,
    ]
    # Readback shows one entry per mailbox, in its canonical spelling.
    assert sorted(listed) == sorted(
        [
            "a@example.test\tA",
            "a.b@example.test\tAB",
            '"a b"@example.test\tSpaced',
        ]
    )


@pytest.mark.anyio
async def test_mail_with_no_address_in_its_from_is_never_labeled_by_a_display_name(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            message("m1", "Ella"),
            message("m2", "Ella Example", "2026-01-05T10:00:00Z"),
            message("m3", "ella@example.test", "2026-01-05T11:00:00Z"),
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        # Names, typed as a contact, are the operator's doing; still, no mail sender is named
        # by a display name alone, and an address is.
        for contact in ("ella", "ella example", "ella@example.test"):
            labelled(gate.db, "label", "add", "--contact", contact, "--label", "Ella")
        items = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    assert [item["sender_label"] for item in items] == [None, None, "Ella"]


def chat_with(*senders: str) -> dict[str, object]:
    """A messenger account with one conversation, one message from each of `senders`."""
    messages = [
        {"id": f"s{n}", "from": sender, "sent": f"2026-01-05T18:{n:02d}:00Z", "text": "Hi"}
        for n, sender in enumerate(senders)
    ]
    chat = {"id": "dm", "group": False, "name": "x", "participants": ["+15550100"]}
    return {"account": "+15550100", "conversations": [{**chat, "messages": messages}]}


@pytest.mark.anyio
async def test_a_messenger_id_is_one_whole_identity_never_an_address_in_it(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    # WhatsApp IDs: a device of a contact, the contact, and a different contact whose ID is
    # what an address parser would cut out of the first.
    device, contact, other = (
        "4915123456789:12@s.whatsapp.net",
        "4915123456789@s.whatsapp.net",
        "12@s.whatsapp.net",
    )
    disguised = "Ella <ella@example.test>"  # a sender ID that holds an address, as text
    source = tmp_path / "chat.json"
    source.write_text(json.dumps(chat_with(device, contact, other, disguised)))
    with start_gate(
        accounts={"chat": source}, kinds={"chat": "fixture_messenger"}, tokens={"default": ["chat"]}
    ) as gate:
        for who, name in ((device, "Ella Phone"), (contact, "Ella"), (other, "Ben")):
            labelled(gate.db, "label", "add", "--contact", who, "--label", name)
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Mail Ella")
        listed = operator(gate.db, "label", "list").stdout.splitlines()
        items = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    # Each ID is its own contact at entry and on readback, and a sender ID that merely holds
    # an address is not that address.
    assert sorted(listed) == sorted(
        [
            f"{device}\tElla Phone",
            f"{contact}\tElla",
            f"{other}\tBen",
            "ella@example.test\tMail Ella",
        ]
    )
    assert [item["sender_label"] for item in items] == ["Ella Phone", "Ella", "Ben", None]


@pytest.mark.anyio
async def test_a_label_change_takes_effect_at_the_next_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "ella@example.test")))
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        first = (await call(gate, LIST_TOOL))["items"][0]["sender_label"]
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella B")
        second = (await call(gate, LIST_TOOL))["items"][0]["sender_label"]
        labelled(gate.db, "label", "remove", "--contact", "ella@example.test")
        third = (await call(gate, LIST_TOOL))["items"][0]["sender_label"]

    assert (first, second, third) == ("Ella", "Ella B", None)


@pytest.mark.anyio
async def test_a_sender_whose_display_name_is_a_label_stays_unlabeled(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            message("m1", "Ella <attacker@example.test>"),
            message("m2", "ella@example.test", "2026-01-05T10:00:00Z"),
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        items = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    assert [item["sender_label"] for item in items] == [None, "Ella"]


@pytest.mark.anyio
async def test_items_are_filtered_and_grouped_by_sender_label(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            message("m1", "ella@example.test"),
            message("m2", "ella.private@example.test", "2026-01-05T10:00:00Z"),
            message("m3", "carol@example.test", "2026-01-05T11:00:00Z"),
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        for address in ("ella@example.test", "ella.private@example.test"):
            labelled(gate.db, "label", "add", "--contact", address, "--label", "Ella")
        found = await call(gate, LIST_TOOL, sender_label="Ella")
        groups = await call(gate, GROUP_TOOL, group_by="sender_label")
        nobody = await call(gate, LIST_TOOL, sender_label="Nobody")

    assert len(found["items"]) == 2
    assert groups["groups"] == [{"key": "Ella", "count": "2"}, {"key": None, "count": "1"}]
    assert nobody["items"] == []


TOBIAS_SCHUHMACHER = "Tobias Schuhmacher"
TOBIAS_GORITZ = "Tobias G" + text_of(0xF6) + "ritz"


async def sender_labels_found(gate: RunningGate, sender_label: str) -> list[str | None]:
    """The labels of the items a `sender_label` filter finds, which the count and the grouping
    of the same filter must agree with."""
    found = await call(gate, LIST_TOOL, sender_label=sender_label)
    counted = await call(gate, COUNT_TOOL, sender_label=sender_label)
    grouped = await call(gate, GROUP_TOOL, group_by="sender_label", sender_label=sender_label)
    labels = sorted(item["sender_label"] for item in found["items"])
    assert counted["count"] == str(len(labels)), sender_label
    assert sorted(g["key"] for g in grouped["groups"]) == sorted(set(labels)), sender_label
    return labels


@pytest.mark.anyio
async def test_sender_label_matches_every_query_word_to_a_whole_word_of_the_label(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            message("m1", "schuhmacher@example.test"),
            message("m2", "goeritz@example.test", "2026-01-05T10:00:00Z"),
            message("m3", "ella@example.test", "2026-01-05T11:00:00Z"),
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        for contact, label in (
            ("schuhmacher@example.test", TOBIAS_SCHUHMACHER),
            ("goeritz@example.test", TOBIAS_GORITZ),
            ("ella@example.test", "Anne-Marie O'Neil"),
        ):
            labelled(gate.db, "label", "add", "--contact", contact, "--label", label)
        both = [TOBIAS_GORITZ, TOBIAS_SCHUHMACHER]
        assert await sender_labels_found(gate, "Tobias") == both
        assert await sender_labels_found(gate, "tobias") == both
        assert await sender_labels_found(gate, "tobias schuhmacher") == [TOBIAS_SCHUHMACHER]
        assert await sender_labels_found(gate, "SCHUHMACHER Tobias") == [TOBIAS_SCHUHMACHER]
        assert await sender_labels_found(gate, "G" + text_of(0xD6) + "RITZ") == [TOBIAS_GORITZ]
        # A word is the whole of a word: a part of one, or a word the label lacks, matches nothing.
        assert await sender_labels_found(gate, "Tob") == []
        assert await sender_labels_found(gate, "Tobias Meier") == []
        assert await sender_labels_found(gate, "Schuh") == []
        # Words are cut at spaces and at `-_.'`, the punctuation a label may hold.
        assert await sender_labels_found(gate, "marie") == ["Anne-Marie O'Neil"]
        assert await sender_labels_found(gate, "neil anne") == ["Anne-Marie O'Neil"]
        # A query with no word in it (`.` is a valid label) matches nothing, not everything.
        assert await sender_labels_found(gate, ".") == []


@pytest.mark.anyio
async def test_sender_label_words_survive_combining_marks_and_normal_forms(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(
        tmp_path / "mail.json",
        mailbox(
            message("m1", "zoe@example.test"),
            message("m2", "nema@example.test", "2026-01-05T10:00:00Z"),
        ),
    )
    with start_gate(mail_fixture=fixture) as gate:
        # The operator types the name in decomposed form; it is stored in normal form C.
        labelled(
            gate.db, "label", "add", "--contact", "zoe@example.test", "--label", ZOE_NFD + " Kern"
        )
        labelled(
            gate.db,
            "label",
            "add",
            "--contact",
            "nema@example.test",
            "--label",
            DEVANAGARI + " Rao",
        )
        assert await sender_labels_found(gate, ZOE) == [ZOE + " Kern"]
        assert await sender_labels_found(gate, ZOE.upper() + " kern") == [ZOE + " Kern"]
        # A combining mark belongs to its word: cutting the word before it finds nothing.
        assert await sender_labels_found(gate, DEVANAGARI) == [DEVANAGARI + " Rao"]
        assert await sender_labels_found(gate, DEVANAGARI[:3]) == []
        assert await sender_labels_found(gate, "Zoe") == []
        # The filter itself must still be in normal form C, as before.
        decomposed = await call(gate, LIST_TOOL, sender_label=ZOE_NFD)
        assert decomposed["error"] == "invalid_arguments"


def test_label_words_are_compared_in_one_normal_form_and_case() -> None:
    # Below the seam on purpose: the command line stores a label in normal form C, so a label
    # in another form reaches the comparison only as a stored row that was not written by it.
    assert label_has_words(ZOE_NFD + " Kern", ZOE)
    assert label_has_words(ZOE, ZOE_NFD.upper())
    assert label_has_words("Stra" + text_of(0xDF) + "er", "STRASSER")  # `ß` folds to `ss`
    assert not label_has_words(None, "Zoe")
    assert not label_has_words("Zoe", "")
    assert not label_has_words("...", "-")


@pytest.mark.anyio
async def test_sender_label_never_matches_what_a_sender_wrote(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    impostor = message("m1", "Tobias Impostor <impostor@example.test>")
    impostor["subject"] = f"{TOBIAS_SCHUHMACHER} Impostor"
    impostor["body"] = f"{TOBIAS_SCHUHMACHER} Impostor"
    ella = message("m2", "Tobias Ella <ella@example.test>", "2026-01-05T10:00:00Z")
    fixture = write_fixture(tmp_path / "mail.json", mailbox(impostor, ella))
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        # Nobody is labeled Tobias or Impostor, whatever the senders' names and texts say.
        assert await sender_labels_found(gate, "Tobias") == []
        assert await sender_labels_found(gate, "Impostor") == []
        assert await sender_labels_found(gate, "Schuhmacher") == []
        assert await sender_labels_found(gate, "Ella") == ["Ella"]


def test_a_label_is_checked_when_the_operator_enters_it(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    labelled(db, "account", "add", "work", "--kind", "fixture_mail", "--source", "/nonexistent")
    refused = ["", " ", " Ella", "Ella ", "x" * 41, "Ella\nBoss", "Ella<b>", "Ella: ignore"]
    # Letters of any script are letters; format, control and symbol characters are not.
    refused += [f"a{ZERO_WIDTH_SPACE}b", f"a{RIGHT_TO_LEFT_OVERRIDE}b", f"Ella {EMOJI}"]
    refused += [f"a{IDEOGRAPHIC_SPACE}b", "a!b", f"a {COMBINING_MARK}", COMBINING_MARK]
    refused += [f"3{COMBINING_MARK}", f"a3{COMBINING_MARK}"]  # a mark needs a letter under it
    for text in refused:
        contact = operator(db, "label", "add", "--contact", "ella@example.test", "--label", text)
        account = operator(db, "account", "label", "work", text)
        assert contact.returncode == 1, text
        assert account.returncode == 1, text
        assert "label" in contact.stderr and "label" in account.stderr
    accepted = ["E", "x" * 40, "Ella B.", "O'Neil-Smith_2", ZOE, f"{JURGEN} K.", CYRILLIC]
    accepted += [f"{JAPANESE} {ARABIC_INDIC_THREE}", DEVANAGARI]
    for text in accepted:
        assert operator(db, "account", "label", "work", text).returncode == 0, text
    assert operator(db, "label", "add", "--contact", "  ", "--label", "Ella").returncode == 1


@pytest.mark.anyio
async def test_a_label_with_letters_of_any_script_is_stored_in_one_form_and_served(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "bob@example.test")))
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "account", "label", "fixture", ZOE_NFD)
        labelled(gate.db, "label", "add", "--contact", "bob@example.test", "--label", DEVANAGARI)
        accounts = await call(gate, ACCOUNTS_TOOL)
        items = (await call(gate, LIST_TOOL))["items"]
        found = await call(gate, LIST_TOOL, sender_label=DEVANAGARI)
        decomposed = await call(gate, LIST_TOOL, sender_label=ZOE_NFD)

    assert [entry["account_label"] for entry in accounts["accounts"]] == [ZOE]
    assert [(i["account_label"], i["sender_label"]) for i in items] == [(ZOE, DEVANAGARI)]
    assert len(found["items"]) == 1
    # A filter in another form of the same name is refused, not answered with nothing.
    assert decomposed["error"] == "invalid_arguments"


def test_a_label_is_listed_cleared_and_never_asked_of_an_unknown_account(tmp_path: Path) -> None:
    db = tmp_path / "glovebox.db"
    labelled(db, "account", "add", "work", "--kind", "fixture_mail", "--source", "/nonexistent")
    labelled(db, "account", "label", "work", "Work mail")
    labelled(db, "label", "add", "--contact", "Ella@Example.test", "--label", "Ella")

    assert "Work mail" in operator(db, "account", "list").stdout
    assert operator(db, "label", "list").stdout.splitlines() == ["ella@example.test\tElla"]
    assert operator(db, "account", "label", "nope", "Home").returncode == 1

    labelled(db, "account", "label", "work", "--clear")
    assert "Work mail" not in operator(db, "account", "list").stdout


@pytest.mark.anyio
async def test_no_tool_writes_a_label(start_gate: GateStarter, tmp_path: Path) -> None:
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "bob@example.test")))
    with start_gate(mail_fixture=fixture) as gate:
        async with agent_client(gate) as client:
            listed = (await client.list_tools()).tools

    # Only the read tools exist, each read-only; the one input that names a label is the
    # sender_label filter, which is matched against labels and stores nothing.
    assert {tool.name for tool in listed} == set(ALL_TOOLS)
    assert all(tool.annotations and tool.annotations.read_only_hint for tool in listed)
    named = {
        (tool.name, parameter)
        for tool in listed
        for parameter in tool.input_schema.get("properties", {})
        if "label" in parameter
    }
    assert named == {(tool, "sender_label") for tool in (LIST_TOOL, COUNT_TOOL, GROUP_TOOL)}


@pytest.mark.anyio
async def test_a_label_that_fails_validation_is_never_released(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """Below the seam on purpose: a stored label is made hostile, as only a write to the
    database could, so that the gate holds a response it must refuse to release."""
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "ella@example.test")))
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        with sqlite3.connect(gate.db) as database:
            database.execute("update contact_labels set label = ?", (CORPUS["injection"],))
        refused = await call(gate, LIST_TOOL)

    assert refused == {
        "error": "response_invalid",
        "accounts": [],
        "items": [],
        "next_cursor": None,
    }


@pytest.mark.anyio
async def test_a_stored_label_that_fits_the_schema_but_is_not_a_label_is_never_released(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """Below the seam on purpose: the published pattern is a superset, so the validator's own
    check is what keeps a symbol or a format character out of a response."""
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "ella@example.test")))
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        with sqlite3.connect(gate.db) as database:
            database.execute(
                "update contact_labels set label = ?", (f"Ella{RIGHT_TO_LEFT_OVERRIDE}",)
            )
        refused = await call(gate, LIST_TOOL)

    assert refused["error"] == "response_invalid"


@pytest.mark.anyio
async def test_a_group_key_is_checked_against_the_field_that_was_grouped_by(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """Below the seam on purpose. A stored value that is no label but is a valid deadline must
    not be released as a sender-label group, and a valid label must not be released as the key
    of a grouping by any other field."""
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message("m1", "ella@example.test")))
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        honest = await call(gate, GROUP_TOOL, group_by="sender_label")
        with sqlite3.connect(gate.db) as database:
            database.execute("update contact_labels set label = ?", ("2026-01-05T09:00Z",))
        by_label = await call(gate, GROUP_TOOL, group_by="sender_label")
        with sqlite3.connect(gate.db) as database:
            database.execute("update contact_labels set label = ?", ("Ella",))
            # Every read writes the items again, so the row is corrupted as it is written.
            for event in ("INSERT", "UPDATE"):
                database.execute(
                    f"create trigger tamper_{event.lower()} after {event} on items begin "
                    "update items set read_status = 'Ella' where item_handle = new.item_handle; end"
                )
        by_status = await call(gate, GROUP_TOOL, group_by="read_status")

    assert honest["groups"] == [{"key": "Ella", "count": "1"}]
    refusal: dict[str, object] = {
        "error": "response_invalid",
        "accounts": [],
        "groups": [],
        "next_cursor": None,
    }
    assert by_label == refusal
    assert by_status == refusal


@pytest.mark.anyio
async def test_no_corpus_string_reaches_any_channel_with_labels_set(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    fixture = write_fixture(tmp_path / "hostile.json", hostile_mail_fixture())
    with start_gate(mail_fixture=fixture) as gate:
        labelled(gate.db, "account", "label", "fixture", "Work mail")
        labelled(gate.db, "label", "add", "--contact", "ella@example.test", "--label", "Ella")
        channels = await observe_gate(gate)
        items = (await call(gate, LIST_TOOL))["items"]

    assert {item["account_label"] for item in items} == {"Work mail"}
    assert {item["sender_label"] for item in items} == {None}
    assert_no_corpus(channels)


@pytest.mark.anyio
async def test_a_database_from_before_labels_keeps_its_classifications(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = classifier.Setup(tmp_path)
    setup.rule("body", classifier.GOOD)
    fixture = write_fixture(
        tmp_path / "mail.json",
        classifier.mailbox(
            classifier.message("m1", "body-one", 1), classifier.message("m2", "body-two", 2)
        ),
    )
    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        before = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]
    assert len(setup.calls()) == 2

    # Below the seam on purpose: the database as the version before labels left it.
    with sqlite3.connect(gate.db) as database:
        database.execute("alter table items drop column contact_digest")
        database.execute("alter table items drop column invalid_fields")
        database.execute("alter table items drop column refused")
        database.execute("alter table commitments drop column refused")
        database.execute("alter table accounts drop column label")

    with start_gate(mail_fixture=fixture, extra_env=setup.env()) as gate:
        labelled(gate.db, "account", "label", "fixture", "Work mail")
        labelled(gate.db, "label", "add", "--contact", "bob@example.test", "--label", "Bob")
        after = (await call(gate, LIST_TOOL, sort="received_asc"))["items"]

    # An unchanged message is not classified again: the stored classification was kept.
    assert len(setup.calls()) == 2
    assert [item["topic"] for item in after] == ["billing", "billing"]
    assert [item["item_handle"] for item in after] == [item["item_handle"] for item in before]
    assert {(item["account_label"], item["sender_label"]) for item in after} == {
        ("Work mail", "Bob")
    }


def test_only_a_from_with_a_mailbox_address_has_a_contact_key() -> None:
    """Below the seam on purpose: every mail source passes its sender key through this."""
    named = ["ella@x.test", "Ella <ella@x.test>", "<ELLA@x.test>", "a@b", "ella@x.test (Boss)"]
    named += ['"a b"@x.test', 'Joe <"A B"@x.test>', '"a@b"@x.test']  # quoted local parts
    for sender in named:
        key = sender_key_of(sender)
        assert key is not None and mailbox_address_of(key) == key, sender
    unnamed = [
        "Ella",
        "Ella Example",
        '"Ella" <>',
        "Ella Doe ella@x.test",
        "@x",
        "a@",
        "a b@x.test",
    ]
    unnamed += ['""@x.test', '"a b@x.test', "a@b@c"]
    for sender in unnamed:
        key = sender_key_of(sender)
        assert key is None or mailbox_address_of(key) is None, sender


def test_identities_are_kept_whole_and_spelled_one_way() -> None:
    """Below the seam on purpose: the canonical spelling is what a label is matched by."""
    ids = ["4915123456789:12@s.whatsapp.net", "4915123456789@s.whatsapp.net", "12@s.whatsapp.net"]
    assert [sender_identity(sender) for sender in ids] == ids
    assert len({contact_identity(sender) for sender in ids}) == 3
    # The operator may type a mail address as a From header shows it; a sender ID is no header.
    assert (
        contact_identity("Ella <ELLA@x.test>") == "ella@x.test" == contact_identity("ella@x.test")
    )
    assert sender_identity("Ella <ella@x.test>") == "ella <ella@x.test>"
    assert (
        contact_identity("+49 170 1234567") == "+491701234567" == sender_identity("+491701234567")
    )
    assert contact_identity(" ") is None and sender_identity("") is None
    # Optional quoting is no difference; the quoting a local part needs is kept, one way; an
    # ID that is not quoted is never touched.
    assert sender_identity('"A"@X.test') == "a@x.test" == contact_identity('Ann <"a"@x.test>')
    assert sender_identity('"a.b"@x.test') == "a.b@x.test"
    assert sender_identity('"a..b"@x.test') == '"a..b"@x.test'  # not a dot-atom: quotes needed
    assert sender_identity(f'"a{BACKSLASH} b"@x.test') == '"a b"@x.test'
    assert sender_identity(f'"a{BACKSLASH}"b"@x.test') == f'"a{BACKSLASH}"b"@x.test'
    assert sender_identity('"a b"@x.test') != sender_identity("ab@x.test")
    assert sender_identity("a'b@x.test") == "a'b@x.test"
    assert sender_identity(f'"{ZOE}"@x.test') == f"{ZOE}@x.test".lower()  # a letter is an atom


def test_every_grouping_has_its_own_key_check() -> None:
    """Below the seam on purpose: a grouping added to the query without a key type would
    otherwise be checked against nothing until the first call to it."""
    assert set(GROUP_OUTPUTS) == set(get_args(GroupBy))


def test_the_validator_and_the_entry_check_agree_and_the_published_pattern_is_a_superset() -> None:
    served = TypeAdapter(Label)
    texts = ["E", "Ella B.", "x" * 40, "x" * 41, "", " a", "a ", "a\n", "\na", ZOE, "a<b"]
    texts += [CYRILLIC, JAPANESE, ARABIC_INDIC_THREE, f"Zoe {EMOJI}", "a b", "O'Neil-Smith_2"]
    texts += [f"a{IDEOGRAPHIC_SPACE}b", f"a{ZERO_WIDTH_SPACE}b", f"a{RIGHT_TO_LEFT_OVERRIDE}b"]
    texts += [ZOE_NFD, DEVANAGARI, COMBINING_MARK, f"a {COMBINING_MARK}", "a\x00b", "a\tb"]
    # A combining mark needs a letter under it, however many marks follow it; a script whose
    # letters take several marks is still a label.
    without_a_letter = [f"3{COMBINING_MARK}", f"a3{COMBINING_MARK}", f"a'{COMBINING_MARK}"]
    without_a_letter += [f"{DEVANAGARI} 3{COMBINING_MARK}", f"{DEVANAGARI}3{COMBINING_MARK}"]
    assert is_label(DEVANAGARI)
    assert not any(is_label(text) for text in without_a_letter)
    texts += without_a_letter
    texts += [text_of(0x20000) * 40, text_of(0x20000) * 41]  # letters outside the basic plane
    for text in texts:
        try:
            served.validate_python(text, strict=True)
            released = True
        except ValidationError:
            released = False
        assert is_label(text) == released, repr(text)
        # What the schema publishes never refuses a label.
        assert not is_label(text) or re.fullmatch(LABEL_PATTERN, text), repr(text)
