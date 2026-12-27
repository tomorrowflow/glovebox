"""Whose a nameless candidate card and its group are, after a restart (GLB-4.04, the operator's
addition of 2026-12-26 from GLB-4.01's acceptance): proven from what is on the card and in the gate
alone, never from a token held in memory; a fresh process proves, updates and removes such a card
and its group, and refuses a lookalike. The cleanup of a test container (`contacts_probe.py cleanup
--gate-db`) leaves 0 such cards. Everything runs over fakes; nothing touches Contacts."""

from pathlib import Path

import pytest

from glovebox.access import Access
from glovebox.contacts.candidates import owned_candidate, owned_group
from glovebox.contacts.card import Card
from glovebox.contacts.probe_model import DateField
from glovebox.contacts.writer_api import CONFIRM_GROUP_NAME
from glovebox.written_record import (
    ADDITION,
    CANDIDATE,
    CONFIRMED,
    DECLINED,
    INTENDED,
    WAITING,
    Step,
    Written,
    read_written,
)
from tests.contacts_fake import FakeBackend
from tests.outward_world import ANNA, ANNA_JID, Scene, later, make_scene
from tests.test_contacts_probe import TEST, probe, world

MARK = "added by Glovebox"


def marked_nameless(*numbers: str) -> Card:
    return Card(numbers=numbers, marked=True)


def written_with(tmp_path: Path, **states: tuple[str, str]) -> Written:
    """A gate that records each number in `states` as (kind, state), read as a fresh process."""
    access = Access(tmp_path / "gate.db")
    written = access.written()
    for number, (kind, state) in states.items():
        digest = written.digest(number)
        access.record_intents([Step(digest, kind, None, INTENDED)])
        here = INTENDED
        for step in (WAITING, state) if state == DECLINED else (state,):
            if step != INTENDED:
                access.record_intents([Step(digest, kind, here, step)])
                here = step
    return Access(tmp_path / "gate.db").written()  # a new object: nothing carried over


# -- the proof, as a table


@pytest.mark.parametrize("state", [INTENDED, WAITING])
def test_a_marked_nameless_card_whose_numbers_the_gate_records_as_live_candidates_is_ours(
    tmp_path: Path, state: str
) -> None:
    written = written_with(tmp_path, **{ANNA: (CANDIDATE, state)})

    assert owned_candidate((ANNA,), marked_nameless(ANNA), written)


@pytest.mark.parametrize(
    ("card", "identities", "why"),
    [
        (Card(numbers=(ANNA,)), (ANNA,), "not marked"),
        (Card(given_name="Anna", numbers=(ANNA,), marked=True), (ANNA,), "it has a name"),
        (Card(organization="Acme", numbers=(ANNA,), marked=True), (ANNA,), "an organization"),
        (marked_nameless(ANNA, "+4915550177"), (ANNA, "+4915550177"), "a number no record knows"),
        (marked_nameless(), (), "no number or address at all"),
    ],
)
def test_a_card_that_is_not_in_that_form_is_a_lookalike(
    tmp_path: Path, card: Card, identities: tuple[str, ...], why: str
) -> None:
    written = written_with(tmp_path, **{ANNA: (CANDIDATE, WAITING)})

    assert not owned_candidate(identities, card, written), why


@pytest.mark.parametrize(
    "record",
    [(CANDIDATE, CONFIRMED), (CANDIDATE, DECLINED), (ADDITION, INTENDED)],
    ids=["confirmed: the operator's now", "declined", "an addition, not a candidate"],
)
def test_a_record_that_is_final_or_of_another_kind_proves_nothing(
    tmp_path: Path, record: tuple[str, str]
) -> None:
    written = written_with(tmp_path, **{ANNA: record})

    assert not owned_candidate((ANNA,), marked_nameless(ANNA), written)


def test_a_card_with_no_record_is_not_ours_even_with_every_other_mark(tmp_path: Path) -> None:
    written = written_with(tmp_path, **{"+4915550177": (CANDIDATE, WAITING)})

    assert not owned_candidate((ANNA,), marked_nameless(ANNA), written)


def test_the_group_is_ours_only_by_its_name_and_when_every_member_is_proven() -> None:
    proven = ["c1", "c2"]

    assert owned_group(CONFIRM_GROUP_NAME, ["c1", "c2"], proven)
    assert owned_group(f'"{CONFIRM_GROUP_NAME}"', ["c1", "c2"], proven)  # as iCloud quotes it
    assert not owned_group(CONFIRM_GROUP_NAME, ["c1", "stranger"], proven)
    for lookalike in (
        f"{CONFIRM_GROUP_NAME} ",
        CONFIRM_GROUP_NAME.lower(),
        f"'{CONFIRM_GROUP_NAME}'",
        "Glovebox",
        "Family",
    ):
        assert not owned_group(lookalike, ["c1"], proven)


def test_an_empty_group_of_the_name_proves_nothing_unless_a_test_container_is_cleaned() -> None:
    assert not owned_group(CONFIRM_GROUP_NAME, [], [])
    assert owned_group(CONFIRM_GROUP_NAME, [], [], may_be_empty=True)


# -- a fresh process, over the real run of the sync


def candidate_scene(tmp_path: Path) -> Scene:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")
    scene.sync(later(hours=1))
    return scene


