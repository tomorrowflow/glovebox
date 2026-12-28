"""`glovebox contacts handover` through the command line over a fake framework and a fake updater
(GLB-4.03): that only adopted cards of the pinned container are marked and nothing of a card changes
but that one date, that a marked card is not marked twice, that a card of another container is
counted, a save that fails, does part or answers yes and does nothing at each point and the run
after it, that the read-back decides, that nothing is written off a terminal, that names are never
in a pipe, the duplicates groups (none removed, none offered twice), a second run after a whole
first one and after an interrupted one, and the refusals before anything is touched. Every name,
address and number is fictional.
"""

import io
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts.book import Refusal
from glovebox.contacts.card import Card
from glovebox.contacts.duplicates_command import NOTHING_CONFIRMED, NOTHING_TO_CHANGE, STALE
from glovebox.contacts.framework_api import NotInstalled
from glovebox.contacts.lock import container_lock
from tests.fake_framework import ERROR_TEXT, FakeContainer, FakeFramework, FakeGroup, factory_of
from tests.fake_updater import (
    INTERRUPTED,
    INTERRUPTED_BEFORE,
    LOST,
    PARTIAL,
    RAISES,
    REFUSED,
    SILENT,
    STRAY,
    FakeUpdater,
)
from tests.hostile import CORPUS, corpus_fragments
from tests.reconcile_world import Interrupted, Result, Terminal, World, make_world, person

DOCS = Path(__file__).resolve().parent.parent / "docs"
MINE = "SENTINEL-CONTAINER-mine"
CLOUD = "SENTINEL-CONTAINER-cloud"
NO_GATE = "the config file needs `gate_db`, the path of the gate's database"
BOB, BOB_MAIL = "+4915550101", "bob@example.test"
ELLA, ELLA_MAIL = "+4915550102", "ella@example.test"
CARA, CARA_MAIL = "+4915550103", "cara@example.test"
DAVE, DAVE_MAIL = "+4915550104", "dave@example.test"
FRED, GINA = "+4915550105", "+4915550106"

BOB_CARD = person("Bob", "Sample", numbers=(BOB,))
ELLA_CARD = person("Ella", "Aaltonen", numbers=(ELLA,), emails=(ELLA_MAIL,))
CARA_CARD = person("Cara", "Placeholder", numbers=(CARA,))
DAVE_CARD = person("Dave", "Sample", numbers=(DAVE,))
# Nobody the gate has a label for: not adopted, never marked.
FRED_CARD = person("Fred", "Nolabel", numbers=(FRED,))
LABELS = {BOB: "Bob Sample", ELLA: "Ella Aaltonen", CARA: "Cara Placeholder", DAVE: "Dave Sample"}


def holds(card: Card) -> tuple[str, ...]:
    return (*card.numbers, *card.emails)


class Scene:
    """A test container of fictional cards, the gate's labels for them, a command run over it and
    what Contacts holds afterwards."""

    def __init__(
        self, tmp_path: Path, *cards: Card, test: bool = True, labels: bool = True
    ) -> None:
        self.world: World = make_world(tmp_path)
        self.mine = FakeContainer(
            MINE, "local", cards=list(cards) or [BOB_CARD, ELLA_CARD, CARA_CARD, FRED_CARD]
        )
        # The operator's iCloud, which a test config never reads.
        self.cloud = FakeContainer(CLOUD, "carddav", is_default=True, cards=[person("Gina")])
        self.framework = FakeFramework(self.mine, self.cloud)
        self.updater = FakeUpdater([self.mine, self.cloud])
        self.config = tmp_path / "sidecar.json"
        self.locks = tmp_path
        if labels:
            # The gate labels the people of the cards a test gives, and no one else.
            held = {key for card in (*self.mine.cards, *self.cloud.cards) for key in holds(card)}
            for identity, label in LABELS.items():
                if identity in held:
                    self.world.label(identity, label)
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
        *,
        typed: str = "",
        terminal: bool = True,
        framework: FakeFramework | None = None,
        updater: FakeUpdater | None = None,
    ) -> Result:
        stdin = Terminal(typed) if terminal else io.StringIO(typed)
        return self.cli(
            stdin=stdin,
            out=Terminal() if terminal else io.StringIO(),
            framework=framework or self.framework,
            updater=updater or self.updater,
        )

    def cli(
        self,
        *,
        stdin: io.StringIO,
        out: io.StringIO,
        framework: FakeFramework | None = None,
        updater: FakeUpdater | None = None,
    ) -> Result:
        return self.world.cli(
            ["contacts", "handover", "--config", str(self.config)],
            stdin=stdin,
            out=out,
            framework=factory_of(framework or self.framework),
            updater=lambda: updater or self.updater,
        )

    def marked(self, container: FakeContainer | None = None) -> list[str]:
        """The names of the cards that carry the mark, in the container's order."""
        return [
            f"{card.given_name} {card.family_name}".strip()
            for card in (container or self.mine).cards
            if card.marked
        ]

    def cards(self) -> list[Card]:
        return list(self.mine.cards)

    def groups(self) -> dict[str, list[str]]:
        return {g.name: sorted(g.members) for g in self.mine.named}


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    return Scene(tmp_path)


def unmarked(cards: list[Card]) -> list[Card]:
    return [replace(card, marked=False) for card in cards]


# -- the plan, and the marks


def test_the_plan_is_shown_and_a_y_marks_the_adopted_cards_and_nothing_else(scene: Scene) -> None:
    result = scene.run(typed="y\n")

    assert result.status == 0 and result.err == ""
    assert result.out.splitlines()[:8] == [
        "contacts: the test container (local), 4 cards read, region DE",
        "adopted cards: 3 (0 carry the mark, 3 do not)",
        "duplicates groups for marked cards that share a number or address with another card "
        "(0 sets, 0 have a group)",
        " to mark as writable by Glovebox (3)",
        " in another container, not marked (0)",
        "kept as they are: 0 numbers or addresses in the gate only",
        "same label on a marked card and another adopted card, not joined (0)",
        "to mark: Bob Sample",
    ]
    assert "mark 3 cards in the test container (local) as writable by Glovebox? [y/N/p]" in (
        result.out
    )
    assert result.out.endswith("marked 3 of 3 cards\n")
    assert scene.marked() == ["Bob Sample", "Ella Aaltonen", "Cara Placeholder"]


