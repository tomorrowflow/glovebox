"""Regressions found in the review of GLB-4.04: a number added and also offered, the marker form of
a candidate card, a number two cards hold, a card the application would not change, and a tidy that
fails. Over fakes; nothing touches Contacts."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from glovebox.access import CONTACTS_ORIGIN, Access
from glovebox.written_record import (
    ADDED,
    ADDITION,
    CANDIDATE,
    CONFIRMED,
    INTENDED,
    WAITING,
    Step,
)
from tests.fake_updater import IDENTITIES, REFUSED, FakeUpdater
from tests.outward_world import (
    ANNA,
    ANNA_JID,
    CONFIRM_GROUP_NAME,
    GROUP_NAME,
    Scene,
    later,
    make_scene,
)
from tests.reconcile_world import BOB, person
from tests.test_outward_links import NEW, NEW_DIGITS, bob_whose_lid_moved, numbers_of


def test_a_number_that_was_added_is_not_also_offered_as_a_candidate(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    scene.converse(f"{NEW_DIGITS}@s.whatsapp.net")  # a two-way chat on the number just added

    result = scene.sync()

    assert result.status == 0, result.err
    assert numbers_of(scene, bob) == ("+4915550101", NEW) and len(scene.container.cards) == 1
    assert scene.state_of(NEW) == (ADDITION, ADDED) and scene.writer.made == []


def test_a_candidate_card_carries_the_marker_in_the_form_the_config_names(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.write_config({"marker": "note"})
    scene.converse(ANNA_JID)

    scene.sync()

    [card] = scene.writer.made
    assert card.marker.note is not None and card.marker.day is None
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)


def test_a_number_that_two_cards_hold_is_not_labeled_by_a_confirmation(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.sync()
    [card] = scene.container.ids
    other = "+4915550188"
    scene.add(person("Zoe", "Other", numbers=(other,)))
    at = scene.container.ids.index(card)
    scene.container.cards[at] = replace(
        scene.container.cards[at], given_name="Anna", family_name="Sender", numbers=(ANNA, other)
    )
    scene.group(GROUP_NAME, card)

    scene.sync(later(minutes=15))

    assert scene.world.labels() == {ANNA: ("Anna Sender", CONTACTS_ORIGIN)}
    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)


def test_a_card_the_application_will_not_change_is_left_counted_and_the_run_goes_on(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.updater = FakeUpdater([scene.container], op_fails={IDENTITIES: {1: REFUSED}})
    bob = bob_whose_lid_moved(scene)
    scene.converse(ANNA_JID)

    result = scene.sync()

    assert numbers_of(scene, bob) == ("+4915550101",)
    assert "left as they are: 1 cards the application would not change" in result.out
    assert "a write to Contacts was stopped" not in result.out
    assert scene.state_of(NEW) == (ADDITION, INTENDED)
    assert len(scene.writer.made) == 1  # the candidate card was made all the same


def changes_what_selects_bobs_card(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, off_bobs: bool, onto_zoes: bool
) -> str:
    """Between the plan and the fresh read of the save (the intent is recorded there), Bob's
    number, which tied the person to his card, is taken off it (`off_bobs`) and/or put on another
    marked card (`onto_zoes`). The identifier of that other card."""
    bob = bob_whose_lid_moved(scene)
    zoe = scene.add(person("Zoe", "Other", numbers=("+4915550188",), marked=True))
    record = Access.record_intents

    def changing(self: Access, steps: Sequence[Step]) -> None:
        record(self, steps)
        if off_bobs:
            at = scene.container.ids.index(bob)
            scene.container.cards[at] = replace(scene.container.cards[at], numbers=())
        if onto_zoes:
            to = scene.container.ids.index(zoe)
            card = scene.container.cards[to]
            scene.container.cards[to] = replace(card, numbers=(*card.numbers, BOB))

    monkeypatch.setattr(Access, "record_intents", changing)
    return zoe


@pytest.mark.parametrize(
    ("off_bobs", "onto_zoes"),
    [(True, True), (True, False), (False, True)],
    ids=["moved to another card", "taken off", "another card holds it too"],
)
def test_a_number_is_not_added_to_a_card_the_identity_no_longer_selects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off_bobs: bool, onto_zoes: bool
) -> None:
    scene = make_scene(tmp_path)
    zoe = changes_what_selects_bobs_card(scene, monkeypatch, off_bobs=off_bobs, onto_zoes=onto_zoes)

    result = scene.sync()

    assert scene.osascript.runs == [] and NEW not in numbers_of(scene, zoe)
    assert "a write to Contacts was stopped: a card was not as it was" in result.out
    assert scene.state_of(NEW) == (ADDITION, INTENDED)


def test_a_tidy_that_fails_ends_and_the_next_run_finishes_it(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")
    scene.sync()
    [card] = scene.container.ids
    scene.named(card, "Anna", "Sender")
    scene.group(GROUP_NAME, card)
    scene.updater = FakeUpdater([scene.container], op_fails={"leave": {1: REFUSED}})

    refused = scene.sync(later(minutes=15))

    assert "tidied" not in refused.out
    assert card in scene.members(CONFIRM_GROUP_NAME) and scene.container.hinted == {card}
    scene.updater = None
    done = scene.sync(later(minutes=30))

    assert "tidied after the gate was written: 2 changes" in done.out
    assert scene.members(CONFIRM_GROUP_NAME) == [] and scene.container.hinted == set()
