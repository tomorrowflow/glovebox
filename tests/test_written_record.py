"""The written record of the Contacts sync (GLB-4.04): its table, its moves, and the migration of
the gate's database rehearsed on fictional data with the backup and the rollback of
`docs/environments.md`, "Migrating the gate's database".

The release adds one table, `contacts_written`, and changes no column of an older one, so the
migration is `db.prepare` opening the file, the backup is a copy of it made first and the rollback
is that copy put back. `tests/schema_before_written_record.sql` is the schema as the release before
this one made it.
"""

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

import pytest

from glovebox import db
from glovebox.access import Access, LabelChange
from glovebox.labels import contact_digest
from glovebox.sync_record import OK, SyncRun
from glovebox.written_record import (
    ADDED,
    ADDITION,
    CANDIDATE,
    CONFIRMED,
    DECLINED,
    INTENDED,
    WAITING,
    Step,
    WrittenChanged,
    WrittenChanges,
)
from tests.sync_world import at

SCHEMA_BEFORE = Path(__file__).with_name("schema_before_written_record.sql")
KEY = bytes(range(32))
FICTIONAL = "+4915550177"


def old_database(path: Path) -> None:
    """A database as the release before made it: a label, a sync record and a tie."""
    with closing(sqlite3.connect(path)) as database, database:
        database.executescript(SCHEMA_BEFORE.read_text())
        database.execute("insert into meta (key, value) values ('handle_key', ?)", (KEY.hex(),))
        database.execute(
            "insert into contact_labels (identity, digest, label, origin) values (?,?,?,?)",
            (FICTIONAL, contact_digest(KEY, FICTIONAL), "Fiona Sample", "contacts"),
        )
        database.execute(
            "insert into contact_ties values (?, ?)", ("98765432101234@lid", FICTIONAL)
        )


def tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as database:
        return {
            row[0] for row in database.execute("select name from sqlite_master where type='table'")
        }


def dump(path: Path, names: set[str]) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(path)) as database:
        return {
            name: database.execute(f"select * from {name} order by 1, 2").fetchall()
            for name in sorted(names)
        }


@pytest.fixture
def old(tmp_path: Path) -> Path:
    path = tmp_path / "glovebox.db"
    old_database(path)
    return path


def test_schema_before_has_no_written_table(old: Path) -> None:
    assert "contacts_written" not in tables(old)


def test_opening_an_old_database_adds_the_table_and_changes_nothing_that_was_there(
    old: Path,
) -> None:
    before = tables(old)
    kept = dump(old, before)

    db.prepare(old)

    assert tables(old) == before | {"contacts_written"}
    assert dump(old, before) == kept
    assert dump(old, {"contacts_written"}) == {"contacts_written": []}


def test_the_migration_is_the_same_the_second_time(old: Path) -> None:
    db.prepare(old)
    once = dump(old, tables(old))

    db.prepare(old)

    assert dump(old, tables(old)) == once


def test_the_rollback_is_the_backup_put_back_and_the_old_release_ignores_the_table(
    old: Path, tmp_path: Path
) -> None:
    saved = tmp_path / "backup.db"
    with closing(sqlite3.connect(old)) as origin, closing(sqlite3.connect(saved)) as copy:
        origin.backup(copy)
    os.chmod(saved, 0o600)
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    access = Access(old)
    written = access.written()
    access.record_intents([Step(written.digest(FICTIONAL), ADDITION, None, INTENDED)])

    # The older release opens the migrated file: its own statements run, the new table is idle.
    with closing(sqlite3.connect(old)) as database, database:
        database.executescript(SCHEMA_BEFORE.read_text())
        assert database.execute("select count(*) from contact_labels").fetchone() == (1,)
    os.replace(saved, old)

    assert "contacts_written" not in tables(old)
    assert dump(old, {"contact_labels", "contact_ties"})["contact_labels"] == [
        (FICTIONAL, contact_digest(KEY, FICTIONAL), "Fiona Sample", "contacts")
    ]


