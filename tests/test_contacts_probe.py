"""What the Contacts probe prints, over a fake framework (GLB-3.01).

The probe's entry point is `glovebox.contacts.probe_commands.main`: argv and a `Context` in,
lines and an exit status out, with a `FakeBackend` (tests/contacts_fake.py) for the framework.
The real backend cannot run here; the probe is the operator's run on the Mac mini.
"""

import io
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts.guard import MAX_TEST_CARDS, GuardRefused
from glovebox.contacts.marker import MARKER_WORDS, is_marker_line, marker_line
from glovebox.contacts.probe import Writer, find_owned
from glovebox.contacts.probe_commands import main
from glovebox.contacts.probe_model import (
    AddCard,
    AddGroup,
    CardRecord,
    Context,
    DateField,
    DeleteCard,
    DeleteGroup,
    Failure,
    FrameworkUnavailable,
    GroupRecord,
    Report,
    group_name,
    group_token,
    load_cast,
    note_markers,
    owner_name,
    owner_token,
)
from tests.contacts_fake import FakeBackend

ROOT = Path(__file__).resolve().parent.parent
CAST = ROOT / "fixtures" / "cast.json"
SCRIPT = ROOT / "scripts" / "contacts_probe.py"
TODAY = date(2026, 12, 21)
TEST = "SENTINEL-CONTAINER-test"
CLOUD = "SENTINEL-CONTAINER-cloud"
LINE = re.compile(r"[a-z][a-z0-9_]*: ([a-z][a-z0-9_]*|[0-9]+)\Z")
PEOPLE = [(person.given, person.family) for person in load_cast(CAST)]


@dataclass
class Result:
    status: int
    text: str
    prompts: list[str]

    @property
    def lines(self) -> dict[str, str]:
        return dict(line.split(": ", 1) for line in self.text.splitlines())


def world(**options: Any) -> FakeBackend:
    """A book with the operator's cloud account (the default, full) and a test container."""
    backend = FakeBackend(**options)
    backend.add_container(CLOUD, "carddav", default=True)
    for number in range(120):
        backend.seed(
            CLOUD, f"SENTINEL-GIVEN-{number}", f"SENTINEL-FAMILY-{number}", "SENTINEL-NOTE"
        )
    backend.add_container(TEST, "local")
    return backend


def probe(
    backend: FakeBackend,
    *argv: str,
    interactive: bool = True,
    answers: tuple[str, ...] = ("y",),
    session: str = "local",
) -> Result:
    out, prompts, replies = io.StringIO(), [], list(answers)

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return replies.pop(0)

    context = Context(
        backend_factory=lambda: backend,
        out=out,
        interactive=interactive,
        ask=ask,
        today=TODAY,
        session=session,
        macos_major=15,
        cast=CAST,
    )
    status = main(argv, context)
    return Result(status, out.getvalue(), prompts)


def run(backend: FakeBackend, **options: Any) -> Result:
    return probe(backend, "run", "--container", TEST, **options)


def assert_only_fixed_text(result: Result) -> None:
    for line in result.text.splitlines():
        assert LINE.match(line), line
    for forbidden in ("SENTINEL", *(word for person in PEOPLE for word in person)):
        assert forbidden not in result.text
        assert not any(forbidden in prompt for prompt in result.prompts)


# -- permission and containers


def test_read_prints_status_and_counts_per_container_and_no_card() -> None:
    backend = world(status="not_determined")
    backend.seed(TEST, *PEOPLE[0])

    result = probe(backend, "read")

    assert result.status == 0
    assert result.lines == {
        "session": "local",
        "macos_major": "15",
        "framework_available": "yes",
        "status_before": "not_determined",
        "access_request_returned": "yes",
        "access_granted": "yes",
        "status_after": "authorized",
        "access": "full",
        "containers": "2",
        "container_1_type": "carddav",
        "container_1_cards": "120",
        "container_1_groups": "0",
        "container_1_default": "yes",
        "container_2_type": "local",
        "container_2_cards": "1",
        "container_2_groups": "0",
        "container_2_default": "no",
        "container_local_present": "yes",
        "container_default_count": "1",
        "cards_total": "121",
    }
    assert backend.access_requests == 1
    assert_only_fixed_text(result)


