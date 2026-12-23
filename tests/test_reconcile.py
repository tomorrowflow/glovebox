"""The reconciliation plan over the fake book (GLB-3.04, `docs/prd/contacts-source-of-truth.md`).

`glovebox label import --contacts` reads a book and the gate's labels, shows what would change
and writes only what the operator confirms on a terminal. These tests drive the command in this
process, over a `FakeBook` of the fictional cast and a real gate database, and read the result
back as the operator does: one test for each kind of line, each row of the table of joins that
is not one-to-one, the questions and what declining does. The incomplete reads, the stale plan,
the pipe and `label add` and `label remove` are in `tests/test_reconcile_safety.py`. Nothing
here reads or writes Contacts.
"""

from pathlib import Path

import pytest

from tests.fake_book import FakeBook
from tests.reconcile_world import (
    BOB,
    BOB_DEVICE,
    BOB_JID,
    BOB_LID,
    CARA,
    CARA_JID,
    CARA_LID,
    CAROL,
    DAVE,
    DAVE_PHONE,
    EARLIER,
    ELLA,
    ERIN,
    HIDDEN_LID,
    LANDLINE,
    NOW,
    World,
    make_world,
    person,
)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def test_new_and_rename_lines_are_shown_and_nothing_is_written_until_the_operator_confirms(
    world: World,
) -> None:
    world.label(BOB, "Bob Sample")
    world.label(ELLA, "Ella Aaltonen", "contacts")
    book = FakeBook(
        person("Robert", "Sample", numbers=(BOB,)),
        person("Ella", "Aaltonen", emails=(ELLA, ERIN)),
    )

    result = world.run(book, typed="n\n")

    assert result.status == 1  # asked, and nothing confirmed
    assert "n1  new  Ella Aaltonen  erin@example.test" in result.out
    assert "r1  rename  Bob Sample → Robert Sample  +4915550101" in result.out
    assert "apply 1 new, 1 renamed? [y/N/p]" in result.out
    assert world.labels() == {BOB: ("Bob Sample", "gate"), ELLA: ("Ella Aaltonen", "contacts")}
    assert world.access.last_reconciliation() == EARLIER  # as it was: a read leaves no trace


def test_a_confirmed_plan_writes_the_labels_their_origin_and_the_time_and_counts(
    world: World,
) -> None:
    world.label(BOB, "Bob Sample")
    world.label(ELLA, "Ella Aaltonen", "contacts")
    book = FakeBook(
        person("Robert", "Sample", numbers=(BOB,)),
        person("Ella", "Aaltonen", emails=(ELLA, ERIN)),
        person("Kim", "Other", emails=("kim@example.test",)),
        containers=2,
    )

    result = world.run(book, typed="y\n")

    assert result.status == 0
    assert world.labels() == {
        BOB: ("Robert Sample", "contacts"),
        ELLA: ("Ella Aaltonen", "contacts"),
        ERIN: ("Ella Aaltonen", "contacts"),
    }
    last = world.access.last_reconciliation()
    assert last is not None and (last.at, last.containers, last.cards) == (NOW, 2, 3)


def test_the_plan_opens_with_the_book_and_the_labels_and_only_adopted_cards_are_in_it(
    world: World,
) -> None:
    world.label(ELLA, "Ella Aaltonen", "contacts")
    book = FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)), person("Kim", "Other"))

    result = world.run(book, "--default-region", "DE", typed="")

    lines = result.out.splitlines()
    assert lines[0] == "contacts: iCloud (CardDAV, default container), 2 cards read, region DE"
    assert lines[1].startswith(
        "labels in the gate: 1 identities, last reconciled 2026-12-20T18:04Z"
    )
    assert lines[1].endswith("with 1 cards")
    assert "Kim" not in result.out  # a card the operator never confirmed is not labeled
    assert "numbers in national form: 0" in lines
    assert lines[-1] == "nothing to change"


def test_a_label_that_is_already_the_cards_follows_it_and_its_origin_becomes_contacts(
    world: World,
) -> None:
    world.label(ELLA, "Ella Aaltonen")
    world.label(BOB, "Bob Sample", "contacts")
    book = FakeBook(
        person("Ella", "Aaltonen", emails=(ELLA,)), person("Bob", "Sample", numbers=(BOB,))
    )

    shown = world.run(book, typed="n\n")

    assert "(0 cards, 0 identities; 1 more follow their card)" in shown.out
    assert "Ella Aaltonen  " not in shown.out  # counted, not listed
    assert "apply 1 that follow their card? [y/N/p]" in shown.out
    assert world.labels()[ELLA] == ("Ella Aaltonen", "gate")

    assert world.run(book, typed="y\n").status == 0
    assert world.labels() == {ELLA: ("Ella Aaltonen", "contacts"), BOB: ("Bob Sample", "contacts")}


