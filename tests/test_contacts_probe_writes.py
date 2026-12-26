"""The write part of the Contacts probe (GLB-4.01), over the fake framework: the three updates of
a card that exists, a card with no name in a group, one card out of a group, and the cards the
operator edits or merges by hand. The real framework is the operator's run on the mini.
"""

from typing import Any

import pytest

from glovebox.contacts.guard import GuardRefused
from glovebox.contacts.probe import Writer, find_owned
from glovebox.contacts.probe_model import (
    AppendPhone,
    CardRecord,
    DeleteCard,
    RemoveMember,
    load_cast,
    owner_name,
)
from glovebox.contacts.probe_writes import EXTRA_NUMBER
from tests.contacts_fake import FakeBackend
from tests.test_contacts_probe import (
    CAST,
    CLOUD,
    PEOPLE,
    TEST,
    Result,
    assert_only_fixed_text,
    probe,
    world,
)

TOKEN = "0a1b2c3d"
OWNER = owner_name(TOKEN)


def write_run(backend: FakeBackend, **options: Any) -> Result:
    return probe(backend, "write-run", "--container", TEST, **options)


def write_setup(backend: FakeBackend, **options: Any) -> Result:
    return probe(backend, "write-setup", "--container", TEST, **options)


def write_check(backend: FakeBackend, card: str, **options: Any) -> Result:
    return probe(backend, "write-check", "--container", TEST, "--card", card, **options)


def hand_card_id(backend: FakeBackend) -> str:
    given, family = PEOPLE[0]
    (found,) = [c for c in backend.containers_by_id[TEST].cards.values() if c.given == given]
    assert found.family == family
    return found.identifier


def hand_edited(backend: FakeBackend) -> str:
    """The card of `write-setup` after the operator gave it a note, a photo and an address."""
    identifier = hand_card_id(backend)
    backend.hand_edit(TEST, identifier, note="SENTINEL-NOTE", postal=1, image=1)
    return identifier


def merged(backend: FakeBackend) -> Result:
    result = probe(backend, "merge-setup", "--container", TEST)
    backend.merge(TEST, *PEOPLE[4], into_one=True)
    return result


def lines_with(result: Result, prefix: str) -> dict[str, str]:
    return {key: value for key, value in result.lines.items() if key.startswith(prefix)}


# -- write-run: what it prints when everything works


def test_a_run_with_everything_working_answers_every_question_and_leaves_nothing() -> None:
    backend = world()
    backend.seed(TEST, *PEOPLE[0])

    result = write_run(backend)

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
        "plain_card_save": "yes",
        "plain_marker_already_there": "no",
        "plain_number_save": "yes",
        "plain_number_phones_before": "1",
        "plain_number_phones_after": "2",
        "plain_number_others_unchanged": "yes",
        "plain_number_readback": "change_only",
        "plain_date_save": "yes",
        "plain_date_dates_before": "1",
        "plain_date_dates_after": "2",
        "plain_date_others_unchanged": "yes",
        "plain_date_readback": "change_only",
        "plain_hint_write_save": "yes",
        "plain_hint_write_relations_before": "1",
        "plain_hint_write_relations_after": "2",
        "plain_hint_write_others_unchanged": "yes",
        "plain_hint_write_readback": "change_only",
        "plain_hint_remove_save": "yes",
        "plain_hint_remove_relations_before": "2",
        "plain_hint_remove_relations_after": "1",
        "plain_hint_remove_others_unchanged": "yes",
        "plain_hint_remove_readback": "change_only",
        "plain_hint_card_as_before": "yes",
        "nameless_save": "yes",
        "nameless_card_found": "yes",
        "nameless_group_found": "yes",
        "nameless_name_empty": "yes",
        "nameless_phone_kept": "yes",
        "nameless_members_after_save": "1",
        "leave_setup_save": "yes",
        "leave_members_before": "2",
        "leave_save": "yes",
        "leave_members_after": "1",
        "leave_card_left_the_group": "yes",
        "leave_other_card_stayed": "yes",
        "leave_cards_kept": "yes",
        "cleanup_save": "yes",
        "cards_before": "1",
        "cards_after": "1",
        "groups_before": "0",
        "groups_after": "0",
    }
    assert backend.group_names(TEST) == []
    assert_only_fixed_text(result)


def test_every_save_of_the_write_run_names_the_test_container_and_no_cloud_card_is_read() -> None:
    backend = world()
    cloud_before = backend.card_count(CLOUD)

    write_run(backend)

    assert backend.saves
    assert {request.container for request in backend.saves} == {TEST}
    assert CLOUD not in backend.card_reads
    assert backend.card_count(CLOUD) == cloud_before


def test_the_write_run_needs_a_terminal_and_a_y() -> None:
    backend = world()

    refused = write_run(backend, interactive=False)
    declined = write_run(backend, answers=("n",))

    assert refused.lines["write"] == "refused_not_a_terminal"
    assert declined.lines["write"] == "declined"
    assert backend.saves == []