def test_a_card_changes_in_that_one_date_and_in_no_other_field(scene: Scene) -> None:
    before = list(scene.mine.cards)
    ids = list(scene.mine.ids)

    scene.run(typed="y\n")

    assert scene.mine.ids == ids
    assert [replace(card, marked=False) for card in scene.mine.cards] == before
    assert [card.marked for card in scene.mine.cards] == [True, True, True, False]
    # The other container is never read as a pinned one, nor saved.
    assert scene.cloud.cards == [person("Gina")]


def test_every_save_names_the_pinned_container_and_each_card_is_saved_once(scene: Scene) -> None:
    scene.run(typed="y\n")

    assert {container for container, _, _ in scene.updater.saves} == {MINE}
    assert scene.updater.saved_cards() == scene.mine.ids[:3]
    assert {day.isoformat() for _, _, day in scene.updater.saves} == {"2026-12-21"}


def test_the_marks_are_the_only_writes_and_no_group_is_made_or_removed(scene: Scene) -> None:
    scene.mine.named.append(FakeGroup("keep", "Family", []))

    scene.run(typed="y\n")

    assert scene.framework.write_calls() == []
    assert scene.groups() == {"Family": []}


def test_a_test_config_reads_the_pinned_container_alone(scene: Scene) -> None:
    scene.run(typed="y\n")

    assert set(scene.framework.read_calls()) == {f"stored_cards:{MINE}"}


def test_a_card_of_no_label_is_never_marked_however_it_is_named(tmp_path: Path) -> None:
    scene = Scene(tmp_path, BOB_CARD, person("Bob", "Sample", numbers=(FRED,)))

    scene.run(typed="y\n")

    assert scene.marked() == ["Bob Sample"] and not scene.mine.cards[1].marked


def test_an_adopted_card_of_another_container_is_counted_and_never_marked(tmp_path: Path) -> None:
    scene = Scene(tmp_path, BOB_CARD, ELLA_CARD, test=False)
    scene.cloud.replace(CARA_CARD, DAVE_CARD)
    scene.world.label(CARA, LABELS[CARA])
    scene.world.label(DAVE, LABELS[DAVE])
    scene.write_config(container=MINE, test=False)

    result = scene.run(typed="y\n")

    assert "adopted cards: 4 (0 carry the mark, 4 do not)" in result.out
    assert " to mark as writable by Glovebox (2)" in result.out
    assert " in another container, not marked (2)" in result.out
    assert result.out.endswith("marked 2 of 2 cards\n"), result.out
    assert scene.marked() == ["Bob Sample", "Ella Aaltonen"] and scene.marked(scene.cloud) == []
    assert {container for container, _, _ in scene.updater.saves} == {MINE}
    # Every card of every container was read, to count them, and the pin is where it wrote.
    assert f"stored_cards:{CLOUD}" in scene.framework.read_calls()


def test_cards_read_counts_every_container_where_check_counts_the_pinned_one(
    tmp_path: Path,
) -> None:
    """The operator's 2026-12-26 run read 1,610 cards "in the default container" where `contacts
    check` said 1,609: the handover's line names the pinned container but counts the cards of every
    container it read (to count the adopted ones elsewhere), and `check` counts one container at a
    time. One card in another container makes exactly that difference (docs/environments.md)."""
    scene = Scene(tmp_path, BOB_CARD, ELLA_CARD, test=False)  # one more card, in `cloud`

    handover = scene.run(terminal=False)
    check = scene.world.cli(
        ["contacts", "check", "--config", str(scene.config)],
        framework=factory_of(scene.framework),
    )

    assert "contacts: the local container, 3 cards read, region DE\n" in handover.out
    assert "container 1: local, cards 2, groups 0, not default\n" in check.out
    assert "container 2: CardDAV, cards 1, groups 0, default\n" in check.out


def test_a_marked_card_is_counted_and_not_marked_twice(tmp_path: Path) -> None:
    scene = Scene(tmp_path, replace(BOB_CARD, marked=True), ELLA_CARD)

    result = scene.run(typed="y\n")

    assert "adopted cards: 2 (1 carry the mark, 1 do not)" in result.out
    assert scene.updater.saved_cards() == [scene.mine.ids[1]]
    assert scene.marked() == ["Bob Sample", "Ella Aaltonen"]


def test_a_card_that_gets_the_mark_meanwhile_is_skipped_and_never_saved(scene: Scene) -> None:
    def another_run() -> None:
        scene.mine.cards[1] = replace(scene.mine.cards[1], marked=True)

    scene.updater.before_save[1] = another_run

    result = scene.run(typed="y\n")

    assert result.out.endswith("marked 2 of 3 cards, 1 already marked\n")
    assert scene.updater.saved_cards() == [scene.mine.ids[0], scene.mine.ids[2]]


def test_a_second_run_after_a_whole_first_one_offers_nothing_and_saves_nothing(
    scene: Scene,
) -> None:
    scene.run(typed="y\n")
    saves = len(scene.updater.saves)

    result = scene.run(typed="y\n")

    assert result.status == 0 and result.out.endswith(f"{NOTHING_TO_CHANGE}\n")
    assert "to mark as writable by Glovebox (0)" in result.out
    assert len(scene.updater.saves) == saves


# -- a save that fails, at each point, and the run after it

SAVES = 3


