"""`glovebox contacts duplicates` through the command line over a fake framework (GLB-3.08): the
groups it makes and removes, that nothing is removed or created without a `y` on a terminal, the
rerun after no merge, after a merge and after an interruption, `--cleanup`, the cards of another
container, the refusals before anything is touched, and that no card is ever changed or deleted
and no name leaves the terminal. Every name, address and number is fictional.
"""

import io
import json
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts.book import Refusal
from glovebox.contacts.card import Card
from glovebox.contacts.duplicates_command import (
    GATE_UNREADABLE,
    NOTHING_CONFIRMED,
    NOTHING_TO_CHANGE,
    STALE,
)
from glovebox.contacts.framework_api import RESERVED_GROUP, GroupRecord, StoredCard
from tests.fake_framework import ERROR_TEXT, FakeContainer, FakeFramework, FakeGroup, factory_of
from tests.hostile import CORPUS, corpus_fragments
from tests.reconcile_world import (
    BOB,
    BOB_LID,
    DAVE_PHONE,
    ELLA,
    LANDLINE,
    Interrupted,
    Result,
    Terminal,
    World,
    make_world,
    person,
)
from tests.test_duplicates import BOBBY, ELLA_ONE, ELLA_TWO, ROBERT
from tests.test_label_origin import old_database

DOCS = Path(__file__).resolve().parent.parent / "docs"
NO_GATE = "the config file needs `gate_db`, the path of the gate's database"
MINE = "SENTINEL-CONTAINER-mine"
CLOUD = "SENTINEL-CONTAINER-cloud"
TEST_CONTAINER = "the test container (local)"
MERGED = person("Robert", "Sample", numbers=(BOB, "+49 155 50101"))
ALLOWED_CALLS = ("authorization_status", "containers", "stored_cards", "groups")
WRITES = ("add_group", "remove_group")


class Scene:
    """A test container of two fictional pairs, a command run over it and what Contacts holds."""

    def __init__(self, tmp_path: Path, *cards: Card, test: bool = True) -> None:
        self.world: World = make_world(tmp_path)
        self.mine = FakeContainer(
            MINE, "local", cards=list(cards) or [ROBERT, BOBBY, ELLA_ONE, ELLA_TWO]
        )
        # The operator's iCloud, which a test config never reads.
        self.cloud = FakeContainer(CLOUD, "carddav", is_default=True, cards=[person("Gina")])
        self.framework = FakeFramework(self.mine, self.cloud)
        self.config = tmp_path / "sidecar.json"
        # The lock that lets one run at a time change the groups: private to the test, so that
        # runs of other tests on the same container identifier never meet it.
        self.locks = tmp_path / "locks"
        self.locks.mkdir()
        self.write_config(container=MINE, test=test)

    def write_config(
        self, *, gate_db: Path | None = None, no_gate: bool = False, **contacts: object
    ) -> None:
        document: dict[str, object] = {"contacts": {"default_region": "DE", **contacts}}
        if not no_gate:
            document["gate_db"] = str(gate_db or self.world.db)
        self.config.write_text(json.dumps(document), encoding="utf-8")
        self.config.chmod(0o600)

    def run(
        self,
        *args: str,
        typed: str = "",
        terminal: bool = True,
        framework: FakeFramework | None = None,
    ) -> Result:
        stdin = Terminal(typed) if terminal else io.StringIO(typed)
        return self.cli(
            ["contacts", "duplicates", "--config", str(self.config), *args],
            stdin=stdin,
            out=Terminal() if terminal else io.StringIO(),
            framework=factory_of(framework or self.framework),
        )

    def cli(self, argv: list[str], **streams: Any) -> Result:
        return self.world.cli(argv, environment={"TMPDIR": str(self.locks)}, **streams)

    def names(self, container: FakeContainer | None = None) -> list[str]:
        return (container or self.mine).group_names()

    def members(self, name: str) -> list[str]:
        [group] = [g for g in self.mine.named if g.name == name]
        return sorted(group.members)

    def groups(self) -> dict[str, list[str]]:
        """Every group of the test container with its members."""
        return {g.name: sorted(g.members) for g in self.mine.named}


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    return Scene(tmp_path)


def test_two_fictional_pairs_are_shown_and_a_y_makes_one_group_each(scene: Scene) -> None:
    result = scene.run(typed="y\n")

    assert result.status == 0 and result.err == ""
    assert result.out.splitlines()[:8] == [
        f"contacts: {TEST_CONTAINER}, 4 cards read",
        "sets: 2",
        "cards in sets: 4",
        "earlier groups: 0",
        "set 1: 2 cards, can be grouped",
        "  Robert Sample",
        "  Bobby Sample",
        "  same number: Robert Sample, Bobby Sample",
    ]
    assert f"create 2 in {TEST_CONTAINER}? [y/N/p]" in result.out
    assert result.out.endswith("removed 0 groups, created 2 groups\n")
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    assert scene.members("Glovebox: duplicates 1") == sorted(scene.mine.ids[:2])
    assert scene.members("Glovebox: duplicates 2") == sorted(scene.mine.ids[2:])


def test_every_write_names_the_pinned_container_and_no_card_is_changed_or_deleted(
    scene: Scene,
) -> None:
    cards_before = list(scene.mine.cards), list(scene.mine.ids)

    scene.run(typed="y\n")
    scene.run(typed="y\n")
    scene.run("--cleanup", typed="y\n")

    assert (list(scene.mine.cards), list(scene.mine.ids)) == cards_before
    assert len(scene.cloud.cards) == 1 and scene.cloud.named == []
    calls = scene.framework.calls
    assert not [call for call in calls if call.split(":")[0] not in (*ALLOWED_CALLS, *WRITES)]
    writes = scene.framework.write_calls()
    assert writes and all(call.endswith(f":{MINE}") for call in writes)