def test_an_already_granted_run_asks_nothing() -> None:
    backend = world()

    result = probe(backend, "read")

    assert backend.access_requests == 0
    assert "access_request_returned" not in result.lines
    assert result.lines["status_before"] == "authorized"


def test_container_identifiers_are_shown_on_a_terminal_only() -> None:
    shown = probe(world(), "read", "--ids", interactive=True)
    hidden = probe(world(), "read", "--ids", interactive=False)

    assert f"container_2_id: {TEST}" in shown.text
    assert hidden.lines["ids"] == "refused_not_a_terminal"
    assert "SENTINEL" not in hidden.text
    assert_only_fixed_text(hidden)


@pytest.mark.parametrize("status", ["denied", "restricted", "limited", "unknown"])
def test_any_status_but_full_access_reads_nothing(status: str) -> None:
    backend = world(status=status)

    result = probe(backend, "read")

    assert result.status == 1
    assert result.lines["status_before"] == status
    assert result.lines["access"] == "refused"
    assert "containers" not in result.lines
    assert backend.access_requests == 0
    assert backend.card_reads == []


def test_over_ssh_a_request_that_never_returns_is_recorded() -> None:
    backend = world(status="not_determined", request_returns=False)

    result = probe(backend, "read", session="ssh")

    assert result.status == 1
    assert result.lines["session"] == "ssh"
    assert result.lines["access_request_returned"] == "no"
    assert result.lines["access_granted"] == "no"
    assert result.lines["status_after"] == "not_determined"
    assert result.lines["access"] == "refused"


def test_a_denied_prompt_is_recorded_and_fails_closed() -> None:
    result = probe(world(status="not_determined", status_after_request="denied"), "read")

    assert result.status == 1
    assert (result.lines["access_granted"], result.lines["status_after"]) == ("no", "denied")


def test_without_the_framework_one_fixed_line_says_so() -> None:
    def unavailable() -> FakeBackend:
        raise FrameworkUnavailable

    out = io.StringIO()
    context = Context(unavailable, out, True, input, TODAY, "local", 0, CAST)

    assert main(["read"], context) == 1
    assert "framework_available: no\n" in out.getvalue()


# -- the guard


@pytest.mark.parametrize(
    ("container", "reason"),
    [
        (CLOUD, "container_is_default"),
        ("SENTINEL-NO-SUCH", "container_not_found"),
    ],
)
def test_a_container_that_fails_the_guard_gets_nothing_written(container: str, reason: str) -> None:
    backend = world()

    for command in ("run", "merge-setup", "merge-check", "cleanup"):
        result = probe(backend, command, "--container", container)

        assert result.status == 1
        assert (result.lines["guard"], result.lines["guard_reason"]) == ("refused", reason)
        assert_only_fixed_text(result)
    assert backend.saves == []
    assert backend.card_count(CLOUD) == 120


def test_a_container_of_more_than_fifty_cards_is_refused() -> None:
    backend = world()
    for number in range(MAX_TEST_CARDS + 1):
        backend.seed(TEST, "Someone", str(number))

    result = run(backend)

    assert result.lines["guard_reason"] == "container_holds_more_than_50_cards"
    assert backend.saves == []


def test_the_guard_is_checked_again_before_every_save() -> None:
    backend = world()

    def grow() -> None:
        for number in range(MAX_TEST_CARDS + 1):
            backend.seed(TEST, "Someone", str(number))

    backend.after_save = grow

    result = run(backend)

    assert result.lines["guard_changed"] == "yes"
    assert result.lines["guard_reason"] == "container_holds_more_than_50_cards"
    assert len(backend.saves) == 1
    assert result.lines["cleanup_save"] == "no"


