"""`glovebox label diagnose` (GLB-2.07): why a label matches no stored item.

The operator runs it on the gate host. These tests build a gate database the way the gate does,
labels through the write path, items below the seam with the keyed digest the gate computes
(`tests/suggest_world.py` does the same for `label suggest`), and read the command's output as the
operator does. All names, IDs and numbers are fictional, and every table is checked for counts
only: no identity, label or digest.
"""

import errno
import io
import os
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

from glovebox import cli, label_diagnose
from glovebox.access import Access
from glovebox.db import meta_key
from glovebox.label_diagnose import (
    SOURCES,
    STANDING,
    Reason,
    Snapshot,
    diagnose,
    kind_of,
    read_snapshot,
    render,
)
from glovebox.labels import NO_DIGEST, contact_digest, sender_identity
from glovebox.sources import SOURCE_KINDS
from tests.conftest import clean_environment, operator
from tests.suggest_world import ITEM_SENTINEL, insert_items

LABEL_SENTINEL = "SENTINEL-LABEL-5d1e"
ACCOUNT_SENTINEL = "sentinel-account-4e2a"
PATH_SENTINEL = "SENTINEL-PATH-9f3a"
HEX_DIGEST = re.compile(r"[0-9a-f]{32,}")
KEY = bytes(range(32))

BOB = "+4915550101"
BOB_JID = "4915550101@s.whatsapp.net"
CARA = "+4915550102"
CARA_JID = "4915550102@s.whatsapp.net"
DAVE = "+4915550103"
DAVE_JID = "4915550103@s.whatsapp.net"
EVA = "+4915550104"
FRED_JID = "4915550105@s.whatsapp.net"
LID = "98765432101234@lid"
SERVICE_ID = "0c0ffee0-aaaa-4bbb-8ccc-0123456789ab"
GINA = "gina@example.test"
HANK = "hank@example.test"
IVY_RAW = "Ivy@Example.test"
JOE_RAW = "Joe@Example.test"


@dataclass
class Gate:
    """A gate database made as the gate makes one."""

    db: Path

    def label(self, identity: str, text: str = LABEL_SENTINEL) -> None:
        Access(self.db).set_contact_label(identity, text)

    def account(self, name: str, kind: str) -> None:
        Access(self.db).add_account(name, kind, "fixture.json")

    def row(self, identity: str, digest: str | None = None) -> None:
        """A label row written below the seam, for a spelling or a digest the write path would
        not produce: an identity as typed, or a digest of another key."""
        with closing(sqlite3.connect(self.db)) as database, database:
            key = meta_key(database, "handle_key")
            database.execute(
                "insert into contact_labels (identity, digest, label) values (?, ?, ?)",
                (identity, digest or contact_digest(key, identity), LABEL_SENTINEL),
            )

    def items(self, identity: str, kind: str, count: int = 1) -> None:
        """`count` stored items of `kind` whose sender is `identity`."""
        with closing(sqlite3.connect(self.db)) as database, database:
            key = meta_key(database, "handle_key")
            insert_items(database, contact_digest(key, sender_identity(identity)), count, kind)

    def unspelled_item(self, kind: str) -> None:
        """An item whose sender has no spelling: its digest is empty."""
        with closing(sqlite3.connect(self.db)) as database, database:
            insert_items(database, NO_DIGEST, 1, kind)


@pytest.fixture
def gate(tmp_path: Path) -> Gate:
    db = tmp_path / "glovebox.db"
    operator(db, "label", "list")  # makes the gate's database
    return Gate(db)


def tables(output: str) -> dict[str, list[dict[str, str]]]:
    """The tables of the output, each by its first two column names (`totals:count`), its rows
    keyed by its header."""
    result = {}
    for block in output.split("\n\n"):
        lines = [line.split("\t") for line in block.strip("\n").splitlines() if "\t" in line]
        if lines:
            header, *rows = lines
            result[":".join(header[:2])] = [dict(zip(header, row, strict=True)) for row in rows]
    return result


def reasons(output: str) -> dict[str, dict[str, int]]:
    """For each reason with an identity, its count by kind."""
    return {
        row["reason"]: {kind: int(row[kind]) for kind in label_diagnose.KINDS if int(row[kind])}
        for row in tables(output)["standing:reason"]
        if int(row["total"])
    }


