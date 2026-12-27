"""The rules of who is offered a candidate card and what the hint may be (GLB-4.04): two-way
exchange, the caps of a run, the permitted fields of a candidate card, the hint under the label rule
with the hostile corpus in both name columns, no name column selected unless a card is made, and
nothing written to Contacts while `write_contacts` is off."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from glovebox import chatdb
from glovebox.formats import is_label
from glovebox.labels import normalized_label
from glovebox.written_record import WAITING
from tests.fake_framework import FakeGroup
from tests.hostile import CORPUS
from tests.outward_world import (
    ANNA,
    ANNA_JID,
    ANNA_LID,
    CONFIRM_GROUP_NAME,
    PIN,
    Scene,
    later,
    make_scene,
)
from tests.reconcile_world import person

NAME_COLUMNS = ("push_name", "business_name", "full_name", "first_name", "system_name")


def anna_writes(scene: Scene, push_name: str | None = "Anna Sender") -> None:
    """A two-way WhatsApp chat with a number that is on no card and has no label."""
    scene.converse(ANNA_JID)
    if push_name is not None:
        scene.wacli.contact(ANNA_JID, push_name=push_name)


def trace_whatsapp(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every statement the WhatsApp reader runs, as SQLite is given it."""
    statements: list[str] = []
    original = chatdb.open_read_only

    @contextmanager
    def traced(path: Path) -> Iterator[sqlite3.Connection]:
        with original(path) as database:
            database.set_trace_callback(statements.append)
            yield database

    monkeypatch.setattr("glovebox.suggest.whatsapp.open_read_only", traced)
    return statements


# -- who is offered, and how many


def test_with_write_contacts_off_nothing_is_written_to_contacts_and_no_record_is_made(
    tmp_path: Path,
) -> None:
    scene = make_scene(tmp_path)
    scene.write_config(write_contacts=False)
    anna_writes(scene)

    result = scene.sync()

    assert result.status == 0, result.err
    assert scene.writer.saves == [] and scene.osascript.runs == []
    assert scene.framework.write_calls() == [] and scene.container.cards == []
    assert scene.container.named == [] and scene.records() == []
    assert "to Contacts" not in result.out


