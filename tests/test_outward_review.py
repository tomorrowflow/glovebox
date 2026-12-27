"""Regressions found in the review of GLB-4.04: a number added and also offered, the marker form of
a candidate card, a number two cards hold, a card the application would not change, and a tidy that
fails. Over fakes; nothing touches Contacts."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from glovebox.access import CONTACTS_ORIGIN, Access
from glovebox.contacts.outward import _only_added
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
from tests.test_outward_links import LID, NEW, NEW_DIGITS, bob_whose_lid_moved, numbers_of


def test_a_number_that_was_added_is_not_also_offered_as_a_candidate(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    scene.converse(f"{NEW_DIGITS}@s.whatsapp.net")  # a two-way chat on the number just added

    result = scene.sync()

    assert result.status == 0, result.err
    assert sorted(numbers_of(scene, bob)) == sorted(["+4915550101", NEW])
    assert len(scene.container.cards) == 1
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


def test_a_tied_identity_that_was_on_no_card_and_lands_on_another_card_stops_the_addition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    other = "+4915550189"  # tied to the person too, and on no card when the plan was made
    scene.world.tie(LID, other, "Bob Sample")
    zoe = scene.add(person("Zoe", "Other", numbers=("+4915550188",), marked=True))
    record = Access.record_intents

    def landing(self: Access, steps: Sequence[Step]) -> None:
        record(self, steps)
        at = scene.container.ids.index(zoe)
        card = scene.container.cards[at]
        scene.container.cards[at] = replace(card, numbers=(*card.numbers, other))

    monkeypatch.setattr(Access, "record_intents", landing)

    result = scene.sync()

    assert scene.osascript.runs == [] and numbers_of(scene, bob) == ("+4915550101",)
    assert "a write to Contacts was stopped: a card was not as it was" in result.out
    assert scene.state_of(NEW) == (ADDITION, INTENDED)


# -- the check after an addition does not depend on where the application puts the number

OLD, NEWLY_ADDED = ("+4915550101", "+4915550102"), "+4915550160"


@pytest.mark.parametrize(
    "numbers", [(*OLD, NEWLY_ADDED), (NEWLY_ADDED, *OLD), (OLD[1], NEWLY_ADDED, OLD[0])]
)
def test_a_number_added_anywhere_in_the_list_is_the_save_that_was_asked_for(
    numbers: tuple[str, ...],
) -> None:
    before = person("Bob", "Sample", numbers=OLD, emails=("bob@example.test",), marked=True)

    assert _only_added(before, replace(before, numbers=numbers), [NEWLY_ADDED], "49")


@pytest.mark.parametrize(
    "changed",
    [
        {"numbers": (NEWLY_ADDED, OLD[0])},  # a number it held is gone
        {"numbers": (NEWLY_ADDED, "+4915550177", *OLD)},  # one more than was asked for
        {"numbers": (*OLD, NEWLY_ADDED, NEWLY_ADDED)},  # the number twice
        {"numbers": (*OLD, "+4915550177")},  # another number than the one asked for
        {"numbers": (NEWLY_ADDED, *OLD), "emails": ()},  # an address is gone
        {"numbers": (NEWLY_ADDED, *OLD), "emails": ("bob@example.test", "x@example.test")},
        {"numbers": (NEWLY_ADDED, *OLD), "nickname": "Bobby"},  # a field the call did not touch
        {"numbers": (NEWLY_ADDED, *OLD), "marked": False},
        {"numbers": (NEWLY_ADDED, *OLD), "given_name": "Robert"},
    ],
)
def test_a_card_that_changed_in_any_other_way_is_not_the_save_that_was_asked_for(
    changed: dict[str, object],
) -> None:
    before = person("Bob", "Sample", numbers=OLD, emails=("bob@example.test",), marked=True)

    assert not _only_added(before, replace(before, **changed), [NEWLY_ADDED], "49")  # type: ignore[arg-type]


def test_two_ids_that_a_store_ties_to_one_new_number_add_it_once(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    second = "98765432101999@lid"
    scene.world.label(second, "Bob Sample", "contacts")
    scene.world.tie(second, BOB, "Bob Sample")
    # The second ID sends a message in the first one's chat: the same chat, so the same number.
    scene.wacli.message(LID, age=3, sent=False, sender=second)

    result = scene.sync()

    assert scene.osascript.runs[0][3:] == [f"n:{NEW}"] and len(scene.osascript.runs) == 1
    assert (
        numbers_of(scene, bob).count(NEW) == 1
        and "a write to Contacts was stopped" not in result.out
    )


def test_a_card_whose_addresses_were_reordered_is_not_the_save_that_was_asked_for() -> None:
    before = person("Bob", "Sample", numbers=OLD, emails=("a@example.test", "b@example.test"))
    after = replace(
        before, numbers=(NEWLY_ADDED, *OLD), emails=("b@example.test", "a@example.test")
    )

    assert not _only_added(before, after, [NEWLY_ADDED], "49")


def test_the_application_that_puts_the_number_first_does_not_stop_the_run(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    bob = bob_whose_lid_moved(scene)
    scene.converse(ANNA_JID)

    result = scene.sync()  # the fake application inserts the new number first, as the mini's does

    assert numbers_of(scene, bob)[0] == NEW and "a write to Contacts was stopped" not in result.out
    assert "1 numbers added, 1 candidate cards" in result.out
    assert scene.state_of(NEW) == (ADDITION, ADDED)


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