def run_diagnose(gate: Gate) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = cli.run(["label", "diagnose"], clean_environment(gate.db), out, err, io.StringIO())
    return status, out.getvalue(), err.getvalue()


def synthetic(
    labels: Sequence[str],
    items: dict[str, int],
    *,
    accounts: dict[str, int] | None = None,
    kinds: dict[str, int] | None = None,
) -> Snapshot:
    """A snapshot with a label for each identity and `items` under the digest of each key."""
    by_digest = {contact_digest(KEY, sender_identity(key)): n for key, n in items.items()}
    return Snapshot(
        KEY,
        {identity: contact_digest(KEY, identity) for identity in labels},
        by_digest,
        kinds if kinds is not None else {"imessage": sum(items.values())},
        accounts if accounts is not None else {"imessage": 1},
    )


def test_a_label_with_an_item_is_counted_and_the_rest_are_given_one_reason_each(
    gate: Gate,
) -> None:
    for name, kind in (("phone", "imessage"), ("signal", "signal")):
        gate.account(name, kind)
    for identity in (BOB, CARA, DAVE, DAVE_JID, EVA, FRED_JID, LID, SERVICE_ID, GINA):
        gate.label(identity)
    gate.row(IVY_RAW)
    gate.row("somebody else", digest="f" * 64)
    gate.items(BOB, "imessage", 2)
    gate.items(CARA_JID, "imessage")  # the sender is stored under the WhatsApp ID: a mismatch
    gate.items(DAVE_JID, "imessage")  # Dave is served under another label
    gate.items("ivy@example.test", "imessage")  # stored canonically, labeled as typed
    gate.items("+4915550199", "imessage", 3)  # a sender nobody labeled
    gate.unspelled_item("imessage")

    status, output, error = run_diagnose(gate)

    assert (status, error) == (0, "")
    assert {row["totals"]: int(row["count"]) for row in tables(output)["totals:count"]} == {
        "labeled identities": 11,
        "with a stored item": 2,
        "with no stored item": 9,
        "stored items": 9,
        "under a labeled identity": 3,
        "under no label": 5,
        "with no spelled sender": 1,
    }
    assert reasons(output) == {
        "alternate_key_labeled": {"phone": 1},
        "mismatch_other_protocol_key": {"phone": 1},
        "mismatch_canonical_spelling": {"mail": 1},
        "digest_not_the_identitys": {"other": 1},
        "absent_no_mismatch_found": {"phone": 1, "mail": 1},
        "no_account_for_source": {"whatsapp_jid": 1, "whatsapp_lid": 1},
        "source_holds_no_items": {"signal_service_id": 1},
    }
    assert [(row["reason"], row["standing"]) for row in tables(output)["standing:reason"]] == [
        (reason.value, STANDING[reason]) for reason in Reason
    ]
    assert {row["result"] for row in tables(output)["check:result"]} == {"ok"}


def test_the_kinds_the_possible_sources_and_the_items_reconcile(gate: Gate) -> None:
    for name, kind in (("phone", "imessage"), ("signal", "signal")):
        gate.account(name, kind)
    for identity in (BOB, CARA, EVA, FRED_JID, GINA):
        gate.label(identity)
    gate.items(BOB, "imessage", 2)
    gate.items(GINA, "imessage")

    _, output, _ = run_diagnose(gate)

    kinds = tables(output)["kind:identities"]
    assert {
        row["kind"]: (row["identities"], row["with_item"], row["no_item"], row["items"])
        for row in kinds
    } == {
        "phone": ("3", "1", "2", "2"),
        "mail": ("1", "1", "0", "1"),
        "whatsapp_jid": ("1", "0", "1", "0"),
        "whatsapp_lid": ("0", "0", "0", "0"),
        "signal_service_id": ("0", "0", "0", "0"),
        "other": ("0", "0", "0", "0"),
    }
    sources = tables(output)["kind:possible_sources"]
    assert [(r["kind"], r["gate_holds"], r["ambiguous"], r["no_item"]) for r in sources] == [
        ("phone", "imessage|signal", "yes", "2"),
        ("whatsapp_jid", "none", "no", "1"),
    ]
    held = {
        row["source"]: (row["accounts"], row["items"]) for row in tables(output)["source:accounts"]
    }
    assert held == {"imessage": ("1", "3"), "signal": ("1", "0")}