def test_only_a_two_way_exchange_inside_ninety_days_is_a_candidate(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    ben, clara = "4915550151@s.whatsapp.net", "4915550152@s.whatsapp.net"
    dora, erik = "4915550153@s.whatsapp.net", "4915550154@s.whatsapp.net"
    scene.converse(ben, sent=(5, 10), received=5)  # two-way: Ben is the one
    scene.wacli.message(clara, age=5, sent=True)  # the operator wrote and nothing came back
    scene.wacli.message(dora, age=5, sent=False)  # somebody wrote and the operator did not
    scene.converse(erik, sent=(95, 100), received=96)  # older than 90 days

    scene.sync()

    [card] = scene.container.cards
    assert card.numbers == ("+4915550151",)


def test_a_number_on_a_card_or_with_a_label_is_not_a_candidate(tmp_path: Path) -> None:
    scene = make_scene(tmp_path, person("Bob", "Sample", numbers=("+4915550151",)))
    scene.world.label("+4915550152", "Clara Label", "gate")
    scene.converse("4915550151@s.whatsapp.net")
    scene.converse("4915550152@s.whatsapp.net")

    scene.sync()

    assert len(scene.container.cards) == 1 and scene.records() == []


def test_at_most_three_new_candidate_cards_in_a_run_best_score_first(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    for place in range(5):  # the later the number, the more contact days
        scene.converse(f"491555016{place}@s.whatsapp.net", sent=tuple(range(3, 3 + place + 1)))

    first = scene.sync()
    after_first = sorted(card.numbers[0] for card in scene.container.cards)
    scene.sync(later(minutes=15))

    assert "3 candidate cards" in first.out
    assert after_first == ["+4915550162", "+4915550163", "+4915550164"]
    assert len(scene.container.cards) == 5


def test_at_most_twenty_candidates_wait_at_once(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    for place in range(24):
        scene.converse(f"49155502{place:02d}@s.whatsapp.net")

    for run in range(10):
        scene.sync(later(minutes=15 * run))

    assert len(scene.container.cards) == 20
    assert sum(state == WAITING for _, state in scene.records()) == 20
    record = scene.world.access.sync_record()
    assert record is not None and record.counts.waiting_candidates == 20


def test_a_candidate_card_holds_exactly_the_permitted_fields_and_no_name(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    anna_writes(scene)
    scene.wacli.message(ANNA_LID, age=4, sent=False)  # a LID chat: a private ID, never on a card

    scene.sync(later(hours=3))

    [card] = scene.writer.made
    assert (card.given, card.family) == ("", "")
    assert card.numbers == (ANNA,) and card.emails == ()
    assert card.marker.day == later(hours=3).date() and card.marker.note is None
    assert card.hint == "Anna Sender"
    assert set(vars(card)) == {"given", "family", "numbers", "emails", "marker", "hint"}
    assert {request.container for request in scene.writer.saves} == {PIN}
    saved = repr(scene.writer.saves)
    assert "@lid" not in saved and "@s.whatsapp.net" not in saved


def test_a_group_of_the_name_is_made_once_and_no_other_group_is_touched(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.group("Family")
    scene.converse(ANNA_JID)
    scene.converse("4915550151@s.whatsapp.net")

    scene.sync()
    scene.sync(later(minutes=15))

    assert sorted(scene.container.group_names()) == ["Family", CONFIRM_GROUP_NAME]
    assert len(scene.members(CONFIRM_GROUP_NAME)) == 2 and scene.members("Family") == []


def test_two_groups_of_the_name_stop_the_writes(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.group(CONFIRM_GROUP_NAME)
    scene.container.named.append(FakeGroup("g-second", CONFIRM_GROUP_NAME))
    anna_writes(scene)

    result = scene.sync()

    assert scene.container.cards == [] and "a write to Contacts was stopped" in result.out


# -- the hint


@pytest.mark.parametrize(("key", "text"), list(CORPUS.items()))
def test_a_hint_is_written_only_where_it_passes_the_label_rule_and_is_in_no_output(
    tmp_path: Path, key: str, text: str
) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name=text, business_name=text)

    result = scene.sync()

    [card] = scene.writer.made
    passes = is_label(normalized_label(text))
    assert card.hint == (normalized_label(text) if passes else None)
    assert bool(scene.container.hinted) == passes
    # Wherever it is written, it is on the card alone: in no output, no log, no config, no record,
    # no database.
    channels = [result.out, result.err, scene.config.read_text()]
    assert not any(fragment in channel for fragment in CORPUS.values() for channel in channels)
    assert text.encode() not in scene.world.db.read_bytes()
    assert text not in repr(scene.world.access.written().entries)
    assert text not in repr(scene.world.access.sync_record())


def test_a_valid_hint_is_written_to_the_card_and_nowhere_else(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    anna_writes(scene, "Anna Sender")

    result = scene.sync()

    assert scene.writer.made[0].hint == "Anna Sender"
    assert b"Anna Sender" not in scene.world.db.read_bytes()
    assert "Anna Sender" not in result.out + result.err + scene.config.read_text()
    assert "Anna Sender" not in repr(scene.world.access.written().entries)


def test_where_both_columns_hold_a_valid_name_the_push_name_is_the_hint(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Push", business_name="Anna Business")

    scene.sync()

    assert scene.writer.made[0].hint == "Anna Push"


def test_a_business_name_is_the_hint_where_the_push_name_fails_the_rule(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="x" * 41, business_name="Anna Business")

    scene.sync()

    assert scene.writer.made[0].hint == "Anna Business"


def test_a_name_with_spaces_around_it_is_not_trimmed_into_a_hint(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna<b>", business_name="Anna!")

    scene.sync()

    assert scene.writer.made[0].hint is None


def test_a_name_the_operator_gave_in_their_phone_is_never_the_hint(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, full_name="Anna Phonebook", first_name="Anna")

    scene.sync()

    assert scene.writer.made[0].hint is None and scene.container.hinted == set()


def test_no_name_column_is_selected_in_a_run_that_makes_no_candidate_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statements = trace_whatsapp(monkeypatch)
    scene = make_scene(tmp_path)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")
    scene.wacli.message(ANNA_JID, age=5, sent=True)  # one-way: not a candidate

    result = scene.sync()

    assert result.status == 0 and scene.container.cards == []
    assert statements and not any(name in text for text in statements for name in NAME_COLUMNS)


def test_a_run_that_makes_a_card_asks_for_the_contacts_own_two_columns_and_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statements = trace_whatsapp(monkeypatch)
    scene = make_scene(tmp_path)
    anna_writes(scene)

    scene.sync()

    asked = [text for text in statements if "from contacts" in text]
    assert len(asked) == 1 and "push_name" in asked[0] and "business_name" in asked[0]
    assert not any(name in asked[0] for name in ("full_name", "first_name", "system_name"))
    elsewhere = [text for text in statements if "from contacts" not in text]
    assert not any(name in text for text in elsewhere for name in NAME_COLUMNS)
