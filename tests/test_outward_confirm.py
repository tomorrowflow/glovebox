"""Confirming a candidate (GLB-4.04, `docs/prd/contacts-sync.md`, "Confirming a candidate"): each
row of the table, the record as the only authority, and what the operator took out never coming
back. The command runs in this process over a fake of the framework, the writer and the
application; nothing touches Contacts."""

from dataclasses import replace
from pathlib import Path

from glovebox.access import CONTACTS_ORIGIN, GATE_ORIGIN
from glovebox.contacts.card import Card
from glovebox.written_record import CANDIDATE, CLOSED, CONFIRMED, DECLINED, WAITING
from tests.outward_world import (
    ANNA,
    ANNA_JID,
    CONFIRM_GROUP_NAME,
    GROUP_NAME,
    Scene,
    adopted,
    later,
    make_scene,
)
from tests.reconcile_world import BOB, person


def offered(scene: Scene) -> str:
    """Anna is offered a candidate card by a first run; the identifier of that card."""
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")
    scene.sync()
    [identifier] = scene.container.ids[-1:]
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)
    return identifier


def delete(scene: Scene, identifier: str) -> None:
    """The operator deletes a card in Contacts: it is in no group either."""
    at = scene.container.ids.index(identifier)
    del scene.container.cards[at], scene.container.ids[at]
    for group in scene.container.named:
        if identifier in group.members:
            group.members.remove(identifier)
    scene.container.hinted.discard(identifier)


def test_a_name_typed_and_the_card_not_moved_waits(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)

    scene.named(card, "Anna", "Sender")
    result = scene.sync(later(minutes=15))

    assert ANNA not in scene.world.labels() and scene.state_of(ANNA) == (CANDIDATE, WAITING)
    assert "candidates: 0 confirmed, 0 declined, 1 waiting, 0 named" in result.out


def test_a_card_moved_with_no_name_waits_and_is_counted(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)

    scene.group(GROUP_NAME, card)
    result = scene.sync(later(minutes=15))

    assert ANNA not in scene.world.labels() and scene.state_of(ANNA) == (CANDIDATE, WAITING)
    assert "1 waiting, 1 named with no valid label" in result.out


def test_a_name_that_is_no_valid_label_is_never_trimmed_and_waits(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)

    scene.named(card, "Anna<br>", "Sender")
    scene.group(GROUP_NAME, card)
    result = scene.sync(later(minutes=15))

    assert scene.world.labels() == {} and scene.state_of(ANNA) == (CANDIDATE, WAITING)
    assert "1 named with no valid label" in result.out


def test_a_card_named_only_in_the_hint_is_not_confirmed(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    assert scene.container.hinted == {card}  # "Anna Sender" is on the card, as the hint only

    scene.group(GROUP_NAME, card)
    scene.sync(later(minutes=15))

    assert scene.world.labels() == {} and scene.state_of(ANNA) == (CANDIDATE, WAITING)
    assert scene.container.hinted == {card}  # still waiting: the hint stays


def test_a_name_and_a_move_confirm_the_card_with_every_number_it_holds(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    at = scene.container.ids.index(card)
    scene.container.cards[at] = replace(
        scene.container.cards[at],
        given_name="Anna",
        family_name="Sender",
        numbers=(ANNA, "+4915550199"),
        emails=("anna@example.test",),
    )
    scene.group(GROUP_NAME, card)

    scene.sync(later(minutes=15))

    assert scene.world.labels() == {
        ANNA: ("Anna Sender", CONTACTS_ORIGIN),
        "+4915550199": ("Anna Sender", CONTACTS_ORIGIN),
        "anna@example.test": ("Anna Sender", CONTACTS_ORIGIN),
    }
    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)


def test_a_candidate_merged_into_an_adopted_card_is_labeled_as_a_new_identity_of_it(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    bob = adopted(scene, "Bob", "Sample", BOB)
    card = offered(scene)

    # "Merge Selected Cards": the number is on Bob's card now, and the candidate card is gone.
    at = scene.container.ids.index(bob)
    scene.container.cards[at] = replace(scene.container.cards[at], numbers=(BOB, ANNA))
    delete(scene, card)
    result = scene.sync(later(minutes=15))

    assert scene.world.labels()[ANNA] == ("Bob Sample", CONTACTS_ORIGIN)
    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)
    assert "1 confirmed" in result.out and scene.container.hinted == set()


def test_a_candidate_merged_into_a_card_that_is_not_adopted_waits_until_it_is_moved(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    own = scene.add(person("Mia", "Example", numbers=("+4915550180",), marked=True))
    card = offered(scene)

    at = scene.container.ids.index(own)
    scene.container.cards[at] = replace(scene.container.cards[at], numbers=("+4915550180", ANNA))
    delete(scene, card)
    scene.sync(later(minutes=15))
    assert scene.world.labels() == {} and scene.state_of(ANNA) == (CANDIDATE, WAITING)

    scene.group(GROUP_NAME, own)
    scene.sync(later(minutes=30))

    assert scene.world.labels() == {
        ANNA: ("Mia Example", CONTACTS_ORIGIN),
        "+4915550180": ("Mia Example", CONTACTS_ORIGIN),
    }
    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)


def test_a_number_labeled_on_the_terminal_meanwhile_closes_the_record_and_the_hint_goes(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)

    scene.world.access.set_contact_label(ANNA, "Anna Terminal")
    scene.sync(later(minutes=15))

    assert scene.world.labels()[ANNA] == ("Anna Terminal", GATE_ORIGIN)
    assert scene.state_of(ANNA) == (CANDIDATE, CLOSED)
    assert scene.container.hinted == set() and card not in scene.members(CONFIRM_GROUP_NAME)


def test_a_deleted_card_is_declined_only_after_two_complete_reads_ten_minutes_apart(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    delete(scene, card)

    scene.sync(later(minutes=15))  # the first read that misses it
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)
    scene.sync(later(minutes=20))  # five minutes later: not yet
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)
    result = scene.sync(later(minutes=25))  # ten minutes after the first

    assert scene.state_of(ANNA) == (CANDIDATE, DECLINED)
    assert "1 declined" in result.out