def test_the_record_holds_a_keyed_digest_and_a_state_and_nothing_else(old: Path) -> None:
    access = Access(old)
    written = access.written()

    access.record_intents([Step(written.digest(FICTIONAL), CANDIDATE, None, INTENDED)])

    rows = dump(old, {"contacts_written"})["contacts_written"]
    assert rows == [(contact_digest(KEY, FICTIONAL), CANDIDATE, INTENDED)]
    assert FICTIONAL not in repr(rows)


def test_a_step_moves_a_record_only_from_the_state_the_run_read(old: Path) -> None:
    access = Access(old)
    digest = access.written().digest(FICTIONAL)
    access.record_intents([Step(digest, CANDIDATE, None, INTENDED)])

    with pytest.raises(WrittenChanged):
        access.record_intents([Step(digest, CANDIDATE, None, INTENDED)])  # it is there already
    with pytest.raises(WrittenChanged):
        access.record_intents([Step(digest, CANDIDATE, WAITING, CONFIRMED)])  # it is intended
    with pytest.raises(WrittenChanged):
        access.record_intents([Step(digest, CANDIDATE, INTENDED, DECLINED)])  # never from here
    with pytest.raises(WrittenChanged):
        access.record_intents([Step(digest, ADDITION, INTENDED, ADDED)])  # another kind
    access.record_intents([Step(digest, CANDIDATE, INTENDED, WAITING)])

    assert access.written().entries[digest].state == WAITING


def test_a_final_record_never_moves(old: Path) -> None:
    access = Access(old)
    digest = access.written().digest(FICTIONAL)
    access.record_intents([Step(digest, CANDIDATE, None, INTENDED)])
    access.record_intents([Step(digest, CANDIDATE, INTENDED, WAITING)])
    access.record_intents([Step(digest, CANDIDATE, WAITING, DECLINED)])

    for target in (WAITING, INTENDED, CONFIRMED):
        with pytest.raises(WrittenChanged):
            access.record_intents([Step(digest, CANDIDATE, DECLINED, target)])


def test_a_digest_in_two_steps_of_one_write_is_refused(old: Path) -> None:
    access = Access(old)
    digest = access.written().digest(FICTIONAL)

    with pytest.raises(WrittenChanged):
        access.record_intents(
            [Step(digest, CANDIDATE, None, INTENDED), Step(digest, CANDIDATE, INTENDED, WAITING)]
        )

    assert access.written().entries == {}


def test_a_run_whose_step_is_stale_changes_nothing_in_the_gate(old: Path) -> None:
    access = Access(old)
    digest = access.written().digest(FICTIONAL)
    changes = [LabelChange("+4915550178", None, "Gina Sample", "contacts")]

    with pytest.raises(WrittenChanged):
        access.apply_sync(
            changes,
            SyncRun(at(0), False, OK, True),
            missing=[],
            seen=[],
            removed_lines=0,
            read=None,
            written=WrittenChanges((Step(digest, CANDIDATE, WAITING, CONFIRMED),)),
        )

    assert dict(access.contact_labels()) == {FICTIONAL: "Fiona Sample"}
    assert access.sync_record() is None


def test_the_digests_of_records_that_no_card_holds_are_remembered_as_missing(old: Path) -> None:
    access = Access(old)
    digest = access.written().digest(FICTIONAL)
    access.record_intents([Step(digest, ADDITION, None, INTENDED)])

    access.apply_sync(
        [],
        SyncRun(at(0), False, OK, True),
        missing=[],
        seen=[],
        removed_lines=0,
        read=None,
        written=WrittenChanges(missing=(digest,)),
    )

    assert access.written().first_missed == {digest: at(0)}
    # A later read that sees it on a card forgets the first miss, with nothing else changed.
    access.apply_sync(
        [],
        SyncRun(at(30), False, OK, False),
        missing=None,
        seen=[],
        removed_lines=0,
        read=None,
        written=WrittenChanges(missing=None, seen=(digest,)),
    )
    assert access.written().first_missed == {}