def test_a_test_config_reads_the_pinned_container_alone(scene: Scene) -> None:
    scene.run(typed="n\n")

    assert scene.framework.read_calls() == [f"stored_cards:{MINE}"]
    assert f"groups:{CLOUD}" not in scene.framework.calls


@pytest.mark.parametrize("typed", ["", "\n", "n\n", "N\n", "yes\n", "no\ny\n", "q\n", " \n"])
def test_nothing_is_removed_or_created_without_a_y_on_a_terminal(scene: Scene, typed: str) -> None:
    scene.mine.named.append(FakeGroup("old", "Glovebox: duplicates 4", []))

    result = scene.run(typed=typed)

    assert result.status == 1 and result.out.endswith(f"{NOTHING_CONFIRMED}\n")
    assert scene.framework.write_calls() == []
    assert scene.names() == ["Glovebox: duplicates 4"]


@pytest.mark.parametrize("flags", [[], ["--cleanup"]])
@pytest.mark.parametrize(
    ("input_is_terminal", "output_is_terminal"), [(False, False), (True, False), (False, True)]
)
def test_unless_both_streams_are_a_terminal_a_y_writes_and_removes_nothing(
    scene: Scene, flags: list[str], input_is_terminal: bool, output_is_terminal: bool
) -> None:
    scene.mine.named.append(FakeGroup("old", "Glovebox: duplicates 4", []))

    result = scene.cli(
        ["contacts", "duplicates", "--config", str(scene.config), *flags],
        stdin=(Terminal if input_is_terminal else io.StringIO)("y\ny\ny\n"),
        out=Terminal() if output_is_terminal else io.StringIO(),
        framework=factory_of(scene.framework),
    )

    assert result.status == 0
    assert scene.framework.write_calls() == [] and scene.names() == ["Glovebox: duplicates 4"]


def test_off_a_terminal_the_plan_is_three_counts_and_no_name(scene: Scene) -> None:
    result = scene.run(terminal=False)

    assert result.out == "sets: 2\ncards in sets: 4\nearlier groups: 0\n"
    assert result.err == ""


def test_the_cleanup_off_a_terminal_is_one_count(scene: Scene) -> None:
    scene.mine.named.append(FakeGroup("old", "Glovebox: duplicates 4", []))

    result = scene.run("--cleanup", terminal=False)

    assert result.out == "earlier groups: 1\n" and scene.framework.read_calls() == []


def test_a_rerun_with_no_merge_removes_the_earlier_groups_and_makes_the_same_ones(
    scene: Scene,
) -> None:
    scene.run(typed="y\n")
    first = scene.groups()

    result = scene.run(typed="y\n")

    assert f"remove 2 earlier groups and create 2 in {TEST_CONTAINER}? [y/N/p]" in result.out
    assert result.out.endswith("removed 2 groups, created 2 groups\n")
    assert scene.groups() == first
    assert len(scene.mine.named) == 2


def test_a_rerun_after_a_merge_leaves_one_group_and_the_cards_changed_only_by_the_merge(
    scene: Scene,
) -> None:
    scene.run(typed="y\n")
    before = len(scene.mine.cards)
    scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], MERGED)

    result = scene.run(typed="y\n")

    assert f"remove 2 earlier groups and create 1 in {TEST_CONTAINER}? [y/N/p]" in result.out
    assert len(scene.mine.cards) == before - 1
    # The pair that is left is the first set now: the number is the set's place in this plan.
    assert scene.names() == ["Glovebox: duplicates 1"]
    [group] = scene.mine.named
    assert sorted(group.members) == sorted(scene.mine.ids[:2])


def test_a_rerun_after_every_pair_is_merged_only_removes(scene: Scene) -> None:
    scene.run(typed="y\n")
    scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], MERGED)
    scene.mine.merge(
        scene.mine.ids[0], scene.mine.ids[1], person("Ella", "Aaltonen", emails=(ELLA,))
    )

    result = scene.run(typed="y\n")

    assert "remove 2 earlier groups? [y/N]" in result.out and "and create" not in result.out
    assert scene.names() == []
    assert len(scene.mine.cards) == 2


def test_nothing_to_change_asks_nothing(tmp_path: Path) -> None:
    scene = Scene(tmp_path, ROBERT, ELLA_ONE)

    result = scene.run(typed="y\n")

    assert result.status == 0 and result.out.endswith(f"{NOTHING_TO_CHANGE}\n")
    assert scene.framework.write_calls() == []


@pytest.mark.parametrize("number", [1, 2])
def test_a_group_that_could_not_be_made_does_not_stop_the_others_and_a_rerun_makes_it(
    scene: Scene, number: int
) -> None:
    scene.framework.fail_next("add_group", number)

    broken = scene.run(typed="y\n")

    assert broken.status == 1 and broken.err == f"glovebox: {Refusal.GROUP_WRITE.value}\n"
    assert broken.out.endswith("removed 0 groups, created 1 group\n1 group not made\n")
    assert ERROR_TEXT not in broken.err + broken.out and len(scene.names()) == 1
    scene.framework.stop_failing()

    repaired = scene.run(typed="y\n")

    assert repaired.status == 0
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    assert scene.members("Glovebox: duplicates 2") == sorted(scene.mine.ids[2:])
    assert len(scene.mine.cards) == 4


