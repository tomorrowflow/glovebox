"""`glovebox label suggest`: the section "not on a card" and the questions about it (GLB-2.01).

The commands run in this process over fake streams so that a test can be a terminal or not; one
test runs the real command line on a pseudo-terminal. A message "N days ago" is on the morning of
the day N days before the pinned clock (`tests.conftest.NOW`). All names, IDs and numbers are
fictional.
"""

import io
import os
import pty
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

from glovebox.access import Access
from glovebox.label_import import write_labels
from glovebox.suggest import command
from glovebox.suggest.events import SuggestError
from tests.conftest import clean_environment, operator
from tests.signal_desktop_fixtures import CANNED_SIGNAL, canned_signal, millis
from tests.suggest_fixtures import (
    NOW_AT,
    Messages,
    Session,
    Wacli,
    address_book,
    card,
    converse,
    sidecar_config,
)

ELLA = "ella@example.test"
BOB = "+4915550101"
BOB_JID = "4915550101@s.whatsapp.net"
LID = "98765432101234@lid"
SERVICE_ID = "0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@dataclass
class World:
    tmp_path: Path
    db: Path
    messages: Messages
    wacli: Wacli
    config: Path

    def contacts(self, *cards: list[str]) -> Path:
        return address_book(self.tmp_path, *(cards or (card("Ella Aaltonen", emails=(ELLA,)),)))

    def labels(self) -> list[str]:
        return operator(self.db, "label", "list").stdout.splitlines()


@pytest.fixture
def world(tmp_path: Path) -> World:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")  # makes the gate's database
    messages = Messages(tmp_path / "chat.db")
    wacli = Wacli(tmp_path / "wacli.db")
    config = sidecar_config(
        tmp_path,
        db,
        {"kind": "imessage", "path": str(messages.path)},
        {"kind": "whatsapp", "path": str(wacli.path)},
    )
    return World(tmp_path, db, messages, wacli, config)


def suggest(
    world: World,
    contacts: Path,
    *,
    typed: str = "",
    terminal: bool = False,
    out: io.StringIO | None = None,
    stdin: io.StringIO | None = None,
    yes: bool = False,
    more: int = command.DEFAULT_MORE,
    find: str | None = None,
    region: str | None = None,
) -> tuple[int, str]:
    """Run the command as `command.run`, on a terminal or not, and return its status and what it
    printed."""
    out = out or (Terminal() if terminal else io.StringIO())
    stdin = stdin or (Terminal(typed) if terminal else io.StringIO(typed))
    status = command.run(
        contacts,
        world.config,
        top=command.DEFAULT_TOP,
        region=region,
        yes=yes,
        now=NOW_AT,
        out=out,
        stdin=stdin,
        more=more,
        find=find,
    )
    return status, out.getvalue()


def section(output: str, title: str = "not on a card") -> list[str]:
    """The lines of a section of the plan, its heading first."""
    lines = output.splitlines()
    start = next(place for place, line in enumerate(lines) if line.startswith(title))
    end = next(
        (place for place in range(start + 1, len(lines)) if lines[place][:1] not in ("", " ")),
        len(lines),
    )
    return lines[start:end]


def three_numbers(world: World) -> None:
    """Three numbers on no card: one that was written to on 4 days and answered, one on 2 days
    that answered, and one written to once that never did."""
    converse(world.messages, BOB, sent=[0, 1, 2, 3], received=[4])
    converse(world.messages, "+4915550103", sent=[6, 7], received=[8])
    converse(world.messages, "+4915550102", sent=[5], received=[])


def test_a_number_on_no_card_is_listed_with_its_days_and_the_rule_it_misses(
    world: World,
) -> None:
    three_numbers(world)
    world.messages.message("+4915550104", age=2, sent=False)  # only wrote to the operator

    status, output = suggest(world, world.contacts())

    assert status == 0
    assert section(output) == [
        "not on a card (3 shown of 3):",
        " u1  imessage +4915550101",
        "     4 contact days, last 2026-01-10, received: yes, score 3.99",
        " u2  imessage +4915550103",
        "     2 contact days, last 2026-01-04, received: yes, score 1.98"
        "   not eligible: 2 of 3 contact days",
        " u3  imessage +4915550102",
        "     1 contact days, last 2026-01-05, received: no, score 0.99"
        "   not eligible: 1 of 3 contact days, nothing received",
    ]
    assert "no question is asked: one is asked on a terminal, and not with --yes\n" in output
    assert "unmatched messenger IDs: 4" in output  # all of them, a contact day or not