@pytest.mark.parametrize("token", [None, "0badf00d"])
def test_a_delete_of_something_outside_the_container_is_refused(token: str | None) -> None:
    backend = world()
    outsider = backend.seed(CLOUD, "Outside", "Card", organization=owner_name("0badf00d"))

    with pytest.raises(GuardRefused) as refused:
        Writer(backend, TEST, load_cast(CAST), token).save([DeleteCard(outsider)])

    assert refused.value.reason == "delete_not_proven_ours"
    assert backend.saves == []
    assert backend.card_count(CLOUD) == 121


def test_the_writer_refuses_to_delete_a_marked_card_or_a_same_name_group_in_the_container() -> None:
    backend = world()
    unrelated = seed_unrelated_records(backend)
    writer = Writer(backend, TEST, load_cast(CAST), None)

    for key in ("marked_note", "marked_date", "stranger_with_org", "loose_org"):
        with pytest.raises(GuardRefused) as refused:
            writer.save([DeleteCard(unrelated[key])])
        assert refused.value.reason == "delete_not_proven_ours"
    for key in ("old_group", "token_group_unowned_member", "empty_other_group"):
        with pytest.raises(GuardRefused):
            writer.save([DeleteGroup(unrelated[key])])
    assert backend.saves == []
    assert remaining(backend) == set(unrelated.values())


def test_a_group_with_the_probes_name_is_owned_only_on_proof() -> None:
    cast = load_cast(CAST)
    ours = CardRecord("c1", *PEOPLE[2], organization=owner_name("0badf00d"))
    other_run = CardRecord("c2", *PEOPLE[3], organization=owner_name("1badf00d"))
    stranger = CardRecord("c3", *PEOPLE[3])
    groups = [
        GroupRecord("empty", group_name("0badf00d", 1)),
        GroupRecord("proven", group_name("0badf00d", 2), ("c1",)),
        GroupRecord("other_runs_member", group_name("0badf00d", 3), ("c1", "c2")),
        GroupRecord("stranger_member", group_name("0badf00d", 4), ("c1", "c3")),
    ]

    restart = find_owned([ours, other_run, stranger], groups, cast, None)
    run = find_owned([ours, other_run, stranger], groups, cast, "0badf00d")

    assert restart.groups == ("proven",)
    assert (restart.cards, restart.skipped_groups) == (("c1", "c2"), 3)
    assert run.groups == ("empty", "proven")
    assert run.cards == ("c1",)


# -- every write is confirmed


def test_nothing_is_written_without_a_terminal() -> None:
    backend = world()

    result = run(backend, interactive=False)

    assert result.status == 1
    assert result.lines["write"] == "refused_not_a_terminal"
    assert backend.saves == []


@pytest.mark.parametrize("answer", ["n", "", "yes please", "Y "])
def test_only_a_y_confirms(answer: str) -> None:
    backend = world()

    result = run(backend, answers=(answer,))

    wrote = bool(backend.saves)
    assert wrote == (answer.strip().lower() == "y")
    if not wrote:
        assert result.lines["write"] == "declined"
        assert result.status == 1


# -- the automatic probes