def test_a_container_of_more_than_fifty_cards_gets_no_write() -> None:
    backend = world()

    result = probe(backend, "write-run", "--container", CLOUD)

    assert result.status == 1
    assert result.lines["guard"] == "refused"
    assert backend.saves == []


# -- what each answer says when the framework does something else


def test_an_update_the_framework_refuses_gives_its_error_number_and_no_change() -> None:
    backend = world(update_policy="refused_with_note")
    probe(backend, "merge-setup", "--container", TEST)
    backend.merge(TEST, *PEOPLE[4], into_one=True)
    assert backend.card(TEST, next(iter(backend.containers_by_id[TEST].cards))).note

    result = write_check(backend, "merged")

    assert result.lines["merged_number_save"] == "no"
    assert result.lines["merged_number_save_failure"] == "other"
    assert result.lines["merged_number_save_error_code"] == "134092"
    assert result.lines["merged_number_phones_before"] == result.lines["merged_number_phones_after"]
    assert result.lines["merged_number_readback"] == "no_change"
    assert result.lines["merged_hint_write_save_error_code"] == "134092"
    assert result.lines["merged_hint_remove"] == "not_needed"
    assert_only_fixed_text(result)


@pytest.mark.parametrize(
    ("policy", "readback"),
    [("drops_postal", "other_fields_changed"), ("drops_image", "other_fields_changed")],
)
def test_an_update_that_loses_the_postal_address_or_the_photo_is_not_change_only(
    policy: str, readback: str
) -> None:
    backend = world(update_policy=policy)
    write_setup(backend)
    hand_edited(backend)

    result = write_check(backend, "hand")

    assert result.lines["hand_number_save"] == "yes"
    assert result.lines["hand_number_others_unchanged"] == "no"
    assert result.lines["hand_number_readback"] == readback


def test_a_hint_that_comes_back_with_its_label_but_not_its_name_is_not_change_only() -> None:
    backend = world(update_policy="drops_hint_name")

    result = write_run(backend)

    assert result.lines["plain_hint_write_save"] == "yes"
    assert result.lines["plain_hint_write_readback"] == "wrong_change"
    assert result.lines["plain_hint_remove_save"] == "yes"
    assert result.lines["plain_hint_card_as_before"] == "yes"


def test_an_update_that_saves_and_changes_nothing_is_said_so() -> None:
    backend = world(update_policy="noop")

    result = write_run(backend)

    assert result.lines["plain_number_save"] == "yes"
    assert result.lines["plain_number_readback"] == "no_change"
    assert result.lines["plain_hint_write_readback"] == "no_change"
    assert result.lines["plain_hint_remove"] == "not_needed"
    assert "plain_hint_card_as_before" not in result.lines


def test_a_card_with_no_name_that_cannot_be_saved_says_so_and_the_rest_carries_on() -> None:
    backend = world(nameless_policy="save_error")

    result = write_run(backend)

    assert result.lines["nameless_save"] == "no"
    assert result.lines["nameless_save_failure"] == "validation_multiple"
    assert result.lines["nameless_save_error_code"] == "300"
    assert "nameless_card_found" not in result.lines
    assert result.lines["leave_save"] == "yes"
    assert result.lines["cards_after"] == result.lines["cards_before"]


def test_taking_a_card_out_of_a_group_that_is_not_there_is_a_failure_line() -> None:
    backend = world()
    probe(backend, "write-run", "--container", TEST)
    writer = Writer(backend, TEST, load_cast(CAST), None)

    with pytest.raises(GuardRefused) as refused:
        writer.save([RemoveMember("card-nobody-made", "group-nobody-made")])

    assert refused.value.reason == "not_proven_ours"


# -- write-setup and write-check: the card edited by hand and the card merged by hand


def test_setup_adds_a_card_to_edit_and_a_card_with_no_name_and_says_what_is_next() -> None:
    backend = world()

    result = write_setup(backend)

    assert result.status == 0
    assert result.lines["hand_card_save"] == "yes"
    assert result.lines["nameless_save"] == "yes"
    assert (
        result.lines["next_step"]
        == "add_a_note_a_photo_and_a_postal_address_by_hand_then_run_write_check"
    )
    assert backend.card_count(TEST) == 2
    assert len(backend.group_names(TEST)) == 1
    assert_only_fixed_text(result)


def test_setup_does_not_add_a_second_hand_card() -> None:
    backend = world()
    write_setup(backend)

    result = write_setup(backend)

    assert result.status == 1
    assert result.lines["hand_card_present"] == "1"
    assert backend.card_count(TEST) == 2


def test_setup_needs_a_terminal_and_a_y() -> None:
    backend = world()

    assert write_setup(backend, interactive=False).lines["write"] == "refused_not_a_terminal"
    assert write_setup(backend, answers=("n",)).lines["write"] == "declined"
    assert backend.saves == []


