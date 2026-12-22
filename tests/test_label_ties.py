"""The write of `label suggest --contacts` (GLB-3.06): labels and the ties found beside them, in
one transaction, with no reconciliation recorded. Nothing here reads Contacts; every identity and
name is fictional.
"""

from pathlib import Path

import pytest

from glovebox.access import GATE_ORIGIN, Access, AccessError, LabelTie

BOB = "+4915550101"
BOB_LID = "98765432101234@lid"
CARA_LID = "98765432105678@lid"


@pytest.fixture
def access(tmp_path: Path) -> Access:
    return Access(tmp_path / "glovebox.db")


def test_labels_and_their_ties_are_written_together_with_the_origin_gate(access: Access) -> None:
    written, tied = access.write_contact_labels_with_ties(
        [(BOB, "Bob Sample"), (BOB_LID, "Bob Sample")],
        [LabelTie(BOB_LID, BOB, "Bob Sample")],
        insert_only=True,
    )

    assert (written, tied) == ([BOB, BOB_LID], 1)
    assert access.contact_ties() == [(BOB_LID, BOB)]
    assert {origin for _, _, origin in access.contact_label_origins()} == {GATE_ORIGIN}


def test_the_write_records_no_reconciliation(access: Access) -> None:
    access.write_contact_labels_with_ties(
        [(BOB_LID, "Bob Sample")], [LabelTie(BOB_LID, BOB, "Bob Sample")], insert_only=True
    )

    assert access.last_reconciliation() is None


def test_a_label_that_was_there_before_gets_its_tie_with_the_label_it_has(access: Access) -> None:
    access.set_contact_label(BOB_LID, "Bobby")

    written, tied = access.write_contact_labels_with_ties(
        [], [LabelTie(BOB_LID, BOB, "Bobby")], insert_only=True
    )

    assert (written, tied) == ([], 1)
    assert access.contact_labels() == [(BOB_LID, "Bobby")]


def test_a_tie_is_left_out_when_the_identity_has_another_label_by_the_time_of_the_write(
    access: Access,
) -> None:
    access.set_contact_label(BOB_LID, "Boss")

    written, tied = access.write_contact_labels_with_ties(
        [(BOB_LID, "Bob Sample"), (BOB, "Bob Sample")],
        [LabelTie(BOB_LID, BOB, "Bob Sample")],
        insert_only=True,
    )

    assert (written, tied) == ([BOB], 0)
    assert access.contact_labels() == [(BOB, "Bob Sample"), (BOB_LID, "Boss")]
    assert access.contact_ties() == []


def test_a_tie_written_twice_is_one_tie(access: Access) -> None:
    pairs = [(BOB_LID, "Bob Sample")]
    ties = [LabelTie(BOB_LID, BOB, "Bob Sample")]
    access.write_contact_labels_with_ties(pairs, ties, insert_only=True)

    assert access.write_contact_labels_with_ties(pairs, ties, insert_only=True) == ([], 0)
    assert access.contact_ties() == [(BOB_LID, BOB)]


def test_a_second_card_identity_is_a_second_tie(access: Access) -> None:
    access.write_contact_labels_with_ties(
        [(BOB_LID, "Bob Sample")], [LabelTie(BOB_LID, BOB, "Bob Sample")], insert_only=True
    )

    access.write_contact_labels_with_ties(
        [], [LabelTie(BOB_LID, "+4915550199", "Bob Sample")], insert_only=True
    )

    assert access.contact_ties() == [(BOB_LID, BOB), (BOB_LID, "+4915550199")]


def test_a_line_that_breaks_the_label_rule_writes_nothing_and_no_tie(access: Access) -> None:
    with pytest.raises(AccessError):
        access.write_contact_labels_with_ties(
            [(BOB_LID, "Bob Sample"), (CARA_LID, "not/a label")],
            [LabelTie(BOB_LID, BOB, "Bob Sample")],
            insert_only=True,
        )

    assert access.contact_labels() == []
    assert access.contact_ties() == []


def test_a_tie_that_is_malformed_writes_nothing(access: Access) -> None:
    with pytest.raises(AccessError):
        access.write_contact_labels_with_ties(
            [(BOB_LID, "Bob Sample")], [LabelTie(BOB_LID, "", "Bob Sample")], insert_only=True
        )

    assert access.contact_labels() == []