def test_a_run_with_everything_working_answers_every_question_and_leaves_nothing() -> None:
    backend = world()
    backend.seed(TEST, *PEOPLE[0])
    cloud_before = backend.card_count(CLOUD)

    result = run(backend)

    assert result.status == 0
    assert result.lines == {
        "session": "local",
        "macos_major": "15",
        "framework_available": "yes",
        "status_before": "authorized",
        "access": "full",
        "guard": "passed",
        "test_container_type": "local",
        "test_container_cards": "1",
        "test_container_groups": "0",
        "other_containers": "1",
        "note_write": "yes",
        "note_read": "matches",
        "date_write": "yes",
        "date_label_kept": "yes",
        "date_value_kept": "yes",
        "date_read": "matches",
        "atomic_unsaved_group_save_failed": "yes",
        "atomic_unsaved_group_failure": "record_does_not_exist",
        "atomic_unsaved_group_error_code": "200",
        "atomic_unsaved_group_cards_left": "0",
        "atomic_unsaved_group_groups_left": "0",
        "atomic_unsaved_group_all_or_nothing": "yes",
        "atomic_unsaved_card_save_failed": "yes",
        "atomic_unsaved_card_failure": "record_does_not_exist",
        "atomic_unsaved_card_error_code": "200",
        "atomic_unsaved_card_cards_left": "0",
        "atomic_unsaved_card_groups_left": "0",
        "atomic_unsaved_card_all_or_nothing": "yes",
        "membership_save": "yes",
        "members_after_save": "2",
        "cards_raw": "5",
        "cards_unified": "5",
        "unified_equals_raw": "yes",
        "container_of_card_found": "yes",
        "container_of_card_is_the_test_container": "yes",
        "container_of_unified_card_found": "yes",
        "container_of_unified_card_is_the_test_container": "yes",
        "group_delete": "yes",
        "group_removed": "yes",
        "cards_lost_by_group_delete": "0",
        "delete_group_keeps_cards": "yes",
        "marker_form": "note",
        "cleanup_save": "yes",
        "cards_before": "1",
        "cards_after": "1",
        "groups_before": "0",
        "groups_after": "0",
    }
    assert backend.card_count(CLOUD) == cloud_before
    assert backend.group_names(TEST) == []
    assert_only_fixed_text(result)


def test_every_save_names_the_test_container_and_no_field_of_a_cloud_card_is_read() -> None:
    backend = world()

    run(backend)

    assert backend.saves
    assert {save.container for save in backend.saves} == {TEST}
    assert set(backend.card_reads) == {TEST}


def test_a_card_that_appears_in_the_container_meanwhile_is_not_removed_with_the_probes() -> None:
    backend = world()
    stranger = backend.seed(TEST, "Someone", "Else")

    def another_card_arrives() -> None:
        backend.seed(TEST, "Newly", "Synced")

    backend.after_save = another_card_arrives

    result = run(backend)

    assert result.lines["cards_after"] == str(backend.card_count(TEST))
    assert backend.containers_by_id[TEST].cards[stranger].given == "Someone"
    assert {c.given for c in backend.containers_by_id[TEST].cards.values()} >= {"Newly", "Someone"}


def test_when_the_note_save_is_refused_the_date_field_is_the_marker() -> None:
    result = run(world(note_policy="save_error"))

    assert result.lines["note_write"] == "no"
    assert result.lines["note_write_failure"] == "unauthorized_keys"
    assert result.lines["note_write_error_code"] == "102"
    assert result.lines["note_read"] == "not_tried"
    assert result.lines["marker_form"] == "date_field"
    assert result.lines["cards_after"] == result.lines["cards_before"]


def test_a_note_that_saves_and_comes_back_empty_is_not_a_marker() -> None:
    result = run(world(note_policy="dropped"))

    assert (result.lines["note_write"], result.lines["note_read"]) == ("yes", "empty")
    assert result.lines["marker_form"] == "date_field"


def test_a_note_fetch_that_fails_says_how_and_that_the_card_is_there() -> None:
    result = run(world(note_policy="fetch_error"))

    assert result.lines["note_write"] == "yes"
    assert result.lines["note_read"] == "failed"
    assert result.lines["note_read_failure"] == "unauthorized_keys"
    assert result.lines["note_card_found_without_note_key"] == "yes"
    assert result.lines["marker_form"] == "date_field"
    assert result.lines["cards_after"] == result.lines["cards_before"]