def test_an_identity_with_a_label_or_on_two_cards_is_no_candidate_and_is_not_counted(
    world: World,
) -> None:
    three_numbers(world)
    converse(world.messages, "+4915550105", sent=[0, 1, 2], received=[3])  # on two cards
    operator(world.db, "label", "add", "--contact", "+4915550103", "--label", "Carol")
    contacts = world.contacts(
        card("Mom Meyer", numbers=("+49 155 5010 5",)), card("Dad Meyer", numbers=("+4915550105",))
    )

    status, output = suggest(world, contacts)

    assert status == 0
    assert [line.split()[1] for line in section(output)[1:] if line.startswith(" u")] == [
        "imessage",
        "imessage",
    ]
    assert "+4915550103" not in output.split("source 1")[1]
    assert "unmatched messenger IDs: 2" in output
    assert "duplicate identities dropped: 1" in output


def test_a_chat_under_a_lid_that_is_joined_to_no_card_is_one_candidate_with_its_number_chat(
    world: World,
) -> None:
    Session(world.tmp_path / "session.db").link("98765432101234", "4915550101")
    for age in (0, 1, 2):
        world.wacli.message(BOB_JID, age=age, sent=True)
    world.wacli.message(BOB_JID, age=3, sent=False)
    for age in (5, 6):
        world.wacli.message(LID, age=age, sent=True)
    world.messages.message(BOB, age=8, sent=True)

    status, output = suggest(world, world.contacts())

    assert status == 0
    assert section(output)[:3] == [
        "not on a card (1 shown of 1):",
        f" u1  imessage {BOB}, whatsapp {BOB_JID}, whatsapp {LID}",
        "     6 contact days, last 2026-01-10, received: yes, score 5.96",
    ]
    assert "LID map joined 1 of 1 LID chats to a number" in output
    assert "unmatched messenger IDs: 3" in output


def test_a_lid_that_nothing_joins_is_marked_as_a_number_that_is_hidden(world: World) -> None:
    for age in (0, 1):
        world.wacli.message(LID, age=age, sent=True)

    _, output = suggest(world, world.contacts())

    assert section(output)[:2] == [
        "not on a card (1 shown of 1):",
        f" u1  whatsapp {LID} (number hidden (LID))",
    ]


def test_an_id_with_a_terminal_escape_in_it_is_never_listed_or_printed(world: World) -> None:
    hostile = "98\x1b[2J‮765@lid"
    for age in (0, 1, 2):
        world.wacli.message(hostile, age=age, sent=True)
    world.wacli.message(BOB_JID, age=0, sent=True, sender="1\x1b]0;x\x07@s.whatsapp.net")
    world.wacli.message(BOB_JID, age=1, sent=False)

    _, output = suggest(world, world.contacts())

    assert "\x1b" not in output and "‮" not in output and "\x07" not in output
    assert "1 chat under another kind of ID skipped" in output
    assert section(output)[1].startswith(f" u1  whatsapp {BOB_JID}")
    assert len([line for line in section(output) if line.startswith(" u")]) == 1