def test_a_deletion_that_fails_once_is_asked_again_after_the_group_is_emptied(
    scene: Scene,
) -> None:
    scene.run(typed="y\n")
    scene.framework.fail_next("remove_group", 1)

    result = scene.run(typed="y\n")

    assert result.status == 0 and result.err == ""
    assert scene.framework.write_calls()[2:5] == [
        f"remove_group:{MINE}",
        f"empty_group:{MINE}",
        f"remove_group:{MINE}",
    ]
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    assert len(scene.mine.cards) == 4


def test_a_group_that_will_not_go_is_kept_and_the_other_set_is_made_under_a_free_number(
    scene: Scene,
) -> None:
    """The refusal of the framework that the operator met (run A6, error 134092), when even
    emptying the group does not help: the other group is removed, the set that is left is made
    under the next free number instead of the name the kept group holds, no card is touched, the
    run says what stays, the number it got and the error number, and does not promise that a rerun
    repairs the kept group."""
    scene.run(typed="y\n")
    scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], MERGED)
    scene.framework.fails = {"empty_group"}
    stuck = scene.members("Glovebox: duplicates 1")

    broken = scene.run(typed="y\n")

    assert broken.status == 1 and broken.err == f"glovebox: {Refusal.GROUP_WRITE.value}\n"
    assert "repair" not in broken.err and "next run" not in broken.err
    assert broken.out.endswith(
        "removed 1 group, created 1 group\n"
        "set 1 made as Glovebox: duplicates 2\n"
        "1 group could not be removed (kept as it is), framework error codes 134092\n"
    )
    # The group of the merged cards stays as it was; the set that is left (the first of this
    # plan) has its own group under the next free number; the cards are the three that were left.
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    assert scene.members("Glovebox: duplicates 1") == stuck
    assert scene.members("Glovebox: duplicates 2") == sorted(scene.mine.ids[:2])
    assert len(scene.mine.cards) == 3
    scene.framework.fails = set()

    repaired = scene.run(typed="y\n")

    assert repaired.status == 0 and scene.names() == ["Glovebox: duplicates 1"]
    assert scene.members("Glovebox: duplicates 1") == sorted(scene.mine.ids[:2])


THIRD_ONE = person("Gina", "Third", numbers=("+49 155 50301",))
THIRD_TWO = person("Gerda", "Third", numbers=("+4915550301",))


def stuck_scene(tmp_path: Path, pairs: int = 3, merged: int = 1) -> Scene:
    """A test container of `pairs` fictional pairs, each in a group, with the first `merged` pairs
    merged by hand and their groups refused for good (the emptying step fails)."""
    cards = [ROBERT, BOBBY, ELLA_ONE, ELLA_TWO, THIRD_ONE, THIRD_TWO][: pairs * 2]
    scene = Scene(tmp_path, *cards)
    scene.run(typed="y\n")
    for pair in range(merged):
        scene.mine.merge(
            scene.mine.ids[0],
            scene.mine.ids[1],
            person("Merged", f"Pair{pair}", numbers=(f"+49 155 5040{pair}",)),
        )
    scene.framework.fails = {"empty_group"}
    return scene


def test_a_set_keeps_its_own_number_where_it_is_free_and_only_the_collision_moves(
    tmp_path: Path,
) -> None:
    scene = stuck_scene(tmp_path)  # groups 1, 2, 3; the first pair merged: 1 is stuck
    stuck = scene.members("Glovebox: duplicates 1")
    # The plan is now: set 1 (the second pair), set 2 (the third pair).
    second, third = scene.mine.ids[0:2], scene.mine.ids[2:4]

    result = scene.run(typed="y\n")

    assert result.status == 1
    assert result.out.endswith(
        "removed 2 groups, created 2 groups\n"
        "set 1 made as Glovebox: duplicates 3\n"
        "1 group could not be removed (kept as it is), framework error codes 134092\n"
    )
    # Set 2 keeps its number, set 1 takes the next one that no kept or new group holds.
    assert scene.names() == [f"Glovebox: duplicates {n}" for n in (1, 2, 3)]
    assert scene.members("Glovebox: duplicates 1") == stuck
    assert scene.members("Glovebox: duplicates 2") == sorted(third)
    assert scene.members("Glovebox: duplicates 3") == sorted(second)


def test_the_numbers_skip_every_kept_group_and_every_group_made_in_the_run(
    tmp_path: Path,
) -> None:
    scene = stuck_scene(tmp_path, merged=2)  # groups 1 and 2 stuck, one set left: planned 1
    left = scene.mine.ids[:2]

    result = scene.run(typed="y\n")

    assert result.out.endswith(
        "removed 1 group, created 1 group\n"
        "set 1 made as Glovebox: duplicates 3\n"
        "2 groups could not be removed (kept as it is), framework error codes 134092\n"
    )
    assert scene.names() == [f"Glovebox: duplicates {n}" for n in (1, 2, 3)]
    assert scene.members("Glovebox: duplicates 3") == sorted(left)


def test_a_stuck_group_that_stays_stuck_is_met_again_by_every_rerun_and_nothing_piles_up(
    tmp_path: Path,
) -> None:
    scene = stuck_scene(tmp_path)
    scene.run(typed="y\n")
    after_first = scene.groups()

    second = scene.run(typed="y\n")
    third = scene.run(typed="y\n")

    # The kept group is asked for again each time and still refused; the others are removed and
    # made again under the same numbers, so that the container does not grow.
    assert f"remove 3 earlier groups and create 2 in {TEST_CONTAINER}? [y/N/p]" in third.out
    assert second.status == third.status == 1
    assert second.out.splitlines()[-3:] == third.out.splitlines()[-3:]
    assert scene.groups() == after_first
    assert len(scene.mine.cards) == 5


