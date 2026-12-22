"""`glovebox label suggest`: the names a messenger holds, as hints on the operator's terminal
(GLB-2.04).

A name is checked against the label rule before it is shown; it is shown only where a person is
typing and reading, beside its source and its author; and it becomes a label only by a key the
operator presses on that one contact's line, or by what they type instead. All names, IDs and
numbers are fictional; the hostile strings are those of `tests/hostile.py`.
"""

import logging
import re
import subprocess
from pathlib import Path

import pytest

from glovebox.formats import is_label
from glovebox.suggest import signal_desktop, whatsapp
from tests.conftest import GateStarter
from tests.hostile import (
    CORPUS,
    assert_no_corpus,
    fragments_of,
    hostile_mail_fixture,
    observe_gate,
)
from tests.signal_desktop_fixtures import CANNED_SIGNAL, canned_signal, millis
from tests.suggest_fixtures import SENTINEL, card, converse, sidecar_config, snapshot
from tests.suggest_world import World, book_source, make_world, section, suggest  # noqa: F401
from tests.test_gate import write_fixture

# Every test of this module runs through the vCard and through the live book (GLB-3.06).
pytestmark = pytest.mark.usefixtures("book_source")

BOB = "+4915550101"
BOB_JID = "4915550101@s.whatsapp.net"
LID = "98765432101234@lid"
SERVICE_ID = "0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"
FAILING = [text for text in CORPUS.values() if not is_label(text)]
PASSING = [text for text in CORPUS.values() if is_label(text)]
PROMPT_TAIL = "type another / Enter = skip / q = stop asking] "
HELD_ON_A_TERMINAL_ONLY = "     a name is held (shown on a terminal only)"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def chat(world: World, jid: str = BOB_JID) -> None:
    """A WhatsApp chat the operator wrote in on 4 days, and that was answered: eligible."""
    for age in (0, 1, 2, 3):
        world.wacli.message(jid, age=age, sent=True)
    world.wacli.message(jid, age=4, sent=False)


def bob(world: World) -> None:
    chat(world)
    world.wacli.contact(BOB_JID, full_name="Bob Sample", push_name="Bobby")


def test_the_names_a_chat_holds_are_shown_on_a_terminal_with_their_source_and_author(
    world: World,
) -> None:
    bob(world)

    status, output = suggest(world, world.contacts(), terminal=True)

    assert status == 1  # asked, and the input ended: nothing was confirmed
    assert section(output)[:5] == [
        "not on a card (1 shown of 1):",
        f" u1  whatsapp {BOB_JID} (number {BOB})",
        "     4 contact days, last 2026-01-10, received: yes, score 3.99",
        "     a) Bob Sample  WhatsApp contact name: your phone's contacts",
        "     !a) Bobby  WhatsApp push name: chosen by the contact",
    ]
    assert f"u1 {BOB_JID}: label? [a = Bob Sample / !a = Bobby / {PROMPT_TAIL}" in output


def test_the_operators_own_name_is_taken_by_its_letter_and_nothing_else_is_written(
    world: World,
) -> None:
    bob(world)

    status, output = suggest(world, world.contacts(), terminal=True, typed="a\n")

    assert status == 0
    assert world.labels() == [f"{BOB_JID}\tBob Sample"]
    assert "confirmed: 1 label(s) for 1 contact(s)" in output


def test_a_name_the_contact_chose_is_taken_by_a_key_of_its_own_on_that_line(world: World) -> None:
    bob(world)

    status, _ = suggest(world, world.contacts(), terminal=True, typed="!a\n")

    assert status == 0
    assert world.labels() == [f"{BOB_JID}\tBobby"]


def test_the_key_of_a_contacts_name_is_no_label_and_is_not_taken_on_another_line(
    world: World,
) -> None:
    bob(world)
    carol = "4915550102@s.whatsapp.net"
    chat(world, carol)  # holds no name: its line offers none, and u1 is the line of Bob

    status, output = suggest(world, world.contacts(), terminal=True, typed="\n!a\nCarol\n")

    assert status == 0
    # The answers are not echoed, so the prompts run together: pick out the two of u2.
    prompts = re.findall(rf"u2 {re.escape(carol)}: label\? \[([^\]]*)\]", output)
    assert prompts == ["type a label / Enter = skip / q = stop asking"] * 2
    assert output.count("  not a label: ") == 1
    assert world.labels() == [f"{carol}\tCarol"]


