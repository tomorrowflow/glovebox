"""The candidates of the Contacts sync (GLB-4.04): a two-way chat becomes a card in `Glovebox: to
confirm` with the name its sender chose as a hint, the operator names it and moves it into
`Glovebox`, and the next run labels it, takes the card out of the group and removes the hint. Every
test runs the command in this process over a fake of the framework, the writer and the application,
and the synthetic message stores of `tests/suggest_fixtures.py`: nothing touches Contacts."""

from pathlib import Path

from glovebox.access import CONTACTS_ORIGIN
from glovebox.written_record import CANDIDATE, CONFIRMED, WAITING
from tests.outward_world import (
    ANNA,
    ANNA_JID,
    CONFIRM_GROUP_NAME,
    GROUP_NAME,
    Scene,
    later,
    make_scene,
)


def anna_writes(scene: Scene, push_name: str | None = "Anna Sender") -> None:
    """A two-way WhatsApp chat with a number that is on no card and has no label."""
    scene.converse(ANNA_JID)
    if push_name is not None:
        scene.wacli.contact(ANNA_JID, push_name=push_name)


def test_a_two_way_chat_becomes_a_nameless_candidate_card_with_its_hint(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    anna_writes(scene)

    result = scene.sync()

    assert result.status == 0, result.err
    [card] = scene.container.cards
    assert (card.given_name, card.family_name, card.organization, card.nickname) == ("",) * 4
    assert card.numbers == (ANNA,) and card.emails == () and card.marked
    [identifier] = scene.container.ids
    assert scene.members(CONFIRM_GROUP_NAME) == [identifier]
    assert scene.container.hinted == {identifier}
    assert scene.state_of(ANNA) == (CANDIDATE, WAITING)
    assert "to Contacts: 0 numbers added, 1 candidate cards, 0 duplicates groups" in result.out
    assert (
        "candidates: 0 confirmed, 0 declined, 1 waiting, 0 named with no valid label" in result.out
    )


def test_the_operator_names_the_card_and_moves_it_and_the_next_run_labels_it(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    anna_writes(scene)
    scene.sync()
    [identifier] = scene.container.ids

    scene.named(identifier, "Anna", "Sender")
    scene.group(GROUP_NAME, identifier)
    result = scene.sync(later(minutes=15))

    assert result.status == 0, result.err
    assert scene.world.labels()[ANNA] == ("Anna Sender", CONTACTS_ORIGIN)
    assert scene.state_of(ANNA) == (CANDIDATE, CONFIRMED)
    assert scene.members(CONFIRM_GROUP_NAME) == []
    assert scene.container.hinted == set()
    assert "candidates: 1 confirmed, 0 declined, 0 waiting" in result.out
    # The card stays where the operator put it and is not changed but for the group and the hint.
    assert scene.members(GROUP_NAME) == [identifier]
    assert len(scene.container.cards) == 1
