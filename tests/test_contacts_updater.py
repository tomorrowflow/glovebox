"""The updater that marks a card and adds it to a group through the Contacts application (GLB-4.03)
and the walls around it.

The application cannot run on the factory nodes, so two kinds of test stand for it. Structural ones
read what the code can do: the interface has five operations, the one script of the repository adds
a date, a membership, numbers and addresses, or takes a card out of one group or a hint off a card,
and reads and returns nothing else (no note, no name, no other delete, no merge),
it is the only script run, and nothing the gate or the command line loads reaches the updater. And
the updater's code runs over a fake runner of `osascript` (`tests/fake_osascript.py`) and the fake
framework (`tests/fake_framework.py`): a card and a group reach the application as arguments and
never as text of a script, the framework proves the container before each call, and what the
process printed or failed with is never shown. The real application is the operator's run.
"""

import inspect
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from glovebox.contacts import updater as updater_module
from glovebox.contacts.marker import MARKER_WORDS
from glovebox.contacts.updater import SCRIPT, ContactsAppUpdater
from glovebox.contacts.updater_api import CardUpdater, UpdaterFailed
from glovebox.contacts.writer_api import CONFIRM_GROUP_NAME, HINT_LABEL
from tests.fake_framework import ERROR_TEXT, FakeContainer, FakeFramework, FakeGroup
from tests.fake_osascript import (
    FAILS,
    NO_PROCESS,
    QUIET,
    SILENT,
    TIMES_OUT,
    FakeOsascript,
)
from tests.reconcile_world import person
from tests.test_contacts_probe import loaded_modules

SOURCE = Path(updater_module.__file__ or "")
DAY = date(2026, 12, 21)
MINE, CLOUD = "SENTINEL-CONTAINER-mine", "SENTINEL-CONTAINER-cloud"


def public_methods(cls: type) -> set[str]:
    return {name for name, _ in inspect.getmembers(cls, inspect.isfunction) if name[0] != "_"}


def code_of(path: Path) -> str:
    """The module without its docstring, which says what the code does not do."""
    return path.read_text(encoding="utf-8").split('"""', 2)[2]


def script_code() -> str:
    """The script without its comment lines, which say what it does not do."""
    return "\n".join(
        line
        for line in SCRIPT.read_text(encoding="utf-8").splitlines()
        if not line.startswith("--")
    )


# -- what the interface, the script and the source can do


def test_the_interface_is_a_listing_and_five_operations() -> None:
    assert public_methods(CardUpdater) == {
        "containers",
        "add_marker",
        "add_to_group",
        "leave_group",
        "add_identities",
        "remove_hint",
    }


def test_the_updater_offers_the_interface_and_nothing_more() -> None:
    assert public_methods(ContactsAppUpdater) == public_methods(CardUpdater)


def test_there_is_one_script_in_the_repository_and_it_is_the_one_that_is_run() -> None:
    scripts = sorted(path.name for path in SOURCE.parent.parent.rglob("*.applescript"))

    assert scripts == ["contacts_app.applescript"] and SCRIPT.name == scripts[0]
    assert SCRIPT.is_file() and SCRIPT.parent == SOURCE.parent


def test_the_script_only_appends_or_takes_out_one_membership_or_one_hint_and_saves() -> None:
    code = script_code()

    assert re.findall(r"\bmake new (\w+)", code) == ["custom", "phone", "email"]
    assert re.findall(r"\badd \(", code) == ["add ("]
    assert code.count("save") == 1 and code.count(f'label:"{MARKER_WORDS}"') == 1
    assert 'return "ok"' in code and code.count("return") == 1


def test_the_script_removes_one_card_from_a_group_and_nothing_else_of_a_card() -> None:
    code = script_code()

    assert re.findall(r"\bremove \(person id cardId\) from \(group id", code) == [
        "remove (person id cardId) from (group id"
    ]
    assert code.count("remove") == 1


def test_the_script_deletes_the_related_names_of_the_hints_label_and_nothing_else() -> None:
    code = script_code()

    assert re.findall(r"\bdelete\b[^\n]*", code) == [
        'delete (every related name of (person id cardId) whose label is "name chosen by sender'
        ' (Glovebox hint)")'
    ]
    assert HINT_LABEL in code and code.count("related name") == 1