def test_a_rename_reaches_the_whatsapp_ids_of_the_number_and_the_lid_tied_to_it(
    world: World,
) -> None:
    for identity in (BOB, BOB_JID, BOB_DEVICE, BOB_LID):
        world.label(identity, "Bob Sample", "contacts")
    world.tie(BOB_LID, BOB, "Bob Sample")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))

    shown = world.run(book, typed="y\n")

    assert f"{BOB}, {BOB_DEVICE}, {BOB_JID}, {BOB_LID} (tie)" in shown.out
    assert "(1 cards, 4 identities; 0 more follow their card)" in shown.out
    assert {label for label, _ in world.labels().values()} == {"Robert Sample"}
    assert world.access.contact_ties() == [(BOB_LID, BOB)]  # ties are kept by a rename


def test_two_cards_the_operator_merged_are_one_card_and_each_identity_takes_its_name(
    world: World,
) -> None:
    world.label(BOB, "Bob Sample", "contacts")
    world.label(ELLA, "Ella Aaltonen", "contacts")
    merged = person("Robert", "Sample", numbers=(BOB,), emails=(ELLA,))

    shown = world.run(FakeBook(merged), typed="y\n")

    assert "rename  Bob Sample, Ella Aaltonen → Robert Sample" in shown.out
    assert world.labels() == {
        BOB: ("Robert Sample", "contacts"),
        ELLA: ("Robert Sample", "contacts"),
    }


def test_an_identity_on_two_cards_belongs_to_neither_and_keeps_its_label(world: World) -> None:
    world.label(LANDLINE, "Office Line")
    book = FakeBook(
        person("Alpha", "Shared", numbers=(LANDLINE,)),
        person("Beta", "Shared", numbers=(LANDLINE, "+4915550199")),
    )

    shown = world.run(book)
    counts = world.run(book, terminal=False)

    assert "kept as stored: 1 shared between cards, 0 tied" in shown.out
    assert "shared: Alpha Shared, Beta Shared" in shown.out  # the names, on a terminal
    assert "`glovebox contacts duplicates` groups such cards" in shown.out
    assert "Shared" not in counts.out and "kept as stored: 1 shared between cards" in counts.out
    assert "nothing to change" in shown.out and world.labels() == {
        LANDLINE: ("Office Line", "gate")
    }


def test_a_messenger_only_identity_tied_to_two_cards_is_ambiguous_and_keeps_its_label(
    world: World,
) -> None:
    for identity in (DAVE_PHONE, ERIN, CARA_LID):
        world.label(identity, "Dan Fixture")
    world.tie(CARA_LID, DAVE_PHONE, "Dan Fixture")
    world.tie(CARA_LID, ERIN, "Dan Fixture")
    book = FakeBook(
        person("Dave", "Fixture", numbers=(DAVE_PHONE,)),
        person("Erin", "Stub", emails=(ERIN,)),
    )

    shown = world.run(book, typed="n\n")

    assert "1 tied to two cards" in shown.out
    assert "tied to two cards: Dave Fixture, Erin Stub" in shown.out  # listed, on a terminal
    assert "Dave" not in world.run(book, terminal=False).out
    assert world.labels()[CARA_LID] == ("Dan Fixture", "gate")
    assert "(tie)" not in shown.out  # it follows neither card


def test_a_card_that_lost_an_identity_proposes_the_removal_with_what_belonged_to_it(
    world: World,
) -> None:
    for identity in (CARA, CARA_JID, CARA_LID):
        world.label(identity, "Cara Placeholder", "contacts")
    world.tie(CARA_LID, CARA, "Cara Placeholder")
    world.label(ELLA, "Ella Aaltonen", "contacts")
    book = FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)))

    shown = world.run(book, typed="n\n")

    assert "removals (1):" in shown.out
    assert f"x1  remove  Cara Placeholder  {CARA}, {CARA_JID}, {CARA_LID} (tie)  on no card" in (
        shown.out
    )
    assert "remove 1 label? [y/N/p]" in shown.out
    assert CARA in world.labels()  # asked once, declined: nothing changed

    assert world.run(book, typed="y\n").status == 0
    assert world.labels() == {ELLA: ("Ella Aaltonen", "contacts")}
    assert world.access.contact_ties() == []