def test_a_save_that_fails_for_one_set_is_counted_and_the_next_set_is_still_made(
    tmp_path: Path,
) -> None:
    scene = stuck_scene(tmp_path)
    scene.framework.fail_next("add_group", 1)

    result = scene.run(typed="y\n")

    # Two sets, the first of them (planned number 1, held by the kept group) failed to save: it
    # is the one that is not made, and the other is made under its own number.
    assert result.status == 1
    assert result.out.endswith(
        "removed 2 groups, created 1 group\n"
        "1 group could not be removed (kept as it is), 1 group not made, "
        "framework error codes 134092\n"
    )
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    assert len(scene.mine.cards) == 5


def test_the_confirmed_cleanup_removes_what_it_can_says_what_stays_and_makes_no_group(
    tmp_path: Path,
) -> None:
    scene = stuck_scene(tmp_path)
    stuck = scene.members("Glovebox: duplicates 1")
    cards = list(scene.mine.ids)

    result = scene.run("--cleanup", typed="y\n")

    assert result.status == 1 and result.err == f"glovebox: {Refusal.GROUP_WRITE.value}\n"
    assert "remove 3 groups? [y/N]" in result.out
    assert result.out.endswith(
        "removed 2 groups, created 0 groups\n"
        "1 group could not be removed (kept as it is), framework error codes 134092\n"
    )
    assert scene.names() == ["Glovebox: duplicates 1"] and scene.members(scene.names()[0]) == stuck
    assert list(scene.mine.ids) == cards and len(scene.mine.cards) == 5
    assert "add_group" not in " ".join(scene.framework.write_calls()[3:])


def test_a_run_that_is_declined_changes_nothing_while_a_group_is_stuck(tmp_path: Path) -> None:
    scene = stuck_scene(tmp_path)
    before = scene.groups()
    writes = len(scene.framework.write_calls())

    for typed, flags in (("n\n", ()), ("\n", ()), ("n\n", ("--cleanup",)), ("p\nn\nn\nn\n", ())):
        result = scene.run(*flags, typed=typed)

        assert result.status == 1 and result.out.endswith(f"{NOTHING_CONFIRMED}\n")
        assert scene.groups() == before
    assert len(scene.framework.write_calls()) == writes


def test_piped_output_with_a_stuck_group_is_counts_and_writes_and_removes_nothing(
    tmp_path: Path,
) -> None:
    scene = stuck_scene(tmp_path)
    before = scene.groups()
    writes = len(scene.framework.write_calls())

    plan = scene.run(terminal=False, typed="y\ny\n")
    cleanup = scene.run("--cleanup", terminal=False, typed="y\n")

    assert plan.status == cleanup.status == 0
    assert plan.out == "sets: 2\ncards in sets: 4\nearlier groups: 3\n"
    assert cleanup.out == "earlier groups: 3\n"
    assert scene.groups() == before
    assert len(scene.framework.write_calls()) == writes


def test_a_group_made_under_another_number_is_still_a_reserved_name_of_the_pinned_container(
    tmp_path: Path,
) -> None:
    scene = stuck_scene(tmp_path)
    scene.run(typed="y\n")

    assert all(RESERVED_GROUP.fullmatch(name) for name in scene.names())
    assert scene.names(scene.cloud) == [] and len(scene.cloud.cards) == 1
    assert all(call.endswith(f":{MINE}") for call in scene.framework.write_calls())


def test_a_group_emptied_whose_deletion_then_fails_stays_empty_and_is_said_to_stay(
    scene: Scene,
) -> None:
    scene.run(typed="y\n")
    scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], MERGED)
    # The deletion of the merged group is refused (the fake's own refusal), the group is emptied,
    # and the deletion that is asked again fails too.
    scene.framework.fail_next("remove_group", 2)

    broken = scene.run(typed="y\n")

    assert broken.status == 1
    assert "1 group could not be removed (kept as it is)" in broken.out
    assert "not made" not in broken.out and "set 1 made as Glovebox: duplicates 2" in broken.out
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    assert scene.members("Glovebox: duplicates 1") == []
    assert len(scene.mine.cards) == 3


def test_a_confirmed_run_that_fails_prints_counts_and_numbers_and_no_name_off_the_terminal(
    tmp_path: Path,
) -> None:
    cards = [
        Card(given_name=text, family_name=text, nickname=text, numbers=(BOB,))
        for text in list(CORPUS.values())[:2]
    ]
    scene = Scene(tmp_path, *cards)
    scene.framework.fail_next("add_group", 1)

    broken = scene.run(typed="y\n")

    assert broken.status == 1
    fragments = corpus_fragments()
    assert not [f for f in fragments if f in broken.err.lower()]
    last = broken.out.splitlines()[-2:]
    assert last[0].endswith("removed 0 groups, created 0 groups") and last[1] == "1 group not made"


def test_the_lock_is_beside_the_gate_database_where_the_config_names_one(scene: Scene) -> None:
    result = scene.run(typed="y\n")

    assert result.status == 0
    assert list(scene.world.db.parent.glob("glovebox-contacts-*.lock"))
    assert not list(scene.locks.glob("glovebox-contacts-*.lock"))


