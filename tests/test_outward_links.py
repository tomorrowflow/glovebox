"""Hard links and what each does (GLB-4.04, `docs/prd/contacts-sync.md`, "What a hard link
does"): each row of the table, add-only on a marked card of the pinned container and nowhere else,
what the operator took out never written again, the caps of a run, and a conflict that makes a
group and changes no label. The command runs in this process over a fake of the framework, the
writer and the application; nothing touches Contacts."""

from dataclasses import replace
from pathlib import Path

from glovebox.access import CONTACTS_ORIGIN, GATE_ORIGIN
from glovebox.contacts.updater import SCRIPT
from glovebox.written_record import ADDED, ADDITION, DECLINED
from tests.fake_framework import FakeContainer, FakeFramework
from tests.outward_world import Scene, adopted, later, make_scene
from tests.reconcile_world import BOB, person

LID_USER = "98765432101234"
LID = f"{LID_USER}@lid"
NEW = "+4915550160"
NEW_DIGITS = "4915550160"


def bob_whose_lid_moved(scene: Scene, new_number: str = NEW_DIGITS) -> str:
    """Bob has a marked card and a number; his LID is tied to it (a tie the gate holds), and the
    LID map of the WhatsApp store now says the LID is another number: the identifier of the card."""
    card = adopted(scene, "Bob", "Sample", BOB)
    scene.world.label(LID, "Bob Sample", "contacts")
    scene.world.tie(LID, BOB, "Bob Sample")
    scene.wacli.message(LID, age=3, sent=False)  # the chat that makes the store ask for the LID
    scene.session.link(LID_USER, new_number)
    return card


def numbers_of(scene: Scene, identifier: str) -> tuple[str, ...]:
    return scene.container.cards[scene.container.ids.index(identifier)].numbers


# -- the rows of the table


def test_a_number_a_store_ties_to_a_persons_marked_card_is_added_to_that_card(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)

    result = scene.sync()

    assert result.status == 0, result.err
    assert numbers_of(scene, bob) == (NEW, BOB)  # the application puts the new number first
    assert scene.osascript.runs == [[str(SCRIPT), "identities", bob, f"n:{NEW}"]]
    assert scene.world.labels()[NEW] == ("Bob Sample", CONTACTS_ORIGIN)
    assert (LID, NEW) in scene.world.access.contact_ties()
    assert scene.state_of(NEW) == (ADDITION, ADDED)
    assert "to Contacts: 1 numbers added, 0 candidate cards" in result.out
    assert len(scene.container.cards) == 1  # no card was made


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob_whose_lid_moved(scene)
    scene.sync()
    before = (list(scene.container.cards), scene.world.labels(), len(scene.osascript.runs))

    result = scene.sync(later(minutes=15))

    assert (list(scene.container.cards), scene.world.labels(), len(scene.osascript.runs)) == before
    assert "1 numbers added" not in result.out and "state: ok" in result.out