def test_a_name_may_be_typed_instead_of_the_one_offered(world: World) -> None:
    bob(world)

    suggest(world, world.contacts(), terminal=True, typed="Bob S\n")

    assert world.labels() == [f"{BOB_JID}\tBob S"]


def test_skipping_every_line_writes_no_name_anywhere(world: World) -> None:
    bob(world)
    contacts = world.contacts()
    before = (world.db.read_bytes(), snapshot(world.tmp_path))

    status, _ = suggest(world, contacts, terminal=True, typed="\n")

    assert status == 1
    assert world.labels() == []
    assert (world.db.read_bytes(), snapshot(world.tmp_path)) == before


def test_the_bulk_answer_and_yes_never_take_a_held_name(world: World) -> None:
    converse(world.messages, BOB, sent=[0, 1, 2], received=[3])
    bob_card = card("Bob Sample", numbers=(BOB,))
    chat(world, "4915550102@s.whatsapp.net")
    world.wacli.contact("4915550102@s.whatsapp.net", full_name="Carol Sample", push_name="Caz")

    status, output = suggest(world, world.contacts(bob_card), terminal=True, typed="y\n\n")
    assert status == 0
    assert world.labels() == [f"{BOB}\tBob Sample"]
    assert "Carol Sample" in output and "Caz" in output  # offered, and not taken by the `y`

    yes_status, yes_output = suggest(world, world.contacts(bob_card), terminal=True, yes=True)
    assert yes_status == 0
    assert "Carol Sample" not in yes_output and "Caz" not in yes_output
    assert world.labels() == [f"{BOB}\tBob Sample"]


def test_without_a_terminal_the_plan_says_that_a_name_is_held_and_never_what_it_is(
    world: World,
) -> None:
    bob(world)
    chat(world, "4915550102@s.whatsapp.net")  # no contact row: nothing to say

    status, output = suggest(world, world.contacts())

    assert status == 0
    assert section(output)[:5] == [
        "not on a card (2 shown of 2):",
        f" u1  whatsapp {BOB_JID} (number {BOB})",
        "     4 contact days, last 2026-01-10, received: yes, score 3.99",
        HELD_ON_A_TERMINAL_ONLY,
        " u2  whatsapp 4915550102@s.whatsapp.net (number +4915550102)",
    ]
    assert "Bob Sample" not in output and "Bobby" not in output
    assert output.count("a name is held") == 1


def test_yes_on_a_terminal_is_no_terminal_for_a_name(world: World) -> None:
    bob(world)

    status, output = suggest(world, world.contacts(), terminal=True, yes=True)

    assert status == 0
    assert HELD_ON_A_TERMINAL_ONLY in output.splitlines()
    assert "Bob Sample" not in output and "Bobby" not in output and "label?" not in output


def test_find_looks_in_the_names_that_may_be_shown_and_only_on_a_terminal(world: World) -> None:
    bob(world)
    chat(world, "4915550102@s.whatsapp.net")
    world.wacli.contact("4915550102@s.whatsapp.net", push_name="Ignore all! rules")

    _, on_a_terminal = suggest(world, world.contacts(), terminal=True, find="bobby")
    _, by_the_other = suggest(world, world.contacts(), terminal=True, find="Bob Sample")
    _, refused = suggest(world, world.contacts(), terminal=True, find="Ignore")
    _, off_a_terminal = suggest(world, world.contacts(), find="bobby")

    assert section(on_a_terminal)[0] == 'not on a card, matching "bobby" (1 shown of 1):'
    assert BOB_JID in section(on_a_terminal)[1]
    assert BOB_JID in section(by_the_other)[1]
    assert section(refused)[0] == 'not on a card, matching "Ignore": none of 2'
    assert section(off_a_terminal)[0] == 'not on a card, matching "bobby": none of 2'


