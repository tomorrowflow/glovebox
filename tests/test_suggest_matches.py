"""`glovebox label suggest` (GLB-2.05): after the write, how many stored items each label matches.

The counts are read from the gate's database in the run, `items.contact_digest` against the digest
of each labeled identity: for each label just written, and as one total for the labels that were
there before. Counts only, never an item's content or a digest. The items are put in the gate's
database below the seam (`World.store_items`), with the keyed digest the gate itself computes.
All names, IDs and numbers are fictional.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from glovebox.access import Access
from glovebox.label_import import write_label_identities
from glovebox.suggest import label_matches
from glovebox.suggest.events import SuggestError
from tests.conftest import operator
from tests.suggest_fixtures import card, converse
from tests.suggest_world import (  # noqa: F401
    ELLA,
    ITEM_SENTINEL,
    Terminal,
    World,
    book_source,
    make_world,
    suggest,
)

# Every test of this module runs through the vCard and through the live book (GLB-3.06).
pytestmark = pytest.mark.usefixtures("book_source")

BOB = "+4915550101"
BOB_JID = "4915550101@s.whatsapp.net"
HEADER = "stored items each label matches, counted in the gate's database after the write:"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def ella_and_bob(world: World) -> None:
    """Ella, on a card and eligible, and a number on no card that the operator can label."""
    converse(world.messages, ELLA, sent=[0, 1, 2], received=[3])
    converse(world.messages, BOB, sent=[0, 1, 2], received=[3])


def counted(output: str) -> list[str]:
    """The lines under the header of the counts, up to the first line that is not indented."""
    lines = output.splitlines()
    start = lines.index(HEADER) + 1
    end = next((n for n in range(start, len(lines)) if not lines[n].startswith("  ")), len(lines))
    return lines[start:end]


def test_each_label_just_written_says_how_many_stored_items_it_matches(world: World) -> None:
    ella_and_bob(world)
    world.store_items(ELLA, 2)
    world.store_items(BOB, 3)
    world.store_items("+4915550199", 4)  # a sender nobody labeled: in no count

    status, output = suggest(world, world.contacts(), terminal=True, typed="y\nBob Sample\nq\n")

    assert status == 0
    assert counted(output) == [
        "  Ella Aaltonen: 2 items under 1 of 1 identity",
        "  Bob Sample: 3 items under 1 of 1 identity",
        "  earlier labels: 0 identities, 0 items, 0 identities with no item",
    ]
    assert output.index("wrote 2 label(s)") < output.index(HEADER)


def test_a_label_under_a_key_no_stored_item_has_matches_zero_and_says_so(world: World) -> None:
    ella_and_bob(world)
    world.store_items(BOB_JID, 5)  # the gate sees the sender under its WhatsApp ID, not the number

    status, output = suggest(world, world.contacts(), terminal=True, typed="y\nBob Sample\nq\n")

    assert status == 0
    assert counted(output)[:2] == [
        "  Ella Aaltonen: 0 items under 0 of 1 identity",
        "  Bob Sample: 0 items under 0 of 1 identity",
    ]
    assert world.labels() == [f"{BOB}\tBob Sample", f"{ELLA}\tElla Aaltonen"]


def test_a_person_with_several_identities_counts_the_items_of_each_once(world: World) -> None:
    converse(world.messages, ELLA, sent=[0, 1], received=[2])
    converse(world.messages, BOB, sent=[3, 4], received=[5])
    contacts = world.contacts(card("Ella Aaltonen", emails=(ELLA,), numbers=(BOB,)))
    world.store_items(ELLA, 2)
    world.store_items(BOB, 3)
    world.store_items("ella@elsewhere.test", 7)  # her name, another address: never hers

    status, output = suggest(world, contacts, yes=True)

    assert status == 0
    assert counted(output)[0] == "  Ella Aaltonen: 5 items under 2 of 2 identities"


def test_an_identity_confirmed_twice_is_written_and_counted_once_for_the_label_stored(
    world: World,
) -> None:
    world.store_items(BOB, 3)
    world.store_items(ELLA, 2)
    confirmed = [("Bob Sample", (BOB, BOB)), ("Bob Berg", (BOB, ELLA)), ("Ella Aaltonen", (ELLA,))]
    inserted = write_label_identities(Access(world.db), confirmed, insert_only=True)

    matches = label_matches.read_matches(world.db, inserted)

    # The first line that named an identity got it; the others only add what is still theirs.
    assert inserted == [BOB, ELLA]
    assert [(m.label, m.identities, m.matching, m.items) for m in matches.written] == [
        ("Bob Sample", 1, 1, 3),
        ("Bob Berg", 1, 1, 2),
    ]
    assert (matches.earlier_identities, matches.earlier_items) == (0, 0)


def test_two_contacts_confirmed_with_one_label_are_one_row_that_totals_both(world: World) -> None:
    other = "+4915550103"
    converse(world.messages, BOB, sent=[0, 1, 2], received=[3])
    converse(world.messages, other, sent=[0, 1, 2], received=[3])
    world.store_items(BOB, 2)
    world.store_items(other, 3)

    status, output = suggest(world, world.contacts(), terminal=True, typed="Dave Work\nDave Work\n")

    assert status == 0
    assert counted(output) == [
        "  Dave Work: 5 items under 2 of 2 identities",
        "  earlier labels: 0 identities, 0 items, 0 identities with no item",
    ]
    assert world.labels() == [f"{BOB}\tDave Work", f"{other}\tDave Work"]


def test_one_label_with_a_key_that_matches_and_one_that_does_not_is_one_row(world: World) -> None:
    other = "+4915550103"
    converse(world.messages, BOB, sent=[0, 1, 2], received=[3])
    converse(world.messages, other, sent=[0, 1, 2], received=[3])
    world.store_items(BOB, 4)  # the other number has no stored item

    _, output = suggest(world, world.contacts(), terminal=True, typed="Dave Work\nDave Work\n")

    assert counted(output)[0] == "  Dave Work: 4 items under 1 of 2 identities"


class RacingTerminal(Terminal):
    """The operator's terminal where, while the plan is open, another command labels a contact."""

    def __init__(self, db: Path, contact: str, label: str) -> None:
        super().__init__()
        self._race = (db, contact, label)

    def write(self, text: str, /) -> int:
        if text.startswith("confirmed:"):
            db, contact, label = self._race
            operator(db, "label", "add", "--contact", contact, "--label", label)
        return super().write(text)