def test_a_removal_takes_only_labels_from_contacts_and_keeps_those_the_gate_wrote(
    world: World,
) -> None:
    world.label(CARA, "Cara Placeholder", "contacts")
    world.label(CARA_JID, "Cara Placeholder")  # typed with `label add`: origin gate
    world.label(CARA_LID, "Cara Placeholder")  # tied to the number, origin gate
    world.tie(CARA_LID, CARA, "Cara Placeholder")
    book = FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)))

    shown = world.run(book, typed="y\nn\n")

    assert f"x1  remove  Cara Placeholder  {CARA}  on no card" in shown.out
    assert f"{CARA}, {CARA_JID}" not in shown.out  # the gate's label is not on the removal line
    assert f"c1  new card  Cara Placeholder  {CARA}  on no card" in shown.out  # the number
    assert shown.status == 0
    assert world.labels() == {
        CARA_JID: ("Cara Placeholder", "gate"),
        CARA_LID: ("Cara Placeholder", "gate"),
    }
    assert world.access.contact_ties() == [(CARA_LID, CARA)]  # its label stayed, so its tie did
    # what the gate kept is still offered a card, and the LID that no card holds is its own
    again = world.run(book, typed="n\n")
    assert f"c1  new card  Cara Placeholder  {CARA}" in again.out
    assert "x1" not in again.out and "1 in the gate only" in again.out


def test_a_declined_removal_is_proposed_again_with_the_tied_identity_from_contacts(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder", "contacts")
    world.label(CARA_LID, "Carol Placeholder", "contacts")
    world.tie(CARA_LID, CAROL, "Carol Placeholder")
    book = FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)))

    first = world.run(book, typed="n\n")
    second = world.run(book, typed="n\n")

    assert f"x1  remove  Carol Placeholder  {CAROL}, {CARA_LID} (tie)" in first.out
    assert first.out == second.out  # nothing is remembered
    assert "0 in the gate only" in first.out  # the LID is on the removal line: it is not left
    assert world.labels() == {
        CAROL: ("Carol Placeholder", "contacts"),
        CARA_LID: ("Carol Placeholder", "contacts"),
    }


def test_a_tied_identity_the_gate_wrote_stays_when_its_number_is_removed(world: World) -> None:
    world.label(CAROL, "Carol Placeholder", "contacts")
    world.label(CARA_LID, "Carol Placeholder")  # origin gate
    world.tie(CARA_LID, CAROL, "Carol Placeholder")
    book = FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)))

    shown = world.run(book, typed="y\n")

    assert f"x1  remove  Carol Placeholder  {CAROL}  on no card" in shown.out
    assert world.labels() == {CARA_LID: ("Carol Placeholder", "gate")}
    assert "1 in the gate only" in world.run(book, terminal=False).out


def test_a_tie_to_an_identity_on_no_card_whose_label_the_gate_wrote_stays_in_the_gate_only(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")  # origin gate: a card is proposed, never a removal
    world.label(CARA_LID, "Carol Placeholder")
    world.tie(CARA_LID, CAROL, "Carol Placeholder")
    world.label(HIDDEN_LID, "Hidden Person")  # a person who is only an ID: nothing ties it

    shown = world.run(FakeBook(person("Ella", "Aaltonen")), typed="n\n")

    assert "removals (0):" in shown.out
    assert "0 card names that are no valid label, 2 in the gate only" in shown.out
    assert f"c1  new card  Carol Placeholder  {CAROL}" in shown.out
    assert HIDDEN_LID not in shown.out.split("kept as stored")[0]  # no card for a hidden ID


def test_a_yes_to_a_new_card_with_no_config_to_name_the_container_adds_none_and_writes_nothing(
    world: World,
) -> None:
    world.label(CAROL, "Carol Placeholder")
    book = FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)))

    shown = world.run(book, typed="y\n")

    assert 'new cards in "Glovebox" (1):' in shown.out
    assert f"c1  new card  Carol Placeholder  {CAROL}  on no card" in shown.out
    assert 'add 1 card to "Glovebox" in iCloud (CardDAV, default container)? [y/N/p]' in shown.out
    assert "nothing confirmed" not in shown.out  # something was: the card, which cannot be made
    assert "no card is added: --config names the container that cards are added to" in shown.out
    assert shown.status == 1 and world.labels() == {CAROL: ("Carol Placeholder", "gate")}
    assert world.access.last_reconciliation() is None