@pytest.mark.parametrize("how", [REFUSED, SILENT, RAISES, PARTIAL, STRAY])
@pytest.mark.parametrize("at", range(1, SAVES + 1))
def test_a_save_that_fails_stops_the_run_and_the_cards_before_it_stay_marked(
    scene: Scene, how: str, at: int
) -> None:
    scene.updater.fails[at] = how

    result = scene.run(typed="y\n")

    assert result.status == 1 and result.err == f"glovebox: {Refusal.MARKS_STOPPED.value}\n"
    assert f"marked {at - 1} of {SAVES} cards" in result.out
    assert len(scene.updater.saves) == at
    assert [card.marked for card in scene.mine.cards[:SAVES]] == [
        place < at - 1 or (place == at - 1 and how in (PARTIAL, STRAY)) for place in range(SAVES)
    ]


@pytest.mark.parametrize("how", [REFUSED, SILENT, RAISES])
@pytest.mark.parametrize("at", range(1, SAVES + 1))
def test_the_run_after_a_failed_save_offers_the_card_it_stopped_at_and_those_after_it(
    scene: Scene, how: str, at: int
) -> None:
    scene.updater.fails[at] = how
    scene.run(typed="y\n")
    scene.updater.fails.clear()

    again = scene.run(typed="y\n")

    left = SAVES - at + 1
    assert f" to mark as writable by Glovebox ({left})" in again.out
    assert again.out.endswith(f"marked {left} of {left} card{'s' if left > 1 else ''}\n")
    assert scene.marked() == ["Bob Sample", "Ella Aaltonen", "Cara Placeholder"]
    # The first run saved up to the failure and the second saved each card that was left once.
    assert len(scene.updater.saves) == at + left


@pytest.mark.parametrize("how", [PARTIAL, STRAY])
def test_a_save_that_changed_more_than_the_mark_stops_the_run_and_says_so(
    scene: Scene, how: str
) -> None:
    scene.updater.fails[2] = how

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.MARKS_STOPPED.value}\n"
    assert "marked 1 of 3 cards" in result.out
    # The card the save damaged carries the mark, so the run after it does not offer it again:
    # what the run does not undo it does not claim to have done either.
    again = scene.run(typed="y\n")
    assert " to mark as writable by Glovebox (1)" in again.out


def test_a_save_that_did_its_work_and_answered_no_counts_because_the_read_back_decides(
    scene: Scene,
) -> None:
    scene.updater.fails[2] = LOST

    result = scene.run(typed="y\n")

    assert result.status == 0 and result.out.endswith("marked 3 of 3 cards\n")
    assert scene.marked() == ["Bob Sample", "Ella Aaltonen", "Cara Placeholder"]


def test_a_save_that_answered_yes_and_did_nothing_is_not_counted(scene: Scene) -> None:
    scene.updater.fails[1] = SILENT

    result = scene.run(typed="y\n")

    assert "marked 0 of 3 cards" in result.out and scene.marked() == []
    assert len(scene.updater.saves) == 1


@pytest.mark.parametrize("how", [INTERRUPTED, INTERRUPTED_BEFORE])
def test_an_interrupted_run_leaves_what_it_did_and_the_next_run_offers_what_is_left(
    scene: Scene, how: str
) -> None:
    scene.updater.fails[2] = how

    with pytest.raises(KeyboardInterrupt):
        scene.run(typed="y\n")
    scene.updater.fails.clear()
    again = scene.run(typed="y\n")

    done = 2 if how == INTERRUPTED else 1
    assert f"to mark as writable by Glovebox ({SAVES - done})" in again.out
    assert scene.marked() == ["Bob Sample", "Ella Aaltonen", "Cara Placeholder"]


def test_the_guard_of_a_test_container_is_checked_on_a_fresh_listing_before_each_save(
    scene: Scene,
) -> None:
    class Drifting(FakeUpdater):
        """A listing that names the test container as the system's default once a card is saved."""

        def containers(self) -> Any:
            listed = list(super().containers())
            if self.saves:
                return [replace(each, is_default=each.identifier == MINE) for each in listed]
            return listed

    drifting = Drifting([scene.mine, scene.cloud])

    result = scene.run(typed="y\n", updater=drifting)

    assert result.err == f"glovebox: {Refusal.TEST_CONTAINER_DEFAULT.value}\n"
    assert "marked 1 of 3 cards" in result.out and len(drifting.saves) == 1
    assert drifting.calls == ["containers", "save:1", "containers"]


def test_a_card_that_stops_being_adopted_during_the_run_is_not_marked(scene: Scene) -> None:
    def loses_its_number() -> None:
        scene.mine.cards[1] = replace(scene.mine.cards[1], numbers=("+4915559998",), emails=())

    scene.updater.before_save[1] = loses_its_number

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.MARKS_STOPPED.value}\n"
    assert "marked 1 of 3 cards" in result.out
    assert scene.updater.saved_cards() == [scene.mine.ids[0]]
    assert scene.marked() == ["Bob Sample"]


def test_a_card_whose_identity_a_card_elsewhere_takes_during_the_run_is_not_marked(
    tmp_path: Path,
) -> None:
    scene = Scene(tmp_path, BOB_CARD, ELLA_CARD, CARA_CARD, test=False)
    scene.write_config(container=MINE, test=False)

    def shared_by_a_card_elsewhere() -> None:
        scene.cloud.add(person("Elle", "Twin", numbers=(ELLA,), emails=(ELLA_MAIL,)))

    scene.updater.before_save[1] = shared_by_a_card_elsewhere

    result = scene.run(typed="y\n")

    # An identity that two cards hold adopts neither: Ella's card is not marked, and the run stops.
    assert "marked 1 of 3 cards" in result.out
    assert scene.updater.saved_cards() == [scene.mine.ids[0]]
    assert scene.marked() == ["Bob Sample"] and scene.marked(scene.cloud) == []


def test_a_card_that_stops_being_adopted_during_the_group_save_is_not_marked(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)

    class Moving(FakeFramework):
        def add_group(self, container: str, name: str, members: Any) -> None:
            super().add_group(container, name, members)
            scene.mine.cards[2] = replace(scene.mine.cards[2], numbers=("+4915559998",))

    moving = Moving(scene.mine, scene.cloud)

    result = scene.run(typed="y\ny\n", framework=moving)

    assert result.err == f"glovebox: {Refusal.MARKS_STOPPED.value}\n"
    assert "created 1 group" in result.out and "marked 0 of 1 card" in result.out
    assert scene.updater.saves == [] and scene.marked() == ["Gina Sample"]