def test_a_date_whose_label_is_not_kept_is_not_a_marker() -> None:
    result = run(world(note_policy="save_error", date_policy="label_lost"))

    assert result.lines["date_label_kept"] == "no"
    assert result.lines["date_value_kept"] == "yes"
    assert result.lines["date_read"] == "different"
    assert result.lines["marker_form"] == "none"


def test_a_refused_date_is_recorded_and_the_other_probes_carry_on() -> None:
    result = run(world(date_policy="save_error"))

    assert (result.lines["date_write"], result.lines["date_read"]) == ("no", "not_tried")
    assert result.lines["date_write_failure"] == "validation_type_mismatch"
    assert result.lines["marker_form"] == "note"
    assert result.lines["delete_group_keeps_cards"] == "yes"


def test_a_save_that_keeps_its_good_parts_is_not_all_or_nothing_and_is_cleaned_up() -> None:
    backend = world(atomic=False)

    result = run(backend)

    assert result.lines["atomic_unsaved_group_cards_left"] == "2"
    assert result.lines["atomic_unsaved_group_groups_left"] == "1"
    assert result.lines["atomic_unsaved_group_all_or_nothing"] == "no"
    assert result.lines["atomic_unsaved_card_all_or_nothing"] == "no"
    assert result.lines["cards_after"] == result.lines["cards_before"] == "0"
    assert backend.group_names(TEST) == []


def test_a_part_that_does_not_fail_leaves_the_question_untested() -> None:
    result = run(world(refuses_unsaved_parts=False))

    assert result.lines["atomic_unsaved_group_save_failed"] == "no"
    assert result.lines["atomic_unsaved_group_all_or_nothing"] == "untested"
    assert result.lines["cards_after"] == result.lines["cards_before"]


def test_a_unified_read_the_framework_refuses_does_not_lose_the_group_delete_answer() -> None:
    backend = world()
    backend.unified_failure = Failure("predicate_invalid", 400)

    result = run(backend)

    assert result.lines["reading_failure"] == "predicate_invalid"
    assert result.lines["reading_error_code"] == "400"
    assert result.lines["delete_group_keeps_cards"] == "yes"


def test_deleting_a_group_that_takes_its_cards_with_it_is_reported() -> None:
    result = run(world(group_delete_removes_cards=True))

    assert result.lines["cards_lost_by_group_delete"] == "2"
    assert result.lines["delete_group_keeps_cards"] == "no"


# -- the merge by hand


def merge_setup(backend: FakeBackend) -> Result:
    return probe(backend, "merge-setup", "--container", TEST)


def merge_check(backend: FakeBackend) -> Result:
    return probe(backend, "merge-check", "--container", TEST)


MERGED = PEOPLE[4]


def test_merge_setup_adds_two_cards_and_names_the_next_step() -> None:
    backend = world()

    result = merge_setup(backend)

    assert result.status == 0
    assert result.lines["merge_setup_note_included"] == "yes"
    assert result.lines["merge_setup_cards"] == "2"
    assert result.lines["next_step"] == "merge_the_two_cards_by_hand_then_run_merge_check"
    assert backend.card_count(TEST) == 2
    assert_only_fixed_text(result)


def test_merge_setup_without_a_usable_note_still_adds_the_cards() -> None:
    backend = world(note_policy="save_error")

    result = merge_setup(backend)

    assert result.lines["merge_setup_note_included"] == "no"
    assert result.lines["merge_setup_save"] == "yes"
    assert backend.card_count(TEST) == 2


def test_merge_setup_does_not_add_a_second_pair() -> None:
    backend = world()
    backend.seed(TEST, *MERGED)

    result = merge_setup(backend)

    assert result.status == 1
    assert result.lines["merge_person_present"] == "1"
    assert backend.saves == []


def test_merge_check_before_a_merge_reads_two_cards() -> None:
    backend = world()
    merge_setup(backend)

    result = merge_check(backend)

    assert result.status == 0
    assert result.lines["merge_result"] == "not_merged"
    assert (result.lines["merge_cards_raw"], result.lines["merge_cards_unified"]) == ("2", "2")


