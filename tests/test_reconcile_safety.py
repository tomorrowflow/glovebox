"""What keeps the reconciliation from writing what it should not (GLB-3.04).

A read that is not the whole book, a plan that goes stale while it is open, a name that must
never leave the terminal, the flag that is refused, and `label add` and `label remove` as the
spec has them. Everything runs over the `FakeBook` and the fictional cast; the hostile strings
are those of `tests/hostile.py`.
"""

import io
from pathlib import Path
from typing import Any

import pytest

from glovebox.access import Access, LabelsChanged
from glovebox.contacts.book import FILE_REFUSED, Refusal
from glovebox.contacts.card import Card
from glovebox.contacts.reconcile import reconcile
from tests.fake_book import FakeBook
from tests.hostile import CORPUS, corpus_fragments
from tests.reconcile_world import (
    BOB,
    CARA,
    CARA_JID,
    CARA_LID,
    CAROL,
    DAVE,
    DAVE_PHONE,
    EARLIER,
    ELLA,
    ERIN,
    NOW,
    Interrupted,
    Terminal,
    World,
    fillers,
    make_world,
    person,
)

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def a_removal(world: World) -> FakeBook:
    """A gate that holds a label from Contacts for a number that is on no card, and a book that
    still holds the card of another."""
    world.label(CARA, "Cara Placeholder", "contacts")
    world.label(CARA_LID, "Cara Placeholder", "contacts")
    world.tie(CARA_LID, CARA, "Cara Placeholder")
    return FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)))


@pytest.mark.parametrize("reason", list(Refusal), ids=lambda r: r.name)
def test_a_read_that_is_not_the_whole_book_is_one_fixed_line_and_proposes_nothing(
    world: World, reason: Refusal
) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)), refuses=reason)

    result = world.run(book, typed="y\n")

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {reason.value}\n"
    assert world.labels() == {BOB: ("Bob Sample", "gate")}
    assert world.access.last_reconciliation() is None
    assert "Robert" not in result.err and "iCloud" not in result.err


def test_without_a_book_or_a_config_the_command_has_no_pin_and_fails_with_one_fixed_line(
    world: World,
) -> None:
    world.label(BOB, "Bob Sample")

    result = world.cli(["label", "import"])

    assert result.status == 1 and result.out == ""
    assert result.err == f"glovebox: {Refusal.NO_PIN.value}\n"
    assert world.labels() == {BOB: ("Bob Sample", "gate")}


def test_yes_is_refused_before_anything_is_read(world: World) -> None:
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))
    world.label(BOB, "Bob Sample")

    result = world.run(book, "--yes", typed="y\n")

    assert result.status == 1 and result.out == ""
    assert result.err == (
        "glovebox: --yes is not accepted: every change is confirmed on a terminal\n"
    )
    assert book.reads == 0 and world.labels() == {BOB: ("Bob Sample", "gate")}


def test_a_file_is_refused_with_one_fixed_line_and_nothing_is_read(world: World) -> None:
    book = FakeBook()
    refused = f"glovebox: {FILE_REFUSED}\n"
    assert world.cli(["label", "import", "export.txt"], book=book).err == refused
    assert world.cli(["label", "import", "export.txt", "--fewer-cards"], book=book).err == refused
    assert book.reads == 0


def test_the_flag_that_chose_the_live_book_is_gone(world: World) -> None:
    with pytest.raises(SystemExit):
        world.cli(["label", "import", "--contacts"], book=FakeBook())


def test_a_short_read_confirmed_for_something_else_does_not_lower_the_baseline(
    world: World,
) -> None:
    book = a_removal(world)
    book.replace(*book.cards(), person("Kim", "Other", emails=("kim@example.test",)))
    world.label("kim@example.test", "Kim Old", "contacts")
    world.stamp(containers=1, cards=20)  # the last run saw 20 cards; this read has 2

    assert world.run(book, typed="y\n").status == 0  # the rename of Kim, with removals held

    last = world.access.last_reconciliation()
    assert last is not None and (last.at, last.containers, last.cards) == (NOW, 1, 20)
    assert "removals are not proposed" in world.run(book, typed="n\n").out  # still held