def test_a_number_on_one_adopted_card_labels_the_id_that_a_store_ties_to_it(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    adopted(scene, "Cara", "Sample", "+4915550102")
    scene.wacli.message(LID, age=3, sent=False)
    scene.session.link(LID_USER, "4915550102")

    scene.sync()

    assert scene.world.labels()[LID] == ("Cara Sample", CONTACTS_ORIGIN)
    assert (LID, "+4915550102") in scene.world.access.contact_ties()
    assert scene.osascript.runs == [] and scene.writer.saves == []  # a write to the gate alone


def test_a_number_that_has_a_label_of_another_text_is_not_added(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    scene.world.label(NEW, "Somebody Else", "gate")

    result = scene.sync()

    assert numbers_of(scene, bob) == (BOB,) and scene.osascript.runs == []
    assert scene.world.labels()[NEW] == ("Somebody Else", GATE_ORIGIN)
    assert "1 numbers with another label" in result.out and scene.state_of(NEW) is None


def test_a_card_that_is_adopted_but_not_marked_gets_no_number(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    at = scene.container.ids.index(bob)
    scene.container.cards[at] = replace(scene.container.cards[at], marked=False)

    result = scene.sync()

    assert numbers_of(scene, bob) == (BOB,) and scene.osascript.runs == []
    assert "1 cards not writable" in result.out and scene.state_of(NEW) is None


def test_a_card_of_another_container_gets_no_number(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.write_config({"test": False})
    elsewhere = FakeContainer("OTHER", "carddav", cards=[person("Bob", "Sample", numbers=(BOB,))])
    elsewhere.cards[0] = replace(elsewhere.cards[0], marked=True)
    scene.container.replace()  # the pinned container holds nothing of Bob's
    scene.framework = FakeFramework(scene.container, elsewhere)
    scene.world.label(BOB, "Bob Sample", "contacts")
    scene.world.label(LID, "Bob Sample", "contacts")
    scene.world.tie(LID, BOB, "Bob Sample")
    scene.wacli.message(LID, age=3, sent=False)
    scene.session.link(LID_USER, NEW_DIGITS)

    result = scene.sync()

    assert elsewhere.cards[0].numbers == (BOB,) and scene.osascript.runs == []
    assert "1 cards not writable" in result.out and scene.state_of(NEW) is None


def test_a_number_nobody_ties_to_a_card_is_added_to_none(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    adopted(scene, "Bob", "Sample", BOB)
    scene.wacli.message(LID, age=3, sent=False)  # a LID with no label and no tie
    scene.session.link(LID_USER, NEW_DIGITS)

    scene.sync()

    assert scene.osascript.runs == [] and scene.state_of(NEW) is None


def test_an_id_on_two_cards_records_the_second_tie_changes_no_label_and_groups_the_cards(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    dave = adopted(scene, "Dave", "Sample", NEW)
    before = scene.world.labels()

    result = scene.sync()

    assert (LID, NEW) in scene.world.access.contact_ties()
    assert scene.world.labels() == before  # not one label changed
    assert scene.osascript.runs[:0] == [] and all(
        run[1] != "identities" for run in scene.osascript.runs
    )
    [group] = [each for each in scene.container.named if each.name.startswith("Glovebox: dup")]
    assert sorted(group.members) == sorted([bob, dave])
    assert "1 duplicates groups" in result.out
    assert scene.state_of(NEW) is None  # nothing was written for it


def test_a_conflict_that_has_its_group_gets_no_second_one(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob_whose_lid_moved(scene)
    adopted(scene, "Dave", "Sample", NEW)
    scene.sync()

    scene.sync(later(minutes=15))

    assert sum(group.name.startswith("Glovebox: dup") for group in scene.container.named) == 1


def test_a_group_the_operator_deleted_while_the_conflict_stands_is_made_again(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob_whose_lid_moved(scene)
    adopted(scene, "Dave", "Sample", NEW)
    scene.sync()
    scene.container.named.clear()

    scene.sync(later(minutes=15))

    assert sum(group.name.startswith("Glovebox: dup") for group in scene.container.named) == 1


# -- what the operator took out is never written again


def test_a_number_the_operator_took_off_is_never_added_again_and_only_after_two_reads(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    scene.sync()
    at = scene.container.ids.index(bob)
    scene.container.cards[at] = replace(scene.container.cards[at], numbers=(BOB,))

    scene.sync(later(minutes=15))  # the first read that misses it: it is not declined yet
    assert scene.state_of(NEW) == (ADDITION, ADDED)
    scene.sync(later(minutes=30))

    assert scene.state_of(NEW) == (ADDITION, DECLINED)
    scene.sync(later(hours=48))
    assert numbers_of(scene, bob) == (BOB,) and len(scene.osascript.runs) == 1


def test_a_number_taken_off_is_not_added_again_even_before_it_is_declined(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    scene.sync()
    at = scene.container.ids.index(bob)
    scene.container.cards[at] = replace(scene.container.cards[at], numbers=(BOB,))

    for minutes in (15, 16, 17):
        scene.sync(later(minutes=minutes))

    assert numbers_of(scene, bob) == (BOB,) and len(scene.osascript.runs) == 1


# -- the caps of a run


def test_at_most_ten_existing_cards_are_changed_in_a_run(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    cards = []
    for place in range(12):
        number = f"+49155503{place:02d}"
        lid = f"9876543210{place:04d}@lid"
        cards.append(adopted(scene, "Person", chr(ord("A") + place), number))
        scene.world.label(lid, f"Person {chr(ord('A') + place)}", "contacts")
        scene.world.tie(lid, number, f"Person {chr(ord('A') + place)}")
        scene.wacli.message(lid, age=3, sent=False)
        scene.session.link(lid.removesuffix("@lid"), f"49155504{place:02d}")

    scene.sync()
    after_first = sum(len(numbers_of(scene, card)) == 2 for card in cards)
    scene.sync(later(minutes=15))

    assert after_first == 10
    assert all(len(numbers_of(scene, card)) == 2 for card in cards)
    assert len(scene.osascript.runs) == 12
