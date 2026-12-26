"""Every failure point of a write of the sync, and the run after it (GLB-4.04, `docs/prd/
contacts-sync.md`, "The written record"): a run killed between the record's intent and the save, and
between the save and the gate's write, is settled by the next run with no second card, no number
added twice and no card the record does not know. The failures are those a framework or an
application can have (`tests/fake_writer.py`, `tests/fake_updater.py`); nothing touches Contacts."""

from pathlib import Path

import pytest

from glovebox.access import CONTACTS_ORIGIN, GATE_ORIGIN
from glovebox.written_record import ADDED, ADDITION, CANDIDATE, INTENDED, WAITING
from tests.fake_container_writer import (
    INTERRUPTED,
    INTERRUPTED_BEFORE,
    LOST,
    OUTSIDE,
    PARTIAL,
    RAISES,
    REFUSED,
    SILENT,
)
from tests.fake_updater import IDENTITIES, LATE, STRAY, FakeUpdater
from tests.fake_updater import INTERRUPTED as APP_INTERRUPTED
from tests.fake_updater import INTERRUPTED_BEFORE as APP_BEFORE
from tests.fake_updater import LOST as APP_LOST
from tests.fake_updater import PARTIAL as APP_PARTIAL
from tests.fake_updater import RAISES as APP_RAISES
from tests.fake_updater import REFUSED as APP_REFUSED
from tests.fake_updater import SILENT as APP_SILENT
from tests.outward_world import ANNA, ANNA_JID, Scene, adopted, later, make_scene
from tests.reconcile_world import BOB
from tests.test_outward_links import NEW, bob_whose_lid_moved, numbers_of

KILLS = {INTERRUPTED, INTERRUPTED_BEFORE}
CARD_FAILURES = [REFUSED, PARTIAL, LOST, RAISES, INTERRUPTED, INTERRUPTED_BEFORE, OUTSIDE, SILENT]


def run_killed_or_not(scene: Scene, mode: str, at: int = 1) -> None:
    """A run in which the save number `at` fails as `mode`: a kill is raised through the command."""
    scene.writer.fails = {at: mode}
    if mode in KILLS:
        with pytest.raises(KeyboardInterrupt):
            scene.sync()
    else:
        assert scene.sync().status == 0
    scene.writer.fails = {}


def settled(scene: Scene) -> None:
    """The invariants of every run that follows a failure, once it has run clean."""
    holders = scene.cards_holding(ANNA)
    assert len(holders) == 1, "one card, never two and never none"
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)
    assert len(scene.container.cards) == 1  # no card the record does not know
    assert scene.world.labels() == {}


@pytest.mark.parametrize("mode", CARD_FAILURES)
@pytest.mark.parametrize("at", [1, 2], ids=["the group's save", "the card's save"])
def test_a_candidate_card_that_fails_to_save_is_settled_by_the_next_runs(
    tmp_path: Path, mode: str, at: int
) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)

    run_killed_or_not(scene, mode, at)
    scene.sync(later(minutes=15))
    scene.sync(later(minutes=30))

    settled(scene)


@pytest.mark.parametrize("mode", [INTERRUPTED_BEFORE, REFUSED, RAISES, SILENT])
def test_a_save_that_made_no_card_leaves_an_intent_that_the_next_run_makes_good(
    tmp_path: Path, mode: str
) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.group("Glovebox: to confirm")  # so that the card's save is the first

    run_killed_or_not(scene, mode)

    assert scene.state_of(ANNA) == (CANDIDATE, INTENDED) and scene.cards_holding(ANNA) == []
    scene.sync(later(minutes=15))
    settled(scene)
    assert len(scene.writer.made) == 1


@pytest.mark.parametrize("mode", [INTERRUPTED, LOST, PARTIAL, OUTSIDE])
def test_a_save_that_made_the_card_is_joined_and_never_made_twice(
    tmp_path: Path, mode: str
) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.group("Glovebox: to confirm")

    run_killed_or_not(scene, mode)
    if mode in KILLS:  # killed after the save: the record says intended, the card is there
        assert scene.state_of(ANNA) == (CANDIDATE, INTENDED)
    scene.sync(later(minutes=15))

    settled(scene)
    assert len(scene.writer.made) == 1