def test_the_script_names_no_note_no_name_no_other_field_and_no_call_that_reads_or_merges() -> None:
    code = script_code().lower()

    for never in (
        "note",
        "given name",
        "family name",
        "first name",
        "last name",
        "nickname",
        "organization",
        "birthday",
        "image",
        "address",
        "url",
        "merge",
        "link",
        "get ",
        "properties of",
        "do shell script",
        "run script",
        "evaluate",
        "delete person",
        "delete group",
        "delete (person",
        "delete (group",
    ):
        assert never not in code, never


def test_the_script_takes_its_card_and_group_from_the_arguments_and_holds_no_identifier() -> None:
    code = script_code()

    assert re.findall(r"item (\d) of argv", code) == ["1", "2", "3", "4", "5", "3", "3"]
    assert "person id cardId" in code and "group id (item 3 of argv)" in code
    # An identifier of the application looks like a UUID and a kind; none is in the text.
    assert not re.search(r"[0-9A-F]{8}-[0-9A-F]{4}|:AB(Person|Group)", code)
    assert 'error "unknown operation"' in code


def test_the_script_waits_long_enough_for_a_large_book_to_load() -> None:
    [limit] = re.findall(r"with timeout of (\d+) seconds", script_code())

    # The default of two minutes timed out on 1609 cards.
    assert int(limit) >= 600 and updater_module.RUN_SECONDS > int(limit)


def test_the_updater_runs_osascript_in_one_place_with_a_fixed_program_and_script() -> None:
    code = code_of(SOURCE)

    assert code.count("subprocess.run(") == 1 and "shell=True" not in code
    assert '"-e"' not in code and "-e " not in code
    assert updater_module.OSASCRIPT == "/usr/bin/osascript"
    assert code.count("self._runner(") == 1 and "str(SCRIPT)" in code


def test_the_updater_imports_no_framework_and_neither_the_gate_nor_the_cli_loads_it() -> None:
    assert not {"Contacts", "objc", "Foundation"} & loaded_modules("glovebox.contacts.updater")
    assert not {m for m in loaded_modules("glovebox.server") if m.startswith("glovebox.contacts")}
    for module in ("glovebox.cli", "glovebox.contacts.live", "glovebox.contacts.marking"):
        assert "glovebox.contacts.updater" not in loaded_modules(module)


# -- the updater's code over a fake runner and the fake framework


class Scene:
    def __init__(self) -> None:
        self.mine = FakeContainer(
            MINE, "local", cards=[person("Ann", "Sample"), person("Ben", "Sample")]
        )
        self.cloud = FakeContainer(CLOUD, "carddav", is_default=True, cards=[person("Gina")])
        self.mine.named.append(FakeGroup("g-reserved", "Glovebox: duplicates 1", []))
        self.mine.named.append(FakeGroup("g-family", "Family", []))
        self.cloud.named.append(FakeGroup("g-elsewhere", "Glovebox: duplicates 2", []))
        self.framework = FakeFramework(self.mine, self.cloud)
        self.runner = FakeOsascript([self.mine, self.cloud])
        self.updater = ContactsAppUpdater(self.framework, self.runner)


@pytest.fixture
def scene() -> Scene:
    return Scene()


def test_a_marker_reaches_the_application_as_arguments_and_marks_only_that_card(
    scene: Scene,
) -> None:
    saved = scene.updater.add_marker(MINE, scene.mine.ids[0], DAY)

    assert saved.ok
    assert scene.runner.runs == [[str(SCRIPT), "mark", scene.mine.ids[0], "2026", "12", "21"]]
    assert [card.marked for card in scene.mine.cards] == [True, False]
    assert not scene.cloud.cards[0].marked


def test_a_membership_reaches_the_application_as_arguments_and_adds_only_that_card(
    scene: Scene,
) -> None:
    saved = scene.updater.add_to_group(MINE, "g-reserved", scene.mine.ids[1])

    assert saved.ok
    assert scene.runner.runs == [[str(SCRIPT), "member", scene.mine.ids[1], "g-reserved"]]
    assert scene.mine.named[0].members == [scene.mine.ids[1]]
    assert scene.mine.named[1].members == [] and scene.cloud.named[0].members == []


@pytest.mark.parametrize(
    "hostile",
    ['X"; do shell script "id" --', "x' & (get note of person 1)", "-e", "a\nb", "{}\\"],
)
def test_an_identifier_is_one_argument_and_never_part_of_a_script(
    scene: Scene, hostile: str
) -> None:
    scene.mine.ids[0] = hostile

    scene.updater.add_marker(MINE, hostile, DAY)

    [run] = scene.runner.runs
    assert run == [str(SCRIPT), "mark", hostile, "2026", "12", "21"]
    assert "-e" not in run[:2] and hostile not in script_code()