def test_a_merge_into_one_card_keeps_both_markers() -> None:
    backend = world()
    merge_setup(backend)
    backend.merge(TEST, *MERGED, into_one=True)

    result = merge_check(backend)

    assert result.lines["merge_result"] == "one_record"
    assert result.lines["merge_note_markers"] == "2"
    assert result.lines["merge_date_markers"] == "2"
    assert result.lines["merge_marker_survives_note"] == "yes"
    assert result.lines["merge_marker_survives_date"] == "yes"
    assert_only_fixed_text(result)


def test_linked_cards_read_as_one_unified_card_in_one_container() -> None:
    backend = world()
    merge_setup(backend)
    backend.merge(TEST, *MERGED, into_one=False)

    result = merge_check(backend)

    assert result.lines["merge_result"] == "linked"
    assert (result.lines["merge_cards_raw"], result.lines["merge_cards_unified"]) == ("2", "1")
    assert result.lines["merge_unified_container_count"] == "1"


def test_a_merge_that_loses_the_marker_says_so() -> None:
    backend = world()
    merge_setup(backend)
    backend.merge(TEST, *MERGED, into_one=True)
    backend.drop_marker(TEST)

    result = merge_check(backend)

    assert result.lines["merge_marker_survives_note"] == "no"
    assert result.lines["merge_marker_survives_date"] == "no"


def test_merge_check_when_the_note_cannot_be_read_still_reports_the_date() -> None:
    backend = world()
    merge_setup(backend)
    backend.note_policy = "fetch_error"

    result = merge_check(backend)

    assert result.lines["merge_note_read"] == "failed"
    assert result.lines["merge_note_read_failure"] == "unauthorized_keys"
    assert result.lines["merge_date_markers"] == "2"
    assert "merge_marker_survives_note" not in result.lines


# -- cleanup


def test_cleanup_leaves_a_card_a_merge_gave_another_company_and_counts_its_marker() -> None:
    backend = world()
    merge_setup(backend)
    for card in backend.containers_by_id[TEST].cards.values():
        card.organization = "Somebody Else Inc"

    result = probe(backend, "cleanup", "--container", TEST)

    assert result.status == 0
    assert (result.lines["cleanup_cards"], result.lines["cleanup_groups"]) == ("0", "0")
    assert result.lines["cleanup_marked_not_ours"] == "2"
    assert backend.card_count(TEST) == 2
    assert result.prompts == []


def test_cleanup_removes_the_cards_of_a_merge_setup_and_nothing_else() -> None:
    backend = world()
    backend.seed(TEST, "Own", "Card")
    merge_setup(backend)

    result = probe(backend, "cleanup", "--container", TEST)

    assert result.status == 0
    assert (result.lines["cleanup_cards"], result.lines["cleanup_groups"]) == ("2", "0")
    assert result.lines["cards_after"] == "1"
    assert backend.card_count(CLOUD) == 120


SHARED_MARKER = marker_line(TODAY)
MARKER_DATE = DateField(MARKER_WORDS, TODAY.year, TODAY.month, TODAY.day)


def seed_unrelated_records(backend: FakeBackend) -> dict[str, str]:
    """Records that were in the container before any probe run and that look like the probe's:
    cards with the shared marker, a card with a probe-like organization and the wrong name,
    groups named like the probe's. None of them is proven to be the probe's."""
    alice, bob = PEOPLE[0], PEOPLE[1]
    ids = {
        "marked_note": backend.seed(TEST, *alice, SHARED_MARKER),
        "marked_date": backend.seed(TEST, *bob, dates=(MARKER_DATE,)),
        "stranger_with_org": backend.seed(
            TEST, "Someone", "Else", organization=owner_name("cafebabe")
        ),
        "loose_org": backend.seed(TEST, *PEOPLE[2], organization="Glovebox probe"),
    }
    ids["old_group"] = backend.seed_group(TEST, "Glovebox probe 1", [ids["marked_note"]])
    ids["token_group_unowned_member"] = backend.seed_group(
        TEST, group_name("deadbeef", 1), [ids["marked_note"]]
    )
    ids["empty_other_group"] = backend.seed_group(TEST, "Glovebox probe deadbeef", [])
    return ids


