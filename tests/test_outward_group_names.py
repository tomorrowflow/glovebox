"""The candidate group survives iCloud renaming it (GLB-4.06, from the first iCloud write of
GLB-4.04): after an edit on the phone the book held `"Glovebox: to confirm"` with literal double
quotes, and the next run made a second group of the exact name. A quoted lookalike is the sync's
group only when every member is a card the sync made (a card of the written record's candidates,
named by the operator since or not); the sync never makes a second group beside it. Over fakes;
nothing touches Contacts."""

from pathlib import Path

from glovebox.contacts.updater import ContactsAppUpdater
from glovebox.contacts.updater_api import UpdaterFailed
from glovebox.written_record import CANDIDATE, CONFIRMED, WAITING
from tests.fake_framework import FakeGroup
from tests.outward_world import (
    ANNA,
    ANNA_JID,
    BEN,
    BEN_JID,
    CLARA,
    CLARA_JID,
    CONFIRM_GROUP_NAME,
    GROUP_NAME,
    Scene,
    later,
    make_scene,
)
from tests.reconcile_world import person

QUOTED = f'"{CONFIRM_GROUP_NAME}"'


def two_candidates(scene: Scene) -> list[str]:
    """Run 1: two candidate cards in the group `Glovebox: to confirm`; their identifiers."""
    scene.converse(ANNA_JID)
    scene.converse(BEN_JID)
    scene.sync()
    return list(scene.container.ids)


def renamed_by_icloud(scene: Scene) -> FakeGroup:
    [group] = [each for each in scene.container.named if each.name == CONFIRM_GROUP_NAME]
    group.name = QUOTED
    return group


def group_names(scene: Scene) -> list[str]:
    return sorted(scene.container.group_names())


def test_a_group_iCloud_renamed_with_quotes_is_the_group_and_no_second_one_is_made(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    first = two_candidates(scene)
    group = renamed_by_icloud(scene)
    scene.converse(CLARA_JID)

    result = scene.sync(later(minutes=15))

    assert result.status == 0, result.err
    assert group_names(scene) == [QUOTED]
    assert sorted(group.members) == sorted(scene.container.ids) and len(group.members) == 3
    assert set(first) < set(group.members)
    assert scene.state_of(CLARA) == (CANDIDATE, WAITING)
    assert "a write to Contacts was stopped" not in result.out


def test_runs_every_fifteen_minutes_over_a_renamed_group_make_no_group_at_all(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    two_candidates(scene)
    renamed_by_icloud(scene)

    for minutes in (15, 30, 45):
        scene.sync(later(minutes=minutes))

    assert group_names(scene) == [QUOTED] and len(scene.container.cards) == 2


def test_a_card_named_and_moved_leaves_the_renamed_group_and_is_labeled(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    anna, _ = two_candidates(scene)
    group = renamed_by_icloud(scene)

    scene.named(anna, "Anna", "Sender")
    scene.group(GROUP_NAME, anna)
    result = scene.sync(later(minutes=15))

    assert result.status == 0, result.err
    assert anna not in group.members and len(group.members) == 1
    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)
    assert scene.state_of(BEN) == (CANDIDATE, WAITING)
    assert group_names(scene) == sorted([GROUP_NAME, QUOTED])


def test_a_quoted_group_that_holds_a_card_the_sync_did_not_make_is_not_the_group(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    two_candidates(scene)
    group = renamed_by_icloud(scene)
    stranger = scene.add(person("Mia", "Example", numbers=("+4915550180",), marked=True))
    group.members.append(stranger)
    scene.converse(CLARA_JID)

    scene.sync(later(minutes=15))

    assert group_names(scene) == sorted([QUOTED, CONFIRM_GROUP_NAME])
    assert stranger in group.members and len(group.members) == 3  # nothing was taken out of it
    [made] = [each for each in scene.container.named if each.name == CONFIRM_GROUP_NAME]
    assert len(made.members) == 1 and scene.state_of(CLARA) == (CANDIDATE, WAITING)


def test_a_quoted_group_with_a_marked_card_of_no_candidate_record_is_not_the_group(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    two_candidates(scene)
    group = renamed_by_icloud(scene)
    other = scene.add(person("", numbers=("+4915550181",), marked=True))
    group.members.append(other)
    scene.converse(CLARA_JID)

    scene.sync(later(minutes=15))

    assert sorted(scene.container.group_names()) == sorted([QUOTED, CONFIRM_GROUP_NAME])


def test_the_state_the_first_icloud_runs_left_is_one_group_and_nothing_new(
    tmp_path: Path,
) -> None:
    """A quoted group with 2 candidates and an exact one with more: the next run makes no third
    group, adds to the exact one and takes a confirmed card out of whichever holds it."""
    scene = make_scene(tmp_path)
    anna, ben = two_candidates(scene)
    renamed_by_icloud(scene)
    scene.converse(CLARA_JID)
    scene.group(CONFIRM_GROUP_NAME)  # run 2 made the second group, as the book still shows it
    scene.sync(later(minutes=15))
    quoted = next(each for each in scene.container.named if each.name == QUOTED)
    exact = next(each for each in scene.container.named if each.name == CONFIRM_GROUP_NAME)
    assert exact.members  # the card made by run 2 is in it, and the quoted one is not adopted
    before = group_names(scene)

    scene.named(anna, "Anna", "Sender")
    scene.group(GROUP_NAME, anna)
    scene.converse("4915550153@s.whatsapp.net")
    result = scene.sync(later(minutes=30))

    assert result.status == 0, result.err
    assert group_names(scene) == sorted([*before, GROUP_NAME])
    assert anna not in quoted.members and ben in quoted.members
    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)


def test_two_renamed_groups_and_no_exact_one_stop_the_writes_and_make_none(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    two_candidates(scene)
    renamed_by_icloud(scene)
    scene.container.named.append(FakeGroup("g-second", QUOTED))
    scene.converse(CLARA_JID)

    result = scene.sync(later(minutes=15))

    assert group_names(scene) == [QUOTED, QUOTED] and len(scene.container.cards) == 2
    assert "a write to Contacts was stopped" in result.out and scene.state_of(CLARA) is None


def test_the_application_leaves_a_group_only_under_the_name_or_its_quoted_form(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    anna, _ = two_candidates(scene)
    renamed_by_icloud(scene)
    updater = ContactsAppUpdater(scene.framework, scene.osascript)
    pin = scene.container.identifier
    [group] = [each for each in scene.container.named if each.name == QUOTED]

    assert updater.leave_group(pin, group.identifier, anna).ok

    for name in (f"{QUOTED} ", f"'{CONFIRM_GROUP_NAME}'", f'"{GROUP_NAME}"', f'""{QUOTED}""'):
        group.name = name
        try:
            updater.leave_group(pin, group.identifier, anna)
        except UpdaterFailed:
            continue
        raise AssertionError(f"{name!r} was taken for the confirm group")