def test_withheld_removals_leave_both_origins_of_a_mixed_key_and_still_offer_the_card(
    world: World,
) -> None:
    book = a_removal(world)
    world.label(CARA_JID, "Cara Placeholder")  # the gate's own label on the same number
    world.stamp(containers=2, cards=1)

    result = world.run(book, typed="n\n")

    assert "removals are not proposed: the read has fewer containers" in result.out
    assert "x1" not in result.out and f"c1  new card  Cara Placeholder  {CARA}" in result.out
    assert world.labels()[CARA] == ("Cara Placeholder", "contacts")
    assert world.labels()[CARA_JID] == ("Cara Placeholder", "gate")


def test_a_number_in_national_form_with_no_region_holds_the_removals_back(world: World) -> None:
    book = a_removal(world)
    book.replace(*book.cards(), person("Tom", "Berg", numbers=("0170 5550104",)))

    held = world.run(book, typed="n\n")
    joined = world.run(book, "--default-region", "DE", typed="n\n")

    assert "no --default-region is given" in held.out and "x1" not in held.out
    assert "--fewer-cards" not in held.out  # that flag does not help here
    assert "x1  remove  Cara Placeholder" in joined.out


def test_a_card_that_could_not_be_read_holds_the_removals_back(world: World) -> None:
    book = a_removal(world)
    book.replace(*book.cards(), Card(problem="unreadable", numbers=(CARA,)))

    result = world.run(book, "--fewer-cards", typed="n\n")

    assert "removals are not proposed: a card could not be read" in result.out
    assert "x1" not in result.out and world.labels()[CARA][0] == "Cara Placeholder"


def test_a_read_with_fewer_containers_proposes_no_removal_and_says_so(world: World) -> None:
    book = a_removal(world)
    world.stamp(containers=2, cards=1)

    result = world.run(book, typed="y\n")

    assert "removals (0):" in result.out
    assert "removals are not proposed: the read has fewer containers" in result.out
    assert "(1 withheld)" in result.out
    assert world.labels()[CARA] == ("Cara Placeholder", "contacts")
    assert "remove" not in result.out.replace("removals", "")


def test_a_read_with_more_than_a_tenth_fewer_cards_proposes_no_removal(world: World) -> None:
    book = a_removal(world)
    book.replace(*book.cards(), *fillers(16))  # 17 cards, the last reconciliation saw 20
    world.stamp(containers=1, cards=20)

    result = world.run(book, typed="y\n")

    assert "removals are not proposed: the read has more than a tenth fewer cards" in result.out
    assert world.labels()[CARA] == ("Cara Placeholder", "contacts")


def test_exactly_a_tenth_fewer_cards_is_still_a_whole_read(world: World) -> None:
    book = a_removal(world)
    book.replace(*book.cards(), *fillers(17))  # 18 cards, the last reconciliation saw 20
    world.stamp(containers=1, cards=20)

    result = world.run(book, typed="y\n")

    assert "removals are not proposed" not in result.out
    assert result.status == 0 and CARA not in world.labels()


def test_fewer_cards_shows_the_removals_of_a_read_that_is_markedly_smaller(
    world: World,
) -> None:
    book = a_removal(world)
    world.stamp(containers=2, cards=20)

    held = world.run(book, typed="n\n")
    shown = world.run(book, "--fewer-cards", typed="y\n")

    assert "removals are not proposed" in held.out and "x1" not in held.out
    assert "x1  remove  Cara Placeholder" in shown.out and shown.status == 0
    assert CARA not in world.labels() and CARA_LID not in world.labels()
    last = world.access.last_reconciliation()
    assert last is not None and (last.containers, last.cards) == (1, 1)