@pytest.mark.parametrize("temporary", ["", "relative/dir"])
def test_a_config_without_a_gate_database_takes_the_systems_own_temporary_directory(
    scene: Scene, temporary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.run(typed="y\n")
    scene.write_config(container=MINE, test=True, no_gate=True)
    monkeypatch.setattr(tempfile, "tempdir", str(scene.locks))  # what `gettempdir()` then names

    result = scene.world.cli(
        ["contacts", "duplicates", "--config", str(scene.config), "--cleanup"],
        stdin=Terminal("y\n"),
        out=Terminal(),
        framework=factory_of(scene.framework),
        environment={"TMPDIR": temporary},
    )

    assert result.status == 0 and scene.names() == []
    assert list(scene.locks.glob("glovebox-contacts-*.lock"))
    assert not list(Path(temporary or ".").glob("glovebox-contacts-*.lock"))


def test_a_rerun_after_a_manual_merge_leaves_one_group_and_every_card_and_unrelated_group(
    scene: Scene,
) -> None:
    """Run A6 of the operator: two groups, one pair merged in Contacts, the rerun."""
    scene.run(typed="y\n")
    scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], MERGED)
    scene.mine.named += [
        FakeGroup("family", "Family", list(scene.mine.ids)),
        FakeGroup("glovebox", "Glovebox", [scene.mine.ids[0]]),
    ]
    cards = list(scene.mine.ids)

    result = scene.run(typed="y\n")

    assert result.status == 0 and result.err == ""
    assert result.out.endswith("removed 2 groups, created 1 group\n")
    assert scene.names() == ["Family", "Glovebox", "Glovebox: duplicates 1"]
    assert scene.members("Glovebox: duplicates 1") == sorted(scene.mine.ids[:2])
    assert scene.members("Family") == sorted(cards) and scene.members("Glovebox") == [cards[0]]
    assert list(scene.mine.ids) == cards and len(scene.mine.cards) == 3
    # Only the group the framework refused was emptied first.
    assert [call.split(":")[0] for call in scene.framework.write_calls()[2:]] == [
        "remove_group",
        "empty_group",
        "remove_group",
        "remove_group",
        "add_group",
    ]


def test_the_cleanup_after_a_manual_merge_removes_both_groups_and_nothing_else(
    scene: Scene,
) -> None:
    """Run A7 of the operator: the cleanup after the merge leaves none, and the cards stay."""
    scene.run(typed="y\n")
    scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], MERGED)
    scene.mine.named.append(FakeGroup("family", "Family", list(scene.mine.ids)))
    cards = list(scene.mine.ids)

    result = scene.run("--cleanup", typed="y\n")

    assert result.status == 0 and result.out.endswith("removed 2 groups, created 0 groups\n")
    assert scene.names() == ["Family"] and scene.members("Family") == sorted(cards)
    assert list(scene.mine.ids) == cards and len(scene.mine.cards) == 3
    assert "add_group" not in " ".join(scene.framework.write_calls()[2:])


def test_an_interrupt_at_the_question_writes_nothing_and_the_next_run_shows_the_same_plan(
    scene: Scene,
) -> None:
    before = scene.run(typed="n\n").out

    with pytest.raises(KeyboardInterrupt):
        scene.cli(
            ["contacts", "duplicates", "--config", str(scene.config)],
            stdin=Interrupted(),
            out=Terminal(),
            framework=factory_of(scene.framework),
        )

    assert scene.framework.write_calls() == []
    assert scene.run(typed="n\n").out == before


def test_the_groups_that_p_asks_for_are_chosen_set_by_set(scene: Scene) -> None:
    scene.run(typed="y\n")

    result = scene.run(typed="p\ny\nn\ny\n")

    assert "remove 2 earlier groups? [y/N]" in result.out
    assert "set 1 (Robert Sample, Bobby Sample): make its group? [y/N]" in result.out
    assert result.out.endswith("removed 2 groups, created 1 group\n")
    assert scene.names() == ["Glovebox: duplicates 2"]


def test_p_that_keeps_the_earlier_groups_does_not_make_a_second_group_of_a_name(
    scene: Scene,
) -> None:
    scene.run(typed="y\n")
    scene.mine.named[0].members.clear()  # the operator took the cards out of the first group

    result = scene.run(typed="p\nn\n")

    assert "make its group" not in result.out
    assert result.status == 1 and result.out.endswith(f"{NOTHING_CONFIRMED}\n")
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]


def test_the_cleanup_removes_every_group_of_the_reserved_names_and_makes_none(
    scene: Scene,
) -> None:
    scene.run(typed="y\n")
    cards = len(scene.mine.cards)

    result = scene.run("--cleanup", typed="y\n")

    assert "remove 2 groups? [y/N]" in result.out and "remove 2 earlier" not in result.out
    assert result.out.endswith("removed 2 groups, created 0 groups\n")
    assert scene.names() == [] and len(scene.mine.cards) == cards
    writes = scene.framework.write_calls()
    # Two groups were made by the first run and two removed by the cleanup: it made none.
    assert [call.split(":")[0] for call in writes] == ["add_group"] * 2 + ["remove_group"] * 2
    # The first run read the cards twice (the plan, then the check before the write): the cleanup
    # read none.
    assert scene.framework.read_calls() == [f"stored_cards:{MINE}"] * 2


def test_the_cleanup_with_nothing_to_remove_says_so_and_reads_no_card(scene: Scene) -> None:
    result = scene.run("--cleanup", typed="y\n")

    assert result.status == 0 and result.out.endswith(f"{NOTHING_TO_CHANGE}\n")
    assert scene.framework.read_calls() == []


def test_the_cleanup_opens_no_gate_database(scene: Scene, tmp_path: Path) -> None:
    missing = tmp_path / "never-made.db"
    scene.write_config(container=MINE, test=True, gate_db=missing)

    scene.run("--cleanup", typed="n\n")

    assert not missing.exists()


