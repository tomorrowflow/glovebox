"""Origin, ties and the reconciliation write of the gate's database (GLB-3.03).

Every label has an origin, `gate` or `contacts`; a tie records that a messenger-only identity
belonged to the same chat as a card identity; one write applies a whole reconciliation or none
of it. Nothing here reads Contacts: the write takes what a plan would hand it, over the
fictional cast. The gate's read path reads neither addition (`test_the_read_path_...`).
"""

import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from glovebox import db
from glovebox.access import (
    Access,
    AccessError,
    LabelChange,
    LabelsChanged,
    LabelTie,
    Reconciled,
)
from glovebox.labels import contact_digest
from tests.client import LIST_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate, operator
from tests.test_gate import write_fixture

SCHEMA_BEFORE = Path(__file__).with_name("schema_before_origin.sql")
SRC = Path(db.__file__).parent

BOB = "+4915550101"
BOB_JID = "4915550101@s.whatsapp.net"
BOB_LID = "98765432101234@lid"
ELLA = "ella@example.test"
CARA = "+4915550102"
DAVE = "dave@example.test"
KEY = bytes(range(32))
THEN = datetime(2026, 12, 20, 18, 4, tzinfo=UTC)
NOW = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)


def old_database(path: Path, labels: dict[str, str]) -> None:
    """A database of the schema before origins, holding `labels` (identity to label)."""
    with closing(sqlite3.connect(path)) as database, database:
        database.executescript(SCHEMA_BEFORE.read_text())
        database.execute("insert into meta (key, value) values ('handle_key', ?)", (KEY.hex(),))
        for identity, label in labels.items():
            database.execute(
                "insert into contact_labels (identity, digest, label) values (?, ?, ?)",
                (identity, contact_digest(KEY, identity), label),
            )


def rows(path: Path, sql: str, *parameters: object) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as database:
        return database.execute(sql, parameters).fetchall()


def origins(path: Path) -> dict[str, str]:
    return dict(rows(path, "select identity, origin from contact_labels"))


def labels(path: Path) -> dict[str, str]:
    return dict(Access(path).contact_labels())


def reconciled(at: datetime = NOW, containers: int = 1, cards: int = 40) -> Reconciled:
    return Reconciled(at=at, containers=containers, cards=cards)


@pytest.fixture
def gate_db(tmp_path: Path) -> Path:
    path = tmp_path / "glovebox.db"
    Access(path)
    return path


# --- the migration -------------------------------------------------------------------------


def test_a_database_of_the_present_schema_opens_with_every_label_in_the_gate_origin(
    tmp_path: Path,
) -> None:
    path = tmp_path / "glovebox.db"
    old_database(path, {BOB: "Bob Sample", BOB_JID: "Bob Sample", ELLA: "Ella"})
    before = rows(path, "select identity, digest, label from contact_labels order by identity")

    access = Access(path)

    assert origins(path) == {BOB: "gate", BOB_JID: "gate", ELLA: "gate"}
    assert (
        rows(path, "select identity, digest, label from contact_labels order by identity") == before
    )
    assert access.contact_labels() == [(BOB, "Bob Sample"), (BOB_JID, "Bob Sample"), (ELLA, "Ella")]
    assert access.contact_ties() == []
    assert access.last_reconciliation() is None


def test_opening_a_migrated_database_again_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "glovebox.db"
    old_database(path, {ELLA: "Ella"})
    Access(path)
    Access(path).apply_reconciliation(
        [LabelChange(ELLA, expected="Ella", label="Ella", origin="contacts")], [], reconciled()
    )

    Access(path)

    assert origins(path) == {ELLA: "contacts"}
    assert Access(path).last_reconciliation() == reconciled()


def test_a_migrated_database_has_the_columns_and_tables_of_a_new_one(tmp_path: Path) -> None:
    migrated = tmp_path / "migrated.db"
    old_database(migrated, {ELLA: "Ella"})
    Access(migrated)
    fresh = tmp_path / "fresh.db"
    Access(fresh)

    def shape(path: Path) -> list[tuple[str, str, str]]:
        found = []
        for (table,) in rows(path, "select name from sqlite_master where type = 'table'"):
            found += [
                (table, row[1], f"{row[2]} {row[3]} {row[4]}")
                for row in rows(path, f"pragma table_info({table})")
            ]
        return sorted(found)

    assert shape(migrated) == shape(fresh)


