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