def test_the_three_updates_on_the_hand_edited_card_keep_its_photo_and_postal_address() -> None:
    backend = world()
    write_setup(backend)
    identifier = hand_edited(backend)

    result = write_check(backend, "hand")

    assert result.status == 0
    assert result.lines["hand_card_records"] == "1"
    for update in ("number", "date", "hint_write", "hint_remove"):
        assert result.lines[f"hand_{update}_save"] == "yes"
        assert result.lines[f"hand_{update}_readback"] == "change_only"
        assert result.lines[f"hand_{update}_others_unchanged"] == "yes"
    assert result.lines["hand_hint_card_as_before"] == "yes"
    assert result.lines["next_step"] == "look_at_the_card_in_contacts_then_run_cleanup"
    card = backend.card(TEST, identifier)
    assert (card.postal_addresses, card.images, card.note) == (1, 1, "SENTINEL-NOTE")
    assert_only_fixed_text(result)


def test_the_hand_card_that_is_not_there_is_one_fixed_line() -> None:
    result = write_check(world(), "hand")

    assert result.status == 1
    assert result.lines["write_check"] == "no_card_found"


def test_the_updates_on_a_card_merged_by_hand_say_that_the_marker_was_already_there() -> None:
    backend = world()
    merged(backend)

    result = write_check(backend, "merged")

    assert result.status == 0
    assert result.lines["merged_card_records"] == "1"
    assert result.lines["merged_marker_already_there"] == "yes"
    assert result.lines["merged_date_save"] == "yes"
    assert result.lines["merged_date_readback"] == "change_only"
    labels = {
        found.label
        for card in backend.containers_by_id[TEST].cards.values()
        for found in card.dates
    }
    assert "Glovebox probe" in labels


def test_cards_not_yet_merged_are_not_updated() -> None:
    backend = world()
    probe(backend, "merge-setup", "--container", TEST)
    saves = len(backend.saves)

    result = write_check(backend, "merged")

    assert result.status == 1
    assert result.lines["merged_card_records"] == "2"
    assert result.lines["write_check"] == "not_one_record"
    assert len(backend.saves) == saves


def test_a_card_the_probe_cannot_prove_it_made_is_not_updated() -> None:
    backend = world()
    merged(backend)
    for card in backend.containers_by_id[TEST].cards.values():
        card.organization = "SENTINEL-COMPANY"
    saves = len(backend.saves)

    result = write_check(backend, "merged")

    assert result.status == 1
    assert result.lines["write_check"] == "not_proven_ours"
    assert len(backend.saves) == saves


def test_a_check_needs_a_terminal_and_a_y() -> None:
    backend = world()
    write_setup(backend)
    saves = len(backend.saves)

    assert (
        write_check(backend, "hand", interactive=False).lines["write"] == "refused_not_a_terminal"
    )
    assert write_check(backend, "hand", answers=("n",)).lines["write"] == "declined"
    assert len(backend.saves) == saves


def test_cleanup_removes_what_setup_left_the_nameless_card_and_its_group_included() -> None:
    backend = world()
    write_setup(backend)

    result = probe(backend, "cleanup", "--container", TEST)

    assert result.status == 0
    assert result.lines["cleanup_cards"] == "2"
    assert result.lines["cleanup_groups"] == "1"
    assert backend.card_count(TEST) == 0
    assert backend.group_names(TEST) == []


# -- ownership: only what the probe can prove it made is changed


def card(
    identifier: str, given: str = "", family: str = "", organization: str = "", department: str = ""
) -> CardRecord:
    return CardRecord(identifier, given, family, organization=organization, department=department)


def test_a_card_with_no_name_is_the_probes_only_with_its_proof_in_the_department() -> None:
    cast = load_cast(CAST)
    cards = [
        card("proven", department=OWNER),
        card("stranger"),
        card("company", organization="SENTINEL-COMPANY", department=OWNER),
        card("named_stranger", "SENTINEL-GIVEN", "SENTINEL-FAMILY", department=OWNER),
        card("other_token", department=owner_name("ffffffff")),
    ]

    owned = find_owned(cards, [], cast, TOKEN)

    assert owned.cards == ("proven",)
    assert owned.skipped_cards == 2  # the company and the named stranger look like the probe's


def test_a_card_named_like_the_cast_with_the_proof_in_the_department_is_the_probes() -> None:
    given, family = PEOPLE[1]

    owned = find_owned([card("c1", given, family, department=OWNER)], [], load_cast(CAST), TOKEN)

    assert owned.cards == ("c1",)


def test_the_writer_changes_and_deletes_no_card_it_cannot_prove_it_made() -> None:
    backend = world()
    stranger = backend.seed(TEST, *PEOPLE[0], organization="SENTINEL-COMPANY")
    writer = Writer(backend, TEST, load_cast(CAST), None)

    for operation in (AppendPhone(stranger, EXTRA_NUMBER), DeleteCard(stranger)):
        with pytest.raises(GuardRefused):
            writer.save([operation])

    assert backend.saves == []


def test_a_card_with_no_name_made_by_a_save_is_found_as_the_probes_own() -> None:
    backend = world()
    write_setup(backend)

    owned = Writer(backend, TEST, load_cast(CAST), None).owned()

    assert len(owned.cards) == 2
    assert len(owned.groups) == 1
    assert owned.skipped_cards == owned.skipped_groups == 0
