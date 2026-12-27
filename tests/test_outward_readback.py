"""The read-back of a new candidate card on a CardDAV container (GLB-4.06, from the first iCloud
write of GLB-4.04): a correct save is not stopped by what the container does to the card, the hint
that is not read back does not stop it, a card that is not the sync's own still does, with a fixed
word for each part of the check, and the next run settles a record the stop left `intended`. Over
fakes; nothing touches Contacts."""

from dataclasses import replace
from pathlib import Path

import pytest

from glovebox.contacts.card import Card
from glovebox.written_record import CANDIDATE, INTENDED, WAITING
from tests.outward_world import ANNA, ANNA_JID, Scene, later, make_scene


def anna(scene: Scene) -> None:
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")


def spaced(card: Card) -> Card:
    """The number as a server may hand it back: spelled with spaces."""
    return replace(card, numbers=tuple(f"{n[:3]} {n[3:7]} {n[7:]}" for n in card.numbers))


def test_a_number_the_container_hands_back_spelled_with_spaces_is_the_same_number(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.writer.normalise = spaced
    anna(scene)

    result = scene.sync()

    assert "a write to Contacts was stopped" not in result.out
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)


def test_a_hint_that_is_not_read_back_does_not_stop_a_card_that_is_the_syncs_own(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.writer.keeps_hint = False
    anna(scene)
    scene.converse("4915550151@s.whatsapp.net")

    result = scene.sync()

    assert result.status == 0, result.err
    assert "a write to Contacts was stopped" not in result.out
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING) and len(scene.container.cards) == 2
    assert "candidate cards whose hint was not read back: 1" in result.out


def test_a_card_whose_hint_was_not_read_back_is_not_made_twice_by_the_next_run(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.writer.keeps_hint = False
    anna(scene)
    scene.sync()

    for minutes in (15, 30):
        result = scene.sync(later(minutes=minutes))

    assert len(scene.container.cards) == 1 and "hint was not read back" not in result.out
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)


@pytest.mark.parametrize(
    ("what", "word"),
    [
        ("named", "the new candidate card is not as it was made"),
        ("unmarked", "the new candidate card is not as it was made"),
        ("lost", "the new candidate card was not found by its number or address"),
        ("twice", "the number or address of the new candidate card is on more than one card"),
    ],
)
def test_a_card_that_is_not_the_syncs_own_still_stops_the_run_and_says_which_part(
    tmp_path: Path, what: str, word: str
) -> None:
    scene = make_scene(tmp_path)

    def damaged(card: Card) -> Card:
        if what == "named":
            return replace(card, given_name="Anna")
        if what == "unmarked":
            return replace(card, marked=False)
        if what == "lost":
            return replace(card, numbers=("+4915550199",))
        if what == "twice":
            scene.add(Card(given_name="Mia", numbers=card.numbers, marked=True))
        return card

    scene.writer.normalise = damaged
    anna(scene)

    result = scene.sync()

    assert f"a write to Contacts was stopped: {word}" in result.out
    assert scene.state_of(ANNA) == (CANDIDATE, INTENDED)


def test_a_record_the_stop_left_intended_is_settled_by_the_next_run_with_no_second_card(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.writer.normalise = lambda card: replace(card, given_name="Anna")
    anna(scene)
    scene.sync()
    assert scene.state_of(ANNA) == (CANDIDATE, INTENDED)
    [identifier] = scene.container.ids
    at = scene.container.ids.index(identifier)
    scene.container.cards[at] = replace(scene.container.cards[at], given_name="")

    result = scene.sync(later(minutes=15))

    assert result.status == 0, result.err
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING) and len(scene.container.cards) == 1
