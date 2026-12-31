# Source: WhatsApp

The `whatsapp` source serves the operator's received WhatsApp messages as messenger items: handles and permitted fields only, the rolling 30 days, read-only (ADR 0003, ticket 20). The operator decided on 2026-11-29 to adopt **`steipete/wacli` v0.26.1** as the bridge, and the gate reads its local store, `wacli.db`, in place and read-only. The reader's mapping is grounded in the pinned v0.26.1 source (commit `83869f1e16c4e5224b6eca7c470d2afa7ff5595b`, read by the operator's researcher on 2026-11-29): the table, the columns, their types and constraints, and the unit of `ts` are those of that source. It is implemented and tested against the test tier's HTTP stand-in and synthetic stores built to that schema. **It has not been run against a real wacli or a paired account: that is the operator's acceptance run below, and until it passes the source is not delivered** (ADR 0003: a stand-in never counts as delivering a source). A synthetic store built to the pinned schema shows the reader follows the source; it does not show what a live store holds.

The `lharries/whatsapp-mcp` store layout is still read, as a **fixture layout only**: its last release is from April 2025 (see "Research status"), so it is not for live pairing.

## The access method, and why

WhatsApp has no read API for a personal account. The only route is a **linked device**: a program that pairs with the operator's phone the way WhatsApp Web does (Settings, Linked devices, scan a QR code) and then receives the account's messages. The gate does not speak the WhatsApp protocol itself. A bridge does, keeps its history in SQLite, and the gate reads that history read-only without calling the bridge. For wacli that history is `wacli.db`; its session keys are in a separate `session.db`, which the gate never opens.

### Research status

Sourced on 2026-11-28 and 2026-11-29 by the operator's researcher (the author of the reader could not fetch these pages) from GitHub and WhatsApp's own pages: release pages, commit logs, source at the pinned revisions and open issues. Nothing was paired and no account, credential or message was touched. Dates are the days the pages showed; check them again before relying on them.

| Option | Maintenance (checked 2026-11-28) | Fit and verdict |
|---|---|---|
| [`steipete/wacli`](https://github.com/steipete/wacli) (MIT), Go CLI on whatsmeow | Release [v0.26.1](https://github.com/steipete/wacli/releases/tag/v0.26.1), 2026-11-16, which resolves to commit `83869f1e16c4e5224b6eca7c470d2afa7ff5595b`; HEAD `81ae2b4`, 2026-11-21. The pinned sources below are linked under `github.com/openclaw/wacli`; the release page was found under `steipete/wacli`. Confirm that both give the same tag and commit before installing. | **Adopted by the operator on 2026-11-29, pinned to v0.26.1.** The gate reads `wacli.db` only. The pinned [integration docs](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/docs/integrations.md#L55-L87) describe the read-only SQLite path with `wacli.db` and a separately held `session.db`. |
| [`lharries/whatsapp-mcp`](https://github.com/lharries/whatsapp-mcp) (MIT), Go bridge on whatsmeow | Last release v0.0.1, 2025-04-06; HEAD `7d6a06d`, 2025-07-13, a README change only. Its [`go.mod`](https://github.com/lharries/whatsapp-mcp/blob/7d6a06d/whatsapp-bridge/go.mod) pins a whatsmeow from 2025-03-18. Open [maintenance request #220](https://github.com/lharries/whatsapp-mcp/issues/220) and [dependency report #109](https://github.com/lharries/whatsapp-mcp/issues/109). | **Not maintained: a fixture layout only.** Its [source](https://github.com/lharries/whatsapp-mcp/blob/7d6a06d/whatsapp-bridge/main.go) confirms `store/messages.db` and `store/whatsapp.db`; the reader keeps that layout for tests. The bridge also logs message content and serves unauthenticated send and download endpoints on an all-interface bind ([#215](https://github.com/lharries/whatsapp-mcp/issues/215)). Not for live pairing. |
| [whatsmeow](https://github.com/tulir/whatsmeow) (MPL-2.0), the library | Active: HEAD `3fe87b2`, 2026-11-27; no GitHub release. | The library under both bridges. Its activity does not update the binaries built on an older pin. |
| [`mautrix-whatsapp`](https://github.com/mautrix/whatsapp) (AGPL-3.0) | v0.2611.0, 2026-11-16; HEAD 2026-11-27. | Maintained, but needs Matrix infrastructure and keeps message history there. Not adopted. |
| [Baileys](https://github.com/WhiskeySockets/Baileys) (MIT), TypeScript | v7.0.0-rc14, 2026-07-29; HEAD 2026-11-13. | A library, not a ready-made local mirror. Not adopted. |
| [WhatsApp Business Cloud API](https://developers.facebook.com/docs/whatsapp/cloud-api/overview) | n/a | For business numbers and webhooks; no history of a personal account. Not usable. |

Unresolved:

- **History coverage, read receipts and logout behavior are untested on a real account.** Only an operator-authorized run on a nonessential number can verify them (see "Acceptance").
- **Only a logout that wacli itself observed is seen by the gate** (see "Freshness"). The marker that shows it is absent when no wacli was running to observe the revocation, when the logout went unseen, or when the marker could not be written, so its absence proves nothing. The silence rule is the fallback.
- **The pinned source is not a live store.** The columns, types and units come from the v0.26.1 source; what a real `wacli.db` holds is checked at acceptance step 2.
- **Whether the reader stays valid across wacli releases** is not established: it is pinned to v0.26.1, and a newer release needs its schema checked first.

### Account risk

Any bridge is an unofficial client of WhatsApp, and the risk to the account is the operator's, not the gate's:

- [WhatsApp's linked-device guidance](https://faq.whatsapp.com/378279804439436) says a linked device is logged out if the primary device has not been used for 14 days, and warns that linking an unofficial app or site may result in a temporary or permanent ban. The [EEA terms](https://www.whatsapp.com/legal/terms-of-service-eea) restrict unauthorized use and collection of data and reverse engineering. **Read-only ingestion is not an exemption**, and no reliable ban rate exists. The whatsmeow reports [#1203](https://github.com/tulir/whatsmeow/issues/1203) (a 401 logout) and [#810](https://github.com/tulir/whatsmeow/issues/810) (account warnings) are anecdotes, not a probability.
- Pair only a number whose loss is acceptable.
- The bridge appears in the phone's Linked devices list. After a logout, or the 14 days, the bridge stops receiving until the operator pairs again.
- Whether wacli sends a read receipt is not established by this research: marking a chat read is an explicit call in whatsmeow, but the acceptance run checks the sender's phone instead of assuming it.

### The layout the gate expects

The directory given as `--source` is wacli's store directory. If it holds a `wacli.db`, the reader uses the wacli layout; otherwise it reads the `lharries` fixture layout (below).

**wacli v0.26.1, `<store>/wacli.db`**, table `messages` ([DDL](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/internal/store/schema.sql#L58-L100), [writer](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/internal/store/messages.go#L108-L126), [conversions](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/internal/store/types.go#L157-L199), [sync mapping](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/internal/app/sync.go#L484-L544)). The table has `rowid INTEGER PRIMARY KEY AUTOINCREMENT` and `UNIQUE(chat_jid, msg_id)`. The columns the reader selects:

| Column | Type in the DDL | Used as |
|---|---|---|
| `msg_id` | `TEXT NOT NULL` | the message's identity (with the chat) |
| `chat_jid` | `TEXT NOT NULL` | the conversation (`thread_handle`); a chat ending `@broadcast` is left out (WhatsApp status broadcasts are kept in a different table) |
| `sender_jid` | `TEXT`, nullable | the sender (`sender_handle`); a NULL or empty sender is skipped and counted |
| `ts` | `INTEGER NOT NULL` | the time: Unix **seconds** (`t.UTC().Unix()`; 0 when wacli had no time, and such a row is skipped and counted). Not milliseconds, not text |
| `from_me` | `INTEGER NOT NULL` | `0` received, `1` the operator's own (read for `answered` and for commitments, never an item). wacli writes a Go bool as an integer, so any other value is not writer output and is skipped and counted |
| `display_text` | `TEXT`, nullable | the text, for the classifier only. It is wacli's rendered text and can include reply or reaction context, not only the raw body |
| `media_type` | `TEXT`, nullable | attachment presence only, as the SQL flag `COALESCE(TRIM(media_type), '') <> ''`; wacli trims it and stores blank as NULL. The type itself is never selected or served, and a flag says that media was indexed, not that bytes were downloaded or that purged media never existed |

The other columns (names, captions, file names, file types, media paths and keys and the rest) are never selected, and `session.db` is never opened. If a column differs from the table above, the query fails and the account is `stale` with the fixed outage error, never empty and never partial.

The reader opens the file with SQLite `mode=ro`, never `immutable=1`: the database is live and in WAL mode, and immutable would tell SQLite that it cannot change ([SQLite and WAL notes](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/docs/integrations.md#L55-L87)).

**`lharries/whatsapp-mcp` (fixture layout only)**: `<store>/messages.db` has `messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, ...)`, with `timestamp` the text the Go SQLite driver writes for a `time.Time` (`2026-01-05 18:00:00.123456789+01:00`; [driver v1.14.24](https://github.com/mattn/go-sqlite3/blob/v1.14.24/sqlite3.go)); `<store>/whatsapp.db` has `whatsmeow_device`, and no row there is `blocked`. This layout is the only one in which the gate reads a session file, and only for that row.

### The names the stores hold (schema evidence)

The gate never selects a name (above). `glovebox label suggest` reads the columns marked "Read as" below, from `wacli.db` and for the chats of its window only, and nothing else (`docs/prd/label-suggestions-unmatched.md`, tickets 3 and 4, GLB-2.03, GLB-2.04; `src/glovebox/suggest/whatsapp.py`, `NAME_KINDS`; what it does with them is in `docs/contact-labels.md`, "Names on the plan"). This part is schema only: no value and no ID of a real store is in this repository.

**Where it comes from.** The DDL is that of the pinned commit, `internal/store/schema.sql` lines 13 to 22 ([source](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/internal/store/schema.sql#L13-L22)); the session that wrote this had no web access, so the operator fetched it and relayed it on 2026-12-18. The operator also ran `.schema contacts` on the live `wacli.db` of the gate host and reports that it matches column for column (`user_version` 0), with three `retrieval_contacts_*` triggers besides, which hold no name and which no reader touches. `tests/test_name_schemas.py` compares the block below with the `contacts` table of the builder in `tests/suggest_fixtures.py`.

```sql
CREATE TABLE IF NOT EXISTS contacts (
    jid TEXT PRIMARY KEY,
    phone TEXT,
    push_name TEXT,
    full_name TEXT,
    first_name TEXT,
    business_name TEXT,
    system_name TEXT,
    updated_at INTEGER NOT NULL
);
```

**Who wrote each column.** Authorship says whose words a name is, and the plan shows it beside the name: the operator's own (the phone's address book), or the contact's (attacker-writable text, which the label rule does not make safe). It does not decide how a name is accepted: that is one rule for both, below. The column is the operator's reading of wacli and whatsmeow; the session that wrote this could not read those sources, so it is **not confirmed against them**, and a column that turns out to be something else moves to "contact-chosen" or "never read", never the other way without the operator.

| Column | What it holds | Authorship | Shown beside the name | Read as |
|---|---|---|---|---|
| `jid` | the contact's ID, the key | not a name | none | the key of a row |
| `phone` | a number wacli holds for the ID; its spelling is not verified | not a name | none | not read |
| `full_name`, `first_name` | the name in the phone's address book, synced to linked devices through app state | the operator's own | `your phone's contacts` | `WhatsApp contact name` |
| `push_name` | the name the contact set in their WhatsApp profile | contact-chosen | `chosen by the contact` | `WhatsApp push name` |
| `business_name` | the name a WhatsApp business set for itself | contact-chosen | `chosen by the contact` | `WhatsApp business name` |
| `system_name` | not established | **unknown** | never read | not read |
| `updated_at` | when the row was written | not a name | none | not read |

**How a name is accepted** is one rule for every column above, no matter who wrote it (`docs/prd/label-suggestions-unmatched.md`, "What is decided", item 2, and the operator's answers of 2026-12-18 to questions 1 to 3; ADR 0001, addendum GLB-2.04). `label suggest` checks the name against the label rule the moment it reads it and keeps only one that passes: a name that fails is hidden entirely, and the plan says only that a name is held. It shows the name only on a terminal, beside its author; without one it asks the database, in the name's place, whether the column holds a name. A name becomes a label only on that one contact's line, by a key the operator presses (a letter for the operator's own, `!` and a letter for the contact's) or by a label they type, never automatically, in bulk or through `--yes`; what is stored is then an operator label. Where `contacts` is not the table above, the query fails and the source line says `names not available`; the events do not depend on it.

`messages.chat_name`, `messages.sender_name` and `chats.name` are not in this table on purpose: they are wacli's rendered names, a contact name where it has one and otherwise a push name, so the author of one cannot be told, and they stay never read.

**`session.db`, schema only.** The operator also reports the live `session.db` of the gate host (the `label suggest` exception above reads only the map):

```sql
CREATE TABLE whatsmeow_lid_map (
	lid TEXT PRIMARY KEY,
	pn  TEXT UNIQUE NOT NULL
);
CREATE TABLE whatsmeow_contacts (
	our_jid        TEXT,
	their_jid      TEXT,
	first_name     TEXT,
	full_name      TEXT,
	push_name      TEXT,
	business_name  TEXT,
	redacted_phone TEXT,
	PRIMARY KEY (our_jid, their_jid),
	FOREIGN KEY (our_jid) REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE
);
```

That settles the shape of the LID map: one `pn` for each `lid`, and one `lid` for each `pn`, in the table and the two columns `lid_map.py` reads. What the two columns hold (the user part of an ID, or the whole ID) is not part of a schema and stays as the reader checks it, value by value. `whatsmeow_contacts` has the same name columns as wacli's `contacts` and the same authors, but it is outside the exception: the authorizer of the LID map reads two columns of one table and nothing else, and a name is read from `wacli.db` alone, if at all.

## What an item is

- Only **received** messages are items (`from_me` is `0`). A NULL or other flag does not establish that a message was received, so such a row is skipped and counted. The operator's own messages (`1`) are never items, and so are status updates and broadcast lists (chats ending `@broadcast`).
- **`answered`.** The operator's own messages are read for two purposes: whether an item was answered, and whether the operator made a promise (`by_me` commitments, `docs/inference.md`). Per message the chat, the time and the text are selected (`whatsappdb.WACLI_SENT_QUERY`, `WHATSAPP_MCP_SENT_QUERY`), never the sender, the media or a name, and only a flag of `1` counts as the operator's. `answered` uses only the metadata: the gate stores the thread handle and the sent minute, for the 30-day window, and the messages are never items. The text goes to the quarantined classifier alone, in memory, which reads it for a promise; the gate stores none of it (a stored commitment is a closed value, a due minute and a keyed digest of the message) and serves none. Two messages of one chat in one minute are two; a status update or broadcast list is no conversation and answers nothing. An item is `answered: yes` when the operator wrote in its chat in a later minute, in a group too, whoever wrote the item; a message in the same minute does not count, since minutes cannot be put in order. A message of the operator whose time or chat cannot be read is skipped and counted (`incomplete`), because it may have answered an item, and so are those over the 50,000 (distinct chat and minute) cap; they put the window in doubt (`WhatsAppMessages.sent_gap_end`): all of it for a message that cannot be placed, the time before the oldest one kept for the cap. An item with no message of the operator after it is then `answered: unknown`, not `no`, when that time ends after the item's minute; a message that is there still makes it `yes`. A reply on another channel, or in a chat under another JID, leaves the item `no`. The bridge's read state does not exist, and `read_status` stays `unknown`: `answered` is what covers the need. A bridge served over HTTP (the stand-in) says that it delivers the operator's messages with `"outgoing_included": true` and marks each with `"from_me": true` (and gives its `text`, if it wants it read for a promise), and may name spans in which it cannot vouch for having all of them as `"outgoing_gaps": [{"from", "to"}]` (an unreadable list is the whole window, and so is any message that names no sender and is not the operator's flagged own, or a conversation that cannot be read: what it was cannot be told); without `outgoing_included`, items are `answered: unknown`.
- `thread_handle` stands for the chat (a direct chat or a group, by its JID) and `sender_handle` for the sender as the bridge records it; the gate turns both into opaque handles. Chat names, contact names, file names, media paths and keys and every other column are never selected (`whatsappdb.WACLI` and `whatsappdb.WHATSAPP_MCP` hold the queries).
- **Labeling a contact.** An operator label (`glovebox label add --contact ID --label TEXT`) matches the sender ID as the bridge records it, whole and in lower case: type the full ID (`4915…@s.whatsapp.net`, or with a device, `4915…:12@s.whatsapp.net`), not the phone number. The IDs are never cut to an address, so a contact and its device are two contacts and each needs its own label.
- `read_status` is always `unknown`: the gate keeps no read state and asks WhatsApp for none. `has_attachments` is true when a media type is recorded; nothing of the media is read or downloaded.
- The text goes to the quarantined classifier in memory and nowhere else; the gate stores, logs and serves none of it. A message that cannot be understood (no ID, chat or sender, a time that is not a number in range) is skipped and counted (`incomplete`). A row whose time cannot be read cannot be placed in the window, so it counts as skipped even if it is old. A row whose sender flag, chat or sender is unreadable counts as skipped when its time puts it in the window. Only a row with a real time outside the window, a broadcast or one of the operator's own is left out silently. So does any excess over 50,000 messages in the window.
- **One range of times, for the query and the decoder alike.** A wacli time above 0 and below 100000000000 (the year 5138) is seconds and is placed by its value; a future one is left out. A time of 0 or below (wacli writes 0 when it had no time) says nothing about when, and a time at or above the limit is milliseconds or damage: it is kept and counted, never taken for a future row, and the decoder refuses it too, so a value a clock could still represent (173568960000 reads as the year 7470) is not silently dropped.
- The 30-day window is counted back from the gate's clock. A bridge has history only from pairing (plus whatever history WhatsApp sent to the new linked device, which is the bridge's to ingest), so right after pairing the window is shorter than 30 days; nothing older ever existed here.
- The store is read at every tool call, like every source, and only the window's rows are kept.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`. For WhatsApp it is **`gateway`**, not `provider`: the bridge's session holds the keys of a linked device, which can send, react, delete and mark read, wacli has commands that do so, and the store files are writable by their owner. What holds the line is the gate, and that agents cannot reach the bridge:

- The gate has no write tool and exposes no operation that sends, reacts, deletes, marks read or pairs (ADR 0003). Pairing is not an MCP operation or a `glovebox` command: it is done on the bridge itself.
- **The gate runs no wacli command and opens no socket of the bridge.** It opens one file, `wacli.db`, with `chatdb.open_read_only`: `mode=ro`, `query_only`, and an authorizer that refuses everything except reading, so an `UPDATE`, `ATTACH`, `PRAGMA` or schema change fails inside SQLite. It never opens `session.db` (only the operator's `glovebox label suggest` does, for the LID map: "The one exception: `label suggest` reads the LID map" below), and it looks at one other directory entry, `SESSION_REVOKED`, only to see that it exists: it never opens or reads it. Tests put a fake `wacli` first on the gate's PATH and assert it is never run, make `session.db` unreadable and absent and assert nothing changes, make the marker unreadable and full of hostile text and assert only its presence counts, attempt each write on the connection, and check that the rows and the session file are unchanged after reads.
- With an `http(s)` source (the test tier's stand-in, or a bridge on another host) the gate makes one request, `GET` of the configured location, and no other method; a test records every request the stand-in receives and asserts that. A source on another host needs `--credentials` (a file holding its bearer token, mode `0600`, sent only over https), as for iMessage.
- **The bridge session could write.** Agents cannot reach it: they run as other Linux users, possibly on other hosts, and reach only the gate's MCP endpoint with an agent token. Anything that can run as the gate's or the bridge's user can send as the operator; that is outside what the gate claims (ADR 0001). Do not run wacli's send or state-changing commands against this account, and never run it under a user an agent can use.

### The one exception: `label suggest` reads the LID map

WhatsApp may record a one-to-one chat under a LID (`<digits>@lid`) and not under the number, and a card carries no LID. The operator's `glovebox label suggest` (`docs/contact-labels.md`, "WhatsApp LIDs"; GLB-2.01, ADR 0001 addendum) therefore opens `session.db`, beside `wacli.db`, for the map from a LID to its number, so that it can show who a LID chat is. This is an exception to "the session is never opened" that holds for that command only; the gate, its read path and its tools are not changed and still never open `session.db`. It is bounded this way (`src/glovebox/suggest/lid_map.py`):

- **Only when needed.** The file is opened only if `wacli.db` has a one-to-one chat under an `@lid` ID of the window, and the query names only those LIDs.
- **Opening method.** A SQLite URI of the form `file:<path>?mode=ro&immutable=1`: read-only, never created, and with `immutable=1` SQLite takes no lock and writes no journal, WAL or shared-memory file, so the read leaves the file, the directory and the live bridge as they were (a test compares every byte, modification time and directory entry of the store before and after, with the bridge's WAL mode and its files in place). The price is that a mapping the live bridge committed and has not yet checkpointed into the main file is not seen: its LID stays an unresolved candidate. SQLite documents the result as undefined if the file changes while it is open, so the file's size and modification time are compared before and after the read, and a read during which they changed joins nothing (`session.db changed while it was read`). The connection is also `query_only` and no wacli or whatsmeow client is started or attached (a test makes starting any process fail).
- **Only the map.** The authorizer allows `SELECT` and a read of the columns `lid` and `pn` of the table `whatsmeow_lid_map` and denies every other read, so the keys, the identity and the contact tables of the session cannot be read through that connection (a test records every action SQLite asks the authorizer about, over a `session.db` that holds a sentinel in every other column, and asserts that only those two columns are read). The values are used in memory for the run and kept nowhere.
- **Fail closed, retain the candidate.** No `session.db`, a file that is not a regular file or not a database, a table or column other than the ones named, a `pn` that is not, as a whole value, the digits of an E.164 number or `<digits>@s.whatsapp.net` (a LID in the `pn` column is no number), and a LID that the map gives two numbers all join nothing (so does one that two stores tie to different numbers, in either order, and one that a map gives two numbers is not joined by another store's map either), and the LID chat stays a candidate of its own, marked `number hidden (LID)`, with the source line saying `LID map unavailable (…)` in fixed words where the file or its shape is the problem (a row with a value that is not well formed is skipped on its own, and the source line then counts that LID chat as not joined; a LID with conflicting numbers, in one map or between two stores, is marked `number hidden (conflicting numbers)` and counted on its own line of the plan, in place of `number hidden (LID)`). The table and its two columns (`whatsmeow_lid_map (lid, pn)`) match the schema of the live `session.db` of the gate host, which the operator reported on 2026-12-18 (schema only, "The names the stores hold" above). What a `lid` or a `pn` holds, the user part of an ID or the whole ID, is not part of a schema, and each value is checked as described.

## Freshness: what the gate can and cannot see

- **A missing, unreadable or non-listable store** (no `wacli.db`, a mode that keeps the gate out, a directory it cannot enter) is `blocked`, with the fixed outage error and the last sync time kept.
- **A revoked session that wacli saw is `blocked`.** wacli v0.26.1 records a terminal, observed remote revocation in a file beside the store, `<store>/SESSION_REVOKED` (a reason and an RFC3339 time; [marker source](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/internal/app/session_state.go#L16-L54)), and clears it on a confirmed login. The gate checks only that the file exists, as wacli itself does, and never reads it: its text comes from the server. A present marker makes the account `blocked`, with the fixed outage error and the last sync time kept, even while the history is fresh and readable. It is `current` again as soon as a login clears the file.
- **No logout flag was found in `wacli.db`.** The marker's absence is not proof of a working session: no wacli may have been running to observe the revocation, the logout may have gone unseen, or the marker may not have been written. The gate does not infer a logout from a message-level `revoked` flag, from old timestamps or from quiet traffic, except through the silence rule below.
- **The silence rule stays as the fallback.** The account is `stale` when the history shows no activity of any kind (a received or sent message) in the last **72 hours**, and when it holds no messages at all, which is also what an account that was paired but never synced looks like. Set the limit with `GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS` (whole hours; `0` turns the check off; a bad value stops the service from starting). An operator who is quiet on WhatsApp for longer gets `stale` too, which is the safe side of the guess. Rows dated after the minute of the gate's clock count for nothing. The check applies to the local store only: a bridge answers for its own freshness. A logout wacli did not see therefore reads `current` until the limit passes.
- A store the gate cannot understand (a layout change, a damaged file, a missing column) is `stale`, never empty.
- **A message that wacli syncs is noticed without a read (GLB-5.03).** `glovebox.whatsapp.sync` keeps wacli running, so its store changes when a message arrives. The gate looks at the size and modification time of `wacli.db`, its write-ahead log `wacli.db-wal` (the `lharries` layout's `messages.db` and its log too) and the `SESSION_REVOKED` marker, every second, without opening any of them, and refreshes the account once the files have been still for a second (`docs/inference.md`, "Classify on arrival, not on read"). A store the gate watches this way is not changed by watching it. Over HTTP (a bridge or stand-in) the account is refreshed at `GLOVEBOX_ARRIVAL_POLL_SECONDS`.

## Build and run wacli

Do this as the gate's user, on the gate's host. Pairing and the commands below are the operator's; the gate has no part in them. The setup follows the pinned [README quickstart](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/README.md#L24-L55) and [install and store notes](https://github.com/openclaw/wacli/blob/83869f1e16c4e5224b6eca7c470d2afa7ff5595b/docs/install.md#L24-L89); the commands were read from that source and not run here, so confirm with `wacli --help` for the version you installed.

1. **Install the pinned release**, v0.26.1, as the install notes describe, and not `@latest`. Record the version it reports.
2. **A private store directory, before the first run:**

   ```sh
   install -d -m 700 ~/glovebox-whatsapp
   umask 077
   ```

   Give wacli this directory explicitly, with `--store "$HOME/glovebox-whatsapp"` on every command (or `WACLI_STORE_DIR`), and use the same path as the gate's `--source`. The default store (`$XDG_STATE_HOME/wacli` or `~/.local/state/wacli` on Linux, with the legacy `~/.wacli` if it exists and the default does not; `~/.wacli` elsewhere) can be overridden by named or default accounts, so an explicit directory avoids picking the wrong one. The files wacli creates there are `0600` inside the `0700` directory.
3. **Pair** (a nonessential number, authorized by you): `wacli --store "$HOME/glovebox-whatsapp" auth`, then scan the QR code it prints under Settings, Linked devices on the phone. The first sync runs as part of it.
4. **Keep it syncing**: `wacli --store "$HOME/glovebox-whatsapp" sync --follow` as the gate's user, for example under a LaunchAgent or a systemd user unit. The gate reads whatever that process has written, and the revocation marker only appears while it runs.
5. **Check the layout, read-only**, before registering the account (the gate itself is not involved):

   ```sh
   sqlite3 -readonly ~/glovebox-whatsapp/wacli.db ".schema messages"
   ```

   It must show the columns, types and constraints of "The layout the gate expects". If one differs, stop and report: `whatsappdb.py` needs the real layout first.

## Local history, and who can read it

- wacli keeps **everything it receives, forever**: `wacli.db` holds the rendered text of every message it has seen (and chat and contact names, file names and media paths), and `session.db` holds the **session keys**. Neither is pruned by wacli, and the 30-day window is a limit of the gate, not of this history. Media bytes are stored only if wacli is asked to download them; the gate never asks. Check retention at acceptance, as it was read from the source and not observed.
- The store directory is owned by the gate's user with mode `0700` and the files `0600`, and wacli runs as that user. The agents' Linux users are other users, so they get `Permission denied`; the operator checks this at acceptance. If the host has agent accounts, none may be in a group that can read the directory.
- Glovebox stores no raw message text. Its database (`GLOVEBOX_DB`) holds handles, permitted fields, classifications and sync state; the SQLite connection keeps temporary tables in memory.
- To limit wacli's own history, the operator deletes old rows or the files while wacli is stopped; deleting `session.db` unpairs the device.

## The test tier

The seeded WhatsApp stand-in (`standins:9107`, `GLOVEBOX_STANDIN_WHATSAPP`) serves a fictional conversation at `GET /`:

```sh
glovebox account add whatsapp-test --kind whatsapp --source http://127.0.0.1:9107
glovebox token issue --account whatsapp-test --label test-agent
```

The tests (`tests/test_whatsapp.py`) drive it with a real MCP client: the mapping, `blocked` and `stale`, no request but `GET /`, no pairing tool, account scope, bearer authentication, and a hostile corpus in every field the bridge, a sender or a chat participant controls (bodies, captions, contact and group names, quotes, reactions, filenames, content types, and the bridge's error text). `tests/test_whatsapp.py` also builds `messages.db` and `whatsapp.db` of the fixture layout. `tests/test_wacli.py` builds a `wacli.db` with the DDL of the pinned source (`WacliStore`) and checks the mapping, the unreadable-row accounting, the one range of times for the query and the decoder, silence, `blocked` and `stale`, the revocation marker, that the session file is never opened and no wacli command is run, the connection's read-only guarantee, account scope, the hostile corpus, and that no text is stored. A second, looser table stands in for a store that does not follow the pinned DDL.

## Acceptance (operator-only)

Run once at merge, as the gate's user on the gate's host, **in an isolated gate: a scratch database, another port, and a checkout of your own. Not the shared test tier and not the production install.** If pairing is not possible, record the source as `blocked` with the reason; the ticket then closes as blocked, not as delivered.

1. **Install wacli v0.26.1 and pair** as in "Build and run wacli" (steps 1 to 4), with the store in a `0700` directory. Record the version it reports and the date next to the result.
2. **Check the layout** against the pinned DDL, read-only (step 5 of "Build and run wacli"). Also look at the real values: `sqlite3 -readonly <store>/wacli.db "select typeof(ts), typeof(from_me), count(*) from messages group by 1, 2"` should show `integer` for both, and `select min(ts), max(ts) from messages` should be Unix seconds (about 1.7 billion), `select distinct from_me from messages` only `0` and `1`. If not, stop and report.
3. **An isolated gate** on a free port with a scratch database:

   ```sh
   export GLOVEBOX_DB=$(mktemp -d)/acceptance.db GLOVEBOX_PORT=18765
   <checkout>/.venv/bin/glovebox account add whatsapp --kind whatsapp --source <store directory>
   export GLOVEBOX_CHECK_TOKEN=$(<checkout>/.venv/bin/glovebox token issue --account whatsapp 2>/dev/null)
   <checkout>/.venv/bin/glovebox serve &
   ```

4. **Live messages appear as items.** `<checkout>/.venv/bin/python scripts/imessage_check.py --url http://127.0.0.1:18765/mcp` (the script is named for iMessage but asks for any account). Expect `read_only_enforcement: gateway`, status `current`, a recent last sync, and items that carry only handles, minute-precision `received`, `read_status: unknown` and `has_attachments`, with no text. `incomplete` means some rows could not be read (look at the values in step 2); `stale` means the layout did not match or the store shows no recent activity; `blocked` means the gate cannot open `wacli.db` or the revocation marker exists.
5. **A newly received message.** Send a message to the paired number from another phone, wait a few seconds, run step 4 again: one more item with a newer `received` time.
6. **Reading sends no read receipt.** On the sender's phone the message from step 5 must still show two grey ticks (delivered, not read) after the gate has served it. Do not open the chat on the paired phone. Also check, below the gate, that the count of the operator's own messages did not change: `sqlite3 -readonly <store>/wacli.db "select count(*) from messages where from_me = 1"` before and after.
7. **Lost session.** With wacli syncing, unlink the device on the phone and wait for wacli to notice. If wacli observes the revocation, `<store>/SESSION_REVOKED` appears and step 4 shows `blocked`, never `current` with no items; clear it by pairing again. If no marker appears (an unseen logout), the gate cannot tell: expect `current` until the silence limit passes (set `GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS=1` for the check, with no new messages arriving) and then `stale`. Record which of the two you saw.
8. **The gate never ran wacli, opened the session or read the marker.** While the gate is running, `ls -l <store>/session.db` shows an unchanged modification time between two runs of step 4, and no `wacli` process was started by the gate (`ps` shows only the one you started).
9. **Agents cannot read the history.** For each agent user that exists on this host: `sudo -u <user> cat <store>/wacli.db` and the same for `session.db` fail with `Permission denied`. Agents on other hosts have no account here.
10. Stop the isolated gate (`kill %1`) and delete the scratch directory. Leave wacli running if the account stays in use.

Record the result on the ticket: delivered (all steps pass), or `blocked` with the step that failed and the reason.