def test_a_competing_insert_of_the_same_label_is_in_the_earlier_total_only(world: World) -> None:
    other = "+4915550103"
    converse(world.messages, BOB, sent=[0, 1, 2], received=[3])
    converse(world.messages, other, sent=[0, 1, 2], received=[3])
    world.store_items(BOB, 3)
    world.store_items(other, 2)

    # Another command labels the first number "Dave Work" before this run's write: the run's
    # insert of that identity is skipped, though the label text is the one it confirmed.
    status, output = suggest(
        world,
        world.contacts(),
        out=RacingTerminal(world.db, BOB, "Dave Work"),
        stdin=Terminal("Dave Work\nDave Work\n"),
    )

    assert status == 0
    assert "wrote 1 label(s)\n1 already labeled meanwhile, left as they are\n" in output
    assert counted(output) == [
        "  Dave Work: 2 items under 1 of 1 identity",
        "  earlier labels: 1 identity, 3 items, 0 identities with no item",
    ]


def test_the_labels_that_were_there_before_are_one_total_and_never_part_of_the_new_ones(
    world: World,
) -> None:
    ella_and_bob(world)
    for contact, label in (
        ("+4915550177", "Old One"),
        ("old@example.test", "Old Two"),
        ("+4915550188", "Old Three"),
    ):
        operator(world.db, "label", "add", "--contact", contact, "--label", label)
    world.store_items("+4915550177", 2)
    world.store_items("old@example.test", 4)
    world.store_items(ELLA, 1)

    status, output = suggest(world, world.contacts(), yes=True)

    assert status == 0
    assert counted(output) == [
        "  Ella Aaltonen: 1 item under 1 of 1 identity",
        "  earlier labels: 3 identities, 6 items, 1 identity with no item",
    ]