def test_the_operator_line_lists_a_migrated_database_as_it_did(tmp_path: Path) -> None:
    path = tmp_path / "glovebox.db"
    old_database(path, {BOB: "Bob Sample", ELLA: "Ella"})

    listed = operator(path, "label", "list")

    assert listed.returncode == 0, listed.stderr
    assert listed.stdout == f"{BOB}\tBob Sample\n{ELLA}\tElla\n"


@pytest.mark.anyio
async def test_the_gate_serves_a_migrated_database_as_before(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    old_database(tmp_path / "glovebox.db", {ELLA: "Ella Aaltonen"})
    fixture = write_fixture(
        tmp_path / "mail.json",
        {
            "account": "alice@example.test",
            "messages": [
                {
                    "id": "m1",
                    "from": "Someone <ella@example.test>",
                    "thread": "m1",
                    "received": "2026-01-05T09:00:00Z",
                    "read": False,
                    "subject": "Subject",
                    "body": "Body",
                }
            ],
        },
    )

    with start_gate(mail_fixture=fixture) as gate:
        served = await served_labels(gate)

    assert served == ["Ella Aaltonen"]


async def served_labels(gate: RunningGate) -> list[str | None]:
    async with agent_client(gate) as client:
        result = await client.call_tool(LIST_TOOL, {})
    structured = result.structured_content
    assert structured is not None
    return [item["sender_label"] for item in structured["items"]]


def test_the_read_path_names_neither_origin_nor_ties() -> None:
    """Only the schema, the operator's writes and its listing name the two additions: the
    store, the query and the output (what an agent is served) and the commands that read the
    database read-only do not. The operator's reconciliation (`contacts/plan.py` and
    `contacts/reconcile.py`, GLB-3.04, which the gate never imports) is one of the writers, and
    so is the operator's `label suggest` (`suggest/command.py`, GLB-3.06: the counts of the
    reconciliation and the ties it writes), and `contacts duplicates`
    (`contacts/duplicates_command.py`, GLB-3.08) reads the ties; so does the sync's gate to
    Contacts (`contacts/outward.py` and `contacts/hardlinks.py`, GLB-4.04), a sidecar the gate
    never imports."""
    names = re.compile(r"contact_labels\.origin|contact_ties|\breconciliation\b|\borigin\b.*label")
    operator_side = {
        "db.py",
        "access.py",
        "cli.py",
        "plan.py",
        "reconcile.py",
        "command.py",
        "duplicates_command.py",
        "outward.py",
        "hardlinks.py",
    }
    found = {
        path.name: sorted(set(names.findall(text)))
        for path in SRC.rglob("*.py")
        if path.name not in operator_side and (text := path.read_text())
    }

    assert {name: hits for name, hits in found.items() if hits} == {}


# --- the write -----------------------------------------------------------------------------


def test_one_write_adds_changes_removes_and_sets_origins_ties_and_the_time(
    gate_db: Path,
) -> None:
    access = Access(gate_db)
    access.set_contact_labels(
        [(BOB, "Bobby"), (CARA, "Cara"), (DAVE, "Dave"), (BOB_JID, "Bobby"), (ELLA, "Ella")]
    )

    access.apply_reconciliation(
        [
            LabelChange("eve@example.test", expected=None, label="Eve Added", origin="contacts"),
            LabelChange(BOB, expected="Bobby", label="Bob Sample", origin="contacts"),
            LabelChange(CARA, expected="Cara", label="Cara", origin="contacts"),
            LabelChange(DAVE, expected="Dave", label=None),
            LabelChange(BOB_LID, expected=None, label="Bob Sample", origin="contacts"),
        ],
        [LabelTie(BOB_LID, BOB, "Bob Sample")],
        reconciled(),
    )

    assert access.contact_ties() == [(BOB_LID, BOB)]
    assert labels(gate_db) == {
        BOB_LID: "Bob Sample",
        "eve@example.test": "Eve Added",
        BOB: "Bob Sample",
        CARA: "Cara",
        BOB_JID: "Bobby",
        ELLA: "Ella",
    }
    assert origins(gate_db) == {
        BOB_LID: "contacts",
        "eve@example.test": "contacts",
        BOB: "contacts",
        CARA: "contacts",
        BOB_JID: "gate",
        ELLA: "gate",
    }
    assert access.last_reconciliation() == reconciled()


def test_a_tie_needs_a_labeled_identity_and_a_label_that_goes_takes_its_ties_along(
    gate_db: Path,
) -> None:
    access = Access(gate_db)
    access.apply_reconciliation(
        [
            LabelChange(BOB, expected=None, label="Bob Sample", origin="contacts"),
            LabelChange(BOB_LID, expected=None, label="Bob Sample", origin="contacts"),
        ],
        [LabelTie(BOB_LID, BOB, "Bob Sample")],
        reconciled(),
    )
    assert access.contact_ties() == [(BOB_LID, BOB)]

    access.apply_reconciliation(
        [LabelChange(BOB_LID, expected="Bob Sample", label=None)], [], reconciled(NOW, 1, 41)
    )
    assert access.contact_ties() == []

    with pytest.raises(AccessError):
        access.apply_reconciliation(
            [], [LabelTie("98765432109999@lid", BOB, "Bob Sample")], reconciled()
        )
    assert access.contact_ties() == []


def test_removing_a_label_by_hand_takes_its_ties_along(gate_db: Path) -> None:
    access = Access(gate_db)
    access.apply_reconciliation(
        [LabelChange(BOB_LID, expected=None, label="Bob Sample", origin="gate")],
        [LabelTie(BOB_LID, BOB, "Bob Sample")],
        reconciled(),
    )

    assert access.remove_contact_label(BOB_LID)

    assert access.contact_ties() == []


def test_a_tie_written_twice_is_one_tie(gate_db: Path) -> None:
    access = Access(gate_db)
    change = [LabelChange(BOB_LID, expected=None, label="Bob Sample", origin="gate")]
    tie = LabelTie(BOB_LID, BOB, "Bob Sample")
    access.apply_reconciliation(change, [tie, tie], reconciled())
    access.apply_reconciliation([], [tie, LabelTie(BOB_LID, CARA, "Bob Sample")], reconciled())

    assert access.contact_ties() == [(BOB_LID, BOB), (BOB_LID, CARA)]


def bob_lid_labeled_gate(gate_db: Path) -> Access:
    """A gate where BOB_LID has the label "Bob Sample", as a plan of ties saw it."""
    access = Access(gate_db)
    access.set_contact_labels([(BOB_LID, "Bob Sample")])
    return access


def reconcile_while_another_command_holds_the_lock(
    gate_db: Path,
    access: Access,
    changes: list[LabelChange],
    ties: list[LabelTie],
    identity: str,
    new_label: str,
) -> BaseException | None:
    """Start the write while another command holds the write lock, let that command relabel
    `identity` and commit, and return what the write raised (None if it went through)."""
    outcome: list[BaseException | None] = []

    def reconcile() -> None:
        try:
            access.apply_reconciliation(changes, ties, reconciled())
            outcome.append(None)
        except BaseException as error:
            outcome.append(error)

    with db.transaction(gate_db) as database:
        writer = threading.Thread(target=reconcile)
        writer.start()
        time.sleep(0.3)  # the writer is waiting for the lock, or about to
        database.execute(
            "update contact_labels set label = ? where identity = ?", (new_label, identity)
        )
    writer.join(timeout=30)

    assert not writer.is_alive()
    assert len(outcome) == 1
    return outcome[0]


@pytest.mark.parametrize(
    ("meanwhile", "left"),
    [
        (("label", "add", "--contact", BOB_LID, "--label", "Robert"), {BOB_LID: "Robert"}),
        (("label", "remove", "--contact", BOB_LID), {}),
    ],
    ids=["relabeled", "removed"],
)
def test_a_tie_only_plan_does_not_commit_against_a_label_that_changed_after_planning(
    gate_db: Path, meanwhile: tuple[str, ...], left: dict[str, str]
) -> None:
    access = bob_lid_labeled_gate(gate_db)
    plan = [LabelTie(BOB_LID, BOB, "Bob Sample")]

    operator(gate_db, *meanwhile)
    with pytest.raises(LabelsChanged):
        access.apply_reconciliation([], plan, reconciled())

    assert access.contact_ties() == []
    assert labels(gate_db) == left
    assert access.last_reconciliation() is None


def test_a_tie_only_plan_that_still_holds_is_written(gate_db: Path) -> None:
    access = bob_lid_labeled_gate(gate_db)

    access.apply_reconciliation([], [LabelTie(BOB_LID, BOB, "Bob Sample")], reconciled())

    assert access.contact_ties() == [(BOB_LID, BOB)]
    assert access.last_reconciliation() == reconciled()


def test_a_tie_only_plan_waiting_for_the_lock_sees_the_label_that_landed_first(
    gate_db: Path,
) -> None:
    access = bob_lid_labeled_gate(gate_db)

    outcome = reconcile_while_another_command_holds_the_lock(
        gate_db, access, [], [LabelTie(BOB_LID, BOB, "Bob Sample")], BOB_LID, "Robert"
    )

    assert isinstance(outcome, LabelsChanged)
    assert access.contact_ties() == []
    assert access.last_reconciliation() is None


def test_a_tie_must_carry_the_label_its_identity_ends_with(gate_db: Path) -> None:
    access = bob_lid_labeled_gate(gate_db)

    with pytest.raises(LabelsChanged):
        access.apply_reconciliation(
            [LabelChange(BOB_LID, expected="Bob Sample", label="Bob S", origin="contacts")],
            [LabelTie(BOB_LID, BOB, "Bob Sample")],
            reconciled(),
        )

    assert labels(gate_db) == {BOB_LID: "Bob Sample"}
    assert access.contact_ties() == []


def test_a_line_that_expects_an_origin_is_refused_when_the_same_label_changed_owner(
    gate_db: Path,
) -> None:
    access = Access(gate_db)
    access.set_contact_labels([(BOB, "Bob"), (ELLA, "Ella")])  # the origin `gate`
    expected_from_contacts = LabelChange(
        BOB, expected="Bob", label=None, origin="contacts", expected_origin="contacts"
    )

    with pytest.raises(LabelsChanged):
        access.apply_reconciliation(
            [LabelChange(ELLA, "Ella", "Ella Aaltonen", "contacts"), expected_from_contacts],
            [],
            reconciled(),
        )

    assert access.contact_label_origins() == [(BOB, "Bob", "gate"), (ELLA, "Ella", "gate")]
    assert access.last_reconciliation() is None


def test_a_line_that_expects_the_origin_the_label_has_is_written(gate_db: Path) -> None:
    access = Access(gate_db)
    access.set_contact_label(BOB, "Bob")

    access.apply_reconciliation(
        [LabelChange(BOB, "Bob", "Bob", "contacts", expected_origin="gate")], [], reconciled()
    )

    assert access.contact_label_origins() == [(BOB, "Bob", "contacts")]


def test_a_label_that_is_not_what_the_plan_saw_refuses_the_whole_write(gate_db: Path) -> None:
    access = Access(gate_db)
    access.set_contact_labels([(BOB, "Bob"), (ELLA, "Ella")])

    with pytest.raises(LabelsChanged):
        access.apply_reconciliation(
            [
                LabelChange(DAVE, expected=None, label="Dave Added", origin="contacts"),
                LabelChange(BOB, expected="Bob", label="Bob Sample", origin="contacts"),
                LabelChange(ELLA, expected="Eli", label="Ella Aaltonen", origin="contacts"),
            ],
            [LabelTie(BOB_LID, BOB, "Bob Sample")],
            reconciled(),
        )

    assert labels(gate_db) == {BOB: "Bob", ELLA: "Ella"}
    assert origins(gate_db) == {BOB: "gate", ELLA: "gate"}
    assert access.contact_ties() == []
    assert access.last_reconciliation() is None


@pytest.mark.parametrize(
    ("change", "unchanged"),
    [
        (LabelChange(DAVE, expected=None, label="Dave"), "an addition of an identity that has one"),
        (LabelChange(BOB, expected="Bob", label="Rob"), "a change of an identity that changed"),
        (LabelChange(BOB, expected="Bob", label=None), "a removal of an identity that is gone"),
        (LabelChange(ELLA, expected="Ella", label="Ella"), "an origin of an identity that is gone"),
    ],
)
def test_every_kind_of_line_checks_its_precondition(
    gate_db: Path, change: LabelChange, unchanged: str
) -> None:
    access = Access(gate_db)
    # The plan saw BOB as "Bob", ELLA as "Ella" and DAVE as none; now DAVE has "Existing", BOB
    # has "Bobby" and ELLA has none.
    access.set_contact_labels([(BOB, "Bobby"), (DAVE, "Existing")])
    sibling = LabelChange(CARA, expected=None, label="Cara", origin="contacts")

    with pytest.raises(LabelsChanged):
        access.apply_reconciliation([sibling, change], [], reconciled())

    assert labels(gate_db) == {BOB: "Bobby", DAVE: "Existing"}, unchanged
    assert access.last_reconciliation() is None


def test_a_line_that_breaks_the_label_rule_writes_nothing(gate_db: Path) -> None:
    access = Access(gate_db)

    with pytest.raises(AccessError):
        access.apply_reconciliation(
            [
                LabelChange(BOB, expected=None, label="Bob", origin="contacts"),
                LabelChange(CARA, expected=None, label="Cara [work]", origin="contacts"),
            ],
            [],
            reconciled(),
        )

    assert labels(gate_db) == {}
    assert access.last_reconciliation() is None


@pytest.mark.parametrize(
    "bad",
    [
        LabelChange(BOB, expected=None, label="Bob", origin="elsewhere"),
        LabelChange("", expected=None, label="Bob", origin="gate"),
        LabelChange(BOB, expected=None, label=None),  # a removal of nothing
        LabelChange(BOB, expected="Bob", label="Bob", expected_origin="elsewhere"),
        LabelChange(BOB, expected=None, label="Bob", expected_origin="gate"),  # an addition
    ],
)
def test_a_line_that_is_malformed_is_refused(gate_db: Path, bad: LabelChange) -> None:
    with pytest.raises(AccessError):
        Access(gate_db).apply_reconciliation([bad], [], reconciled())


def test_an_identity_twice_in_one_write_is_refused(gate_db: Path) -> None:
    with pytest.raises(AccessError):
        Access(gate_db).apply_reconciliation(
            [
                LabelChange(BOB, expected=None, label="Bob", origin="contacts"),
                LabelChange(BOB.upper(), expected=None, label="Robert", origin="contacts"),
            ],
            [],
            reconciled(),
        )


@pytest.mark.parametrize("counts", [(-1, 3), (1, -3), (True, 3)])
def test_the_counts_of_a_reconciliation_are_whole_numbers_from_zero(
    gate_db: Path, counts: tuple[int, int]
) -> None:
    with pytest.raises(AccessError):
        Access(gate_db).apply_reconciliation([], [], Reconciled(NOW, *counts))


def test_a_reconciliation_replaces_the_one_before_it(gate_db: Path) -> None:
    access = Access(gate_db)
    access.apply_reconciliation([], [], reconciled(THEN, 2, 38))
    access.apply_reconciliation([], [], reconciled(NOW, 1, 40))

    assert access.last_reconciliation() == reconciled(NOW, 1, 40)
    assert rows(gate_db, "select count(*) from reconciliation") == [(1,)]


def test_the_time_is_kept_to_the_minute(gate_db: Path) -> None:
    Access(gate_db).apply_reconciliation(
        [], [], Reconciled(datetime(2026, 12, 20, 18, 4, 59, tzinfo=UTC), 1, 40)
    )

    assert rows(gate_db, "select at from reconciliation") == [("2026-12-20T18:04Z",)]


# --- against the operator's other commands -------------------------------------------------


def test_a_label_add_that_lands_before_the_write_refuses_it_whole(gate_db: Path) -> None:
    access = Access(gate_db)
    access.set_contact_labels([(BOB, "Bob")])
    plan = [
        LabelChange(BOB, expected="Bob", label="Bob Sample", origin="contacts"),
        LabelChange(CARA, expected=None, label="Cara", origin="contacts"),
    ]

    operator(gate_db, "label", "add", "--contact", CARA, "--label", "Carol")  # after the plan
    with pytest.raises(LabelsChanged):
        access.apply_reconciliation(plan, [], reconciled())

    assert labels(gate_db) == {BOB: "Bob", CARA: "Carol"}
    assert origins(gate_db) == {BOB: "gate", CARA: "gate"}
    assert access.last_reconciliation() is None


def test_a_label_add_that_lands_while_the_write_waits_for_the_lock_refuses_it_whole(
    gate_db: Path,
) -> None:
    """The preconditions are read under the write lock: a `label add` that holds it first and
    commits after the writer began is seen by the writer, never overwritten by it."""
    access = Access(gate_db)
    access.set_contact_labels([(BOB, "Bob")])
    plan = [
        LabelChange(BOB, expected="Bob", label="Bob Sample", origin="contacts"),
        LabelChange(CARA, expected=None, label="Cara", origin="contacts"),
    ]

    outcome = reconcile_while_another_command_holds_the_lock(
        gate_db, access, plan, [], BOB, "Robert"
    )

    assert isinstance(outcome, LabelsChanged)
    assert labels(gate_db) == {BOB: "Robert"}
    assert access.last_reconciliation() is None


def test_a_label_add_of_another_identity_does_not_stop_the_write(gate_db: Path) -> None:
    access = Access(gate_db)
    access.set_contact_labels([(BOB, "Bob")])
    plan = [LabelChange(BOB, expected="Bob", label="Bob Sample", origin="contacts")]

    operator(gate_db, "label", "add", "--contact", DAVE, "--label", "Dave")
    access.apply_reconciliation(plan, [], reconciled())

    assert labels(gate_db) == {BOB: "Bob Sample", DAVE: "Dave"}
    assert origins(gate_db) == {BOB: "contacts", DAVE: "gate"}


def test_writes_racing_with_label_adds_leave_each_identity_one_writers_whole_answer(
    gate_db: Path,
) -> None:
    """Many `label add`s and one reconciliation at once: the reconciliation either applied all
    of its lines or none, and no identity ends with a label nobody wrote."""
    access = Access(gate_db)
    identities = [f"+49155501{n:04d}" for n in range(20)]
    access.set_contact_labels([(identity, "Old") for identity in identities])
    plan = [
        LabelChange(identity, expected="Old", label="New", origin="contacts")
        for identity in identities
    ]
    adds = [
        threading.Thread(
            target=lambda identity=identity: access.set_contact_label(identity, "Typed")
        )
        for identity in identities[::4]
    ]
    result: list[bool] = []

    def reconcile() -> None:
        try:
            access.apply_reconciliation(plan, [], reconciled())
            result.append(True)
        except LabelsChanged:
            result.append(False)

    threads = [threading.Thread(target=reconcile), *adds]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    final = labels(gate_db)
    typed = set(identities[::4])
    if result == [True]:
        # Every line applied; a `label add` that came after it replaced one label and its origin.
        assert set(final.values()) <= {"New", "Typed"}
        assert all(
            origins(gate_db)[i] == ("gate" if final[i] == "Typed" else "contacts")
            for i in identities
        )
        assert access.last_reconciliation() == reconciled()
    else:
        assert result == [False]
        assert set(final.values()) <= {"Old", "Typed"}
        assert {i for i in identities if final[i] == "Typed"} == typed
        assert set(origins(gate_db).values()) == {"gate"}
        assert access.last_reconciliation() is None


# --- origin through the operator's other commands ------------------------------------------


def test_label_add_gives_the_origin_gate_even_to_a_label_a_card_gave(gate_db: Path) -> None:
    access = Access(gate_db)
    access.apply_reconciliation(
        [LabelChange(BOB, expected=None, label="Bob Sample", origin="contacts")], [], reconciled()
    )

    operator(gate_db, "label", "add", "--contact", BOB, "--label", "Robert")

    assert labels(gate_db) == {BOB: "Robert"}
    assert origins(gate_db) == {BOB: "gate"}


def test_a_label_written_only_if_missing_keeps_the_origin_it_has(gate_db: Path) -> None:
    access = Access(gate_db)
    access.apply_reconciliation(
        [LabelChange(BOB, expected=None, label="Bob Sample", origin="contacts")], [], reconciled()
    )

    assert access.write_contact_labels([(BOB, "Robert"), (DAVE, "Dave")], insert_only=True) == [
        DAVE
    ]

    assert origins(gate_db) == {BOB: "contacts", DAVE: "gate"}


# --- label list ----------------------------------------------------------------------------


def test_label_list_with_origins_shows_each_origin_and_the_time_of_the_last_reconciliation(
    gate_db: Path,
) -> None:
    access = Access(gate_db)
    access.set_contact_labels([(DAVE, "Dave")])
    access.apply_reconciliation(
        [LabelChange(BOB, expected=None, label="Bob Sample", origin="contacts")],
        [],
        reconciled(THEN, 2, 40),
    )

    listed = operator(gate_db, "label", "list", "--origins")

    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.splitlines() == [
        f"{BOB}\tBob Sample\tcontacts",
        f"{DAVE}\tDave\tgate",
        "last reconciled: 2026-12-20T18:04Z with 2 containers and 40 cards",
    ]


def test_label_list_with_origins_says_never_before_the_first_reconciliation(
    gate_db: Path,
) -> None:
    Access(gate_db).set_contact_labels([(DAVE, "Dave")])

    listed = operator(gate_db, "label", "list", "--origins")

    assert listed.stdout.splitlines() == [f"{DAVE}\tDave\tgate", "last reconciled: never"]


def test_label_list_without_the_option_prints_what_it_printed(gate_db: Path) -> None:
    access = Access(gate_db)
    access.apply_reconciliation(
        [LabelChange(BOB, expected=None, label="Bob Sample", origin="contacts")], [], reconciled()
    )

    assert operator(gate_db, "label", "list").stdout == f"{BOB}\tBob Sample\n"