def test_a_signal_chat_that_hides_its_number_is_listed_under_its_service_id(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned_signal(
        monkeypatch,
        [
            ["hidden", "outgoing", millis(1), "", SERVICE_ID],
            ["hidden", "incoming", millis(2), "", SERVICE_ID],
            ["pni", "outgoing", millis(1), "", "PNI:0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"],
        ],
    )
    world.config = sidecar_config(
        world.tmp_path, world.db, {"kind": CANNED_SIGNAL[0], **CANNED_SIGNAL[1]}
    )

    _, output = suggest(world, world.contacts())

    assert section(output)[:2] == [
        "not on a card (1 shown of 1):",
        f" u1  signal {SERVICE_ID} (number hidden)",
    ]
    assert "1 conversations with a number, 1 with the number hidden" not in output
    assert "0 conversations with a number, 1 with the number hidden, 1 skipped" in output
    assert "unmatched messenger IDs: 1" in output


def test_the_other_ids_of_a_chat_are_labeled_with_a_person_from_a_card_even_under_yes(
    world: World,
) -> None:
    converse(world.messages, BOB, sent=[0, 1, 2], received=[3])
    world.wacli.message(BOB_JID, age=4, sent=False, sender="4915550101:12@s.whatsapp.net")
    world.wacli.message(BOB_JID, age=5, sent=False, sender=LID)
    world.wacli.message(BOB_JID, age=6, sent=False, sender="4915550999@s.whatsapp.net")
    world.wacli.message(BOB_JID, age=6, sent=True, sender="4915550888@s.whatsapp.net")
    contacts = world.contacts(card("Bob Sample", numbers=(BOB,)))

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    row = next(line.split("\t") for line in output.splitlines() if line.startswith("1\t"))
    assert row[5] == "5 identities"
    assert row[7] == ("chat IDs: 4915550101:12@s.whatsapp.net, 4915550999@s.whatsapp.net, " + LID)
    assert sorted(line.split("\t")[0] for line in world.labels()) == [
        BOB,
        "4915550101:12@s.whatsapp.net",
        BOB_JID,
        "4915550999@s.whatsapp.net",
        LID,
    ]


def test_a_sender_id_that_is_on_a_card_is_no_other_id_of_a_chat_on_no_card(world: World) -> None:
    for age in (0, 1, 2):
        world.wacli.message(LID, age=age, sent=True)
    world.wacli.message(LID, age=3, sent=False, sender="4915550777@s.whatsapp.net")
    contacts = world.contacts(card("Dan Dunn", numbers=("+4915550777",)))

    status, output = suggest(world, contacts, terminal=True, typed="Tobias\n")

    assert status == 0
    assert f"\nu1 {LID}: label?" in output  # one identity: no "(+1 more)"
    assert world.labels() == [f"{LID}\tTobias"]


def test_a_sender_id_that_spells_the_number_of_another_card_is_not_added_to_a_person(
    world: World,
) -> None:
    for age in (0, 1, 2):
        world.wacli.message(BOB_JID, age=age, sent=True)
    world.wacli.message(BOB_JID, age=3, sent=False, sender="4915550777@s.whatsapp.net")
    contacts = world.contacts(
        card("Bob Sample", numbers=(BOB,)), card("Dan Dunn", numbers=("+4915550777",))
    )

    status, _ = suggest(world, contacts, yes=True)

    assert status == 0
    assert world.labels() == [f"{BOB}\tBob Sample", f"{BOB_JID}\tBob Sample"]


def test_an_id_that_two_chats_record_is_the_other_id_of_neither(world: World) -> None:
    carol_jid = "4915550102@s.whatsapp.net"
    for age in (0, 1, 2):
        world.wacli.message(BOB_JID, age=age, sent=True)
        world.wacli.message(carol_jid, age=age, sent=True)
    world.wacli.message(BOB_JID, age=3, sent=False, sender=LID)
    world.wacli.message(carol_jid, age=3, sent=False, sender=LID)
    world.wacli.message(BOB_JID, age=4, sent=False, sender="4915550101:12@s.whatsapp.net")
    contacts = world.contacts(card("Bob Sample", numbers=(BOB,)))

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    assert sorted(line.split("\t")[0] for line in world.labels()) == [
        BOB,
        "4915550101:12@s.whatsapp.net",
        BOB_JID,
    ]
    assert f" u1  whatsapp {carol_jid} (number +4915550102)\n" in output  # a line of her own
    assert LID not in output.split("not on a card")[1]


def test_both_keys_of_a_signal_conversation_are_labeled_with_the_person_on_the_card(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [["bob", "outgoing", millis(age), BOB, SERVICE_ID] for age in (0, 1, 2)]
    canned_signal(monkeypatch, rows + [["bob", "incoming", millis(3), BOB, SERVICE_ID]])
    world.config = sidecar_config(
        world.tmp_path, world.db, {"kind": CANNED_SIGNAL[0], **CANNED_SIGNAL[1]}
    )

    status, _ = suggest(world, world.contacts(card("Bob Sample", numbers=(BOB,))), yes=True)

    assert status == 0
    assert world.labels() == [f"{BOB}\tBob Sample", f"{SERVICE_ID}\tBob Sample"]


def test_a_lid_that_the_map_joins_to_a_card_is_the_persons_and_gets_the_persons_label(
    world: World,
) -> None:
    Session(world.tmp_path / "session.db").link("98765432101234", "4915550101")
    for age in (0, 1, 2):
        world.wacli.message(LID, age=age, sent=True)
    world.wacli.message(LID, age=3, sent=False)
    contacts = world.contacts(card("Bob Sample", numbers=(BOB,)))

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    assert "unmatched messenger IDs: 0" in output
    assert "not on a card" not in output
    assert world.labels() == [f"{BOB}\tBob Sample", f"{LID}\tBob Sample"]

    # Without the map the same chat is nobody's, and the card has no days.
    (world.tmp_path / "session.db").unlink()
    operator(world.db, "label", "remove", "--contact", BOB)
    operator(world.db, "label", "remove", "--contact", LID)
    status, output = suggest(world, contacts, yes=True)
    assert world.labels() == []
    assert f"whatsapp {LID} (number hidden (LID))" in output


def test_a_lid_in_the_phone_column_of_the_map_is_never_a_card_s_number(world: World) -> None:
    session = Session(world.tmp_path / "session.db")
    session.link("98765432101234", "4915550101@lid")  # looks like the number of the card, is not
    for age in (0, 1, 2):
        world.wacli.message(LID, age=age, sent=True)
    world.wacli.message(LID, age=3, sent=False)
    contacts = world.contacts(card("Bob Sample", numbers=(BOB,)))

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    assert world.labels() == []
    assert f"whatsapp {LID} (number hidden (LID))" in output

    # The same row with the valid spelling of the number joins the chat to the card.
    with sqlite3.connect(session.path) as database:
        database.execute("update whatsmeow_lid_map set pn = '4915550101@s.whatsapp.net'")
    suggest(world, contacts, yes=True)
    assert world.labels() == [f"{BOB}\tBob Sample", f"{LID}\tBob Sample"]


@pytest.mark.parametrize("reversed_order", [False, True])
def test_a_lid_that_two_stores_tie_to_two_cards_belongs_to_neither(
    world: World, reversed_order: bool
) -> None:
    stores = []
    for name, number in (("a", "4915550101"), ("b", "4915550102")):
        folder = world.tmp_path / name
        folder.mkdir()
        wacli = Wacli(folder / "wacli.db")
        Session(folder / "session.db").link("98765432101234", number)
        for age in (0, 1, 2):
            wacli.message(LID, age=age, sent=True)
        wacli.message(LID, age=3, sent=False)
        stores.append({"kind": "whatsapp", "path": str(wacli.path)})
    world.config = sidecar_config(
        world.tmp_path, world.db, *(stores[::-1] if reversed_order else stores)
    )
    contacts = world.contacts(
        card("Alice Ahn", numbers=(BOB,)), card("Bea Berg", numbers=("+4915550102",))
    )

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    assert world.labels() == []  # neither card was given the chat's days or its LID
    assert "cards matched: 0" in output
    assert "IDs with conflicting numbers, left without one: 1\n" in output
    assert "unmatched messenger IDs: 1\n" in output
    assert f"whatsapp {LID} (number hidden (conflicting numbers))" in output


@pytest.mark.parametrize("reversed_order", [False, True])
def test_a_sender_id_takes_no_number_from_a_chat_whose_own_number_another_store_disputes(
    world: World, reversed_order: bool
) -> None:
    alias = "55555555555555@lid"
    stores = []
    for name, number in (("a", "4915550101"), ("b", "4915550102")):
        folder = world.tmp_path / name
        folder.mkdir()
        wacli = Wacli(folder / "wacli.db")
        Session(folder / "session.db").link("98765432101234", number)
        for age in (0, 1, 2):
            wacli.message(LID, age=age, sent=True)
        # Only the first store records the sender ID in the chat; the other has it as a chat.
        if name == "a":
            wacli.message(LID, age=3, sent=False, sender=alias)
        else:
            for age in (0, 1, 2):
                wacli.message(alias, age=age, sent=True)
            wacli.message(alias, age=3, sent=False)
        stores.append({"kind": "whatsapp", "path": str(wacli.path)})
    world.config = sidecar_config(
        world.tmp_path, world.db, *(stores[::-1] if reversed_order else stores)
    )
    contacts = world.contacts(
        card("Alice Ahn", numbers=(BOB,)), card("Bea Berg", numbers=("+4915550102",))
    )

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    assert world.labels() == []  # neither card inherited the alias's events or its ID
    assert "cards matched: 0" in output
    assert "IDs with conflicting numbers, left without one: 1\n" in output


@pytest.mark.parametrize("reversed_order", [False, True])
def test_a_lid_that_one_store_ties_to_two_numbers_is_not_joined_by_another_store(
    world: World, reversed_order: bool
) -> None:
    stores = []
    for name, numbers in (("a", ("4915550101", "4915550102")), ("b", ("4915550101",))):
        folder = world.tmp_path / name
        folder.mkdir()
        wacli = Wacli(folder / "wacli.db")
        with closing(sqlite3.connect(folder / "session.db")) as database:  # no key: may repeat
            database.execute("create table whatsmeow_lid_map (lid text, pn text)")
            database.executemany(
                "insert into whatsmeow_lid_map values ('98765432101234', ?)",
                [(number,) for number in numbers],
            )
            database.commit()
        for age in (0, 1, 2):
            wacli.message(LID, age=age, sent=True)
        wacli.message(LID, age=3, sent=False)
        stores.append({"kind": "whatsapp", "path": str(wacli.path)})
    world.config = sidecar_config(
        world.tmp_path, world.db, *(stores[::-1] if reversed_order else stores)
    )
    contacts = world.contacts(
        card("Alice Ahn", numbers=(BOB,)), card("Bea Berg", numbers=("+4915550102",))
    )

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    assert world.labels() == []  # neither card was given the chat's days or its LID
    assert "cards matched: 0" in output
    assert "IDs with conflicting numbers, left without one: 1\n" in output
    assert "unmatched messenger IDs: 1\n" in output
    assert f"whatsapp {LID} (number hidden (conflicting numbers))" in output


def test_the_count_of_unmatched_ids_counts_every_alias_once_before_find_and_more(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    for age in (0, 1, 2):  # a WhatsApp chat with a device that wrote to the operator
        world.wacli.message(BOB_JID, age=age, sent=True)
    world.wacli.message(BOB_JID, age=3, sent=False, sender="4915550101:12@s.whatsapp.net")
    # A chat that only wrote to the operator, with a LID of its own: no contact day, two IDs.
    world.wacli.message("4915550102@s.whatsapp.net", age=2, sent=False, sender=LID)
    canned_signal(
        monkeypatch,
        [
            ["both", "outgoing", millis(1), "+4915550103", SERVICE_ID],
            ["quiet", "incoming", millis(2), "+4915550104", "1111aaaa-aaaa-4bbb-8ccc-0123456789ab"],
        ],
    )
    world.config = sidecar_config(
        world.tmp_path,
        world.db,
        {"kind": "whatsapp", "path": str(world.wacli.path)},
        {"kind": CANNED_SIGNAL[0], **CANNED_SIGNAL[1]},
    )
    contacts = world.contacts()

    _, plain = suggest(world, contacts)
    _, found = suggest(world, contacts, find="nobody")
    _, cut = suggest(world, contacts, more=1)
    _, omitted = suggest(world, contacts, more=0)

    for output in (plain, found, cut, omitted):
        assert "unmatched messenger IDs: 8\n" in output
    assert (
        " u1  whatsapp 4915550101:12@s.whatsapp.net, whatsapp 4915550101@s.whatsapp.net"
        " (number +4915550101)\n"
    ) in plain
    assert f" u2  signal +4915550103, signal {SERVICE_ID}\n" in plain
    assert section(plain)[0] == "not on a card (2 shown of 2):"


def test_the_count_leaves_out_the_aliases_that_a_candidate_cannot_list(world: World) -> None:
    labeled = "11111111111111@lid"
    ambiguous = "55555555555555@lid"
    kept = "4915550101:12@s.whatsapp.net"
    for age in (0, 1, 2):
        world.wacli.message(BOB_JID, age=age, sent=True)
    for sender in (labeled, ambiguous, kept, "4915550777@s.whatsapp.net"):  # the last: Dan's number
        world.wacli.message(BOB_JID, age=3, sent=False, sender=sender)
    world.wacli.message("4915550102@s.whatsapp.net", age=1, sent=True)
    world.wacli.message("4915550102@s.whatsapp.net", age=2, sent=False, sender=ambiguous)
    world.wacli.message(BOB_JID, age=4, sent=False, sender=ambiguous)
    operator(world.db, "label", "add", "--contact", labeled, "--label", "Lia")
    contacts = world.contacts(card("Dan Dunn", numbers=("+4915550777",)))

    _, output = suggest(world, contacts)

    # Two chats, and the one alias that only the first chat records and that is free to label.
    assert "unmatched messenger IDs: 3\n" in output
    assert f" u1  whatsapp {kept}, whatsapp {BOB_JID} (number +4915550101)\n" in output


def test_more_cuts_the_section_and_says_how_many_are_left(world: World) -> None:
    for number in range(53):
        world.messages.message(f"+49155500{1000 + number}", age=1, sent=True)
    contacts = world.contacts()

    _, default = suggest(world, contacts)
    _, few = suggest(world, contacts, more=2)
    _, omitted = suggest(world, contacts, more=0)
    _, capped = suggest(world, contacts, more=300)

    assert section(default)[0] == "not on a card (50 shown of 53):"
    assert "  3 more not shown: --more N lists up to 250, --find TEXT narrows the list" in default
    assert section(few)[0] == "not on a card (2 shown of 53):"
    assert "  51 more not shown" in few
    assert "not on a card" not in omitted and "unmatched messenger IDs: 53" in omitted
    assert "--more is capped at 250" in capped and section(capped)[0].endswith("(53 shown of 53):")
    with pytest.raises(SuggestError, match="--more is 0 or more"):
        suggest(world, contacts, more=-1)


def test_find_chooses_by_number_or_by_the_name_of_a_card_before_the_cut(world: World) -> None:
    three_numbers(world)
    contacts = world.contacts(
        card("Tobias 🙂", numbers=("+49 155 5010 2",)),  # a name that is no valid label
        card("Carol Berg", numbers=("+49 155 5010 3",)),  # a person, so not listed
    )

    _, by_name = suggest(world, contacts, find="tobias")
    _, by_digits = suggest(world, contacts, find="+49 155 5010 2")
    _, by_region = suggest(world, contacts, find="01555 0102", region="DE")
    _, cut_first = suggest(world, contacts, find="+49155501", more=1)
    _, nobody = suggest(world, contacts, find="nobody")

    for output in (by_name, by_digits, by_region):
        assert [line for line in section(output) if line.startswith(" u")] == [
            " u1  imessage +4915550102"
        ]
    assert section(by_name)[0] == 'not on a card, matching "tobias" (1 shown of 1):'
    assert "🙂" not in by_name  # the name finds the line and is never shown
    assert section(cut_first)[0] == 'not on a card, matching "+49155501" (1 shown of 2):'
    assert section(nobody) == ['not on a card, matching "nobody": none of 2']
    with pytest.raises(SuggestError, match="--find needs some text"):
        suggest(world, contacts, find="  ")


def test_find_changes_nothing_that_the_bulk_answer_and_yes_write(world: World) -> None:
    converse(world.messages, ELLA, sent=[0, 1, 2], received=[3])
    three_numbers(world)
    contacts = world.contacts()

    status, _ = suggest(world, contacts, find="0102", yes=True)

    assert status == 0
    assert world.labels() == [f"{ELLA}\tElla Aaltonen"]


def test_nothing_is_asked_off_a_terminal_and_nothing_is_asked_under_yes(world: World) -> None:
    three_numbers(world)
    converse(world.messages, ELLA, sent=[0, 1, 2], received=[3])
    contacts = world.contacts()

    piped, piped_output = suggest(world, contacts, typed="y\nBob\nBob\nBob\n")
    under_yes, yes_output = suggest(world, contacts, terminal=True, yes=True, typed="Bob\n")

    assert (piped, under_yes) == (0, 0)  # the bulk "y" wrote Ella and nothing else
    assert "label?" not in piped_output + yes_output
    assert "no question is asked" in piped_output and "no question is asked" in yes_output
    assert world.labels() == [f"{ELLA}\tElla Aaltonen"]


def test_the_operator_labels_a_line_by_typing_the_label_and_one_write_follows(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    three_numbers(world)
    converse(world.messages, ELLA, sent=[0, 1, 2], received=[3])
    writes: list[object] = []

    def counting(access: Access, selected: Sequence[tuple[str, Sequence[str]]], **kw: bool) -> int:
        writes.append(selected)
        return write_labels(access, selected, **kw)

    monkeypatch.setattr("glovebox.suggest.command.write_labels", counting)

    status, output = suggest(world, world.contacts(), terminal=True, typed="y\nBob Sample\nq\n")

    assert status == 0
    assert len(writes) == 1  # the bulk answer and the typed label, written together at the end
    assert "u1 +4915550101: label? [type a label / Enter = skip / q = stop asking] " in output
    assert "u3 +4915550102: label?" not in output  # `q` stopped the asking
    assert "confirmed: 2 label(s) for 2 contact(s)\nwrote 2 label(s)\n" in output
    assert world.labels() == [f"{BOB}\tBob Sample", f"{ELLA}\tElla Aaltonen"]


def test_no_to_the_bulk_question_goes_on_to_the_lines_and_a_label_can_be_one_character(
    world: World,
) -> None:
    three_numbers(world)
    converse(world.messages, ELLA, sent=[0, 1, 2], received=[3])

    status, output = suggest(world, world.contacts(), terminal=True, typed="n\n=q\nq\n")

    assert status == 0
    assert "wrote 1 label(s)" in output
    assert world.labels() == [f"{BOB}\tq"]


def test_a_label_is_read_in_normal_form_c_and_asked_again_until_it_is_one(
    world: World,
) -> None:
    three_numbers(world)

    status, output = suggest(
        world, world.contacts(), terminal=True, typed="Bob!\n Bob\nAmélie\nq\n"
    )

    assert status == 0
    assert output.count("  not a label: a label is 1 to 40 letters") == 2
    assert world.labels() == [f"{BOB}\tAmélie"]


def test_a_label_that_already_names_another_contact_is_said_so_and_still_accepted(
    world: World,
) -> None:
    three_numbers(world)
    operator(world.db, "label", "add", "--contact", "+4915550199", "--label", "Bob")
    operator(world.db, "label", "add", "--contact", "+4915550198", "--label", "Bob")

    status, output = suggest(world, world.contacts(), terminal=True, typed="Bob\nBob\nCarol\n")

    assert status == 0
    assert "  note: also the label of 2 other contacts\n" in output
    assert "  note: also the label of 3 other contacts\n" in output
    assert output.count("note:") == 2
    assert [line.split("\t")[1] for line in world.labels()].count("Bob") == 4


def test_asked_and_confirmed_nothing_is_status_1_and_nothing_proposed_is_status_0(
    world: World,
) -> None:
    three_numbers(world)
    skipped, skipped_output = suggest(world, world.contacts(), terminal=True, typed="\n\n\n")
    stopped, _ = suggest(world, world.contacts(), terminal=True, typed="q\n")
    empty = Messages(world.tmp_path / "other-chat.db")
    nothing = sidecar_config(
        world.tmp_path, world.db, {"kind": "imessage", "path": str(empty.path)}
    )
    world.config = nothing

    proposed, proposed_output = suggest(world, world.contacts(), terminal=True)

    assert (skipped, stopped, proposed) == (1, 1, 0)
    assert "nothing written" in skipped_output
    assert "nothing to write" in proposed_output and "label?" not in proposed_output
    assert world.labels() == []


class Interrupted(Terminal):
    """A keyboard that answers what it was given and then the operator presses Ctrl-C."""

    def readline(self, size: int = -1, /) -> str:  # type: ignore[override]
        line = super().readline(size)
        if not line:
            raise KeyboardInterrupt
        return line


def test_an_interrupt_writes_nothing_not_even_the_bulk_answer_or_a_label_already_typed(
    world: World,
) -> None:
    three_numbers(world)
    converse(world.messages, ELLA, sent=[0, 1, 2], received=[3])

    status, output = suggest(
        world, world.contacts(), out=Terminal(), stdin=Interrupted("y\nBob Sample\n")
    )

    assert status == 1
    assert "interrupted: nothing written" in output
    assert world.labels() == []


def test_the_end_of_the_input_stops_the_questions_as_q_does_and_keeps_what_was_confirmed(
    world: World,
) -> None:
    three_numbers(world)
    converse(world.messages, ELLA, sent=[0, 1, 2], received=[3])

    status, output = suggest(world, world.contacts(), terminal=True, typed="y\nBob Sample\n")

    assert status == 0
    assert "wrote 2 label(s)" in output
    assert world.labels() == [f"{BOB}\tBob Sample", f"{ELLA}\tElla Aaltonen"]


class RacingTerminal(Terminal):
    """The operator's terminal where, while the plan is open, another command labels a contact."""

    def __init__(self, db: Path, contact: str) -> None:
        super().__init__()
        self._race = (db, contact)

    def write(self, text: str, /) -> int:
        if text.startswith("confirmed:"):
            operator(self._race[0], "label", "add", "--contact", self._race[1], "--label", "Boss")
        return super().write(text)


def test_a_label_added_while_the_questions_were_open_is_kept_and_not_counted_as_written(
    world: World,
) -> None:
    three_numbers(world)

    status, output = suggest(
        world,
        world.contacts(),
        out=RacingTerminal(world.db, BOB),
        stdin=Terminal("Bob Sample\nBob Berg\nq\n"),
    )

    assert status == 0
    assert "wrote 1 label(s)\n1 already labeled meanwhile, left as they are\n" in output
    assert world.labels() == [f"{BOB}\tBoss", "+4915550103\tBob Berg"]


def test_the_real_command_asks_on_a_terminal_and_writes_what_the_operator_typed(
    world: World,
) -> None:
    Session(world.tmp_path / "session.db").link("98765432101234", "4915550101")
    for age in (0, 1):
        world.wacli.message(LID, age=age, sent=True)
    contacts = world.contacts()
    master, slave = pty.openpty()
    argv = [
        sys.executable,
        "-m",
        "glovebox",
        "label",
        "suggest",
        str(contacts),
        "--config",
        str(world.config),
    ]
    environment = clean_environment(world.db)
    with subprocess.Popen(
        argv, stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=environment, text=True
    ) as child:
        os.close(slave)
        os.write(master, b"Tobias Test\n")
        output = _until_closed(master)
        status = child.wait(timeout=60)
    os.close(master)

    assert status == 0, child.stderr
    assert f"u1 {LID}: label? [type a label / Enter = skip / q = stop asking] " in output
    assert "wrote 1 label(s)" in output
    assert world.labels() == [f"{LID}\tTobias Test"]


def _until_closed(master: int) -> str:
    chunks: list[bytes] = []
    while True:
        try:
            data = os.read(master, 4096)
        except OSError:  # Linux: the other side is closed
            break
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks).decode(errors="replace").replace("\r\n", "\n")


def test_a_chat_with_a_label_on_only_one_of_its_ids_lists_the_others(world: World) -> None:
    Session(world.tmp_path / "session.db").link("98765432101234", "4915550101")
    for age in (0, 1):
        world.wacli.message(LID, age=age, sent=True)
        world.wacli.message(BOB_JID, age=age + 2, sent=True)
    operator(world.db, "label", "add", "--contact", BOB_JID, "--label", "Bob Sample")

    _, output = suggest(world, world.contacts())

    assert section(output)[:2] == [
        "not on a card (1 shown of 1):",
        f" u1  whatsapp {LID} (number +4915550101)",
    ]
    assert "unmatched messenger IDs: 1" in output