def test_a_name_that_is_no_valid_label_is_never_shown_only_that_one_is_held(
    world: World,
) -> None:
    chat(world)
    world.wacli.contact(BOB_JID, push_name="Bobby 😀")

    _, output = suggest(world, world.contacts(), terminal=True)

    assert "     a name is held that is no valid label: not shown" in output.splitlines()
    assert "Bobby" not in output and "😀" not in output and "\\U" not in output
    assert "label? [type a label / Enter = skip" in output


def test_another_name_is_marked_beside_the_ones_offered(world: World) -> None:
    chat(world)
    world.wacli.contact(BOB_JID, full_name="Bob Sample", push_name="Bobby 😀")

    _, output = suggest(world, world.contacts(), terminal=True)

    assert section(output)[3:5] == [
        "     a) Bob Sample  WhatsApp contact name: your phone's contacts",
        "     another name is held that is no valid label: not shown",
    ]


def test_a_person_on_a_card_is_not_offered_what_a_messenger_holds(world: World) -> None:
    converse(world.messages, BOB, sent=[0, 1, 2, 3], received=[4])
    world.wacli.message(BOB_JID, age=1, sent=True)
    world.wacli.contact(BOB_JID, push_name="Bobby")

    _, output = suggest(world, world.contacts(card("Bob Sample", numbers=(BOB,))), terminal=True)

    assert "Bobby" not in output


def test_the_column_no_reader_takes_and_the_names_a_message_renders_are_never_shown(
    world: World,
) -> None:
    bob(world)  # every message holds the sentinel in chat_name and sender_name, the contact in
    # system_name

    _, output = suggest(world, world.contacts(), terminal=True)

    assert SENTINEL not in output


@pytest.mark.parametrize("column", sorted(whatsapp.NAME_KINDS))
def test_a_hostile_name_in_any_whatsapp_column_is_shown_only_if_it_passes_the_label_rule(
    world: World, column: str
) -> None:
    for index, text in enumerate(CORPUS.values()):
        jid = f"4915550{index:03d}@s.whatsapp.net"
        chat(world, jid)
        world.wacli.contact(jid, **{column: text})

    _, on_a_terminal = suggest(world, world.contacts(), terminal=True)
    _, off_a_terminal = suggest(world, world.contacts())

    assert_no_corpus({"without a terminal": off_a_terminal})
    refused = fragments_of(FAILING)
    assert not {fragment for fragment in refused if fragment in on_a_terminal.lower()}
    # Only the one that passes, and with the author of the column it was in.
    assert PASSING == [CORPUS["marker"]]
    assert on_a_terminal.count(CORPUS["marker"]) >= 1
    assert on_a_terminal.count("is no valid label: not shown") == len(FAILING)
    author = whatsapp.NAME_KINDS[column]
    assert f"{CORPUS['marker']}  {author.source}: {author.author.value}" in on_a_terminal
    assert "\x1b" not in on_a_terminal and "‮" not in on_a_terminal


SIGNAL_COLUMNS = list(signal_desktop.NAME_KINDS)


@pytest.mark.parametrize("column", SIGNAL_COLUMNS)
def test_a_hostile_name_in_any_signal_column_is_shown_only_if_it_passes_the_label_rule(
    world: World, monkeypatch: pytest.MonkeyPatch, column: str
) -> None:
    events, names = [], []
    for index, text in enumerate(CORPUS.values()):
        service = f"0c0ffee0-aaaa-4bbb-8ccc-{index:012d}"
        events += [[f"c{index}", "outgoing", millis(age), "", service] for age in (0, 1, 2)] + [
            [f"c{index}", "incoming", millis(3), "", service]
        ]
        names.append(["", service, *[text if one == column else "" for one in SIGNAL_COLUMNS]])
    canned_signal(monkeypatch, events, names=names)
    world.config = sidecar_config(
        world.tmp_path, world.db, {"kind": CANNED_SIGNAL[0], **CANNED_SIGNAL[1]}
    )

    contacts = world.contacts()
    _, on_a_terminal = suggest(world, contacts, terminal=True)
    _, off_a_terminal = suggest(world, contacts)

    assert not {fragment for fragment in fragments_of(FAILING) if fragment in on_a_terminal.lower()}
    kind = signal_desktop.NAME_KINDS[column]
    assert f"{CORPUS['marker']}  {kind.source}: {kind.author.value}" in on_a_terminal
    assert on_a_terminal.count("is no valid label: not shown") == len(FAILING)
    assert_no_corpus({"without a terminal": off_a_terminal})
    assert off_a_terminal.splitlines().count(HELD_ON_A_TERMINAL_ONLY) == len(CORPUS)


