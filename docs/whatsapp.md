# Source: WhatsApp

The `whatsapp` source serves the operator's received WhatsApp messages as messenger items: handles and permitted fields only, the rolling 30 days, read-only (ADR 0003, ticket 20). It is implemented and tested against the test tier's HTTP stand-in and a synthetic bridge store. **It has not been run against a real bridge or a paired account: that is the operator's acceptance run below, and until it passes the source is not delivered** (ADR 0003: a stand-in never counts as delivering a source). **The bridge the reader targets today is not a maintained one** (see "Research status", sourced on 2026-11-28): the reader is fixture-tested against the table layout of `lharries/whatsapp-mcp`, whose last release is from April 2025, and the maintained candidate, `wacli`, has a different schema and needs its own reader. Live delivery is unproven and the first ticket checkbox (a maintained bridge) is not yet met; see the status below before pairing anything.

## Status: live pairing is blocked on an operator decision

The sourced comparison below closes the documentation gap of the first ticket checkbox. It does **not** close the checkbox itself, which asks for a maintained bridge that the adapter uses. Until the operator decides, the source stays blocked for live use:

- **Do not pair an account**, and do not register a real WhatsApp store as an account on the test or production gate.
- **Option A, adopt a maintained bridge:** the operator authorizes a version-pinned `wacli` (or another maintained bridge) and a reader for its schema. That adds a runtime dependency and changes what the gate trusts, so it is a separate, authorized change (see "Research status" for what the reader needs), followed by the acceptance run.
- **Option B, close the source as blocked:** the operator records the source as `blocked` with the reason (for example, no maintained bridge adopted); the ticket then closes as blocked, not as delivered (ADR 0003).

What is built stays: a read-only reader of the `lharries/whatsapp-mcp` layout, fixture-tested, and the stand-in path. Neither is a delivery claim.

## The access method, and why

WhatsApp has no read API for a personal account. The only route is a **linked device**: a program that pairs with the operator's phone the way WhatsApp Web does (Settings, Linked devices, scan a QR code) and then receives the account's messages. The gate does not speak the WhatsApp protocol itself. A bridge does, keeps its history in SQLite, and the gate reads that history read-only without calling the bridge.

### Research status

Sourced on 2026-11-28 from GitHub and WhatsApp's own pages (release pages, commit logs, source at the pinned revisions, open issues). Nothing was paired and no account, credential or message was touched. Dates are the days the pages showed; check them again before relying on them.