def remaining(backend: FakeBackend) -> set[str]:
    container = backend.containers_by_id[TEST]
    return set(container.cards) | set(container.groups)


def test_cleanup_after_a_restart_removes_only_what_it_can_prove_the_probe_made() -> None:
    backend = world()
    unrelated = seed_unrelated_records(backend)
    merge_setup(backend)

    result = probe(backend, "cleanup", "--container", TEST)

    assert result.status == 0
    assert (result.lines["cleanup_cards"], result.lines["cleanup_groups"]) == ("2", "0")
    assert result.lines["cleanup_skipped_cards"] == "1"
    assert result.lines["cleanup_skipped_groups"] == "1"
    assert result.lines["cleanup_marked_not_ours"] == "2"
    assert remaining(backend) == set(unrelated.values())
    assert_only_fixed_text(result)


def test_cleanup_removes_a_group_and_cards_of_an_earlier_run_but_not_a_group_with_a_stranger() -> (
    None
):
    backend = world()
    unrelated = seed_unrelated_records(backend)
    token = "0badf00d"
    ours = [
        backend.seed(TEST, *PEOPLE[2], organization=owner_name(token)),
        backend.seed(TEST, *PEOPLE[3], organization=owner_name(token)),
    ]
    backend.seed_group(TEST, group_name(token, 3), ours)
    mixed = backend.seed_group(TEST, group_name(token, 4), [ours[0], unrelated["marked_date"]])

    result = probe(backend, "cleanup", "--container", TEST)

    assert (result.lines["cleanup_cards"], result.lines["cleanup_groups"]) == ("2", "1")
    assert result.lines["cleanup_skipped_groups"] == "2"
    left = remaining(backend)
    assert left == {*unrelated.values(), mixed}


def test_a_run_removes_only_its_own_artifacts_beside_lookalikes() -> None:
    backend = world()
    unrelated = seed_unrelated_records(backend)
    other_run = backend.seed(TEST, *PEOPLE[2], organization=owner_name("0badf00d"))
    before = remaining(backend)
    assert other_run in before

    result = run(backend)

    assert result.status == 0
    assert remaining(backend) == before
    assert set(unrelated.values()) <= remaining(backend)
    assert result.lines["cards_after"] == result.lines["cards_before"]


def test_every_card_and_group_a_run_makes_carries_one_proof_of_ownership() -> None:
    backend = world()

    run(backend)

    cards = [
        operation
        for save in backend.saves
        for operation in save.operations
        if isinstance(operation, AddCard)
    ]
    groups = [
        operation
        for save in backend.saves
        for operation in save.operations
        if isinstance(operation, AddGroup)
    ]
    tokens = {owner_token(card.organization or "") for card in cards}
    tokens |= {group_token(group.name) for group in groups}
    assert len(tokens) == 1
    assert None not in tokens


def test_cleanup_declined_removes_nothing_and_with_nothing_to_remove_asks_nothing() -> None:
    backend = world()
    merge_setup(backend)

    declined = probe(backend, "cleanup", "--container", TEST, answers=("n",))
    assert (declined.status, backend.card_count(TEST)) == (1, 2)

    probe(backend, "cleanup", "--container", TEST)
    empty = probe(backend, "cleanup", "--container", TEST, answers=())
    assert (empty.status, empty.prompts) == (0, [])


# -- the marker, and what is printed