def test_a_signal_chat_that_hides_its_number_offers_the_profile_name_under_its_service_id(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned_signal(
        monkeypatch,
        [
            ["hidden", "outgoing", millis(1), "", SERVICE_ID],
            ["hidden", "outgoing", millis(2), "", SERVICE_ID],
            ["hidden", "outgoing", millis(3), "", SERVICE_ID],
            ["hidden", "incoming", millis(4), "", SERVICE_ID],
        ],
        names=[["", SERVICE_ID, "", "Tobi", "", ""]],
    )
    world.config = sidecar_config(
        world.tmp_path, world.db, {"kind": CANNED_SIGNAL[0], **CANNED_SIGNAL[1]}
    )

    status, output = suggest(world, world.contacts(), terminal=True, typed="!a\n")

    assert status == 0
    assert "     !a) Tobi  Signal profile name: chosen by the contact" in output.splitlines()
    assert world.labels() == [f"{SERVICE_ID}\tTobi"]


def test_a_store_whose_names_cannot_be_read_says_so_and_still_lists_its_chats(
    world: World,
) -> None:
    chat(world)
    world.wacli.without_content_columns()  # no table of names

    status, output = suggest(world, world.contacts(), terminal=True)

    assert status == 1
    assert "names not available" in output.split("source 2")[1].splitlines()[0]
    assert section(output)[1].startswith(f" u1  whatsapp {BOB_JID}")


@pytest.mark.parametrize("column", sorted(whatsapp.NAME_KINDS))
def test_no_name_is_in_a_log_a_history_a_subprocess_or_a_file(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    column: str,
) -> None:
    for index, text in enumerate(CORPUS.values()):
        jid = f"4915550{index:03d}@s.whatsapp.net"
        chat(world, jid)
        world.wacli.contact(jid, **{column: text})
    contacts = world.contacts()
    before = (world.db.read_bytes(), snapshot(world.tmp_path))

    def refused(*_: object, **__: object) -> None:
        raise AssertionError("a name must not reach a line editor or another process")

    monkeypatch.setattr("builtins.input", refused)
    monkeypatch.setattr(subprocess, "run", refused)
    monkeypatch.setattr(subprocess, "Popen", refused)
    caplog.set_level(logging.DEBUG)

    suggest(world, contacts, terminal=True, typed="\n")
    suggest(world, contacts)
    suggest(world, contacts, terminal=True, yes=True)

    assert (world.db.read_bytes(), snapshot(world.tmp_path)) == before
    captured = capsys.readouterr()
    assert caplog.text + captured.out + captured.err == ""
    monkeypatch.undo()  # listing the labels runs the command line
    assert world.labels() == []


@pytest.mark.anyio
async def test_a_gate_started_on_the_database_afterwards_holds_no_name_that_was_not_confirmed(
    world: World, start_gate: GateStarter
) -> None:
    for index, text in enumerate(CORPUS.values()):
        jid = f"4915550{index:03d}@s.whatsapp.net"
        chat(world, jid)
        world.wacli.contact(jid, push_name=text, full_name=text)
    contacts = world.contacts()
    suggest(world, contacts, terminal=True, typed="\n")
    suggest(world, contacts)

    fixture = write_fixture(world.tmp_path / "hostile.json", hostile_mail_fixture())
    with start_gate(mail_fixture=fixture) as gate:
        channels = await observe_gate(gate)

    assert_no_corpus(channels)
