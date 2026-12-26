"""The migration of the gate's database for the Contacts sync (GLB-4.02), rehearsed on fictional
data with the backup and the rollback of `docs/environments.md`, "Migrating the gate's database".

The release adds four tables (`contacts_sync`, `contacts_baseline`, `contacts_missing`,
`contacts_removals`) and changes no column of an older one, so the migration is `db.prepare`
opening the file, the backup is a copy of it made first, and the rollback is that copy put back.
`tests/schema_before_contacts_sync.sql` is the schema as the release before this one made it.
"""

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

import pytest

from glovebox import db
from glovebox.access import OPERATIONS, Access
from glovebox.labels import contact_digest
from glovebox.sync_record import BLOCKED, SyncRun
from tests.fake_book import FakeBook
from tests.reconcile_world import BOB, ELLA, World, fillers, person
from tests.sync_world import Scene, at

SCHEMA_BEFORE = Path(__file__).with_name("schema_before_contacts_sync.sql")
NEW_TABLES = {
    "contacts_sync",
    "contacts_baseline",
    "contacts_missing",
    "contacts_removals",
    "contacts_written",  # GLB-4.04: added by the release after this one
}
KEY = bytes(range(32))


def old_database(path: Path) -> None:
    """A database as the release before made it: two labels, a confirmed reconciliation, a token
    that names the operations of that release and a tie."""
    with closing(sqlite3.connect(path)) as database, database:
        database.executescript(SCHEMA_BEFORE.read_text())
        database.execute("insert into meta (key, value) values ('handle_key', ?)", (KEY.hex(),))
        for identity, label, origin in (
            (BOB, "Bob Old", "contacts"),
            (ELLA, "Ella Sample", "gate"),
        ):
            database.execute(
                "insert into contact_labels (identity, digest, label, origin) values (?,?,?,?)",
                (identity, contact_digest(KEY, identity), label, origin),
            )
        database.execute("insert into contact_ties values (?, ?)", ("98765432101234@lid", BOB))
        database.execute(
            "insert into reconciliation (only_row, at, containers, cards)"
            " values (1, '2026-12-20T18:04Z', 1, 40)"
        )
        database.execute(
            "insert into tokens (id, digest, label, created) values ('t1', 'd1', 'old', 'then')"
        )
        database.execute(
            "insert into token_operations values ('t1', 'list_items'), ('t1', 'list_topics')"
        )


def tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as database:
        return {
            row[0] for row in database.execute("select name from sqlite_master where type='table'")
        }


def dump_of(path: Path, names: set[str]) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(path)) as database:
        return {
            name: database.execute(f"select * from {name} order by 1, 2").fetchall()
            for name in sorted(names)
        }


def backup(source: Path, target: Path) -> None:
    """The operator's step: a mode-0600 `sqlite3 ".backup"` of the gate's database."""
    with closing(sqlite3.connect(source)) as origin, closing(sqlite3.connect(target)) as copy:
        origin.backup(copy)
    os.chmod(target, 0o600)


@pytest.fixture
def old(tmp_path: Path) -> Path:
    path = tmp_path / "glovebox.db"
    old_database(path)
    return path


def test_opening_an_old_database_adds_the_new_tables_and_changes_nothing_that_was_there(
    old: Path,
) -> None:
    before_names = tables(old)
    assert not NEW_TABLES & before_names
    kept = dump_of(old, before_names)

    db.prepare(old)

    assert tables(old) == before_names | NEW_TABLES
    assert dump_of(old, before_names) == kept
    assert all(not rows for rows in dump_of(old, NEW_TABLES).values())


def test_the_migration_is_the_same_the_second_time(old: Path) -> None:
    db.prepare(old)
    once = dump_of(old, tables(old))

    db.prepare(old)

    assert dump_of(old, tables(old)) == once


def test_the_baseline_of_a_migrated_database_is_what_the_last_reconciliation_saw(old: Path) -> None:
    access = Access(old)

    baseline = access.baseline()

    assert baseline is not None and (baseline.containers, baseline.cards) == (1, 40)
    assert access.sync_record() is None


def test_a_run_after_the_migration_records_itself_and_the_rest_is_as_it_was(
    old: Path, tmp_path: Path
) -> None:
    scene = Scene(World(old, Access(old)), tmp_path / "sidecar.json")
    scene.write_config()

    book = FakeBook(person("Robert", "Sample", numbers=(BOB,)), *fillers(39))  # 40 cards

    result = scene.sync(book, now=at(0))

    assert result.status == 0 and "state: ok" in result.out
    assert scene.world.labels()[BOB] == ("Robert Sample", "contacts")
    assert scene.world.labels()[ELLA] == ("Ella Sample", "gate")  # not on a card: not touched
    assert scene.world.access.contact_ties() == [("98765432101234@lid", BOB)]
    record = scene.world.access.sync_record()
    assert record is not None and record.counts.cards_read == 40


def test_a_token_issued_before_does_not_name_the_new_operation(old: Path) -> None:
    db.prepare(old)

    [token] = Access(old).tokens()

    assert "get_contacts_sync" in OPERATIONS and "get_contacts_sync" not in token.operations
    assert token.operations == ("list_items", "list_topics")


def test_the_rollback_is_the_backup_put_back_and_the_old_release_ignores_the_new_tables(
    old: Path, tmp_path: Path
) -> None:
    saved = tmp_path / "backup.db"
    backup(old, saved)
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    db.prepare(old)
    Access(old).record_failed_sync(SyncRun(at(0), False, BLOCKED))

    # The older release opens the migrated file: its own statements run, the new tables are idle.
    with closing(sqlite3.connect(old)) as database, database:
        database.executescript(SCHEMA_BEFORE.read_text())
        assert database.execute("select count(*) from contact_labels").fetchone() == (2,)
    # Rolling back is the file as it was.
    os.replace(saved, old)

    assert not NEW_TABLES & tables(old)
    assert dump_of(old, {"contact_labels", "reconciliation", "token_operations"})[
        "contact_labels"
    ] == [
        (BOB, contact_digest(KEY, BOB), "Bob Old", "contacts"),
        (ELLA, contact_digest(KEY, ELLA), "Ella Sample", "gate"),
    ]


def test_a_terminal_reconciliation_after_the_migration_replaces_the_baseline(
    old: Path, tmp_path: Path
) -> None:
    scene = Scene(World(old, Access(old)), tmp_path / "sidecar.json")
    scene.write_config()
    book = FakeBook(*fillers(60))

    scene.sync(book, now=at(0))  # 60 cards against a baseline of 40: a whole read, raised to 60
    raised = scene.world.access.baseline()
    book.replace(*fillers(50))
    held = scene.sync(book, now=at(10))  # 50 is more than a tenth under 60
    confirmed = scene.world.run(book, "--fewer-cards", typed="y\n")

    assert raised is not None and raised.cards == 60
    assert "state: incomplete_read" in held.out and confirmed.status == 0
    after = scene.world.access.baseline()
    assert after is not None and (after.containers, after.cards) == (1, 50)