def test_only_groups_of_the_reserved_names_are_the_sidecars_to_remove(scene: Scene) -> None:
    other = FakeGroup("other-container", "Glovebox: duplicates 1", [])
    scene.cloud.named.append(other)
    scene.mine.named += [
        FakeGroup("own", "Glovebox", []),
        FakeGroup("family", "Family", []),
        FakeGroup("lookalike", "Glovebox: duplicates", []),
        FakeGroup("spaced", "Glovebox: duplicates 1 ", []),
        FakeGroup("made-by-hand", "Glovebox: duplicates 9", []),
    ]

    result = scene.run("--cleanup", typed="y\n")

    assert "remove 1 group? [y/N]" in result.out
    assert scene.names() == [
        "Family",
        "Glovebox",
        "Glovebox: duplicates",
        "Glovebox: duplicates 1 ",
    ]
    assert scene.names(scene.cloud) == ["Glovebox: duplicates 1"]


def test_a_group_the_operator_made_under_a_reserved_name_is_the_sidecars(scene: Scene) -> None:
    scene.mine.named.append(FakeGroup("made-by-hand", "Glovebox: duplicates 9", []))

    scene.run(typed="y\n")

    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]


def test_a_plan_that_changed_while_it_was_open_writes_nothing(scene: Scene) -> None:
    class Moving(FakeFramework):
        def stored_cards(self, container: str) -> list[StoredCard]:
            found = list(super().stored_cards(container))
            if self.calls.count(f"stored_cards:{container}") == 2:
                scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], MERGED)
                return list(super().stored_cards(container))
            return found

    moving = Moving(scene.mine, scene.cloud)
    scene.mine.named.append(FakeGroup("old", "Glovebox: duplicates 4", []))

    result = scene.run(typed="y\n", framework=moving)

    assert result.status == 1 and result.err == f"glovebox: {STALE}\n"
    assert moving.write_calls() == [] and scene.names() == ["Glovebox: duplicates 4"]


class Overlap:
    """A second run that starts while the first is in the middle of a call, as a second terminal
    would: `other` runs once, right after the `nth` call of `call` of the first run."""

    def __init__(self, scene: Scene, call: str, nth: int, *other_args: str) -> None:
        self.second: Result | None = None
        self.writes_of_the_second: list[str] = []
        overlap = self

        class Interleaved(FakeFramework):
            def _after(self, name: str) -> None:
                made = sum(1 for each in self.calls if each.startswith(f"{name}:"))
                if name == call and made == nth and overlap.second is None:
                    before = len(self.write_calls())
                    overlap.second = scene.run(*other_args, typed="y\n", framework=self)
                    overlap.writes_of_the_second = self.write_calls()[before:]

            def stored_cards(self, container: str) -> list[StoredCard]:
                found = list(super().stored_cards(container))
                self._after("stored_cards")
                return found

            def groups(self, container: str) -> list[GroupRecord]:
                found = list(super().groups(container))
                self._after("groups")
                return found

            def add_group(self, container: str, name: str, members: Sequence[str]) -> None:
                super().add_group(container, name, members)
                self._after("add_group")

            def remove_group(self, container: str, group: str) -> None:
                super().remove_group(container, group)
                self._after("remove_group")

        self.framework = Interleaved(scene.mine, scene.cloud)


def test_a_second_confirmation_that_arrives_while_the_first_writes_is_refused_and_writes_nothing(
    scene: Scene,
) -> None:
    overlap = Overlap(scene, "add_group", 1)

    first = scene.run(typed="y\n", framework=overlap.framework)

    second = overlap.second
    assert second is not None and second.status == 1
    assert second.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert overlap.writes_of_the_second == []
    assert first.status == 0 and first.out.endswith("removed 0 groups, created 2 groups\n")
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]


def test_a_second_confirmation_that_arrives_during_the_first_ones_check_is_refused(
    scene: Scene,
) -> None:
    """Both runs have confirmed. The first has the lock when it checks its plan again, so the
    second cannot also pass its check before either writes."""
    overlap = Overlap(scene, "stored_cards", 2)

    first = scene.run(typed="y\n", framework=overlap.framework)

    second = overlap.second
    assert second is not None and second.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert overlap.writes_of_the_second == []
    assert first.status == 0
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]


def test_a_run_that_confirms_after_another_has_written_finds_its_plan_stale(
    scene: Scene,
) -> None:
    """The second run starts and finishes while the first waits at its question: the first one's
    check, under the lock, sees groups that its plan did not, and writes nothing."""
    overlap = Overlap(scene, "groups", 1)  # the end of the first run's first read

    first = scene.run(typed="y\n", framework=overlap.framework)

    second = overlap.second
    assert second is not None and second.status == 0
    assert first.status == 1 and first.err == f"glovebox: {STALE}\n"
    assert scene.names() == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    assert len(overlap.framework.write_calls()) == 2  # the second run's, and none of the first's
    # The lock is free again: the next run works.
    assert scene.run(typed="y\n").status == 0


def test_two_cleanups_that_overlap_do_not_both_write(scene: Scene) -> None:
    scene.run(typed="y\n")
    overlap = Overlap(scene, "remove_group", 1, "--cleanup")

    first = scene.run("--cleanup", typed="y\n", framework=overlap.framework)

    second = overlap.second
    assert second is not None and second.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert overlap.writes_of_the_second == []
    assert first.status == 0 and scene.names() == []