def test_a_tie_whose_card_identity_stays_is_kept_in_the_gate_only_when_removals_are_held(
    world: World,
) -> None:
    book = a_removal(world)
    world.stamp(containers=2, cards=1)

    counts = world.run(book, terminal=False)

    assert "0 card names that are no valid label, 1 in the gate only" in counts.out


def test_a_phone_that_has_not_synced_shows_the_macs_copy_with_both_card_counts(
    world: World,
) -> None:
    book = a_removal(world)
    book.replace(*book.cards(), *fillers(39))  # 40 cards now; the phone's change is not in
    world.stamp(containers=1, cards=41)

    result = world.run(book, typed="n\n")

    lines = result.out.splitlines()
    assert "40 cards read" in lines[0] and lines[1].endswith("with 41 cards")
    assert "x1  remove  Cara Placeholder" in result.out  # each removal is a line the operator reads


def test_a_book_that_changes_while_the_plan_is_open_writes_nothing(world: World) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))
    book.before_read(2, lambda: book.replace(person("Bobby", "Sample", numbers=(BOB,))))

    result = world.run(book, typed="y\n")

    assert result.status == 1
    assert result.err == (
        "glovebox: the address book or the labels changed while the plan was open: run again\n"
    )
    assert world.labels() == {BOB: ("Bob Sample", "gate")}
    assert world.access.last_reconciliation() is None
    assert world.run(book, typed="y\n").status == 0  # and run again, it is the new plan


def test_a_label_that_changes_while_the_plan_is_open_writes_nothing(world: World) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))
    book.before_read(2, lambda: world.access.set_contact_label(BOB, "Bobby"))

    result = world.run(book, typed="y\n")

    assert result.status == 1 and "changed while the plan was open: run again" in result.err
    assert world.labels() == {BOB: ("Bobby", "gate")}  # the operator's own change stands
    assert world.access.last_reconciliation() is None


def test_a_label_changed_after_the_check_is_refused_by_the_write_itself(world: World) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))

    class Racing(Access):
        """The gate of a run in which another command labels BOB after the plan was checked
        again and before the write."""

        def apply_reconciliation(self, *args: Any) -> None:
            self.set_contact_label(BOB, "Bobby")
            super().apply_reconciliation(*args)

    with pytest.raises(LabelsChanged):
        reconcile(
            Racing(world.db),
            book,
            now=NOW,
            region=None,
            fewer_cards=False,
            out=Terminal(),
            stdin=Terminal("y\n"),
        )

    assert world.labels() == {BOB: ("Bobby", "gate")}  # the operator's own change stands
    assert world.access.last_reconciliation() is None


@pytest.mark.parametrize(
    "book",
    [
        FakeBook(person("Ella", "Aaltonen", emails=(ELLA,))),  # a removal of CARA
        FakeBook(person("Carla", "Placeholder", numbers=(CARA,))),  # a rename of CARA
    ],
    ids=["removal", "rename"],
)
def test_a_label_the_gate_took_over_with_the_same_text_is_kept_and_nothing_is_committed(
    world: World, book: FakeBook
) -> None:
    """`label add` with the text the plan saw changes only the origin, to `gate`: the stale-plan
    check has passed by then, so the write's own precondition must refuse it."""
    world.label(CARA, "Cara Placeholder", "contacts")

    class Racing(Access):
        def apply_reconciliation(self, *args: Any) -> None:
            self.set_contact_label(CARA, "Cara Placeholder")  # the same text, now the gate's
            super().apply_reconciliation(*args)

    with pytest.raises(LabelsChanged):
        reconcile(
            Racing(world.db),
            book,
            now=NOW,
            region=None,
            fewer_cards=False,
            out=Terminal(),
            stdin=Terminal("y\n"),
        )

    assert world.labels() == {CARA: ("Cara Placeholder", "gate")}
    assert world.access.last_reconciliation() == EARLIER  # no baseline update either