@pytest.mark.parametrize(
    "hostile", ['G"; do shell script "id" --', "g' & (get note of person 1)", "-e", "a\nb"]
)
def test_a_group_identifier_is_one_argument_and_never_part_of_a_script(
    scene: Scene, hostile: str
) -> None:
    scene.mine.named[0].identifier = hostile

    scene.updater.add_to_group(MINE, hostile, scene.mine.ids[0])

    [run] = scene.runner.runs
    assert run == [str(SCRIPT), "member", scene.mine.ids[0], hostile]
    assert "-e" not in run[:2] and hostile not in script_code()


def test_a_card_of_another_container_is_refused_before_the_application_is_asked(
    scene: Scene,
) -> None:
    with pytest.raises(UpdaterFailed):
        scene.updater.add_marker(MINE, scene.cloud.ids[0], DAY)
    with pytest.raises(UpdaterFailed):
        scene.updater.add_to_group(MINE, "g-reserved", scene.cloud.ids[0])

    assert scene.runner.runs == [] and not scene.cloud.cards[0].marked


@pytest.mark.parametrize(
    ("container", "card"),
    [("", "mine-card"), (MINE, ""), (MINE, "no-such-card"), ("no-such-container", "mine-card")],
)
def test_an_empty_or_unknown_container_or_card_is_refused_before_the_application_is_asked(
    scene: Scene, container: str, card: str
) -> None:
    card = scene.mine.ids[0] if card == "mine-card" else card

    with pytest.raises(UpdaterFailed):
        scene.updater.add_marker(container, card, DAY)
    with pytest.raises(UpdaterFailed):
        scene.updater.add_to_group(container, "g-reserved", card)

    assert scene.runner.runs == []


@pytest.mark.parametrize(
    "group", ["g-family", "g-elsewhere", "no-such-group", "", "g-reserved-but-wrong"]
)
def test_a_group_that_is_not_a_reserved_group_of_the_container_is_refused(
    scene: Scene, group: str
) -> None:
    with pytest.raises(UpdaterFailed):
        scene.updater.add_to_group(MINE, group, scene.mine.ids[0])

    assert scene.runner.runs == [] and scene.mine.named[1].members == []


@pytest.mark.parametrize(("how", "answer"), [(None, True), (FAILS, False), (SILENT, True)])
def test_the_answer_is_the_exit_status_and_the_word_ok(
    scene: Scene, how: str | None, answer: bool
) -> None:
    if how is not None:
        scene.runner.fails[1] = how

    saved = scene.updater.add_marker(MINE, scene.mine.ids[0], DAY)

    assert saved.ok is answer
    # A run that answered ok and did nothing is not looked behind: the read-back decides.
    assert scene.mine.cards[0].marked is (how is None)


def test_a_process_that_printed_nothing_is_not_an_answer_yes_though_it_did_its_work(
    scene: Scene,
) -> None:
    scene.runner.fails[1] = QUIET

    saved = scene.updater.add_marker(MINE, scene.mine.ids[0], DAY)

    assert not saved.ok and scene.mine.cards[0].marked


@pytest.mark.parametrize("how", [NO_PROCESS, TIMES_OUT])
def test_a_process_that_cannot_be_started_or_does_not_finish_is_a_failure_with_none_of_its_text(
    scene: Scene, how: str
) -> None:
    scene.runner.fails[1] = how

    with pytest.raises(UpdaterFailed) as failed:
        scene.updater.add_marker(MINE, scene.mine.ids[0], DAY)

    assert str(failed.value) == "" and failed.value.__cause__ is None
    assert "SENTINEL" not in repr(failed.value)


def test_the_error_stream_of_the_application_is_never_read(scene: Scene) -> None:
    scene.runner.fails[1] = FAILS

    # The fake raises if it is: a failed run is an answer of no, and nothing else.
    assert not scene.updater.add_marker(MINE, scene.mine.ids[0], DAY).ok


@pytest.mark.parametrize("failing", ["card_identifiers", "groups", "containers"])
def test_a_framework_that_fails_is_a_failure_with_none_of_its_text(
    scene: Scene, failing: str
) -> None:
    scene.framework.fails = {failing}

    with pytest.raises(UpdaterFailed) as failed:
        if failing == "containers":
            scene.updater.containers()
        elif failing == "groups":
            scene.updater.add_to_group(MINE, "g-reserved", scene.mine.ids[0])
        else:
            scene.updater.add_marker(MINE, scene.mine.ids[0], DAY)

    assert ERROR_TEXT not in str(failed.value) + repr(failed.value.__cause__)
    assert scene.runner.runs == []