| Option | Maintenance (checked 2026-11-28) | Fit and verdict |
|---|---|---|
| [`lharries/whatsapp-mcp`](https://github.com/lharries/whatsapp-mcp) (MIT), Go bridge on whatsmeow | Last release v0.0.1, 2025-04-06; HEAD `7d6a06d`, 2025-07-13, a README change only. Its [`go.mod`](https://github.com/lharries/whatsapp-mcp/blob/7d6a06d/whatsapp-bridge/go.mod) pins a whatsmeow from 2025-03-18. Open [maintenance request #220](https://github.com/lharries/whatsapp-mcp/issues/220) and [dependency report #109](https://github.com/lharries/whatsapp-mcp/issues/109). | **The layout the reader targets today, and not a maintained bridge.** Its [source](https://github.com/lharries/whatsapp-mcp/blob/7d6a06d/whatsapp-bridge/main.go) confirms `store/messages.db` (`messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, ...)`) and `store/whatsapp.db`. It does not meet the ticket's "maintained bridge" requirement, so it stays the fixture layout and is not recommended for live pairing. The bridge also logs message content and serves unauthenticated send and download endpoints on an all-interface bind ([#215](https://github.com/lharries/whatsapp-mcp/issues/215)); a read-only Glovebox connection does not contain the bridge process. |
| [`steipete/wacli`](https://github.com/steipete/wacli) (MIT), Go CLI on whatsmeow | Release [v0.26.1](https://github.com/steipete/wacli/releases/tag/v0.26.1), 2026-11-16; HEAD `81ae2b4`, 2026-11-21. | **The recommended candidate for a version-pinned adapter; not adopted in this change.** Its [versioned integration docs](https://github.com/steipete/wacli/blob/v0.26.1/docs/integrations.md) give an explicit read-only SQLite path: `wacli.db` plus a separately held `session.db`. Its `messages` use `msg_id`, a Unix `ts` and `display_text`, so it is not drop-in. A reader would need the schema mapped, the send and state commands and the session keys kept out of the reader, and narrow evidence of logout and freshness. That is a new runtime dependency and a change to what the gate trusts, so it needs the operator's decision first. |
| [whatsmeow](https://github.com/tulir/whatsmeow) (MPL-2.0), the library | Active: HEAD `3fe87b2`, 2026-11-27; no GitHub release. | The library under the bridges above. Its activity does not update the binaries built on an older pin. |
| [`mautrix-whatsapp`](https://github.com/mautrix/whatsapp) (AGPL-3.0) | v0.2611.0, 2026-11-16; HEAD 2026-11-27. | Maintained, but needs Matrix infrastructure and keeps message history there. Not adopted. |
| [Baileys](https://github.com/WhiskeySockets/Baileys) (MIT), TypeScript | v7.0.0-rc14, 2026-07-29; HEAD 2026-11-13. | A library, not a ready-made local mirror; a bridge would have to be written here. Not adopted. |
| [WhatsApp Business Cloud API](https://developers.facebook.com/docs/whatsapp/cloud-api/overview) | n/a | For business numbers and webhooks; no history of a personal account. Not usable. |
| The bridge's own REST API or MCP server | n/a | Has `send` next to the reads and no read-only credential. Never called by the gate. |

Unresolved:

- **No maintained bridge is wired up.** Adopting `wacli` needs the reader above and the operator's go-ahead. Until then the source is fixture-tested only.
- **History coverage, read receipts and logout behavior are untested on a real account.** Only an operator-authorized run on a nonessential number can verify them (see "Acceptance").
- **Whether the `wacli` session or health data can show a logout** without reading session keys is not established.
- **Whether a bridge built on the March 2025 whatsmeow pin still connects and pairs against current WhatsApp servers** is not established. The whatsmeow reports above are anecdotes, and nothing here has run against a live account.

### Account risk

Any of these is an unofficial client of WhatsApp, and the risk to the account is the operator's, not the gate's:

- [WhatsApp's linked-device guidance](https://faq.whatsapp.com/378279804439436) says a linked device is logged out if the primary device has not been used for 14 days, and warns that linking an unofficial app or site may result in a temporary or permanent ban. The [EEA terms](https://www.whatsapp.com/legal/terms-of-service-eea) restrict unauthorized use and collection of data and reverse engineering. **Read-only ingestion is not an exemption**, and no reliable ban rate exists. The whatsmeow reports [#1203](https://github.com/tulir/whatsmeow/issues/1203) (a 401 logout) and [#810](https://github.com/tulir/whatsmeow/issues/810) (account warnings) are anecdotes, not a probability.
- Pair only a number whose loss is acceptable, and only once the operator has authorized the run.
- The bridge appears in the phone's Linked devices list. After a logout, or the 14 days, the account is `blocked` until the operator pairs again.
- Whether a bridge sends a read receipt is not established by this research: marking a chat read is an explicit call in whatsmeow, but the acceptance run checks the sender's phone instead of assuming it.

### The layout the gate expects

Fixture-tested against the `lharries/whatsapp-mcp` layout; live delivery is unproven. If a `lharries/whatsapp-mcp` store differs from this, only `whatsappdb.py` changes: its queries and two table names are all of it. A `wacli` store is a different schema and needs a reader of its own, a new source or a second mapping, after the operator's decision.

- `<store>/whatsapp.db` has a table `whatsmeow_device`. A row means a paired device. The pinned whatsmeow [logout handler](https://github.com/tulir/whatsmeow/blob/06705625cf82/connectionevents.go) deletes the session on device removal or a recognized logout, and its [SQL store](https://github.com/tulir/whatsmeow/blob/06705625cf82/store/sqlstore/container.go) deletes the `whatsmeow_device` row. No row, a missing file or an unreadable one is **`blocked`**. A file without that table is a layout the gate does not know: `stale`. **A row is stored credentials, not proof of liveness**: a bridge that is stopped or disconnected keeps it, and the gate then sees only silence (below). The history database is separate and survives a logout.
- `<store>/messages.db` has `messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, ...)`. `timestamp` is the text the Go SQLite driver writes for a `time.Time` (`2026-01-05 18:00:00.123456789+01:00`; [driver v1.14.24](https://github.com/mattn/go-sqlite3/blob/v1.14.24/sqlite3.go) binds it as text with a numeric offset); a time with no offset is not understood and the message is skipped and counted.

## What an item is

- Only **received** messages are items (`is_from_me` is `0`). A NULL or other flag does not establish that a message was received, so such a row is skipped and counted. The operator's own messages (`1`) are left out silently, and so are status updates and broadcast lists (chats ending `@broadcast`).
- `thread_handle` stands for the chat (a direct chat or a group, by its JID) and `sender_handle` for the sender's number as the bridge records it; the gate turns both into opaque handles. Chat names, contact names, file names, media URLs and keys and every other column are never selected (`whatsappdb.MESSAGES_QUERY`).
- `read_status` is always `unknown`: the bridge keeps no read state, and the gate asks WhatsApp for none. `has_attachments` is true when `media_type` is set; nothing of the media is read or downloaded.
- The text goes to the quarantined classifier in memory and nowhere else; the gate stores, logs and serves none of it. A message that cannot be understood (no ID, chat or sender, a time without an offset) is skipped and counted (`incomplete`). A row whose time cannot be read (empty, not a date, not text, or a date with no offset) cannot be placed in the window, so it counts as skipped even if it is old. A row whose sender flag, chat or sender is unreadable counts as skipped when its time puts it in the window. Only a row whose time starts with a real date outside the window (its first ten characters, whatever follows), a broadcast or one of the operator's own is left out silently. So does any excess over 50,000 messages in the window.
- The 30-day window is counted back from the gate's clock. A bridge has history only from pairing (plus whatever history WhatsApp sent to the new linked device, which is the bridge's to ingest), so right after pairing the window is shorter than 30 days; nothing older ever existed here.
- The store is read at every tool call, like every source, and only the window's rows are kept.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`. For WhatsApp it is **`gateway`**, not `provider`: the bridge's session holds the keys of a linked device, which can send, react, delete and mark read, and the store files are writable by their owner. What holds the line is the gate, and that agents cannot reach the bridge:

- The gate has no write tool and exposes no operation that sends, reacts, deletes, marks read or pairs (ADR 0003). Pairing is not an MCP operation or a `glovebox` command: it is done on the bridge itself.
- The gate never connects to the bridge. It opens two files with `chatdb.open_read_only`: `mode=ro`, `query_only`, and an authorizer that refuses everything except reading, so an `UPDATE`, `ATTACH`, `PRAGMA` or schema change fails inside SQLite. A test attempts each of them on both files, and another checks that the files are byte-identical after reads.
- With an `http(s)` source (the test tier's stand-in, or a bridge on another host) the gate makes one request, `GET` of the configured location, and no other method; a test records every request the stand-in receives and asserts that. A source on another host needs `--credentials` (a file holding its bearer token, mode `0600`, sent only over https), as for iMessage.
- **The bridge session could write.** Agents cannot reach it: they run as other Linux users, possibly on other hosts, and reach only the gate's MCP endpoint with an agent token. Keep the bridge's REST port, if it has one, bound to loopback or off, and never expose it: the `lharries/whatsapp-mcp` bridge binds all interfaces and serves send and download without authentication ([#215](https://github.com/lharries/whatsapp-mcp/issues/215)), and it logs message content, so its logs are as sensitive as its store. Anything that can run as the gate's or the bridge's user can send as the operator; that is outside what the gate claims (ADR 0001).

## Freshness: a lost session is never an empty result

- **Unpaired, logged out or missing session**: `blocked`, with the fixed outage error and the last sync time kept.
- **A bridge that stopped** (not running, no connection) leaves both files readable, so the gate cannot see the cause; the one sign it can see is silence. The account is `stale` when the history shows no activity of any kind (a received or sent message) in the last **72 hours**, and when it holds no messages at all. Set the limit with `GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS` (whole hours; `0` turns the check off; a bad value stops the service from starting). An operator who is quiet on WhatsApp for longer gets `stale` too, which is the safe side of the guess. Rows dated after the minute of the gate's clock count for nothing. The check applies to the local store only: a bridge answers for its own freshness.
- A store the gate cannot understand (a layout change, a damaged file) is `stale`, never empty.

## Local history, and who can read it

- The bridge keeps **everything it receives, forever**: `messages.db` holds the text of every message it has seen (and chat names), and `whatsapp.db` holds the **session keys**. Neither is pruned by the bridge, and the 30-day window is a limit of the gate, not of this history. Media is stored only if the bridge is asked to download it; the gate never asks.
- Put the store in a directory owned by the gate's user, mode `0700`, with the files `0600`, and run the bridge as that user: `install -d -m 700 ~/glovebox-whatsapp && umask 077` before the first run. The agents' Linux users are other users, so they get `Permission denied`; the operator checks this at acceptance. If the Mac or the host has agent accounts, none may be in a group that can read the directory.
- Glovebox stores no raw message text. Its database (`GLOVEBOX_DB`) holds handles, permitted fields, classifications and sync state; the SQLite connections keep temporary tables in memory.
- To limit the bridge's own history, the operator deletes old rows or the files while the bridge is stopped; deleting `whatsapp.db` unpairs the device.

## The test tier

The seeded WhatsApp stand-in (`standins:9107`, `GLOVEBOX_STANDIN_WHATSAPP`) serves a fictional conversation at `GET /`:

```sh
glovebox account add whatsapp-test --kind whatsapp --source http://127.0.0.1:9107
glovebox token issue --account whatsapp-test --label test-agent
```

The tests (`tests/test_whatsapp.py`) drive it with a real MCP client: the mapping, `blocked` and `stale`, no request but `GET /`, no pairing tool, account scope, bearer authentication, and a hostile corpus in every field the bridge, a sender or a chat participant controls (bodies, captions, contact and group names, quotes, reactions, filenames, content types, and the bridge's error text). The store tests build `messages.db` and `whatsapp.db` with the layout above and check the mapping, offsets, unpairing, silence, the connection's read-only guarantee, and that no text is stored.

## Acceptance (operator-only)

Run once at merge, as the gate's user on the gate's host, **in an isolated gate: a scratch database, another port, and a checkout of your own. Not the shared test tier and not the production install.** If pairing is not possible, record the source as `blocked` with the reason; the ticket then closes as blocked, not as delivered.

1. **Decide on the bridge first.** "Research status" recommends a version-pinned `wacli` and not `lharries/whatsapp-mcp`, and the reader does not read `wacli`'s schema yet, so do not pair until the operator has chosen and the matching reader exists. Use a nonessential number, authorized by you. Record the bridge version and its date next to the result. Build and run it as the gate's user, following its own README, with its store in a `0700` directory.
2. **Pair** the phone: Settings, Linked devices, scan the QR code the bridge prints. Pairing happens on the bridge; the gate has no part in it. Leave the bridge running. Then check the layout the gate expects, read-only: `sqlite3 -readonly <store>/whatsapp.db "select count(*) from whatsmeow_device"` prints `1` (or more), and `sqlite3 -readonly <store>/messages.db ".schema messages"` shows the columns of "The layout the gate expects". If either differs, stop: `whatsappdb.py` needs the real layout first.
3. **An isolated gate** on a free port with a scratch database:

   ```sh
   export GLOVEBOX_DB=$(mktemp -d)/acceptance.db GLOVEBOX_PORT=18765
   <checkout>/.venv/bin/glovebox account add whatsapp --kind whatsapp --source <store directory>
   export GLOVEBOX_CHECK_TOKEN=$(<checkout>/.venv/bin/glovebox token issue --account whatsapp 2>/dev/null)
   <checkout>/.venv/bin/glovebox serve &
   ```

4. **Live messages appear as items.** `<checkout>/.venv/bin/python scripts/imessage_check.py --url http://127.0.0.1:18765/mcp` (the script is named for iMessage but asks for any account). Expect `read_only_enforcement: gateway`, status `current`, a recent last sync, and items that carry only handles, minute-precision `received`, `read_status: unknown` and `has_attachments`, with no text. If the layout differs the status is `stale` (check "The layout the gate expects"); if the session is not paired it is `blocked`.
5. **A newly received message.** Send a message to the paired number from another phone, wait a few seconds, run step 4 again: one more item with a newer `received` time.
6. **Reading sends no read receipt.** On the sender's phone the message from step 5 must still show two grey ticks (delivered, not read) after the gate has served it. Do not open the chat on the paired phone. Also check, below the gate, that the count of the operator's own messages did not change: `sqlite3 -readonly <store>/messages.db "select count(*) from messages where is_from_me = 1"` before and after.
7. **Lost session.** Unlink the device on the phone (or delete the device from Linked devices), restart the bridge so it notices, and run step 4: the status is `blocked` or `stale`, never `current` with no items. If it is still `current`, the bridge left the device row in place after the unlink: the gate then sees the loss only as silence (`stale` after the limit, 72 hours by default). Record that, and the bridge's behavior, with the result.
8. **Agents cannot read the history.** For each agent user that exists on this host: `sudo -u <user> cat <store>/messages.db` and the same for `whatsapp.db` fail with `Permission denied`. Agents on other hosts have no account here.
9. Stop the isolated gate (`kill %1`) and delete the scratch directory. Leave the bridge running if the account stays in use.

Record the result on the ticket: delivered (all steps pass), or `blocked` with the step that failed and the reason.