def test_a_card_that_is_gone_when_its_turn_comes_stops_the_run(scene: Scene) -> None:
    def merged_by_hand() -> None:
        scene.mine.merge(scene.mine.ids[1], scene.mine.ids[2], person("Ella", "Merged"))

    scene.updater.before_save[1] = merged_by_hand

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.MARKS_STOPPED.value}\n"
    assert "marked 1 of 3 cards" in result.out and len(scene.updater.saves) == 1


def test_a_read_that_fails_after_a_save_stops_the_run_with_the_fixed_line(scene: Scene) -> None:
    class Failing(FakeFramework):
        def stored_cards(self, container: str) -> Any:
            if len(scene.updater.saves) == 1:
                self.fails = {"stored_cards"}
            return super().stored_cards(container)

    failing = Failing(scene.mine, scene.cloud)

    result = scene.run(typed="y\n", framework=failing)

    # The card was saved and could not be read back: it is not counted, and the next run sees it.
    assert result.err == f"glovebox: {Refusal.ENUMERATION.value}\n"
    assert len(scene.updater.saves) == 1 and scene.marked() == ["Bob Sample"]
    assert ERROR_TEXT not in result.out + result.err


# -- the questions


def test_p_asks_card_by_card_and_the_first_five_are_marked_before_the_rest(
    tmp_path: Path,
) -> None:
    cards = [person(f"Person{n}", "Sample", numbers=(f"+49155501{n:02d}",)) for n in range(7)]
    scene = Scene(tmp_path, *cards, labels=False)
    for n in range(7):
        scene.world.label(f"+49155501{n:02d}", f"Person{n} Sample")

    first = scene.run(typed="p\ny\ny\ny\ny\ny\nq\n")

    # Five answered y, and the sixth card was asked about and stopped with q: the seventh never.
    asked = first.out.rsplit("[y/N/p] ", 1)[1]
    assert asked.startswith("Person0 Sample: mark it? [y/N/q]")
    assert "Person5 Sample: mark it?" in asked and "Person6" not in asked
    assert first.out.endswith("marked 5 of 5 cards\n")
    assert scene.mine.ids[:5] == scene.updater.saved_cards()
    second = scene.run(typed="y\n")
    assert " to mark as writable by Glovebox (2)" in second.out
    assert second.out.endswith("marked 2 of 2 cards\n")
    assert scene.run(typed="y\n").out.endswith(f"{NOTHING_TO_CHANGE}\n")


def test_p_leaves_out_the_cards_it_is_not_told_to_mark(scene: Scene) -> None:
    result = scene.run(typed="p\nn\ny\n\n")

    assert result.out.endswith("marked 1 of 1 card\n")
    assert scene.marked() == ["Ella Aaltonen"]


def test_the_end_of_the_input_stops_p_like_a_q(scene: Scene) -> None:
    result = scene.run(typed="p\ny\n")

    assert result.out.endswith("marked 1 of 1 card\n") and scene.marked() == ["Bob Sample"]
    assert result.out.count("mark it?") == 2


@pytest.mark.parametrize("typed", ["", "\n", "n\n", "N\n", "yes\n", "p\n", "p\nn\nn\nn\n", "q\n"])
def test_nothing_is_marked_without_a_y_on_a_terminal(scene: Scene, typed: str) -> None:
    result = scene.run(typed=typed)

    assert result.status == 1 and result.out.endswith(f"{NOTHING_CONFIRMED}\n")
    assert scene.marked() == [] and scene.updater.saves == []
    assert scene.framework.write_calls() == []


def test_nothing_to_change_asks_nothing(tmp_path: Path) -> None:
    scene = Scene(tmp_path, FRED_CARD, replace(BOB_CARD, marked=True))

    result = scene.run(typed="y\n")

    assert result.status == 0 and result.out.endswith(f"{NOTHING_TO_CHANGE}\n")
    assert "[y/N" not in result.out and scene.updater.saves == []


# -- off a terminal, and names


def test_off_a_terminal_the_plan_is_counts_and_nothing_is_asked_or_written(scene: Scene) -> None:
    result = scene.run(terminal=False, typed="y\n")

    assert result.status == 0 and result.err == ""
    assert result.out.splitlines() == [
        "contacts: the test container (local), 4 cards read, region DE",
        "adopted cards: 3 (0 carry the mark, 3 do not)",
        "duplicates groups for marked cards that share a number or address with another card "
        "(0 sets, 0 have a group)",
        " to mark as writable by Glovebox (3)",
        " in another container, not marked (0)",
        "kept as they are: 0 numbers or addresses in the gate only",
        "same label on a marked card and another adopted card, not joined (0)",
    ]
    assert scene.marked() == [] and scene.updater.saves == []
    assert scene.framework.write_calls() == []


@pytest.mark.parametrize("which", ["stdin", "stdout"])
def test_unless_both_streams_are_a_terminal_a_y_writes_nothing(scene: Scene, which: str) -> None:
    stdin = Terminal("y\n") if which == "stdin" else io.StringIO("y\n")
    out = Terminal() if which == "stdout" else io.StringIO()

    result = scene.cli(stdin=stdin, out=out)

    assert result.status == 0 and "Bob" not in result.out
    assert scene.marked() == [] and scene.updater.saves == []


def test_no_string_of_the_hostile_corpus_leaves_a_pipe_or_the_error_stream(tmp_path: Path) -> None:
    cards = [
        Card(
            given_name=text,
            family_name=text,
            organization=text,
            nickname=text,
            emails=(f"corpus{n}@example.test", text),
            numbers=(f"+49155502{n:02d}", text),
        )
        for n, text in enumerate(CORPUS.values())
    ]
    scene = Scene(tmp_path, *cards, labels=False)
    for n in range(len(cards)):
        scene.world.label(f"+49155502{n:02d}", f"Corpus {n}")

    piped = scene.run(terminal=False, typed="y\n")
    typed = scene.run(typed="n\n")

    assert (
        piped.out.splitlines()[1]
        == f"adopted cards: {len(cards)} (0 carry the mark, {len(cards)} do not)"
    )
    fragments = corpus_fragments()
    assert not [f for f in fragments if f in (piped.out + piped.err).lower()]
    assert all(char.isprintable() or char == "\n" for char in typed.out)