@pytest.mark.parametrize(
    ("identity", "kind"),
    [
        ("+49 170 1234567", "phone"),
        ("4915550101", "phone"),
        (BOB_JID, "whatsapp_jid"),
        ("4915550101:12@S.WhatsApp.net", "whatsapp_jid"),
        (LID, "whatsapp_lid"),
        ("abc@lid", "whatsapp_lid"),
        (SERVICE_ID, "signal_service_id"),
        (f"PNI:{SERVICE_ID}", "signal_service_id"),
        (GINA, "mail"),
        # WhatsApp IDs that are no contact, or not of a form tried here, are no mail address
        ("120363000000000001@g.us", "other"),
        ("4915550101@c.us", "other"),
        ("abc@s.whatsapp.net", "other"),
        ("Ella <ELLA@x.test>", "other"),
        ("a name", "other"),
    ],
)
def test_an_identity_is_one_kind(identity: str, kind: str) -> None:
    assert kind_of(identity) == kind


@pytest.mark.parametrize(
    ("labels", "items", "reason"),
    [
        # the same number is stored in the other messenger's key, and that key is no label
        ([BOB], {BOB_JID: 1}, "mismatch_other_protocol_key"),
        ([BOB_JID], {BOB: 1}, "mismatch_other_protocol_key"),
        # the same number is stored in another spelling of the same messenger's key
        (["4915550101:12@s.whatsapp.net"], {BOB_JID: 1}, "mismatch_number_spelling"),
        (["4915550101"], {BOB: 1}, "mismatch_number_spelling"),
        ([BOB], {"4915550101": 1}, "mismatch_number_spelling"),
        # the same, and that form is a label with items: the contact is served
        ([BOB, BOB_JID], {BOB_JID: 1}, "alternate_key_labeled"),
        # a stored spelling that is no canonical one, and the canonical one holds the items
        ([IVY_RAW], {"ivy@example.test": 2}, "mismatch_canonical_spelling"),
        ([IVY_RAW, "ivy@example.test"], {"ivy@example.test": 2}, "alternate_key_labeled"),
        # no item anywhere: the identity alone shows that none can be stored under it
        ([JOE_RAW], {}, "not_canonical"),
        # nothing found under any form of the number
        ([BOB], {CARA_JID: 1}, "absent_no_mismatch_found"),
        ([GINA], {HANK: 1}, "absent_no_mismatch_found"),
        # a LID and a service ID have no other form to try
        ([LID], {}, "absent_not_testable"),
        ([SERVICE_ID], {}, "absent_not_testable"),
        (["a name"], {}, "absent_not_testable"),
    ],
)
def test_an_identity_with_no_item_has_the_first_reason_that_holds(
    labels: list[str], items: dict[str, int], reason: str
) -> None:
    snapshot = synthetic(
        labels,
        items,
        accounts={"imessage": 1, "whatsapp": 1, "signal": 1},
        kinds={"imessage": 5, "whatsapp": 5, "signal": 5},
    )

    absent = diagnose(snapshot).without_item

    assert dict(absent) == {(reason, kind_of(labels[0])): 1}  # the first label; any other has items


def test_the_gate_accounts_decide_between_expected_absence_and_no_evidence() -> None:
    labels = [BOB_JID]

    def reason(accounts: dict[str, int], kinds: dict[str, int]) -> Reason:
        absent = diagnose(synthetic(labels, {}, accounts=accounts, kinds=kinds)).without_item
        return next(iter(absent))[0]

    assert reason({"imessage": 1}, {"imessage": 4}) == Reason.NO_ACCOUNT_FOR_SOURCE
    assert reason({"whatsapp": 1}, {}) == Reason.SOURCE_HOLDS_NO_ITEMS
    assert reason({"whatsapp": 1}, {"whatsapp": 4}) == Reason.ABSENT_NO_MISMATCH_FOUND


def test_two_accounts_of_one_source_kind_are_as_ambiguous_as_two_kinds() -> None:
    out = io.StringIO()

    render(diagnose(synthetic([BOB], {}, accounts={"imessage": 2}, kinds={"imessage": 4})), out)

    (row,) = tables(out.getvalue())["kind:possible_sources"]
    assert (row["gate_holds"], row["ambiguous"]) == ("imessage", "yes")