def test_a_lock_beside_the_gate_database_that_cannot_be_made_writes_nothing(scene: Scene) -> None:
    scene.run(typed="y\n")
    groups = scene.names()
    for old in scene.world.db.parent.glob("glovebox-contacts-*.lock"):
        old.unlink()
        old.mkdir()  # a directory where the lock file must be: it cannot be opened

    result = scene.run("--cleanup", typed="y\n")

    assert (result.status, result.err) == (1, f"glovebox: {Refusal.GROUPS_LOCK.value}\n")
    assert scene.names() == groups


def test_a_lock_that_cannot_be_made_writes_nothing(scene: Scene) -> None:
    scene.run(typed="y\n")
    scene.write_config(container=MINE, test=True, no_gate=True)
    scene.locks = scene.locks / "not-a-directory"  # the temporary directory a config with no gate
    groups = scene.names()  # database falls back to

    result = scene.run("--cleanup", typed="y\n")

    assert (result.status, result.err) == (1, f"glovebox: {Refusal.GROUPS_LOCK.value}\n")
    assert scene.names() == groups


def test_a_card_of_another_container_joins_a_set_and_is_never_grouped(tmp_path: Path) -> None:
    scene = Scene(tmp_path, test=False)
    scene.mine.replace(ROBERT, ELLA_ONE, ELLA_TWO)
    scene.cloud.replace(BOBBY, person("Ella", "Third", emails=(ELLA,)))
    scene.write_config(container=MINE, test=False)

    result = scene.run(typed="y\n")

    assert "create 1 in the local container? [y/N/p]" in result.out
    assert (
        "set 1: 2 cards, not grouped: fewer than two of its cards are in this container"
        in result.out
    )
    assert "  Bobby Sample (another account)" in result.out
    assert "set 2: 3 cards, can be grouped" in result.out
    assert scene.names() == ["Glovebox: duplicates 2"]
    assert scene.members("Glovebox: duplicates 2") == sorted(scene.mine.ids[1:])
    assert scene.cloud.named == []
    assert {f"stored_cards:{MINE}", f"stored_cards:{CLOUD}"} <= set(scene.framework.calls)


def test_a_messenger_identity_the_gate_ties_to_two_cards_is_a_set(scene: Scene) -> None:
    scene.mine.replace(ROBERT, person("Roberto", "Sample", numbers=(DAVE_PHONE,)))
    scene.world.label(BOB_LID, "Bob Sample")
    scene.world.tie(BOB_LID, BOB, "Bob Sample")
    scene.world.tie(BOB_LID, DAVE_PHONE, "Bob Sample")

    result = scene.run(typed="n\n")

    assert "same messenger identity: Robert Sample, Roberto Sample" in result.out


def test_a_set_of_too_many_cards_is_listed_with_no_group_and_leaves_a_gap(tmp_path: Path) -> None:
    shared = [person(f"Member{n}", numbers=(LANDLINE,)) for n in range(6)]
    scene = Scene(tmp_path, *shared, ROBERT, BOBBY)

    result = scene.run(typed="y\n")

    assert "set 1: 6 cards, shared identity: too many cards, no group" in result.out
    assert f"create 1 in {TEST_CONTAINER}? [y/N/p]" in result.out
    assert scene.names() == ["Glovebox: duplicates 2"]


def test_the_gate_database_is_never_written(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Sample")
    before = scene.world.db.read_bytes()

    scene.run(typed="y\n")
    scene.run("--cleanup", typed="y\n")

    assert scene.world.db.read_bytes() == before
    assert scene.world.access.last_reconciliation() is None


def test_a_gate_database_of_an_older_schema_is_neither_migrated_nor_made(
    scene: Scene, tmp_path: Path
) -> None:
    old = tmp_path / "old.db"
    old_database(old, {BOB: "Bob Sample"})
    before = old.read_bytes()
    scene.write_config(container=MINE, test=True, gate_db=old)

    result = scene.run(typed="y\n")

    assert (result.status, result.err) == (1, f"glovebox: {GATE_UNREADABLE}\n")
    assert old.read_bytes() == before and scene.framework.write_calls() == []


def test_a_gate_database_that_is_not_there_is_not_made_and_has_no_ties(
    scene: Scene, tmp_path: Path
) -> None:
    missing = tmp_path / "scratch-to-be.db"
    scene.write_config(container=MINE, test=True, gate_db=missing)

    result = scene.run(typed="n\n")

    assert "sets: 2" in result.out and not missing.exists()


def test_a_config_without_a_gate_database_never_falls_to_the_one_in_the_environment(
    scene: Scene,
) -> None:
    scene.write_config(container=MINE, test=True, no_gate=True)
    scene.mine.named.append(FakeGroup("old", "Glovebox: duplicates 4", []))
    before = scene.world.db.read_bytes()

    refused = scene.run(typed="y\n")
    cleanup = scene.run("--cleanup", typed="y\n")

    assert refused.err == f"glovebox: {NO_GATE}\n"
    assert scene.framework.read_calls() == [] and cleanup.status == 0
    assert scene.names() == [] and scene.world.db.read_bytes() == before


def test_no_string_of_the_hostile_corpus_leaves_a_pipe_or_the_error_stream(tmp_path: Path) -> None:
    cards = [
        Card(
            given_name=text,
            family_name=text,
            organization=text,
            nickname=text,
            emails=(text,),
            numbers=(BOB, text),
        )
        for text in CORPUS.values()
    ]
    scene = Scene(tmp_path, *cards)

    piped = scene.run(terminal=False, typed="y\n")
    typed = scene.run(typed="n\n")

    assert piped.out == f"sets: 1\ncards in sets: {len(cards)}\nearlier groups: 0\n"
    fragments = corpus_fragments()
    assert not [f for f in fragments if f in (piped.out + piped.err).lower()]
    assert all(char.isprintable() or char == "\n" for char in typed.out)


@pytest.mark.parametrize("reason", [Refusal.NO_PIN, Refusal.CONTAINER_MISSING])
def test_no_pin_or_a_pin_that_matches_no_container_is_one_fixed_line_and_nothing_is_read(
    scene: Scene, reason: Refusal
) -> None:
    scene.write_config(container="" if reason is Refusal.NO_PIN else "SENTINEL-NO-SUCH", test=True)

    result = scene.run(typed="y\n")

    assert (result.status, result.err) == (1, f"glovebox: {reason.value}\n")
    assert scene.framework.read_calls() == [] and scene.framework.write_calls() == []


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("denied", Refusal.PERMISSION_DENIED),
        ("restricted", Refusal.PERMISSION_RESTRICTED),
        ("limited", Refusal.PERMISSION_LIMITED),
        ("not_determined", Refusal.PERMISSION_UNANSWERED),
    ],
)
def test_anything_but_full_access_is_one_fixed_line_and_nothing_is_read_or_written(
    scene: Scene, status: str, reason: Refusal
) -> None:
    scene.framework.status = status

    result = scene.run(typed="y\n")

    assert (result.status, result.err) == (1, f"glovebox: {reason.value}\n")
    assert scene.framework.read_calls() == [] and scene.framework.write_calls() == []


