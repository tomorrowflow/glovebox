"""The SQLite file: its schema and the two ways of opening it.

The gate and the operator's command line open the same file, each for as long as one
statement or transaction needs.

A release that adds a table migrates the database when it first opens it (`prepare`, `create
table if not exists`): the tables of the Contacts sync (GLB-4.02: `contacts_sync`,
`contacts_baseline`, `contacts_missing`, `contacts_removals`; GLB-4.04: `contacts_written`, the
keyed digests the sync wrote to Contacts) are new and additive, change no column of an older table
and are ignored by an older release, so a rollback is the backup the operator made first
(`docs/environments.md`, "Migrating the gate's database").
"""

import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from glovebox.formats import HANDLE_ALPHABET, HANDLE_LENGTH

BUSY_TIMEOUT_SECONDS = 30
MINT_ATTEMPTS = 16

SCHEMA = """
create table if not exists meta (
    key text primary key,
    value text not null
);
create table if not exists handles (
    handle text primary key,
    kind text not null,
    digest text not null,
    unique (kind, digest)
);
create table if not exists accounts (
    handle text primary key,
    name text not null unique,
    source_kind text not null,
    source text not null,
    credentials_file text
);
create table if not exists contact_labels (
    identity text primary key,
    digest text not null unique,
    label text not null,
    origin text not null default 'gate'
);
create table if not exists contact_ties (
    identity text not null,
    card_identity text not null,
    primary key (identity, card_identity)
);
create table if not exists reconciliation (
    only_row integer primary key check (only_row = 1),
    at text not null,
    containers integer not null,
    cards integer not null
);
create table if not exists contacts_sync (
    only_row integer primary key check (only_row = 1),
    last_run text not null,
    last_scheduled_run text,
    last_complete_run text,
    state text not null,
    held_since text,
    cards_read integer not null default 0,
    renamed integer not null default 0,
    added integer not null default 0,
    follows integer not null default 0,
    removed integer not null default 0,
    held_removals integer not null default 0,
    held_renames integer not null default 0,
    waiting_candidates integer not null default 0
);
create table if not exists contacts_baseline (
    only_row integer primary key check (only_row = 1),
    at text not null,
    containers integer not null,
    cards integer not null
);
create table if not exists contacts_missing (
    digest text primary key,
    first_missed text not null
);
create table if not exists contacts_removals (
    applied text not null,
    lines integer not null
);
create table if not exists contacts_written (
    digest text primary key,
    kind text not null check (kind in ('candidate', 'addition')),
    state text not null check (
        state in ('intended', 'waiting', 'added', 'confirmed', 'closed', 'declined')
    )
);
create table if not exists tokens (
    id text primary key,
    digest text not null unique,
    label text not null,
    created text not null,
    revoked text
);
create table if not exists token_accounts (
    token_id text not null references tokens (id),
    account_handle text not null references accounts (handle),
    primary key (token_id, account_handle)
);
create table if not exists token_operations (
    token_id text not null references tokens (id),
    operation text not null,
    primary key (token_id, operation)
);
create table if not exists items (
    item_handle text primary key,
    account_handle text not null,
    source_kind text not null,
    sender_handle text not null,
    thread_handle text not null,
    received text not null,
    read_status text not null,
    has_attachments integer not null,
    topic text not null,
    reply_needed text not null,
    action_requested text not null,
    deadline text,
    item_kind text not null,
    urgency text not null,
    amount text,
    currency text,
    proposed_times text,
    classification_status text not null,
    content_digest text not null,
    config_digest text not null,
    contact_digest text not null,
    invalid_fields text,
    refused integer not null default 0
);
create index if not exists items_by_received on items (received desc, item_handle);
create table if not exists outgoing (
    account_handle text not null,
    thread_handle text not null,
    sent text not null,
    primary key (account_handle, thread_handle, sent)
) without rowid;
create table if not exists outgoing_gaps (
    account_handle text not null,
    gap_start text not null,
    gap_end text not null
);
create index if not exists outgoing_gaps_by_account on outgoing_gaps (account_handle, gap_end);
create table if not exists commitments (
    account_handle text not null,
    message_digest text not null,
    thread_handle text not null,
    sent text not null,
    commitment text not null,
    due text,
    status text not null,
    config_digest text not null,
    refused integer not null default 0,
    primary key (account_handle, message_digest)
) without rowid;
create index if not exists commitments_by_sent on commitments (sent desc);
create table if not exists events (
    event_handle text primary key,
    account_handle text not null,
    start_time text not null,
    end_time text not null,
    all_day integer not null,
    busy_status text not null
);
create index if not exists events_by_start on events (start_time, event_handle);
create table if not exists sync_state (
    account_handle text primary key,
    source_kind text not null,
    status text not null,
    last_sync text not null,
    skipped integer not null default 0,
    coverage_end text not null default '',
    outgoing_covered integer not null default 0
);
"""