def test_a_declined_candidate_never_comes_back_though_the_chat_goes_on(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    delete(scene, card)
    for minutes in (15, 30, 45):
        scene.sync(later(minutes=minutes))
    assert scene.state_of(ANNA) == (CANDIDATE, DECLINED)
    saves = len(scene.writer.saves)

    scene.wacli.message(ANNA_JID, age=1, sent=False)
    scene.wacli.message(ANNA_JID, age=1, sent=True)
    scene.sync(later(hours=24))

    assert len(scene.writer.saves) == saves and scene.cards_holding(ANNA) == []
    assert scene.world.labels() == {}


def test_a_number_taken_off_the_card_is_declined_as_a_deleted_card_is(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    at = scene.container.ids.index(card)
    scene.container.cards[at] = replace(scene.container.cards[at], numbers=())

    for minutes in (15, 30):
        scene.sync(later(minutes=minutes))

    assert scene.state_of(ANNA) == (CANDIDATE, DECLINED)
    # The card is the operator's now, and the hint on it is taken off: it waits for nobody.
    assert scene.container.hinted == set()


def test_a_card_that_is_back_before_the_second_read_is_not_declined(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    at = scene.container.ids.index(card)
    kept = scene.container.cards[at]
    scene.container.cards[at] = replace(kept, numbers=())
    scene.sync(later(minutes=15))  # missed once
    scene.container.cards[at] = kept
    scene.sync(later(minutes=30))  # seen again: the first miss is forgotten
    scene.container.cards[at] = replace(kept, numbers=())
    scene.sync(later(minutes=45))  # missed once again, not twice in a row

    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)


def test_an_incomplete_read_declines_nothing(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    delete(scene, card)
    scene.sync(later(minutes=15))
    scene.container.add(Card(problem="a field could not be read"))

    result = scene.sync(later(minutes=60))

    assert "state: incomplete_read" in result.out
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)


def test_a_candidate_that_waits_stays_for_as_long_as_the_operator_likes(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)

    for day in range(1, 8):
        scene.sync(later(hours=24 * day))

    assert scene.state_of(ANNA) == (CANDIDATE, WAITING) and scene.cards_holding(ANNA) == [card]
    assert len(scene.writer.made) == 1


def test_a_marked_card_in_glovebox_that_the_record_does_not_know_is_not_labeled(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    offered(scene)
    strange = scene.add(person("Eve", "Stranger", numbers=("+4915550166",), marked=True))
    scene.group(GROUP_NAME, strange)

    scene.sync(later(minutes=15))

    assert "+4915550166" not in scene.world.labels()
    assert scene.state_of("+4915550166") is None


def test_a_card_the_record_does_not_know_stays_in_the_confirm_group(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    offered(scene)
    other = scene.add(person("Eve", "Stranger", numbers=("+4915550166",), marked=True))
    scene.group(CONFIRM_GROUP_NAME, other)

    scene.sync(later(minutes=15))

    assert other in scene.members(CONFIRM_GROUP_NAME)


def test_an_incomplete_read_that_sees_the_card_forgets_the_first_miss(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    card = offered(scene)
    at = scene.container.ids.index(card)
    kept = scene.container.cards[at]
    scene.container.cards[at] = replace(kept, numbers=())
    scene.sync(later(minutes=15))  # missed once
    assert scene.world.access.written().first_missed

    scene.container.cards[at] = kept
    scene.container.add(Card(problem="a field could not be read"))
    scene.sync(later(minutes=60))  # not the whole book, but it sees the card

    assert scene.world.access.written().first_missed == {}
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)