def test_a_test_container_that_is_the_default_is_refused_before_a_card_is_read(
    scene: Scene,
) -> None:
    scene.write_config(container=CLOUD, test=True)

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.TEST_CONTAINER_DEFAULT.value}\n"
    assert scene.framework.read_calls() == [] and scene.framework.write_calls() == []


def test_a_test_config_over_the_gate_of_a_live_account_is_refused_before_it_is_opened(
    scene: Scene,
) -> None:
    scene.world.access.add_account("chat", "imessage", "http://127.0.0.1:9/")

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.TEST_GATE_LIVE.value}\n"
    assert scene.framework.calls == []


def test_a_read_that_stops_with_an_error_proposes_and_writes_nothing(scene: Scene) -> None:
    scene.framework.fails = {"stored_cards"}

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.ENUMERATION.value}\n"
    assert ERROR_TEXT not in result.out + result.err and scene.framework.write_calls() == []


def test_without_the_contacts_extra_the_command_says_so_in_one_line(scene: Scene) -> None:
    result = scene.cli(
        ["contacts", "duplicates", "--config", str(scene.config)],
        framework=factory_of(None),
    )

    assert (result.status, result.err) == (1, f"glovebox: {Refusal.NO_READER.value}\n")


def test_the_config_is_required(scene: Scene) -> None:
    with pytest.raises(SystemExit):
        scene.cli(["contacts", "duplicates"], framework=factory_of(scene.framework))


def test_the_default_container_of_a_production_pin_is_written_to_by_name_only(
    tmp_path: Path,
) -> None:
    scene = Scene(tmp_path, test=False)
    scene.write_config(container=CLOUD, test=False)
    scene.cloud.replace(ROBERT, BOBBY)

    result = scene.run(typed="y\n")

    assert "create 1 in the default CardDAV container? [y/N/p]" in result.out
    assert scene.names(scene.cloud) == ["Glovebox: duplicates 1"] and scene.names() == []
    writes = scene.framework.write_calls()
    assert writes == [f"add_group:{CLOUD}"]


def test_the_guide_says_what_the_command_writes() -> None:
    guide = (DOCS / "contact-labels.md").read_text()

    section = guide.split("### Duplicates", 1)[1].split("\n## ", 1)[0]

    assert "contacts duplicates" in section and "Glovebox: duplicates N" in section
    assert "--cleanup" in section and "reserved" in section and "never merges" in section


def test_the_documents_state_the_number_rule_and_the_note_comparison() -> None:
    guide = (DOCS / "contact-labels.md").read_text().split("### Duplicates", 1)[1]
    spec = (DOCS / "prd" / "contacts-source-of-truth.md").read_text()
    runs = (DOCS / "environments.md").read_text().split("## Grouping duplicates", 1)[1]

    assert "next free number" in guide.split("\n## ", 1)[0]
    rule = spec.split("The plan-number rule (GLB-3.12)", 1)[1].split("\n- **", 1)[0]
    assert "next free number" in rule and "no two groups carry one name" in rule
    comparison = spec.split("### A group that Contacts will not delete", 1)[1].split("\n## ", 1)[0]
    assert "The error code alone is not proof" in comparison and "134092" in comparison
    assert "Safe recovery" in comparison and "Never a note's content" in comparison
    notes = runs.split("**The note comparison (GLB-3.12).**", 1)[1].split("\n**B. ", 1)[0]
    assert "no note, name, number or identifier goes in a report" in notes
    assert "`--cleanup` answered `y`" in notes or "`--cleanup`, answered `y`" in notes


def test_every_operator_run_that_can_write_starts_with_a_mode_0600_backup_of_the_gate() -> None:
    runs = (DOCS / "environments.md").read_text().split("## Grouping duplicates", 1)[1]
    runs = runs.split("\n## ", 1)[0]

    assert "answered `n` to every write question" in runs
    for part in ("**A. ", "**B. "):
        first_step = runs.split(part, 1)[1].split("1. ", 1)[1].split("\n2. ", 1)[0]
        assert 'sqlite3 "$GLOVEBOX_DB" ".backup' in first_step or "step 1 of A" in first_step
        assert "600" in first_step