def test_the_listing_is_the_frameworks_with_counts_and_no_card_field(scene: Scene) -> None:
    found = scene.updater.containers()

    assert [(each.identifier, each.cards, each.is_default) for each in found] == [
        (MINE, 2, False),
        (CLOUD, 1, True),
    ]
    assert scene.runner.runs == []


def test_every_proof_of_a_container_is_the_frameworks_and_it_reads_no_field_of_a_card(
    scene: Scene,
) -> None:
    scene.updater.add_marker(MINE, scene.mine.ids[0], DAY)
    scene.updater.add_to_group(MINE, "g-reserved", scene.mine.ids[0])

    assert scene.framework.read_calls() == []
    assert set(scene.framework.calls) == {f"card_identifiers:{MINE}", f"groups:{MINE}"}


def adapter_as_updater(adapter: ContactsAppUpdater) -> CardUpdater:
    """Never called: the type check is the proof that the updater satisfies the protocol."""
    return adapter


# -- the operations of GLB-4.04


def confirm_group(scene: Scene) -> FakeGroup:
    group = FakeGroup("g-confirm", CONFIRM_GROUP_NAME, [scene.mine.ids[0]])
    scene.mine.named.append(group)
    return group


def test_identities_reach_the_application_as_one_argument_each_and_only_append(
    scene: Scene,
) -> None:
    before = scene.mine.cards[0]

    saved = scene.updater.add_identities(
        MINE, scene.mine.ids[0], ["+4915550177"], ["anna@example.test"]
    )

    assert saved.ok
    assert scene.runner.runs == [
        [str(SCRIPT), "identities", scene.mine.ids[0], "n:+4915550177", "e:anna@example.test"]
    ]
    after = scene.mine.cards[0]
    assert after.numbers == (*before.numbers, "+4915550177")
    assert after.emails == (*before.emails, "anna@example.test")
    assert scene.mine.cards[1] == person("Ben", "Sample")


@pytest.mark.parametrize("hostile", ['+1"; do shell script "id" --', "-e", "a\nb", "{}\\"])
def test_an_identity_is_one_argument_and_never_part_of_a_script(scene: Scene, hostile: str) -> None:
    scene.updater.add_identities(MINE, scene.mine.ids[0], [hostile], [])

    [run] = scene.runner.runs
    assert run == [str(SCRIPT), "identities", scene.mine.ids[0], f"n:{hostile}"]
    assert "-e" not in run[:2] and hostile not in script_code()


def test_identities_need_something_to_add_and_a_card_of_the_container(scene: Scene) -> None:
    with pytest.raises(UpdaterFailed):
        scene.updater.add_identities(MINE, scene.mine.ids[0], [], [])
    with pytest.raises(UpdaterFailed):
        scene.updater.add_identities(MINE, scene.cloud.ids[0], ["+4915550177"], [])
    with pytest.raises(UpdaterFailed):
        scene.updater.add_identities("", scene.mine.ids[0], ["+4915550177"], [])

    assert scene.runner.runs == []


def test_a_card_leaves_the_confirm_group_and_no_other_card_moves(scene: Scene) -> None:
    group = confirm_group(scene)
    group.members.append(scene.mine.ids[1])

    saved = scene.updater.leave_group(MINE, "g-confirm", scene.mine.ids[0])

    assert saved.ok
    assert scene.runner.runs == [[str(SCRIPT), "leave", scene.mine.ids[0], "g-confirm"]]
    assert group.members == [scene.mine.ids[1]]


@pytest.mark.parametrize("group", ["g-reserved", "g-family", "g-elsewhere", "unknown", ""])
def test_a_card_never_leaves_a_group_of_another_name(scene: Scene, group: str) -> None:
    confirm_group(scene)
    scene.mine.named[0].members.append(scene.mine.ids[0])

    with pytest.raises(UpdaterFailed):
        scene.updater.leave_group(MINE, group, scene.mine.ids[0])

    assert scene.runner.runs == [] and scene.mine.named[0].members == [scene.mine.ids[0]]


