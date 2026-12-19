"""`glovebox label suggest`: the sections "not on a card" (GLB-2.01) and "on a card, not
proposed" (GLB-2.02), and the questions about them.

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
    top: int = command.DEFAULT_TOP,
) -> tuple[int, str]:
    """Run the command as `command.run`, on a terminal or not, and return its status and what it
    printed."""
    out = out or (Terminal() if terminal else io.StringIO())
    stdin = stdin or (Terminal(typed) if terminal else io.StringIO(typed))
    status = command.run(
        contacts,
        world.config,
        top=top,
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


SECTION = "on a card, not proposed"
DAVE = "+4915550103"
DAVE_JID = "4915550103@s.whatsapp.net"


def seven_people(world: World) -> Path:
    """An address book of seven people the operator wrote to, and its cards: two who are eligible
    (`Ann`, who is the one that fits `--top 1`, and `Bea`), three who are not (`Cy`: nothing came
    back, `Di`: two days, `Gus`: one day and nothing back), one who only wrote to the operator
    (`Ed`) and one who has a label already (`Flo`)."""
    converse(world.messages, "+4915550101", sent=[0, 1, 2, 3], received=[4])
    converse(world.messages, "+4915550102", sent=[10, 11, 12], received=[13])
    converse(world.messages, "+4915550103", sent=[5, 6, 7, 8], received=[])
    converse(world.messages, "+4915550104", sent=[2, 3], received=[4])
    world.messages.message("+4915550105", age=2, sent=False)
    converse(world.messages, "+4915550106", sent=[1, 2, 3], received=[4])
    converse(world.messages, "+4915550107", sent=[9], received=[])
    operator(world.db, "label", "add", "--contact", "+4915550106", "--label", "Flo Fox")
    names = ("Ann Aho", "Bea Berg", "Cy Cole", "Di Dunn", "Ed Eng", "Flo Fox", "Gus Gray")
    return world.contacts(
        *(card(name, numbers=(f"+491555010{place}",)) for place, name in enumerate(names, start=1))
    )


def two_daves(world: World, *others: list[str]) -> Path:
    """Two cards that share a number, which the operator wrote to on three days (iMessage and
    WhatsApp) and which wrote back, and the WhatsApp ID of the number, which the store holds."""
    converse(world.messages, DAVE, sent=[0, 1], received=[3])
    world.wacli.message(DAVE_JID, age=2, sent=True)
    return world.contacts(
        card("Dave Dunn", numbers=(DAVE,)), card("Dave Work", numbers=("+49 155 5010 3",)), *others
    )


def test_a_person_below_the_cut_or_not_eligible_is_listed_with_the_reason(world: World) -> None:
    contacts = seven_people(world)
    converse(world.messages, "+4915550199", sent=[0, 1], received=[])  # on no card

    _, output = suggest(world, contacts, top=1)

    assert section(output, SECTION) == [
        f"{SECTION} (4 shown of 4):",
        " c1  Bea Berg  2.94  3 contact days  imessage  eligible: rank 2, below --top 1",
        " c2  Cy Cole  3.95  4 contact days  imessage  not eligible: nothing received",
        " c3  Di Dunn  1.99  2 contact days  imessage  not eligible: 2 of 3 contact days",
        " c4  Gus Gray  0.98  1 contact days  imessage"
        "  not eligible: 1 of 3 contact days, nothing received",
    ]
    assert output.startswith("1\tAnn Aho\t")  # the list within --top is as before
    assert "Ed Eng" not in output  # wrote to the operator, who never wrote back
    assert "Flo Fox" not in "\n".join(section(output, SECTION))  # nothing left to label
    assert output.index(SECTION) < output.index("not on a card")
    assert "no question is asked: one is asked on a terminal, and not with --yes\n" in output


@pytest.mark.parametrize(("terminal", "yes"), [(False, False), (True, True)])
def test_the_bulk_answer_and_yes_write_the_list_within_top_and_nobody_else(
    world: World, terminal: bool, yes: bool
) -> None:
    contacts = seven_people(world)

    status, output = suggest(
        world, contacts, top=1, terminal=terminal, yes=yes, typed="y\n" + "Bob\n" * 6
    )

    assert status == 0
    assert "label?" not in output
    assert world.labels() == ["+4915550101\tAnn Aho", "+4915550106\tFlo Fox"]


def test_the_operator_names_a_person_not_proposed_by_y_or_by_typing_and_one_write_follows(
    world: World,
) -> None:
    contacts = seven_people(world)
    world.wacli.message("4915550102@s.whatsapp.net", age=14, sent=False, sender=LID)

    status, output = suggest(world, contacts, top=1, terminal=True, typed="y\ny\nCyrus\n\n=y\n")

    assert status == 0
    assert (
        "c1 Bea Berg, 3 identities: label? [y = Bea Berg / type another / Enter = skip"
        " / q = stop asking] "
    ) in output
    assert "c4 Gus Gray, 1 identity: label? [y = Gus Gray / " in output
    assert "  Cyrus: 1 identity\n" in output
    assert "confirmed: 6 label(s) for 4 contact(s)\nwrote 6 label(s)\n" in output
    assert world.labels() == [
        "+4915550101\tAnn Aho",
        "+4915550102\tBea Berg",
        "+4915550103\tCyrus",
        "+4915550106\tFlo Fox",
        "+4915550107\ty",
        "4915550102@s.whatsapp.net\tBea Berg",
        f"{LID}\tBea Berg",
    ]


def test_stop_ends_the_lines_and_a_name_is_offered_on_its_own_line_only(world: World) -> None:
    contacts = seven_people(world)

    status, output = suggest(world, contacts, top=1, terminal=True, typed="n\nq\n")

    assert status == 1
    assert "c1 Bea Berg" in output and "c2 Cy Cole" not in output
    assert world.labels() == ["+4915550106\tFlo Fox"]


def test_more_cuts_each_section_and_zero_leaves_both_out(world: World) -> None:
    contacts = seven_people(world)
    for number in range(3):
        world.messages.message(f"+49155501{number}", age=1, sent=True)

    _, cut = suggest(world, contacts, top=1, more=2)
    _, omitted = suggest(world, contacts, top=1, more=0)

    assert section(cut, SECTION)[0] == f"{SECTION} (2 shown of 4):"
    assert section(cut, "not on a card")[0] == "not on a card (2 shown of 3):"
    assert cut.count("  2 more not shown: --more N lists up to 250") == 1
    assert cut.count("  1 more not shown: --more N lists up to 250") == 1
    assert SECTION not in omitted and "not on a card" not in omitted
    assert "cards matched: 7" in omitted


def test_find_chooses_the_people_by_name_or_number_and_writes_nothing_more(world: World) -> None:
    contacts = seven_people(world)

    _, by_name = suggest(world, contacts, top=1, find="cole")
    _, by_digits = suggest(world, contacts, top=1, find="+49 155 5010 4")
    _, by_region = suggest(world, contacts, top=1, find="01555 0104", region="DE")
    _, nobody = suggest(world, contacts, top=1, find="nobody")
    status, _ = suggest(world, contacts, top=1, find="Gray", yes=True)

    assert section(by_name, SECTION)[0:2] == [
        'on a card, not proposed, matching "cole" (1 shown of 1):',
        " c1  Cy Cole  3.95  4 contact days  imessage  not eligible: nothing received",
    ]
    for output in (by_digits, by_region):
        assert [line.split()[1:3] for line in section(output, SECTION)[1:]] == [["Di", "Dunn"]]
    assert section(nobody, SECTION) == [f'{SECTION}, matching "nobody": none of 4']
    assert status == 0
    assert world.labels() == ["+4915550101\tAnn Aho", "+4915550106\tFlo Fox"]


def test_a_shared_number_is_listed_once_with_the_names_of_its_cards(world: World) -> None:
    contacts = two_daves(world, card("Eve Ek", numbers=("+4915550104",)))
    world.wacli.message(DAVE_JID, age=4, sent=False, sender=LID)
    converse(world.messages, "+4915550104", sent=[5], received=[])

    status, output = suggest(world, contacts)

    assert status == 0
    assert section(output, SECTION) == [
        f"{SECTION} (2 shown of 2):",
        f" s1  {DAVE}, {DAVE_JID}, {LID}, on 2 cards",
        "     3 contact days, last 2026-01-10, received: yes, score 2.99",
        "     a) Dave Dunn",
        "     b) Dave Work",
        " c1  Eve Ek  0.99  1 contact days  imessage"
        "  not eligible: 1 of 3 contact days, nothing received",
    ]
    assert "duplicate identities dropped: 2" in output
    assert "not on a card" not in output and "unmatched messenger IDs: 0" in output


def test_a_letter_names_a_shared_number_for_every_id_of_its_chats(world: World) -> None:
    contacts = two_daves(world)
    world.wacli.message(DAVE_JID, age=4, sent=False, sender=LID)

    status, output = suggest(world, contacts, terminal=True, typed="b\n")

    assert status == 0
    assert (
        f"s1 {DAVE} (+2 more): label? [a = Dave Dunn / b = Dave Work / type another"
        " / Enter = skip / q = stop asking] "
    ) in output
    assert "  Dave Work: 3 identities\n" in output
    assert world.labels() == [f"{DAVE}\tDave Work", f"{DAVE_JID}\tDave Work", f"{LID}\tDave Work"]


def test_a_shared_number_can_be_named_by_typing_and_is_never_written_in_bulk(
    world: World,
) -> None:
    contacts = two_daves(world)

    piped, _ = suggest(world, contacts, typed="a\nDavid\n")
    under_yes, _ = suggest(world, contacts, terminal=True, yes=True, typed="a\n")
    asked, _ = suggest(world, contacts, terminal=True, typed="=a\n")

    assert (piped, under_yes, asked) == (0, 0, 0)
    assert world.labels() == [f"{DAVE}\ta", f"{DAVE_JID}\ta"]


def test_a_name_that_two_cards_hold_is_offered_once_and_the_cards_are_all_counted(
    world: World,
) -> None:
    contacts = two_daves(world, card("Dave Dunn", numbers=(DAVE,)))

    status, output = suggest(world, contacts, terminal=True, typed="a\n")

    assert status == 0
    assert f" s1  {DAVE}, {DAVE_JID}, on 3 cards\n" in output
    assert section(output, SECTION)[3:5] == ["     a) Dave Dunn", "     b) Dave Work"]
    assert world.labels() == [f"{DAVE}\tDave Dunn", f"{DAVE_JID}\tDave Dunn"]


@pytest.mark.parametrize(
    ("count", "key", "chosen", "last_key"),
    [(18, "s", "Dave 17", "s"), (27, "#26", "Dave 25", "#27")],
)
def test_every_name_of_a_shared_number_is_shown_with_a_key_and_q_is_never_one(
    world: World, count: int, key: str, chosen: str, last_key: str
) -> None:
    converse(world.messages, DAVE, sent=[0, 1, 2], received=[3])
    cards = [card(f"Dave {place:02}", numbers=(DAVE,)) for place in range(count)]
    contacts = world.contacts(*cards)

    status, output = suggest(world, contacts, terminal=True, typed=f"{key}\n")

    assert status == 0
    shown_keys = [line.split(")")[0].strip() for line in section(output, SECTION) if ") " in line]
    assert len(shown_keys) == count == len(set(shown_keys))
    assert "q" not in shown_keys and shown_keys[16] == "r"  # `q` stops asking, so it names no card
    assert f"     {last_key}) Dave {count - 1:02}\n" in output
    assert "more names" not in output
    assert world.labels() == [f"{DAVE}\t{chosen}"]


def test_a_person_with_a_labeled_phone_is_found_by_it_and_only_the_email_is_labeled(
    world: World,
) -> None:
    world.messages.message("+4915550108", age=1, sent=True)
    operator(world.db, "label", "add", "--contact", "+4915550108", "--label", "Fay")
    contacts = world.contacts(
        card("Fay Fox", emails=("fay@example.test",), numbers=("+4915550108",))
    )

    _, by_phone = suggest(world, contacts, find="5550108")
    _, by_digits = suggest(world, contacts, find="+49 155 5010 8")
    _, nobody = suggest(world, contacts, find="nobody")
    status, asked = suggest(world, contacts, find="5550108", terminal=True, typed="y\n")

    for output in (by_phone, by_digits):
        assert section(output, SECTION)[1] == (
            " c1  Fay Fox  1.00  1 contact days  imessage"
            "  not eligible: 1 of 3 contact days, nothing received"
        )
    assert section(nobody, SECTION) == [f'{SECTION}, matching "nobody": none of 1']
    assert status == 0
    assert "c1 Fay Fox, 1 identity: label? [y = Fay Fox / " in asked
    assert "wrote 1 label(s)\n" in asked
    assert world.labels() == ["+4915550108\tFay", "fay@example.test\tFay Fox"]


def test_find_reaches_a_person_below_the_cut_by_a_labeled_number_and_never_a_labeled_person(
    world: World,
) -> None:
    converse(world.messages, "+4915550101", sent=[0, 1, 2, 3], received=[4])
    converse(world.messages, "+4915550102", sent=[5, 6, 7], received=[8])
    converse(world.messages, "+4915550106", sent=[1, 2, 3], received=[4])
    for number, name in (("+4915550102", "Bea"), ("+4915550106", "Flo Fox")):
        operator(world.db, "label", "add", "--contact", number, "--label", name)
    contacts = world.contacts(
        card("Ann Aho", numbers=("+4915550101",)),
        card("Bea Berg", emails=("bea@example.test",), numbers=("+4915550102",)),
        card("Flo Fox", numbers=("+4915550106",)),
    )

    _, by_region = suggest(world, contacts, top=1, find="01555 0102", region="DE")
    _, labeled = suggest(world, contacts, top=1, find="0106")

    assert section(by_region, SECTION)[1].endswith("eligible: rank 2, below --top 1")
    assert section(labeled, SECTION) == [f'{SECTION}, matching "0106": none of 1']


def test_q_stops_asking_on_a_line_with_many_names(world: World) -> None:
    converse(world.messages, DAVE, sent=[0, 1, 2], received=[3])
    contacts = world.contacts(*[card(f"Dave {n:02}", numbers=(DAVE,)) for n in range(18)])

    status, _ = suggest(world, contacts, terminal=True, typed="q\n")

    assert status == 1
    assert world.labels() == []


def test_a_labeled_shared_number_still_shows_and_is_found_while_an_opaque_id_needs_a_label(
    world: World,
) -> None:
    contacts = two_daves(world)
    world.wacli.message(DAVE_JID, age=4, sent=False, sender=LID)
    for identity in (DAVE, DAVE_JID):
        operator(world.db, "label", "add", "--contact", identity, "--label", "Dave")

    _, plain = suggest(world, contacts)
    _, by_number = suggest(world, contacts, find="5010 3")
    status, asked = suggest(world, contacts, find="+4915550103", terminal=True, typed="b\n")

    assert section(plain, SECTION)[:2] == [
        f"{SECTION} (1 shown of 1):",
        f" s1  {DAVE} (labeled), {DAVE_JID} (labeled), {LID}, on 2 cards",
    ]
    assert section(by_number, SECTION)[0] == f'{SECTION}, matching "5010 3" (1 shown of 1):'
    assert f"s1 {LID}: label? [a = Dave Dunn / b = Dave Work" in asked
    assert status == 0
    assert "wrote 1 label(s)\n" in asked
    assert world.labels() == [f"{DAVE}\tDave", f"{DAVE_JID}\tDave", f"{LID}\tDave Work"]


def test_an_interrupt_writes_nothing_of_the_lines_of_people_not_proposed(world: World) -> None:
    contacts = seven_people(world)

    status, output = suggest(
        world, contacts, top=1, out=Terminal(), stdin=Interrupted("y\ny\nCyrus\n")
    )

    assert status == 1
    assert "interrupted: nothing written" in output
    assert world.labels() == ["+4915550106\tFlo Fox"]


def test_a_shared_number_that_is_labeled_or_not_eligible_is_dropped_or_marked(
    world: World,
) -> None:
    converse(world.messages, DAVE, sent=[1], received=[])
    contacts = world.contacts(
        card("Dave Dunn", numbers=(DAVE,)), card("Dave Work", numbers=(DAVE,))
    )

    _, unlabeled = suggest(world, contacts)
    operator(world.db, "label", "add", "--contact", DAVE, "--label", "Dave")
    _, labeled = suggest(world, contacts)

    assert section(unlabeled, SECTION)[1:3] == [
        f" s1  {DAVE}, on 2 cards",
        "     1 contact days, last 2026-01-09, received: no, score 1.00"
        "   not eligible: 1 of 3 contact days, nothing received",
    ]
    assert SECTION not in labeled


def test_find_chooses_a_shared_number_by_the_name_of_a_card_that_holds_it(world: World) -> None:
    contacts = two_daves(world)

    _, by_name = suggest(world, contacts, find="work")
    _, by_number = suggest(world, contacts, find="5010 3")
    _, other = suggest(world, contacts, find="Ella")

    for find, output in (("work", by_name), ("5010 3", by_number)):
        assert section(output, SECTION)[:2] == [
            f'{SECTION}, matching "{find}" (1 shown of 1):',
            f" s1  {DAVE}, {DAVE_JID}, on 2 cards",
        ]
    assert section(other, SECTION) == [f'{SECTION}, matching "Ella": none of 1']
