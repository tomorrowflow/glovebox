"""A candidate record that a stop left `intended` while its card exists (GLB-4.05, from the first
iCloud write of GLB-4.04 and the four runs of GLB-4.06 after it): the record did not become
`waiting`. The settling asked the card to be exactly as the sync made it (marked, no name, alone on
its number), which a card that the container changed, or that the operator touched on the phone,
never is again; the tests of GLB-4.06 put such a card back by hand before the next run, which a real
book does not. The card is there, so the record is `waiting`: the rest (a name typed, a deletion, a
move into `Glovebox`) is the table of "Confirming a candidate". Over fakes; nothing touches
Contacts.
"""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from glovebox.contacts.card import Card
from glovebox.written_record import CANDIDATE, CONFIRMED, DECLINED, INTENDED, WAITING
from tests.outward_world import ANNA, ANNA_JID, GROUP_NAME, Scene, later, make_scene
from tests.reconcile_world import fillers

STOPPED = "a write to Contacts was stopped"


def anna(scene: Scene) -> None:
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")


def left_intended(
    tmp_path: Path, damaged: Callable[[Scene], Callable[[Card], Card]], *cards: Card
) -> Scene:
    """Run 1: the card is made, the container hands it back changed by `damaged`, the read-back
    stops the run and the record stays `intended`. The card is left as the container made it."""
    scene = make_scene(tmp_path, *cards)
    scene.writer.normalise = damaged(scene)
    anna(scene)
    result = scene.sync()
    assert STOPPED in result.out
    assert scene.state_of(ANNA) == (CANDIDATE, INTENDED)
    scene.writer.normalise = None
    return scene


def named(scene: Scene) -> Callable[[Card], Card]:
    return lambda card: replace(card, given_name="Anna")


def test_a_card_the_container_gave_a_name_is_settled_and_not_made_again(tmp_path: Path) -> None:
    scene = left_intended(tmp_path, named)

    result = scene.sync(later(minutes=15))

    assert result.status == 0, result.err
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING) and len(scene.container.cards) == 1


def test_a_card_that_is_in_no_group_is_settled(tmp_path: Path) -> None:
    scene = left_intended(tmp_path, named)
    for group in scene.container.named:
        group.members.clear()

    scene.sync(later(minutes=15))

    assert scene.state_of(ANNA) == (CANDIDATE, WAITING) and len(scene.container.cards) == 1


def test_two_cards_the_sync_made_for_one_number_are_settled_and_no_third_is_made(
    tmp_path: Path,
) -> None:
    def twice(scene: Scene) -> Callable[[Card], Card]:
        def make(card: Card) -> Card:
            scene.add(Card(numbers=card.numbers, marked=True))
            return card

        return make

    scene = left_intended(tmp_path, twice)
    assert len(scene.container.cards) == 2

    result = scene.sync(later(minutes=15))

    assert result.status == 0, result.err
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING) and len(scene.container.cards) == 2


def test_a_settled_card_the_operator_names_and_moves_is_confirmed_as_ever(tmp_path: Path) -> None:
    scene = left_intended(tmp_path, named)
    scene.sync(later(minutes=15))
    [identifier] = scene.container.ids
    scene.named(identifier, "Anna", "Sender")
    scene.group(GROUP_NAME, identifier)

    scene.sync(later(minutes=30))

    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)


def test_a_settled_card_the_operator_deletes_is_declined_after_two_reads(tmp_path: Path) -> None:
    scene = left_intended(tmp_path, named, *fillers(30))  # a book big enough to be a whole read
    scene.sync(later(minutes=15))
    at = scene.container.ids.index(scene.cards_holding(ANNA)[0])
    del scene.container.cards[at]
    del scene.container.ids[at]

    scene.sync(later(minutes=30))
    scene.sync(later(minutes=45))

    assert scene.state_of(ANNA) == (CANDIDATE, DECLINED) and len(scene.container.cards) == 30


def test_a_card_that_lost_its_mark_stays_intended_and_the_run_says_so(tmp_path: Path) -> None:
    """The one case that cannot settle: no mark says the card is the sync's. It is counted, in
    fixed words, so that the operator can tell it from a record that is merely waiting."""
    scene = left_intended(tmp_path, lambda scene: lambda card: replace(card, marked=False))

    result = scene.sync(later(minutes=15))

    assert scene.state_of(ANNA) == (CANDIDATE, INTENDED) and len(scene.container.cards) == 1
    assert "candidates left unsettled: 1 on a card that is not marked or not in the pinned" in (
        result.out
    )