def test_an_interrupted_run_changes_nothing_and_the_next_run_has_the_same_plan(
    world: World,
) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))
    before = world.run(book, typed="n\n").out

    with pytest.raises(KeyboardInterrupt):
        world.run(book, stdin=Interrupted())

    assert world.labels() == {BOB: ("Bob Sample", "gate")}
    assert world.access.last_reconciliation() is None
    assert world.run(book, typed="n\n").out == before


def test_where_a_stream_is_not_a_terminal_the_plan_is_counts_and_nothing_is_asked_or_written(
    world: World,
) -> None:
    world.label(BOB, "Bob Sample")
    world.label(CAROL, "Carol Placeholder", "contacts")
    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)))

    runs = [
        world.run(book, terminal=False, typed="y\n"),  # neither stream is a terminal
        world.run(book, typed="y\n", out_is_terminal=False),  # only the input is
        world.run(book, stdin=io.StringIO("y\n")),  # only the output is
    ]
    for result in runs:
        assert result.status == 0
        lines = result.out.splitlines()
        assert lines[0].startswith("contacts: ") and lines[1].startswith("labels in the gate: ")
        assert "(1 cards, 1 identities; 0 more follow their card):" in result.out
        assert "removals (1):" in result.out and 'new cards in "Glovebox" (0):' in result.out
        assert lines[-2].startswith("kept as stored: ") and lines[-1].startswith(
            "numbers in national"
        )
        assert "[y/N" not in result.out
        for name in ("Robert", "Sample", "Carol", BOB, CAROL):
            assert name not in result.out
    assert world.labels() == {BOB: ("Bob Sample", "gate"), CAROL: ("Carol Placeholder", "contacts")}
    assert world.access.last_reconciliation() == EARLIER


def hostile_cards(text: str) -> list[Card]:
    """A card with the hostile string in every field a name can be in, and one with a good name
    that carries it in the nickname and the organization only."""
    return [
        Card(
            given_name=text,
            family_name=text,
            organization=text,
            nickname=text,
            numbers=(BOB,),
        ),
        Card(
            given_name="Cara",
            family_name="Sample",
            organization=text,
            nickname=text,
            numbers=(CARA,),
        ),
        Card(organization=text, nickname=text, emails=(ELLA,)),
    ]


@pytest.mark.parametrize("text", CORPUS.values(), ids=CORPUS.keys())
def test_no_name_of_a_card_is_in_a_pipe_and_on_a_terminal_it_is_shown_escaped(
    world: World, text: str
) -> None:
    for identity in (BOB, CARA, ELLA):
        world.label(identity, "Somebody Else")
    book = FakeBook(*hostile_cards(text))

    piped = world.run(book, terminal=False)
    terminal = world.run(book, typed="n\n")

    fragments = corpus_fragments()
    assert not [f for f in fragments if f in piped.out.lower() or f in piped.err.lower()]
    assert piped.status == 0
    assert all(char.isprintable() or char == "\n" for char in terminal.out)


def test_a_nickname_is_never_shown_offered_or_written(world: World) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(
        Card(given_name="Robert", family_name="Sample", nickname="NICKSENTINEL", numbers=(BOB,))
    )

    shown = world.run(book, typed="y\n")

    assert "NICKSENTINEL" not in shown.out and world.labels()[BOB][0] == "Robert Sample"


def test_a_card_that_could_not_be_read_is_not_joined_to_anything(world: World) -> None:
    world.label(BOB, "Bob Sample")
    book = FakeBook(Card(problem="unreadable", numbers=(BOB,)), person("Kim", "Other"))

    shown = world.run(book)

    assert "1 more follow" not in shown.out and "0 cards, 0 identities" in shown.out


def test_label_add_writes_the_gate_alone_with_the_origin_gate_and_opens_no_book(
    world: World,
) -> None:
    world.label(ELLA, "Ella Aaltonen", "contacts")

    result = world.cli(["label", "add", "--contact", ELLA, "--label", "Ella A"])

    assert result.status == 0 and result.err == ""  # no book was asked for
    assert world.labels() == {ELLA: ("Ella A", "gate")}


