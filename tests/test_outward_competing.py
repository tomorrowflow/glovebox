"""One number that two identities tied to different marked cards both point at (GLB-4.06): neither
card gets it, the conflict is counted once and the cards get a duplicates group, and an unrelated
addition in the same run still completes, with no duplicate digest reaching the written record.
Over fakes, from the plan through the write to the record; nothing touches Contacts."""

from pathlib import Path

from glovebox.access import CONTACTS_ORIGIN
from glovebox.written_record import ADDED, ADDITION
from tests.outward_world import Scene, adopted, later, make_scene
from tests.reconcile_world import BOB
from tests.test_outward_links import LID, LID_USER, NEW, NEW_DIGITS, numbers_of

ELLA = "+4915550104"
ELLA_LID_USER = "98765432101999"
CARA = "+4915550102"
CARA_LID_USER = "98765432101555"
DAVE = "+4915550103"
DAVE_LID_USER = "98765432101777"
DAVE_NEW = "+4915550170"


def tied_lid(scene: Scene, lid_user: str, card: str, label: str) -> str:
    """The LID `lid_user` has a label and a tie the gate holds to `card`'s number: the LID."""
    lid = f"{lid_user}@lid"
    scene.world.label(lid, label, "contacts")
    scene.world.tie(lid, card, label)
    return lid


def competing_run(scene: Scene) -> tuple[str, str, str]:
    """Bob and Cara have marked cards. A store ties Bob's LID to a new number (the LID map) and
    another ties Cara's to the same number (it sends in that number's own chat). Dave has one
    whose LID moved to a number nobody else claims. Their card identifiers."""
    bob = adopted(scene, "Bob", "Sample", BOB)
    cara = adopted(scene, "Cara", "Sample", CARA)
    dave = adopted(scene, "Dave", "Sample", DAVE)
    bob_lid = tied_lid(scene, LID_USER, BOB, "Bob Sample")
    cara_lid = tied_lid(scene, CARA_LID_USER, CARA, "Cara Sample")
    dave_lid = tied_lid(scene, DAVE_LID_USER, DAVE, "Dave Sample")
    scene.wacli.message(bob_lid, age=3, sent=False)
    scene.session.link(LID_USER, NEW_DIGITS)
    scene.wacli.message(f"{NEW_DIGITS}@s.whatsapp.net", age=3, sent=False, sender=cara_lid)
    scene.wacli.message(dave_lid, age=3, sent=False)
    scene.session.link(DAVE_LID_USER, DAVE_NEW.removeprefix("+"))
    return bob, cara, dave


def test_a_number_two_links_ask_for_goes_to_neither_card_and_the_unrelated_addition_completes(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob, cara, dave = competing_run(scene)

    result = scene.sync()

    assert result.status == 0, result.err
    assert numbers_of(scene, bob) == (BOB,) and numbers_of(scene, cara) == (CARA,)
    assert NEW not in scene.world.labels() and scene.state_of(NEW) is None
    assert numbers_of(scene, dave) == (DAVE_NEW, DAVE)
    assert scene.world.labels()[DAVE_NEW] == ("Dave Sample", CONTACTS_ORIGIN)
    assert scene.state_of(DAVE_NEW) == (ADDITION, ADDED)
    assert [run[2] for run in scene.osascript.runs if run[1] == "identities"] == [dave]
    assert "a write to Contacts was stopped" not in result.out
    assert "to Contacts: 1 numbers added, 0 candidate cards, 1 duplicates groups" in result.out
    assert "1 numbers that two cards ask for" in result.out
    assert (LID, NEW) not in scene.world.access.contact_ties()


def test_the_cards_that_compete_for_a_number_get_a_duplicates_group(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob, cara, dave = competing_run(scene)

    scene.sync()

    [group] = [each for each in scene.container.named if each.name.startswith("Glovebox: dup")]
    assert sorted(group.members) == sorted([bob, cara]) and dave not in group.members


def test_a_conflict_is_counted_once_however_many_identities_ask(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    competing_run(scene)
    third = tied_lid(scene, "98765432101888", BOB, "Bob Sample")  # a second ID of Bob's
    scene.wacli.message(f"{NEW_DIGITS}@s.whatsapp.net", age=2, sent=False, sender=third)

    result = scene.sync()

    assert result.status == 0, result.err
    assert "1 numbers that two cards ask for" in result.out
    assert scene.state_of(NEW) is None


def test_a_repeat_run_writes_and_counts_nothing_new_and_the_conflict_stays_counted(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob, cara, _ = competing_run(scene)
    scene.sync()
    before = everything(scene)

    result = scene.sync(later(minutes=15))

    assert result.status == 0, result.err
    assert everything(scene) == before
    assert "0 numbers added, 0 candidate cards, 0 duplicates groups" in result.out
    assert "1 numbers that two cards ask for" in result.out
    assert numbers_of(scene, bob) == (BOB,) and numbers_of(scene, cara) == (CARA,)


def test_a_group_the_operator_deleted_while_the_competition_stands_is_made_again(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob, cara, _ = competing_run(scene)
    scene.sync()
    scene.container.named.clear()

    scene.sync(later(minutes=15))

    [group] = [each for each in scene.container.named if each.name.startswith("Glovebox: dup")]
    assert sorted(group.members) == sorted([bob, cara])
    assert numbers_of(scene, bob) == (BOB,) and numbers_of(scene, cara) == (CARA,)


def test_three_cards_that_ask_for_one_number_are_one_conflict_and_one_group(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob, cara, _ = competing_run(scene)
    ella = adopted(scene, "Ella", "Sample", ELLA)
    ella_lid = tied_lid(scene, ELLA_LID_USER, ELLA, "Ella Sample")
    scene.wacli.message(f"{NEW_DIGITS}@s.whatsapp.net", age=2, sent=False, sender=ella_lid)

    result = scene.sync()

    assert result.status == 0, result.err
    assert all(NEW not in numbers_of(scene, card) for card in (bob, cara, ella))
    assert "1 numbers that two cards ask for" in result.out
    [group] = [each for each in scene.container.named if each.name.startswith("Glovebox: dup")]
    assert sorted(group.members) == sorted([bob, cara, ella])


def everything(scene: Scene) -> tuple[object, ...]:
    """What a run could have changed: the cards, the labels, the record, the application's calls
    and the groups."""
    return (
        [list(card.numbers) for card in scene.container.cards],
        scene.world.labels(),
        scene.records(),
        len(scene.osascript.runs),
        len(scene.container.named),
    )
