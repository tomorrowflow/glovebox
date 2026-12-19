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
from glovebox.label_import import write_labels
from glovebox.suggest import coverage
from glovebox.suggest.events import SuggestError
from tests.conftest import operator
from tests.suggest_fixtures import card, converse
from tests.suggest_world import ELLA, ITEM_SENTINEL, World, make_world, suggest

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


def test_an_identity_confirmed_twice_is_counted_once_and_for_the_label_that_was_stored(
    world: World,
) -> None:
    world.store_items(BOB, 3)
    world.store_items(ELLA, 2)
    write_labels(
        Access(world.db),
        [("Bob Sample", (BOB, BOB)), ("Bob Berg", (BOB, ELLA)), ("Ella Aaltonen", (ELLA,))],
        insert_only=True,
    )

    matches = coverage.read_matches(
        world.db,
        [("Bob Sample", (BOB, BOB)), ("Bob Berg", (BOB, ELLA)), ("Ella Aaltonen", (ELLA,))],
        {},
    )

    # The first line that named an identity got it; the others only add what is still theirs.
    assert [(m.label, m.identities, m.matching, m.items) for m in matches.written] == [
        ("Bob Sample", 1, 1, 3),
        ("Bob Berg", 1, 1, 2),
    ]
    assert (matches.earlier_identities, matches.earlier_items) == (0, 0)


def test_the_labels_that_were_there_before_are_one_total_and_never_part_of_the_new_ones(
    world: World,
) -> None:
    ella_and_bob(world)
    for contact, label in (("+4915550177", "Old One"), ("old@example.test", "Old Two")):
        operator(world.db, "label", "add", "--contact", contact, "--label", label)
    operator(world.db, "label", "add", "--contact", "+4915550188", "--label", "Old Three")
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

    def refuse(*_: object) -> coverage.Matches:
        raise SuggestError("the gate database cannot be read: check `gate_db`")

    monkeypatch.setattr("glovebox.suggest.coverage.read_matches", refuse)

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

    assert coverage.read_matches(world.db, [], {ELLA: "Ella Aaltonen"}).earlier_items == 1
    with closing(sqlite3.connect(world.db)) as database:
        database.set_authorizer(coverage.authorize)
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