def new_handle() -> str:
    return "".join(secrets.choice(HANDLE_ALPHABET) for _ in range(HANDLE_LENGTH))


def prepare(path: Path) -> None:
    """Create the database if it is missing, private to the user, and its tables."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # The file is private to the gateway's user before anything is written to it.
    os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    with closing(sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)) as database:
        _drop_items_from_before_the_latest_semantic_field(database)
        database.executescript(SCHEMA)
        # A database from before operator labels: add the columns the schema now has. Stored
        # items keep their classifications; a sender's label digest is empty until the
        # account is read again, which every call does.
        if "label" not in {row[1] for row in database.execute("pragma table_info(accounts)")}:
            database.execute("alter table accounts add column label text")
        # A database from before origins (GLB-3.03): every label that exists is the operator's
        # own word, so its origin is `gate` until a confirmed reconciliation says otherwise.
        if "origin" not in {
            row[1] for row in database.execute("pragma table_info(contact_labels)")
        }:
            database.execute(
                "alter table contact_labels add column origin text not null default 'gate'"
            )
        if "contact_digest" not in {row[1] for row in database.execute("pragma table_info(items)")}:
            database.execute("alter table items add column contact_digest text not null default ''")
        # A database from before the fields that failed validation were recorded: the column is
        # null for the classifications already stored, which then cannot say why a field is
        # unknown (`glovebox classification stats` counts those apart).
        if "invalid_fields" not in {row[1] for row in database.execute("pragma table_info(items)")}:
            database.execute("alter table items add column invalid_fields text")
        # A database from before a refusal for good was stored (GLB-1.94): none of the items and
        # commitments it holds is marked, so every one is asked about as before.
        for table in ("items", "commitments"):
            if "refused" not in {row[1] for row in database.execute(f"pragma table_info({table})")}:
                database.execute(
                    f"alter table {table} add column refused integer not null default 0"
                )
        # A database from before sync counts: add the column the schema now has.
        columns = {row[1] for row in database.execute("pragma table_info(sync_state)")}
        if "skipped" not in columns:
            database.execute("alter table sync_state add column skipped integer not null default 0")
        if "coverage_end" not in columns:
            database.execute(
                "alter table sync_state add column coverage_end text not null default ''"
            )
        # A database from before `answered`: no account has delivered outgoing messages yet.
        if "outgoing_covered" not in columns:
            database.execute(
                "alter table sync_state add column outgoing_covered integer not null default 0"
            )


def _drop_items_from_before_the_latest_semantic_field(database: sqlite3.Connection) -> None:
    """Items are a copy of what the source serves, rebuilt on every call, so a table from
    before the latest semantic field is dropped rather than migrated: a column of the old
    classifications cannot be filled in. A column that holds no classification (`contact_digest`)
    is added to the table instead, and the classifications in it are kept."""
    columns = {row[1] for row in database.execute("pragma table_info(items)")}
    if columns and "proposed_times" not in columns:
        database.execute("drop table items")


def meta_key(database: sqlite3.Connection, name: str) -> bytes:
    """The secret key stored under `name`, made on first use. Within a transaction."""
    database.execute(
        "insert or ignore into meta (key, value) values (?, ?)", (name, secrets.token_hex(32))
    )
    row = database.execute("select value from meta where key = ?", (name,)).fetchone()
    return bytes.fromhex(row[0])


@contextmanager
def reader(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)) as database:
        yield database


@contextmanager
def transaction(path: Path) -> Iterator[sqlite3.Connection]:
    """One write-locked transaction, so two callers never mint a handle twice."""
    with closing(
        sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    ) as database:
        database.execute("begin immediate")
        try:
            yield database
        except BaseException:
            database.execute("rollback")
            raise
        database.execute("commit")