def test_every_reason_has_a_standing_and_every_possible_source_is_a_source_kind() -> None:
    assert set(STANDING) == set(Reason)
    assert {kind for kinds in SOURCES.values() for kind in kinds} <= set(SOURCE_KINDS)


def test_a_label_whose_digest_is_not_its_identitys_is_evidence_whatever_the_items_say() -> None:
    snapshot = synthetic([BOB], {BOB_JID: 1})
    stale = Snapshot(
        KEY, {BOB: "0" * 64}, snapshot.items_by_digest, {"imessage": 1}, {"imessage": 1}
    )

    assert diagnose(stale).without_item == {(Reason.DIGEST_NOT_THE_IDENTITYS, "phone"): 1}


def test_a_failed_sum_is_marked_and_the_status_is_one() -> None:
    snapshot = synthetic([BOB], {BOB: 2}, kinds={"imessage": 5})  # 5 items by source, 2 stored
    out = io.StringIO()

    reconciled = render(diagnose(snapshot), out)

    assert not reconciled
    assert "items: by source add up to stored\tFAILED" in out.getvalue()


def test_an_item_is_counted_once_however_many_labels_name_a_form_of_its_sender(
    gate: Gate,
) -> None:
    gate.account("phone", "imessage")
    for identity in (BOB, BOB_JID, "4915550101"):
        gate.label(identity)
    gate.items(BOB, "imessage", 3)

    _, output, _ = run_diagnose(gate)

    totals = {row["totals"]: row["count"] for row in tables(output)["totals:count"]}
    assert totals["stored items"] == totals["under a labeled identity"] == "3"
    assert totals["under no label"] == "0"


def test_the_output_is_counts_and_fixed_words_only(gate: Gate) -> None:
    gate.account(ACCOUNT_SENTINEL, "imessage")
    for identity in (BOB, CARA, GINA, LID):
        gate.label(identity)
    gate.row(IVY_RAW)
    gate.items(BOB, "imessage")
    gate.items(CARA_JID, "imessage")
    with closing(sqlite3.connect(gate.db)) as database:
        digests = [row[0] for row in database.execute("select digest from contact_labels")]

    status, output, error = run_diagnose(gate)

    assert status == 0
    secrets = (LABEL_SENTINEL, ITEM_SENTINEL, ACCOUNT_SENTINEL, "4915550101", "98765432101234")
    for secret in (*secrets, "example.test", *digests):
        assert secret not in output + error
    assert HEX_DIGEST.search(output + error) is None


def test_the_command_reads_and_writes_nothing_it_may_not(gate: Gate) -> None:
    gate.account("phone", "imessage")
    gate.label(BOB)
    gate.items(BOB, "imessage")
    before = gate.db.read_bytes()

    status, _, _ = run_diagnose(gate)

    assert status == 0
    assert gate.db.read_bytes() == before
    with closing(sqlite3.connect(gate.db)) as database:
        database.set_authorizer(label_diagnose.authorize)
        for allowed in (label_diagnose.SELECT_LABELS, label_diagnose.SELECT_ITEMS_BY_DIGEST):
            database.execute(allowed).fetchall()
        for denied in (
            "select label from contact_labels",
            "select sender_handle from items",
            "select name from accounts",
            "select token_id from token_accounts",
            "delete from items",
        ):
            with pytest.raises(sqlite3.DatabaseError, match="prohibited|not authorized"):
                database.execute(denied)


def test_the_registered_command_runs_as_the_operator_runs_it(gate: Gate) -> None:
    gate.account("phone", "imessage")
    gate.label(BOB)

    result = operator(gate.db, "label", "diagnose")

    assert result.returncode == 0
    assert result.stderr == ""
    assert tables(result.stdout)["totals:count"][0] == {
        "totals": "labeled identities",
        "count": "1",
    }


def test_no_labeled_identity_is_an_error_and_not_a_table_of_zeros(gate: Gate) -> None:
    status, output, error = run_diagnose(gate)

    assert (status, output) == (1, "")
    assert error == f"glovebox: {label_diagnose.NO_LABELS}\n"


