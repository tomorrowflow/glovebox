"""The write authorization and the hostile-data boundary of the sync's gate to Contacts (GLB-4.04):
what may be written, where, and what attacker-written text can and cannot reach. The calls are read
from the source and the run is made over fakes; nothing touches Contacts."""

import ast
import re
from pathlib import Path

import pytest

from glovebox.contacts import outward
from glovebox.formats import is_label
from glovebox.labels import normalized_label
from tests.fake_framework import FakeContainer, FakeFramework
from tests.hostile import CORPUS
from tests.outward_world import (
    ANNA,
    ANNA_JID,
    CONFIRM_GROUP_NAME,
    GROUP_NAME,
    PIN,
    later,
    make_scene,
)
from tests.reconcile_world import person
from tests.test_contacts_probe import loaded_modules

SOURCE = Path(outward.__file__ or "")
UPDATER_CALLS = {"add_identities", "leave_group", "remove_hint", "containers", "add_to_group"}
WRITER_CALLS = {"save", "containers", "groups"}


def calls_on(name: str) -> set[str]:
    """The methods the source of the outward steps calls on a variable of that name."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    return {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == name
    }


def test_the_outward_steps_change_a_card_only_by_the_three_calls_of_the_updater() -> None:
    assert calls_on("updater") <= UPDATER_CALLS
    assert {"add_identities", "leave_group", "remove_hint"} <= calls_on("updater")
    assert calls_on("writer") <= WRITER_CALLS and "save" in calls_on("writer")


def test_the_outward_steps_name_no_call_that_deletes_merges_links_or_updates() -> None:
    code = SOURCE.read_text(encoding="utf-8").split('"""', 2)[2]

    assert not re.search(
        r"delete|remove_group|empty_group|\bmerge\w*\(|\blink\w*\(|updateContact|add_marker",
        code,
        re.I,
    )


def test_the_outward_steps_import_no_framework_and_the_gate_loads_nothing_of_them() -> None:
    assert not {"Contacts", "objc", "Foundation"} & loaded_modules("glovebox.contacts.outward")
    assert not {
        name
        for name in loaded_modules("glovebox.contacts.outward")
        if name.endswith((".framework", ".writer", ".probe", ".probe_framework", ".updater"))
    }
    assert not {m for m in loaded_modules("glovebox.server") if m.startswith("glovebox.contacts")}


def test_every_save_of_a_run_names_the_pinned_container(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.converse("4915550151@s.whatsapp.net")

    scene.sync()

    assert scene.writer.saves and {each.container for each in scene.writer.saves} == {PIN}


def test_a_test_container_over_the_limit_is_written_nothing(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.container.counted = 51
    scene.converse(ANNA_JID)

    result = scene.sync()

    assert result.status == 1 and scene.writer.saves == [] and scene.osascript.runs == []
    record = scene.world.access.sync_record()
    assert record is not None and record.state == "blocked"


def test_a_default_container_is_written_nothing(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.container.is_default = True
    scene.converse(ANNA_JID)

    result = scene.sync()

    assert result.status == 1 and scene.writer.saves == [] and scene.container.cards == []


def test_a_card_of_another_container_is_never_written_to(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.write_config({"test": False})
    other = FakeContainer("OTHER", "carddav", cards=[person("Zed", numbers=("+4915550170",))])
    scene.framework = FakeFramework(scene.container, other)
    scene.converse(ANNA_JID)

    scene.sync()

    assert other.cards == [person("Zed", numbers=("+4915550170",))] and other.named == []
    assert {each.container for each in scene.writer.saves} == {PIN}


# -- hostile text


@pytest.mark.parametrize(("key", "text"), list(CORPUS.items()))
def test_a_name_an_attacker_wrote_reaches_the_gate_only_as_a_label_that_passes_the_rule(
    tmp_path: Path, key: str, text: str
) -> None:
    """The corpus in the name of the candidate card, which the operator confirms, in its hint, and
    in the name of another card in `Glovebox`: it is a label only where it passes the label rule,
    and it is in no output."""
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name=text, business_name=text)
    scene.sync()
    [card] = scene.container.ids
    scene.named(card, text)
    scene.group(GROUP_NAME, card)
    other = scene.add(person(text, text, numbers=("+4915550166",), marked=True))
    scene.group(GROUP_NAME, other)

    result = scene.sync(later(minutes=15))

    label = normalized_label(text)
    labels = dict(scene.world.access.contact_labels())
    assert (labels.get(ANNA) == label) == is_label(label)
    assert "+4915550166" not in labels  # a marked card the record does not know
    shown = result.out + result.err
    assert not any(fragment in shown for fragment in CORPUS.values())
    record = repr(scene.world.access.sync_record()) + repr(scene.world.access.written().entries)
    assert not any(fragment in record for fragment in CORPUS.values())


def test_a_hostile_card_in_every_field_changes_nothing_and_is_in_no_output(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    for place, text in enumerate(CORPUS.values()):
        scene.add(person(text, text, emails=(f"{place}@example.test",), marked=place % 2 == 0))
        scene.group(GROUP_NAME, scene.container.ids[-1])
        scene.group(CONFIRM_GROUP_NAME, scene.container.ids[-1])
    scene.converse(ANNA_JID)

    result = scene.sync()

    assert result.status == 0, result.err
    assert not any(fragment in result.out + result.err for fragment in CORPUS.values())
    assert scene.world.labels() == {}  # nobody was adopted, so nobody was labeled
    assert ANNA in scene.writer.made[0].numbers


def test_the_label_of_a_candidate_is_never_the_hint(tmp_path: Path) -> None:
    scene = make_scene(tmp_path)
    scene.converse(ANNA_JID)
    scene.wacli.contact(ANNA_JID, push_name="Anna Sender")
    scene.sync()
    [card] = scene.container.ids

    scene.group(GROUP_NAME, card)  # moved, never named
    scene.sync(later(minutes=15))

    assert scene.world.labels() == {} and scene.world.access.contact_labels() == []