def test_a_run_killed_between_the_save_and_the_gate_write_is_settled_by_the_next_run(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")
    scene.group("Glovebox: to confirm")

    run_killed_or_not(scene, INTERRUPTED)
    [identifier] = scene.container.ids
    assert scene.state_of(ANNA) == (CANDIDATE, INTENDED)  # the intent, and a card

    scene.sync(later(minutes=15))

    assert scene.container.ids == [identifier] and scene.state_of(ANNA) == (CANDIDATE, WAITING)
    assert scene.container.hinted == {identifier}  # the hint is on the card it was made with


# -- the numbers added to a card

APP_MODES = [
    APP_REFUSED,
    APP_PARTIAL,
    APP_LOST,
    APP_RAISES,
    APP_INTERRUPTED,
    APP_BEFORE,
    APP_SILENT,
    STRAY,
    LATE,
]


@pytest.mark.parametrize("mode", APP_MODES)
def test_a_number_added_by_a_call_that_fails_is_there_once_after_the_next_runs(
    tmp_path: Path, mode: str
) -> None:
    scene = make_scene(tmp_path)
    updater = FakeUpdater([scene.container], op_fails={IDENTITIES: {1: mode}})
    scene.updater = updater
    bob = bob_whose_lid_moved(scene)

    if mode in (APP_INTERRUPTED, APP_BEFORE):
        with pytest.raises(KeyboardInterrupt):
            scene.sync()
        assert scene.state_of(NEW) == (ADDITION, INTENDED)  # the intent was recorded first
    else:
        assert scene.sync().status == 0
    scene.sync(later(minutes=15))
    scene.sync(later(minutes=30))

    assert numbers_of(scene, bob).count(NEW) == 1 and numbers_of(scene, bob)[0] == BOB
    assert scene.state_of(NEW) == (ADDITION, ADDED)
    assert scene.world.labels()[NEW] == ("Bob Sample", CONTACTS_ORIGIN)
    assert (scene.world.labels()[BOB], len(scene.container.cards)) == (
        ("Bob Sample", CONTACTS_ORIGIN),
        1,
    )


@pytest.mark.parametrize("mode", [APP_INTERRUPTED, LATE, APP_LOST, APP_PARTIAL])
def test_a_number_that_was_added_and_not_recorded_is_joined_and_not_added_twice(
    tmp_path: Path, mode: str
) -> None:
    scene = make_scene(tmp_path)
    updater = FakeUpdater([scene.container], op_fails={IDENTITIES: {1: mode}})
    scene.updater = updater
    bob = bob_whose_lid_moved(scene)

    if mode == APP_INTERRUPTED:
        with pytest.raises(KeyboardInterrupt):
            scene.sync()
    else:
        scene.sync()
    scene.sync(later(minutes=15))

    assert len(updater.additions) == 1 and numbers_of(scene, bob) == (BOB, NEW)
    assert scene.state_of(NEW) == (ADDITION, ADDED)


def test_a_call_that_changed_another_field_stops_the_run_and_adds_nothing_more(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.updater = FakeUpdater([scene.container], op_fails={IDENTITIES: {1: STRAY}})
    bob_whose_lid_moved(scene)
    adopted(scene, "Cara", "Sample", "+4915550102")

    result = scene.sync()

    assert "a write to Contacts was stopped: a card was not as it was" in result.out
    assert len(scene.updater.additions) == 1
    assert scene.state_of(NEW) == (ADDITION, INTENDED) and NEW not in scene.world.labels()


def test_a_gate_that_changed_under_the_run_fails_the_write_whole_and_the_next_run_settles(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    scene.updater = FakeUpdater(
        [scene.container],
        op_before={IDENTITIES: {1: lambda: scene.world.access.set_contact_label(NEW, "Somebody")}},
    )

    first = scene.sync()  # the number is added; a `label add` landed first, so the write is stale

    assert first.status == 1 and "labels changed while the plan was open" in first.err
    assert scene.world.labels()[NEW] == ("Somebody", GATE_ORIGIN)  # not overwritten by the run
    assert scene.state_of(NEW) == (ADDITION, INTENDED)  # nothing of the record moved either
    record = scene.world.access.sync_record()
    assert record is not None and record.state == "blocked"

    scene.sync(later(minutes=15))

    # Contacts leads: the number is on Bob's card now, so it follows its card, as any number does.
    assert numbers_of(scene, bob).count(NEW) == 1 and len(scene.updater.additions) == 1
    assert scene.world.labels()[NEW] == ("Bob Sample", CONTACTS_ORIGIN)
    assert scene.state_of(NEW) == (ADDITION, ADDED)