def into_the_probe(scene: Scene, *lookalikes: str) -> FakeBackend:
    """The container of the scene as the probe's own fake book holds it: the same cards (a number,
    a marker date, no name) and the same groups, in a test container of a book with a cloud
    account. `lookalikes` are extra groups and cards of the operator's."""
    backend = world()
    held = {}
    for identifier, card in zip(scene.container.ids, scene.container.cards, strict=True):
        dates = (DateField(MARK, 2026, 1, 10),) if card.marked else ()
        held[identifier] = backend.seed(
            TEST,
            card.given_name,
            card.family_name,
            dates=dates,
            numbers=card.numbers,
            addresses=card.emails,
        )
    for group in scene.container.named:
        backend.seed_group(TEST, group.name, [held[member] for member in group.members])
    return backend


def cleanup(backend: FakeBackend, scene: Scene, *extra: str) -> dict[str, str]:
    result = probe(
        backend, "cleanup", "--container", TEST, "--gate-db", str(scene.world.db), *extra
    )
    assert result.status == 0, result.text
    return result.lines


def test_a_fresh_process_proves_and_removes_the_candidate_cards_and_their_group(
    tmp_path: Path,
) -> None:
    scene = candidate_scene(tmp_path)
    scene.converse("4915550151@s.whatsapp.net")
    scene.sync(later(hours=2))
    backend = into_the_probe(scene)
    before = len(backend.containers_by_id[TEST].cards)

    lines = cleanup(backend, scene)

    assert (lines["cleanup_cards"], lines["cleanup_groups"]) == ("2", "1")
    assert lines["cleanup_candidate_cards_left"] == "0" and lines["cleanup_save"] == "yes"
    assert before == 2 and not backend.containers_by_id[TEST].cards
    assert not backend.containers_by_id[TEST].groups


def test_a_lookalike_card_and_group_are_left_and_the_operators_own_cards_are_kept(
    tmp_path: Path,
) -> None:
    scene = candidate_scene(tmp_path)
    own = scene.add(Card(given_name="Mia", family_name="Example", numbers=("+4915550180",)))
    scene.add(marked_nameless("+4915550199"))  # marked, nameless, and no record of the gate's
    scene.group(f"{CONFIRM_GROUP_NAME} ", scene.container.ids[-1])  # a group of a likeness
    backend = into_the_probe(scene)

    lines = cleanup(backend, scene)

    assert (lines["cleanup_cards"], lines["cleanup_groups"]) == ("1", "1")
    kept = backend.containers_by_id[TEST]
    assert sorted(card.given for card in kept.cards.values()) == ["", "Mia"]
    assert [group.name for group in kept.groups.values()] == [f"{CONFIRM_GROUP_NAME} "]
    assert own in scene.container.ids


def test_a_group_with_a_member_that_is_not_proven_stays_and_so_does_that_member(
    tmp_path: Path,
) -> None:
    scene = candidate_scene(tmp_path)
    stranger = scene.add(marked_nameless("+4915550199"))
    scene.group(CONFIRM_GROUP_NAME, stranger)
    backend = into_the_probe(scene)

    lines = cleanup(backend, scene)

    assert (lines["cleanup_cards"], lines["cleanup_groups"]) == ("1", "0")
    assert lines["cleanup_skipped_groups"] == "1"
    assert len(backend.containers_by_id[TEST].cards) == 1  # the stranger's card
    assert len(backend.containers_by_id[TEST].groups) == 1


def test_without_the_gate_the_same_cards_are_nobodys_to_remove(tmp_path: Path) -> None:
    scene = candidate_scene(tmp_path)
    backend = into_the_probe(scene)

    result = probe(backend, "cleanup", "--container", TEST)

    assert result.status == 0 and result.lines["cleanup_cards"] == "0"
    assert len(backend.containers_by_id[TEST].cards) == 1  # no token, no record: not proven


def test_a_gate_that_is_not_there_proves_nothing(tmp_path: Path) -> None:
    scene = candidate_scene(tmp_path)
    backend = into_the_probe(scene)

    result = probe(backend, "cleanup", "--container", TEST, "--gate-db", str(tmp_path / "none.db"))

    assert result.lines["cleanup_gate_record"] == "no" and result.lines["cleanup_cards"] == "0"
    assert read_written(tmp_path / "none.db") is None
    assert len(backend.containers_by_id[TEST].cards) == 1


def test_a_candidate_the_operator_confirmed_is_theirs_and_is_not_removed(tmp_path: Path) -> None:
    scene = candidate_scene(tmp_path)
    [card] = scene.container.ids
    scene.named(card, "Anna", "Sender")
    scene.group("Glovebox", card)
    scene.sync(later(hours=3))
    backend = into_the_probe(scene)

    lines = cleanup(backend, scene)

    assert lines["cleanup_cards"] == "0"
    assert len(backend.containers_by_id[TEST].cards) == 1


def test_the_reader_of_a_gate_opens_it_read_only_and_names_no_identity(tmp_path: Path) -> None:
    scene = candidate_scene(tmp_path)
    before = scene.world.db.read_bytes()

    written = read_written(scene.world.db)

    assert written is not None and written.entry(ANNA) is not None
    assert scene.world.db.read_bytes() == before  # nothing was written, a key included
    assert ANNA not in repr(written.entries)