def test_a_marker_line_is_the_words_and_a_real_date_and_nothing_else() -> None:
    assert marker_line(TODAY) == "added by Glovebox 2026-12-21"
    assert is_marker_line("added by Glovebox 2026-12-21")
    for bad in (
        "added by Glovebox 2026-13-21",
        "added by Glovebox 2026-12-21 ",
        " added by Glovebox 2026-12-21",
        "Added by Glovebox 2026-12-21",
        "added by Glovebox 2026-12-2",
        "added by Glovebox ٢٠٢٦-١٢-٢١",
    ):
        assert not is_marker_line(bad)
    assert note_markers("my own note\nadded by Glovebox 2026-12-21\nadded by Glovebox soon") == 1
    assert note_markers(None) == 0


def test_the_report_refuses_text_that_is_not_a_fixed_word() -> None:
    report = Report(io.StringIO())

    for text in ("Alice Example", "a@example.test", "+15550100", "", "Yes"):
        with pytest.raises(ValueError, match="not a fixed word"):
            report.line("key", text)


def test_containers_that_cannot_be_listed_leave_the_guard_closed() -> None:
    backend = world()
    backend.containers_failure = Failure("default_container_unknown")

    result = run(backend)

    assert result.status == 1
    assert result.lines["guard"] == "refused"
    assert result.lines["guard_reason"] == "containers_unreadable"
    assert result.lines["containers_failure"] == "default_container_unknown"
    assert backend.saves == []


@pytest.mark.parametrize("command", ["read", "run", "merge-check"])
def test_an_exception_outside_a_step_prints_no_text_of_its_own(command: str) -> None:
    backend = world()
    backend.crash_on_containers = "SENTINEL-ERROR-TEXT"

    result = probe(backend, command, *(["--container", TEST] if command != "read" else []))

    assert result.status == 1
    assert result.lines["probe_failure"] == "exception"
    assert_only_fixed_text(result)
    assert backend.saves == []


def test_a_cast_that_is_too_short_is_an_exception_and_nothing_is_written(tmp_path: Path) -> None:
    short = tmp_path / "cast.json"
    short.write_text('{"people": []}')
    backend = world()
    out = io.StringIO()
    context = Context(lambda: backend, out, True, lambda prompt: "y", TODAY, "local", 15, short)

    assert main(["run", "--container", TEST], context) == 1
    assert backend.saves == []


def test_a_card_that_the_backend_raises_on_is_a_failure_line_not_a_crash() -> None:
    backend = world()
    backend.crash_on_save = "SENTINEL-ERROR-TEXT"

    result = run(backend)

    assert result.lines["note_failure"] == "exception"
    assert "SENTINEL" not in result.text


# -- the script and the packaging


def test_the_script_without_pyobjc_says_so_and_exits_one() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "read"], capture_output=True, text=True, timeout=60
    )

    if sys.platform == "darwin":
        pytest.skip("the framework may be installed here")
    assert result.returncode == 1
    assert "framework_available: no" in result.stdout
    assert result.stderr == ""


def test_the_script_describes_itself() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0
    assert "merge-check" in result.stdout


def loaded_modules(module: str) -> set[str]:
    """The modules a fresh interpreter has loaded after importing `module`."""
    code = f"import sys, {module}\nprint('\\n'.join(sys.modules))\n"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=True
    )
    return set(result.stdout.split())


def test_the_gate_never_imports_the_contacts_package() -> None:
    assert not {m for m in loaded_modules("glovebox.server") if m.startswith("glovebox.contacts")}


def test_the_commands_load_the_book_seam_but_never_the_probe_or_the_framework() -> None:
    loaded = loaded_modules("glovebox.cli")

    assert "glovebox.contacts.book" in loaded
    probe_side = {
        "glovebox.contacts.framework",
        "glovebox.contacts.probe",
        "glovebox.contacts.probe_model",
        "glovebox.contacts.probe_commands",
        "glovebox.contacts.probe_framework",
        "glovebox.contacts.probe_writes",
        "glovebox.contacts.updater",
        "Contacts",
        "objc",
    }
    assert not probe_side & loaded