def test_what_is_printed_after_a_write_is_counts_and_never_a_name(scene: Scene) -> None:
    result = scene.run(typed="y\n")

    written = result.out.rsplit("[y/N/p] ", 1)[1]
    assert written == "marked 3 of 3 cards\n"


# -- the duplicates groups

GINA_OWN = person("Gina", "Sample", numbers=(GINA,))
GINA_MADE = person("Gina", "Sample", numbers=(GINA,), marked=True)


def pair(tmp_path: Path) -> Scene:
    """A card Glovebox made and the person's own card that came later, sharing a number."""
    return Scene(tmp_path, GINA_MADE, GINA_OWN, BOB_CARD)


def test_a_set_with_a_marked_card_is_offered_a_group_and_a_y_makes_it_and_marks_the_rest(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)

    result = scene.run(typed="y\ny\n")

    assert (
        "duplicates groups for marked cards that share a number or address with another card"
        in (result.out)
    )
    assert "(1 sets, 0 have a group)" in result.out
    assert "set 1 (Gina Sample, Gina Sample): no group yet" in result.out
    assert "create 1 group in the test container (local)? [y/N/p]" in result.out
    assert (
        "mark 1 card in the test container (local) as writable by Glovebox? [y/N/p]" in result.out
    )
    assert result.out.endswith("created 1 group\nmarked 1 of 1 card\n")
    assert scene.groups() == {"Glovebox: duplicates 1": sorted(scene.mine.ids[:2])}
    assert scene.marked() == ["Gina Sample", "Bob Sample"]


def test_the_groups_are_asked_first_and_a_group_alone_marks_no_card(tmp_path: Path) -> None:
    scene = pair(tmp_path)

    result = scene.run(typed="y\nn\n")

    assert result.out.index("create 1 group") < result.out.index("mark 1 card")
    assert result.out.endswith("created 1 group\n")
    assert scene.updater.saves == [] and len(scene.groups()) == 1


def test_a_set_that_has_its_group_is_not_offered_one_again(tmp_path: Path) -> None:
    scene = pair(tmp_path)
    scene.run(typed="y\ny\n")
    made = scene.groups()

    again = scene.run(typed="y\n")

    assert "(1 sets, 1 have a group)" in again.out and "create" not in again.out
    assert again.out.endswith(f"{NOTHING_TO_CHANGE}\n")
    assert scene.groups() == made and scene.framework.write_calls() == ["add_group:" + MINE]


def test_a_group_the_operator_made_under_a_reserved_name_counts_as_the_sets_group(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)
    scene.mine.named.append(
        FakeGroup("g", "Glovebox: duplicates 9", [scene.mine.ids[0], scene.mine.ids[1]])
    )

    result = scene.run(typed="n\n")

    assert "(1 sets, 1 have a group)" in result.out and "create" not in result.out


def test_a_group_that_holds_only_one_card_of_the_set_does_not_count_and_no_name_is_used_twice(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)
    scene.mine.named.append(FakeGroup("g", "Glovebox: duplicates 1", [scene.mine.ids[0]]))

    result = scene.run(typed="y\nn\n")

    assert "(1 sets, 0 have a group)" in result.out
    assert result.out.endswith("created 1 group\nset 1 made as Glovebox: duplicates 2\n")
    assert sorted(scene.groups()) == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]
    # No group was removed and the earlier one is as it was.
    assert scene.groups()["Glovebox: duplicates 1"] == [scene.mine.ids[0]]
    assert "remove_group" not in " ".join(scene.framework.write_calls())


def test_a_run_interrupted_after_the_groups_keeps_them_and_the_next_run_offers_the_marks(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)
    scene.updater.fails[1] = INTERRUPTED_BEFORE

    with pytest.raises(KeyboardInterrupt):
        scene.run(typed="y\ny\n")
    scene.updater.fails.clear()
    again = scene.run(typed="y\n")

    assert len(scene.groups()) == 1
    assert "(1 sets, 1 have a group)" in again.out and "create" not in again.out
    assert again.out.endswith("marked 1 of 1 card\n")
    assert scene.run(typed="y\n").out.endswith(f"{NOTHING_TO_CHANGE}\n")


def test_no_group_is_ever_removed_or_emptied(tmp_path: Path) -> None:
    scene = pair(tmp_path)
    scene.mine.named.append(FakeGroup("old", "Glovebox: duplicates 5", ["SENTINEL-gone"]))
    scene.mine.named.append(FakeGroup("fam", "Family", [scene.mine.ids[2]]))

    scene.run(typed="y\ny\n")

    assert set(scene.groups()) == {"Glovebox: duplicates 5", "Family", "Glovebox: duplicates 1"}
    assert scene.groups()["Family"] == [scene.mine.ids[2]]
    assert all(call.startswith("add_group") for call in scene.framework.write_calls())


def test_p_asks_the_sets_one_at_a_time(tmp_path: Path) -> None:
    scene = Scene(
        tmp_path,
        GINA_MADE,
        GINA_OWN,
        replace(CARA_CARD, marked=True),
        person("Cara", "Other", numbers=(CARA,)),
    )

    result = scene.run(typed="p\nn\ny\nn\n")

    assert "set 1 (Gina Sample, Gina Sample): make its group? [y/N]" in result.out
    assert "set 2 (Cara Placeholder, Cara Other): make its group? [y/N]" in result.out
    assert list(scene.groups()) == ["Glovebox: duplicates 2"]