def test_an_identity_that_kept_its_earlier_label_is_an_earlier_label_not_a_new_one(
    world: World,
) -> None:
    ella_and_bob(world)
    world.store_items(ELLA, 2)
    operator(world.db, "label", "add", "--contact", ELLA, "--label", "Boss")

    # Ella has a label before the run: she is not proposed, so only Bob is written.
    _, output = suggest(world, world.contacts(), terminal=True, typed="Bob Sample\nq\n")

    assert counted(output) == [
        "  Bob Sample: 0 items under 0 of 1 identity",
        "  earlier labels: 1 identity, 2 items, 0 identities with no item",
    ]


def test_the_counts_are_printed_off_a_terminal_and_under_yes_too(world: World) -> None:
    ella_and_bob(world)
    world.store_items(ELLA, 2)

    status, output = suggest(world, world.contacts(), yes=True, terminal=True)

    assert status == 0
    assert counted(output)[0] == "  Ella Aaltonen: 2 items under 1 of 1 identity"


def test_nothing_written_is_nothing_counted(world: World) -> None:
    ella_and_bob(world)
    world.store_items(ELLA, 2)

    status, output = suggest(world, world.contacts(), terminal=True, typed="n\nq\n")

    assert status == 1
    assert HEADER not in output


def test_no_item_content_and_no_digest_reaches_the_output(world: World) -> None:
    ella_and_bob(world)
    world.store_items(ELLA, 2)
    world.store_items(BOB, 2)

    _, output = suggest(world, world.contacts(), terminal=True, typed="y\nBob Sample\nq\n")

    with closing(sqlite3.connect(world.db)) as database:
        digests = [row[0] for row in database.execute("select digest from contact_labels")]
        item_digests = [row[0] for row in database.execute("select contact_digest from items")]
    assert digests and item_digests
    assert ITEM_SENTINEL not in output
    assert not any(digest[:12] in output for digest in digests + item_digests)
    assert "item-" not in output


def test_a_count_that_cannot_be_read_leaves_the_write_and_its_status_alone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ella_and_bob(world)

    def refuse(*_: object) -> label_matches.Matches:
        raise SuggestError("the gate database cannot be read: check `gate_db`")

    monkeypatch.setattr("glovebox.suggest.label_matches.read_matches", refuse)

    status, output = suggest(world, world.contacts(), yes=True)

    assert status == 0
    assert "wrote 1 label(s)" in output
    assert "the stored items could not be counted: the gate database cannot be read" in output
    assert world.labels() == [f"{ELLA}\tElla Aaltonen"]


def test_the_count_reads_the_digests_and_the_labels_and_nothing_else_and_cannot_write(
    world: World,
) -> None:
    world.store_items(ELLA, 1)
    operator(world.db, "label", "add", "--contact", ELLA, "--label", "Ella Aaltonen")

    assert label_matches.read_matches(world.db, []).earlier_items == 1
    with closing(sqlite3.connect(world.db)) as database:
        database.set_authorizer(label_matches.authorize)
        database.execute("select identity, label, digest from contact_labels").fetchall()
        database.execute("select contact_digest from items").fetchall()
        for sql in (
            "select topic from items",
            "select source from accounts",
            "select value from meta",
            "select item_handle from items",
            "delete from items",
            "insert into contact_labels values ('x', 'y', 'z')",
            "pragma writable_schema = on",
        ):
            with pytest.raises(sqlite3.DatabaseError, match="prohibited|not authorized"):
                database.execute(sql)