def test_a_database_file_that_is_not_one_is_a_fixed_line(tmp_path: Path) -> None:
    not_a_database = tmp_path / "glovebox.db"
    not_a_database.write_bytes(b"SENTINEL-DB-CONTENT " * 400)

    status, output, error = run_diagnose(Gate(not_a_database))

    assert (status, output) == (1, "")
    assert error == f"glovebox: {label_diagnose.UNREADABLE}\n"


def test_a_database_of_another_layout_is_a_fixed_line(tmp_path: Path) -> None:
    other = tmp_path / "glovebox.db"
    with closing(sqlite3.connect(other)) as database, database:
        database.execute("create table contact_labels (identity text)")

    status, _, error = run_diagnose(Gate(other))

    assert (status, error) == (1, f"glovebox: {label_diagnose.UNREADABLE}\n")


def test_labels_without_the_digest_key_are_an_error(gate: Gate) -> None:
    gate.label(BOB)
    with closing(sqlite3.connect(gate.db)) as database, database:
        database.execute("delete from meta where key = 'handle_key'")

    status, _, error = run_diagnose(gate)

    assert (status, error) == (1, f"glovebox: {label_diagnose.NO_KEY}\n")


def test_a_key_that_is_no_hex_is_the_same_error_and_is_not_quoted(gate: Gate) -> None:
    gate.label(BOB)
    with closing(sqlite3.connect(gate.db)) as database, database:
        database.execute("update meta set value = 'SENTINEL-KEY' where key = 'handle_key'")

    status, _, error = run_diagnose(gate)

    assert (status, error) == (1, f"glovebox: {label_diagnose.NO_KEY}\n")


def test_a_missing_database_is_a_fixed_line_without_its_path_and_is_never_created(
    tmp_path: Path,
) -> None:
    missing = tmp_path / PATH_SENTINEL / "gone.db"

    status, output, error = run_diagnose(Gate(missing))

    assert (status, output) == (1, "")
    assert error == f"glovebox: {label_diagnose.NO_DATABASE}\n"
    assert PATH_SENTINEL not in output + error
    assert not missing.parent.exists()


def test_a_database_that_cannot_be_checked_is_a_fixed_line_without_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python 3.12 and 3.13 raise from `Path.is_file` where a parent directory is not
    searchable, naming the path; the check is made to raise as they do, so that the test does
    not depend on the interpreter."""
    database = tmp_path / PATH_SENTINEL / "glovebox.db"

    def denied(path: Path) -> bool:
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    def not_opened(*_: object, **__: object) -> None:
        raise AssertionError("a database was opened")

    monkeypatch.setattr(Path, "is_file", denied)
    monkeypatch.setattr(sqlite3, "connect", not_opened)

    status, output, error = run_diagnose(Gate(database))

    assert (status, output) == (1, "")
    assert error == f"glovebox: {label_diagnose.UNREADABLE}\n"
    assert PATH_SENTINEL not in output + error
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches every directory")
def test_a_database_in_a_directory_that_cannot_be_searched_is_a_fixed_line(
    tmp_path: Path,
) -> None:
    locked = tmp_path / PATH_SENTINEL
    locked.mkdir()
    locked.chmod(0)
    try:
        status, output, error = run_diagnose(Gate(locked / "glovebox.db"))
    finally:
        locked.chmod(0o700)

    assert (status, output) == (1, "")
    assert error in (
        f"glovebox: {label_diagnose.NO_DATABASE}\n",
        f"glovebox: {label_diagnose.UNREADABLE}\n",
    )
    assert PATH_SENTINEL not in output + error
    assert list(locked.iterdir()) == []


def test_the_default_database_is_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    env = {k: v for k, v in clean_environment(tmp_path / "x.db").items() if k != "GLOVEBOX_DB"}
    out, err = io.StringIO(), io.StringIO()

    status = cli.run(["label", "diagnose"], env, out, err, io.StringIO())

    assert status == 1
    assert "GLOVEBOX_DB is not set" in err.getvalue()
    assert not (tmp_path / "glovebox.db").exists()


def test_a_snapshot_holds_the_labels_the_items_and_the_accounts(gate: Gate) -> None:
    gate.account("phone", "imessage")
    gate.label(BOB)
    gate.items(BOB, "imessage", 2)

    snapshot = read_snapshot(gate.db)

    assert len(snapshot.labels) == 1
    assert snapshot.stored_items == snapshot.under_labels == 2
    assert snapshot.accounts_by_kind == {"imessage": 1}