def test_a_set_with_no_marked_card_is_not_offered_a_group_until_the_cards_are_marked(
    tmp_path: Path,
) -> None:
    # Two adopted cards that share an address and each own a number: neither carries the mark.
    one = person("Ann", "Sample", numbers=(BOB,), emails=(DAVE_MAIL,))
    two = person("Ben", "Sample", numbers=(ELLA,), emails=(DAVE_MAIL,))
    scene = Scene(tmp_path, one, two)

    first = scene.run(typed="y\n")
    second = scene.run(typed="y\n")

    assert "(0 sets, 0 have a group)" in first.out and "create" not in first.out
    assert first.out.endswith("marked 2 of 2 cards\n")
    assert "(1 sets, 0 have a group)" in second.out and "create 1 group" in second.out
    assert list(scene.groups()) == ["Glovebox: duplicates 1"]
    assert scene.groups()["Glovebox: duplicates 1"] == sorted(scene.mine.ids)
    # After the operator merges the pair, the merged card carries the mark and nothing is offered.
    scene.mine.merge(scene.mine.ids[0], scene.mine.ids[1], replace(one, marked=True))
    assert scene.run(typed="y\n").out.endswith(f"{NOTHING_TO_CHANGE}\n")
    assert [card.marked for card in scene.mine.cards] == [True]


def test_sets_that_are_not_grouped_are_counted(tmp_path: Path) -> None:
    crowd = [replace(person(f"Crowd{n}", numbers=(GINA,)), marked=n == 0) for n in range(6)]
    scene = Scene(tmp_path, *crowd, labels=False)

    result = scene.run(typed="y\n")

    assert "(0 sets, 0 have a group)" in result.out
    assert "sets with a marked card that are not grouped: 1" in result.out
    assert "create" not in result.out


def test_a_failed_group_is_counted_and_no_card_is_marked(tmp_path: Path) -> None:
    scene = pair(tmp_path)
    scene.framework.fail_next("add_group", 1)

    result = scene.run(typed="y\ny\n")

    assert result.status == 1 and result.err == f"glovebox: {Refusal.GROUP_MEMBERS.value}\n"
    assert "created 0 groups\n1 group not made\n" in result.out
    assert scene.updater.saves == [] and scene.marked() == ["Gina Sample"]
    # The run after it offers the group again and the marks that were not made.
    again = scene.run(typed="y\ny\n")
    assert again.out.endswith("created 1 group\nmarked 1 of 1 card\n")


def test_a_group_save_that_returns_normally_without_persisting_the_group_marks_no_card(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)

    class Forgetful(FakeFramework):
        def add_group(self, container: str, name: str, members: Any) -> None:
            self.calls.append(f"add_group:{container}")  # answers, and keeps nothing

    forgetful = Forgetful(scene.mine, scene.cloud)

    result = scene.run(typed="y\ny\n", framework=forgetful)

    assert result.status == 1 and result.err == f"glovebox: {Refusal.GROUP_MEMBERS.value}\n"
    assert "created 0 groups\n1 group not made\n" in result.out
    assert "\nmarked " not in result.out
    assert forgetful.write_calls() == [f"add_group:{MINE}"]
    assert scene.updater.joins == [] and scene.updater.saves == []
    assert scene.groups() == {} and scene.marked() == ["Gina Sample"]
    # The run after it, over a framework that keeps what it saves, makes the group and marks.
    again = scene.run(typed="y\ny\n")
    assert again.out.endswith("created 1 group\nmarked 1 of 1 card\n")


@pytest.mark.parametrize("how", [SILENT, REFUSED, RAISES])
def test_a_membership_that_answers_yes_or_no_and_persists_nothing_is_not_a_group(
    tmp_path: Path, how: str
) -> None:
    scene = pair(tmp_path)
    scene.updater.group_fails = {1: how, 2: how}

    result = scene.run(typed="y\ny\n")

    assert result.err == f"glovebox: {Refusal.GROUP_MEMBERS.value}\n"
    assert "created 0 groups\n1 group not made\n" in result.out
    assert "\nmarked " not in result.out
    # An answer of no is not looked at, so both calls are made; a call that could not be made ends
    # the calls (a missing permission or a timeout would otherwise be asked once per card).
    assert len(scene.updater.joins) == (1 if how == RAISES else 2) and scene.updater.saves == []
    assert scene.groups() == {"Glovebox: duplicates 1": []} and scene.marked() == ["Gina Sample"]
    # The empty group stays, and is never made again under its name: the set's group is made
    # under the next free number, and then the card is marked.
    scene.updater.group_fails.clear()
    again = scene.run(typed="y\ny\n")
    assert again.out.endswith(
        "created 1 group\nset 1 made as Glovebox: duplicates 2\nmarked 1 of 1 card\n"
    )
    assert sorted(scene.groups()) == ["Glovebox: duplicates 1", "Glovebox: duplicates 2"]


def test_two_groups_of_one_name_are_not_a_group_and_mark_nothing(tmp_path: Path) -> None:
    scene = pair(tmp_path)

    class Twice(FakeFramework):
        def add_group(self, container: str, name: str, members: Any) -> None:
            super().add_group(container, name, members)
            super().add_group(container, name, members)

    twice = Twice(scene.mine, scene.cloud)

    result = scene.run(typed="y\ny\n", framework=twice)

    assert result.err == f"glovebox: {Refusal.GROUP_MEMBERS.value}\n"
    assert "created 0 groups\n1 group not made\n" in result.out
    assert scene.updater.joins == [] and scene.updater.saves == []


def test_a_group_that_holds_only_some_of_its_cards_is_not_made_and_marks_nothing(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)
    scene.updater.group_fails = {2: SILENT}

    result = scene.run(typed="y\ny\n")

    assert "created 0 groups\n1 group not made\n" in result.out and scene.updater.saves == []
    assert scene.groups() == {"Glovebox: duplicates 1": [scene.mine.ids[0]]}
    assert scene.marked() == ["Gina Sample"]