def test_a_card_marked_as_added_by_glovebox_with_no_label_is_asked_about_never_adopted(
    world: World,
) -> None:
    book = FakeBook(
        person("Dave", "Fixture", numbers=(DAVE_PHONE,), emails=(DAVE,), marked=True),
        person("Kim", "Other", emails=("kim@example.test",)),
    )

    counts = world.run(book, terminal=False)
    declined = world.run(book, typed="n\n")

    assert "added by Glovebox, no label (1)" in counts.out and "Dave" not in counts.out
    assert f"m1  added by Glovebox, no label  Dave Fixture  {DAVE}, {DAVE_PHONE}" in declined.out
    assert "apply" not in declined.out  # never in the bulk question
    assert world.labels() == {} and declined.status == 1

    accepted = world.run(book, typed="y\n")

    assert accepted.status == 0
    assert world.labels() == {
        DAVE: ("Dave Fixture", "contacts"),
        DAVE_PHONE: ("Dave Fixture", "contacts"),
    }
    assert "added by Glovebox, no label (0)" in world.run(book).out  # now it is adopted


def test_a_card_name_that_is_no_valid_label_is_counted_and_never_trimmed_or_rewritten(
    world: World,
) -> None:
    world.label(ELLA, "Ella Aaltonen")
    book = FakeBook(person("Ella ", "Aaltonen [work]", emails=(ELLA, ERIN)))

    shown = world.run(book)

    assert "1 card names that are no valid label" in shown.out
    assert "no valid label: Ella  Aaltonen [work]" in shown.out
    assert "nothing to change" in shown.out and world.labels() == {ELLA: ("Ella Aaltonen", "gate")}


def test_numbers_in_national_form_are_joined_for_the_plan_and_counted(world: World) -> None:
    world.label("+491705550104", "Tom Berg")
    book = FakeBook(person("Tom", "Berg", numbers=("0170 5550104", "0170 5550105")))

    with_region = world.run(book, "--default-region", "DE", typed="n\n")
    without = world.run(book)

    assert "region DE" in with_region.out.splitlines()[0]
    assert "numbers in national form: 2" in with_region.out
    # the gate's row under the rewritten number belongs to the card; no label is made under the
    # other one (only `label suggest`, where a source matched it, writes one)
    assert "1 more follow their card" in with_region.out and "new  " not in with_region.out
    assert (
        "region none" in without.out.splitlines()[0]
        and "numbers in national form: 0" in without.out
    )


def test_each_section_can_be_answered_line_by_line_with_p(world: World) -> None:
    world.label(BOB, "Bob Sample", "contacts")
    world.label(CARA, "Cara Sample", "contacts")
    world.label(ELLA, "Ella Aaltonen")
    book = FakeBook(
        person("Robert", "Sample", numbers=(BOB,)),
        person("Carla", "Sample", numbers=(CARA,)),
        person("Ella", "Aaltonen", emails=(ELLA,)),
    )

    result = world.run(book, typed="p\nn\ny\ny\n")  # r1 no, r2 yes, then the one that follows

    assert result.status == 0
    assert world.labels() == {
        BOB: ("Bob Sample", "contacts"),
        CARA: ("Carla Sample", "contacts"),
        ELLA: ("Ella Aaltonen", "contacts"),
    }


@pytest.mark.parametrize("answer", ["", "n\n", "x\n", "yes\n", "\n"])
def test_anything_but_a_y_declines_and_nothing_is_written_or_remembered(
    world: World, answer: str
) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))

    result = world.run(book, typed=answer)

    assert result.status == 1 and "nothing confirmed, nothing written" in result.out
    assert world.labels() == {BOB: ("Bob Sample", "gate")}
    assert world.access.last_reconciliation() is None
    assert world.run(book, typed=answer).out == result.out  # the same lines in the next plan


def test_running_twice_changes_nothing_the_second_time(world: World) -> None:
    world.label(BOB, "Bob Sample")
    world.label(CARA, "Cara Placeholder", "contacts")
    world.label(CARA_LID, "Cara Placeholder", "contacts")
    world.tie(CARA_LID, CARA, "Cara Placeholder")
    book = FakeBook(
        person("Robert", "Sample", numbers=(BOB, "+4915550104"), emails=(ELLA,)),
        person("Carla", "Placeholder", numbers=(CARA,)),
    )
    assert world.run(book, typed="y\ny\n").status == 0
    labels = dict(world.labels())
    ties = world.access.contact_ties()
    stamp = world.access.last_reconciliation()

    second = world.run(book, typed="y\ny\n")

    assert second.status == 0 and "nothing to change" in second.out
    assert (world.labels(), world.access.contact_ties(), world.access.last_reconciliation()) == (
        labels,
        ties,
        stamp,
    )
    assert "apply" not in second.out