def test_the_next_plan_proposes_the_cards_name_for_what_label_add_typed(world: World) -> None:
    world.label(ELLA, "Ella Aaltonen", "contacts")
    world.cli(["label", "add", "--contact", ELLA, "--label", "Ella A"])
    book = FakeBook(person("Ella", "Aaltonen", emails=(ELLA,)))

    shown = world.run(book, typed="y\n")

    assert "rename  Ella A → Ella Aaltonen" in shown.out
    assert world.labels() == {ELLA: ("Ella Aaltonen", "contacts")}


def test_for_a_card_whose_name_is_no_valid_label_the_typed_label_stays(world: World) -> None:
    world.cli(["label", "add", "--contact", ELLA, "--label", "Ella Aaltonen"])
    book = FakeBook(person("Ella", "Aaltonen [work]", emails=(ELLA,)))

    shown = world.run(book)

    assert "1 card names that are no valid label" in shown.out and "nothing to change" in shown.out
    assert world.labels() == {ELLA: ("Ella Aaltonen", "gate")}


def test_for_an_identity_on_no_card_the_next_plan_proposes_a_card(world: World) -> None:
    world.cli(["label", "add", "--contact", DAVE_PHONE, "--label", "Dave Fixture"])

    shown = world.run(FakeBook(person("Ella", "Aaltonen")), typed="n\n")

    assert f"c1  new card  Dave Fixture  {DAVE_PHONE}  on no card" in shown.out


def test_label_remove_of_one_identity_is_proposed_again_as_new_while_the_card_is_adopted(
    world: World,
) -> None:
    for identity in (DAVE, DAVE_PHONE):
        world.label(identity, "Dave Fixture", "contacts")
    book = FakeBook(person("Dave", "Fixture", emails=(DAVE,), numbers=(DAVE_PHONE,)))
    assert world.cli(["label", "remove", "--contact", DAVE_PHONE]).out == "took its label away\n"

    shown = world.run(book, typed="y\n")

    assert f"n1  new  Dave Fixture  {DAVE_PHONE}" in shown.out
    assert world.labels()[DAVE_PHONE] == ("Dave Fixture", "contacts")


def test_label_remove_of_every_identity_leaves_the_card_unadopted_and_a_marked_one_listed(
    world: World,
) -> None:
    for identity in (DAVE, DAVE_PHONE):
        world.label(identity, "Dave Fixture", "contacts")
    book = FakeBook(
        person("Dave", "Fixture", emails=(DAVE,), numbers=(DAVE_PHONE,)),
        person("Erin", "Stub", emails=(ERIN,), marked=True),
    )
    for identity in (DAVE, DAVE_PHONE):
        world.cli(["label", "remove", "--contact", identity])

    shown = world.run(book, typed="n\n")

    assert "Dave" not in shown.out  # not adopted: nothing proposed for it
    assert f"m1  added by Glovebox, no label  Erin Stub  {ERIN}" in shown.out
    assert world.run(book, typed="n\n").out == shown.out  # at every run, until it is dealt with


def test_label_remove_of_a_tied_identity_takes_its_tie_with_it(world: World) -> None:
    world.label(CARA, "Cara Placeholder", "contacts")
    world.label(CARA_LID, "Cara Placeholder", "contacts")
    world.label(CARA_JID, "Cara Placeholder", "contacts")
    world.tie(CARA_LID, CARA, "Cara Placeholder")

    world.cli(["label", "remove", "--contact", CARA_LID])

    assert world.access.contact_ties() == []


def test_the_guide_has_a_section_for_the_new_workflow_that_says_what_it_writes_to_contacts() -> (
    None
):
    guide = (REPO / "docs" / "contact-labels.md").read_text()

    section = guide.split("## Contacts: where the labels come from", 1)[1].split("\n## ", 1)[0]
    assert "reader has no call that writes" in section
    assert "only** a confirmed new card" in section and "New cards in Contacts" in section
    assert "contacts check" in section
    assert "label import" in section and "--yes" in section
    assert "--contacts" not in guide