def test_a_membership_that_did_its_work_and_answered_no_counts_because_the_read_back_decides(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)
    scene.updater.group_fails = {1: LOST, 2: LOST}

    result = scene.run(typed="y\ny\n")

    assert result.status == 0 and result.out.endswith("created 1 group\nmarked 1 of 1 card\n")
    assert scene.groups() == {"Glovebox: duplicates 1": sorted(scene.mine.ids[:2])}


def test_a_group_that_cannot_be_read_back_is_not_claimed_and_marks_nothing(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)

    class Unreadable(FakeFramework):
        def group_members(self, group: str) -> frozenset[str]:
            if len(scene.updater.joins) == 2:
                self.fails = {"group_members"}
            return super().group_members(group)

    unreadable = Unreadable(scene.mine, scene.cloud)

    result = scene.run(typed="y\ny\n", framework=unreadable)

    assert result.err == f"glovebox: {Refusal.GROUP_MEMBERS.value}\n"
    assert "created 0 groups\n1 group not made\n" in result.out and scene.updater.saves == []
    assert ERROR_TEXT not in result.out + result.err and scene.marked() == ["Gina Sample"]


def test_the_guard_of_a_test_container_is_checked_before_each_membership(tmp_path: Path) -> None:
    scene = pair(tmp_path)

    class Drifting(FakeUpdater):
        def containers(self) -> Any:
            listed = list(super().containers())
            if self.joins:
                return [replace(each, is_default=each.identifier == MINE) for each in listed]
            return listed

    drifting = Drifting([scene.mine, scene.cloud])

    result = scene.run(typed="y\ny\n", updater=drifting)

    assert result.err == f"glovebox: {Refusal.GROUP_MEMBERS.value}\n"
    assert len(drifting.joins) == 1 and drifting.saves == []
    assert drifting.calls == ["containers", "join:1", "containers"]


def test_an_interrupt_during_the_memberships_leaves_the_group_and_marks_nothing(
    tmp_path: Path,
) -> None:
    scene = pair(tmp_path)
    scene.updater.group_fails = {2: INTERRUPTED_BEFORE}

    with pytest.raises(KeyboardInterrupt):
        scene.run(typed="y\ny\n")
    scene.updater.group_fails.clear()
    again = scene.run(typed="y\ny\n")

    assert len(scene.updater.saves) == 1
    assert "set 1 made as Glovebox: duplicates 2" in again.out
    assert again.out.endswith("marked 1 of 1 card\n")


def test_the_same_label_on_cards_no_set_joins_is_counted_and_nothing_is_joined(
    tmp_path: Path,
) -> None:
    # One person, two cards: one holds the number and one the address, and they share nothing.
    made = person("Cara", "Placeholder", numbers=(CARA,), marked=True)
    other = person("Cara", "Placeholder", emails=(CARA_MAIL,))
    scene = Scene(tmp_path, made, other, labels=False)
    scene.world.label(CARA, "Cara Placeholder")
    scene.world.label(CARA_MAIL, "Cara Placeholder")

    result = scene.run(typed="n\n")

    assert "same label on a marked card and another adopted card, not joined (1)" in result.out
    assert "same label on 2 cards: Cara Placeholder" in result.out
    assert "create" not in result.out and scene.groups() == {}


def test_the_same_label_on_cards_that_a_set_joins_is_not_counted_apart(tmp_path: Path) -> None:
    made = person("Cara", "Placeholder", numbers=(CARA,), marked=True)
    other = person("Cara", "Placeholder", numbers=(CARA,), emails=(CARA_MAIL,))
    scene = Scene(tmp_path, made, other, labels=False)
    scene.world.label(CARA_MAIL, "Cara Placeholder")

    result = scene.run(typed="n\n")

    assert "not joined (0)" in result.out and "(1 sets, 0 have a group)" in result.out


def test_numbers_the_gate_labels_that_no_card_holds_are_counted_and_left(tmp_path: Path) -> None:
    scene = Scene(tmp_path, BOB_CARD)
    scene.world.label("+4915559999", "Nobody Here")
    scene.world.label("gone@example.test", "Nobody Here")

    result = scene.run(typed="y\n")

    assert "kept as they are: 2 numbers or addresses in the gate only" in result.out
    assert scene.world.labels()["+4915559999"][0] == "Nobody Here"


# -- the gate, the lock and the stale plan


def test_the_gate_database_is_never_written(scene: Scene) -> None:
    database = scene.world.db.read_bytes()

    scene.run(typed="y\n")

    assert scene.world.db.read_bytes() == database
    assert not list(scene.world.db.parent.glob("glovebox.db-*"))


def test_a_plan_that_changed_while_it_was_open_writes_nothing(scene: Scene) -> None:
    class Moving(FakeFramework):
        def stored_cards(self, container: str) -> Any:
            found = list(super().stored_cards(container))
            if self.calls.count(f"stored_cards:{container}") == 2:
                scene.mine.cards.append(person("Newcomer"))
                scene.mine.ids.append("SENTINEL-card-new")
                return list(super().stored_cards(container))
            return found

    moving = Moving(scene.mine, scene.cloud)

    result = scene.run(typed="y\n", framework=moving)

    assert result.status == 1 and result.err == f"glovebox: {STALE}\n"
    assert scene.updater.saves == [] and moving.write_calls() == []


def test_a_command_that_finds_the_lock_held_writes_nothing(scene: Scene) -> None:
    with container_lock(scene.world.db.parent, MINE):
        result = scene.run(typed="y\n")

    assert result.status == 1 and result.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert scene.updater.saves == [] and scene.marked() == []


def test_the_lock_is_free_again_after_a_run(scene: Scene) -> None:
    scene.run(typed="y\n")

    with container_lock(scene.world.db.parent, MINE):
        pass


def test_an_interrupt_at_the_question_writes_nothing_and_the_next_run_shows_the_same_plan(
    scene: Scene,
) -> None:
    before = scene.run(typed="n\n").out

    with pytest.raises(KeyboardInterrupt):
        scene.cli(stdin=Interrupted(), out=Terminal())

    assert scene.updater.saves == [] and scene.run(typed="n\n").out == before