def test_a_lookalike_of_the_confirm_group_is_not_the_group(scene: Scene) -> None:
    scene.mine.named.append(FakeGroup("g-like", f"{CONFIRM_GROUP_NAME} ", [scene.mine.ids[0]]))
    scene.mine.named.append(FakeGroup("g-lower", CONFIRM_GROUP_NAME.lower(), [scene.mine.ids[0]]))

    for group in ("g-like", "g-lower"):
        with pytest.raises(UpdaterFailed):
            scene.updater.leave_group(MINE, group, scene.mine.ids[0])

    assert scene.runner.runs == []


def test_the_hint_is_taken_off_one_card_and_nothing_else(scene: Scene) -> None:
    scene.mine.hinted.update(scene.mine.ids)

    saved = scene.updater.remove_hint(MINE, scene.mine.ids[0])

    assert saved.ok
    assert scene.runner.runs == [[str(SCRIPT), "unhint", scene.mine.ids[0]]]
    assert scene.mine.hinted == {scene.mine.ids[1]}


def test_a_hint_is_not_taken_off_a_card_of_another_container(scene: Scene) -> None:
    scene.cloud.hinted.add(scene.cloud.ids[0])

    with pytest.raises(UpdaterFailed):
        scene.updater.remove_hint(MINE, scene.cloud.ids[0])

    assert scene.runner.runs == [] and scene.cloud.hinted


# The classes and properties of the Contacts dictionary. Inside `tell application "Contacts"` a
# variable of such a name does not compile (`entry`: error -2741) or reads the wrong thing
# (`every entry`: -1728), which the operator's first run on the mini showed. `osacompile` is not
# available on the factory nodes, so a name must be a camel-case compound, which no single word of
# the dictionary is, and, as a second check, not a word of this list (a hand list of the common
# ones, which cannot be complete: the compile test below is the check that is).
CONTACTS_WORDS = {
    "address", "application", "birthday", "city", "class", "company", "contact", "contents",
    "country", "custom", "date", "day", "department", "email", "entries", "entry", "group",
    "groups", "id", "image", "item", "items", "kind", "label", "list", "month", "name",
    "nickname", "note", "organization", "people", "person", "phone", "phones", "properties",
    "record", "related", "result", "selection", "state", "street", "suffix", "text", "time",
    "title", "url", "value", "window", "year", "zip",
}  # fmt: skip
PLAIN_VARIABLES = {"operation", "argv"}  # words of no dictionary


def script_variables() -> set[str]:
    """The names the script binds: `set`, `repeat with`, `copy ... to`, `local`, `global`,
    `on error` and the handler's own parameter. A new form of binding is a new pattern here, and
    a test below fails where the script holds a binding that no pattern found."""
    code = script_code()
    return (
        set(re.findall(r"\bset (\w+) to\b", code))
        | set(re.findall(r"\brepeat with (\w+) (?:in|from)\b", code))
        | set(re.findall(r"\bcopy .+ to (\w+)", code))
        | set(re.findall(r"\b(?:local|global) (\w+)", code))
        | set(re.findall(r"\bon error (\w+)", code))
        | set(re.findall(r"\bon run (\w+)", code))
    )


def test_no_variable_of_the_script_is_a_word_of_the_contacts_dictionary() -> None:
    variables = script_variables()

    assert variables >= {"operation", "cardId", "markDate", "identityArgs", "idEntry", "idText"}
    # AppleScript names are not case sensitive, so `eNtry` is `entry`.
    assert not {name.lower() for name in variables} & CONTACTS_WORDS


def test_every_set_of_the_script_is_a_binding_the_patterns_found() -> None:
    """`set day of markDate to ...` sets a property, not a name; every other `set X to` is found."""
    code = script_code()
    sets = set(re.findall(r"^\s*set (\w+) to\b", code, re.MULTILINE))

    assert sets <= script_variables() and not re.search(r"\bset \{", code)


@pytest.mark.skipif(shutil.which("osacompile") is None, reason="osacompile is macOS only")
def test_the_script_compiles_where_macos_is_available(tmp_path: Path) -> None:
    compiled = subprocess.run(  # noqa: S603 - a fixed program, the repository's own script
        [str(shutil.which("osacompile")), "-o", str(tmp_path / "script.scpt"), str(SCRIPT)],
        capture_output=True,
        check=False,
        timeout=60,
    )

    assert compiled.returncode == 0


def test_every_variable_is_a_camel_case_name_or_one_known_plain_word() -> None:
    for name in script_variables():
        assert name in PLAIN_VARIABLES or re.search(r"[a-z][A-Z]", name), name