# -- refusals, before anything is touched


@pytest.mark.parametrize("reason", [Refusal.NO_PIN, Refusal.CONTAINER_MISSING])
def test_no_pin_or_a_pin_that_matches_no_container_is_one_fixed_line_and_nothing_is_read(
    scene: Scene, reason: Refusal
) -> None:
    scene.write_config(container="" if reason is Refusal.NO_PIN else "SENTINEL-NO-SUCH", test=True)

    result = scene.run(typed="y\n")

    assert (result.status, result.err) == (1, f"glovebox: {reason.value}\n")
    assert scene.framework.read_calls() == [] and scene.updater.saves == []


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
    assert scene.framework.read_calls() == [] and scene.updater.saves == []


def test_a_test_container_that_is_the_default_is_refused_before_a_card_is_read(
    scene: Scene,
) -> None:
    scene.write_config(container=CLOUD, test=True)

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.TEST_CONTAINER_DEFAULT.value}\n"
    assert scene.framework.read_calls() == [] and scene.updater.saves == []


def test_a_test_config_over_the_gate_of_a_live_account_is_refused_before_it_is_opened(
    scene: Scene,
) -> None:
    scene.world.access.add_account("chat", "imessage", "http://127.0.0.1:9/")

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.TEST_GATE_LIVE.value}\n"
    assert scene.framework.calls == [] and scene.updater.calls == []


def test_a_config_that_reads_the_mark_as_a_note_is_refused_before_anything_is_read(
    scene: Scene,
) -> None:
    scene.write_config(container=MINE, test=True, marker="note")

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.MARK_FORM.value}\n"
    assert scene.framework.calls == [] and scene.updater.calls == []


def test_a_config_without_a_gate_database_is_refused(scene: Scene) -> None:
    scene.write_config(no_gate=True, container=MINE, test=True)

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {NO_GATE}\n" and scene.framework.calls == []


def test_a_read_that_stops_with_an_error_proposes_and_writes_nothing(scene: Scene) -> None:
    scene.framework.fails = {"stored_cards"}

    result = scene.run(typed="y\n")

    assert result.err == f"glovebox: {Refusal.ENUMERATION.value}\n"
    assert scene.updater.saves == []


def test_without_the_contacts_extra_the_command_says_so_in_one_line(scene: Scene) -> None:
    result = scene.world.cli(
        ["contacts", "handover", "--config", str(scene.config)], framework=factory_of(None)
    )

    assert (result.status, result.err) == (1, f"glovebox: {Refusal.NO_READER.value}\n")


def test_a_mac_without_the_updater_is_refused_in_one_line_after_the_plan_is_confirmed(
    scene: Scene,
) -> None:
    def missing() -> FakeUpdater:
        raise NotInstalled

    result = scene.world.cli(
        ["contacts", "handover", "--config", str(scene.config)],
        stdin=Terminal("y\n"),
        out=Terminal(),
        framework=factory_of(scene.framework),
        updater=missing,
    )

    assert (result.status, result.err) == (1, f"glovebox: {Refusal.NO_READER.value}\n")
    assert scene.marked() == []


def test_the_config_is_required(scene: Scene) -> None:
    with pytest.raises(SystemExit):
        scene.world.cli(["contacts", "handover"], framework=factory_of(scene.framework))


def test_there_is_no_yes_flag(scene: Scene) -> None:
    with pytest.raises(SystemExit):
        scene.world.cli(
            ["contacts", "handover", "--config", str(scene.config), "--yes"],
            framework=factory_of(scene.framework),
        )


# -- the documents


def test_the_guide_says_what_the_command_changes_and_what_it_never_does() -> None:
    guide = (DOCS / "contact-labels.md").read_text()

    section = guide.split("### The handover", 1)[1].split("\n## ", 1)[0].split("\n### ", 1)[0]

    for words in (
        "contacts handover",
        "added by Glovebox",
        "terminal",
        "no `--yes`",
        "adopted",
        "pinned container",
        "never by itself",
        "one date",
        "Taking a card back",
    ):
        assert words in section


def test_every_operator_run_of_the_handover_starts_with_a_mode_0600_backup_of_the_gate() -> None:
    runs = (DOCS / "environments.md").read_text().split("## Handing the adopted cards over", 1)[1]
    runs = runs.split("\n## ", 1)[0]

    assert "answered `n` to every write question" in runs
    assert "Contacts archive" in runs
    for part in ("**A. ", "**B. "):
        first_step = runs.split(part, 1)[1].split("1. ", 1)[1].split("\n2. ", 1)[0]
        assert 'sqlite3 "$GLOVEBOX_DB" ".backup' in first_step or "step 1 of A" in first_step
        assert "600" in first_step


def test_the_runbook_needs_notes_and_the_automation_permission_and_splits_the_reports() -> None:
    runs = (DOCS / "environments.md").read_text().split("## Handing the adopted cards over", 1)[1]
    runs = runs.split("\n## ", 1)[0]
    part_a = runs.split("**A. ", 1)[1].split("**B. ", 1)[0]

    assert "Terminal may control Contacts" in runs and "Automation" in runs
    assert "a note" in part_a.split("2. **The cast", 1)[1].split("\n3. ", 1)[0]
    assert "Report the groups and the marks separately" in part_a


def test_the_documents_name_the_route_through_the_contacts_application() -> None:
    adr = (DOCS / "adr" / "0001-guarantee-and-non-claims.md").read_text()
    addendum = adr.split("Shipped so far", 1)[1].split("**What is decided.**", 1)[0]
    guide = (DOCS / "contact-labels.md").read_text().split("### The handover", 1)[1]
    guide = guide.split("\n### ", 1)[0]
    later = (DOCS / "issues" / "contacts-sync" / "04-gate-to-contacts.md").read_text()

    for text in (addendum, guide):
        assert "osascript" in text and "Automation" in text and "134092" in text
    assert "identifiers in the arguments" in addendum and "never a name" in addendum
    assert "Automation permission" in later and "same route" in later
