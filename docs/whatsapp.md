# Source: WhatsApp

The `whatsapp` source serves the operator's received WhatsApp messages as messenger items: handles and permitted fields only, the rolling 30 days, read-only (ADR 0003, ticket 20). The operator decided on 2026-11-29 to adopt **`steipete/wacli` v0.26.1** as the bridge, and the gate reads its local store, `wacli.db`, in place and read-only. It is implemented and tested against the test tier's HTTP stand-in and synthetic stores. **It has not been run against a real wacli or a paired account: that is the operator's acceptance run below, and until it passes the source is not delivered** (ADR 0003: a stand-in never counts as delivering a source). Two things in the reader are assumptions to verify at that run, not facts: the `wacli.db` columns other than `msg_id`, `ts` and `display_text` (see "The layout the gate expects"), and the wacli command names in "Build and run wacli".

The `lharries/whatsapp-mcp` store layout is still read, as a **fixture layout only**: its last release is from April 2025 (see "Research status"), so it is not for live pairing.

## The access method, and why

WhatsApp has no read API for a personal account. The only route is a **linked device**: a program that pairs with the operator's phone the way WhatsApp Web does (Settings, Linked devices, scan a QR code) and then receives the account's messages. The gate does not speak the WhatsApp protocol itself. A bridge does, keeps its history in SQLite, and the gate reads that history read-only without calling the bridge. For wacli that history is `wacli.db`; its session keys are in a separate `session.db`, which the gate never opens.

### Research status

Sourced on 2026-11-28 by the operator's researcher (the author of the reader could not fetch these pages) from GitHub and WhatsApp's own pages (release pages, commit logs, source at the pinned revisions, open issues). Nothing was paired and no account, credential or message was touched. Dates are the days the pages showed; check them again before relying on them.

| Option | Maintenance (checked 2026-11-28) | Fit and verdict |
|---|---|---|
| [`steipete/wacli`](https://github.com/steipete/wacli) (MIT), Go CLI on whatsmeow | Release [v0.26.1](https://github.com/steipete/wacli/releases/tag/v0.26.1), 2026-11-16; HEAD `81ae2b4`, 2026-11-21. | **Adopted by the operator on 2026-11-29, pinned to v0.26.1.** Its [versioned integration docs](https://github.com/steipete/wacli/blob/v0.26.1/docs/integrations.md) give an explicit read-only SQLite path: `wacli.db` plus a separately held `session.db`. Its `messages` use `msg_id`, a Unix `ts` and `display_text`. The gate reads `wacli.db` only. |
| [`lharries/whatsapp-mcp`](https://github.com/lharries/whatsapp-mcp) (MIT), Go bridge on whatsmeow | Last release v0.0.1, 2025-04-06; HEAD `7d6a06d`, 2025-07-13, a README change only. Its [`go.mod`](https://github.com/lharries/whatsapp-mcp/blob/7d6a06d/whatsapp-bridge/go.mod) pins a whatsmeow from 2025-03-18. Open [maintenance request #220](https://github.com/lharries/whatsapp-mcp/issues/220) and [dependency report #109](https://github.com/lharries/whatsapp-mcp/issues/109). | **Not maintained: a fixture layout only.** Its [source](https://github.com/lharries/whatsapp-mcp/blob/7d6a06d/whatsapp-bridge/main.go) confirms `store/messages.db` and `store/whatsapp.db`; the reader keeps that layout for tests. The bridge also logs message content and serves unauthenticated send and download endpoints on an all-interface bind ([#215](https://github.com/lharries/whatsapp-mcp/issues/215)). Not for live pairing. |
| [whatsmeow](https://github.com/tulir/whatsmeow) (MPL-2.0), the library | Active: HEAD `3fe87b2`, 2026-11-27; no GitHub release. | The library under both bridges. Its activity does not update the binaries built on an older pin. |
| [`mautrix-whatsapp`](https://github.com/mautrix/whatsapp) (AGPL-3.0) | v0.2611.0, 2026-11-16; HEAD 2026-11-27. | Maintained, but needs Matrix infrastructure and keeps message history there. Not adopted. |
| [Baileys](https://github.com/WhiskeySockets/Baileys) (MIT), TypeScript | v7.0.0-rc14, 2026-07-29; HEAD 2026-11-13. | A library, not a ready-made local mirror. Not adopted. |
| [WhatsApp Business Cloud API](https://developers.facebook.com/docs/whatsapp/cloud-api/overview) | n/a | For business numbers and webhooks; no history of a personal account. Not usable. |

Unresolved:

- **History coverage, read receipts and logout behavior are untested on a real account.** Only an operator-authorized run on a nonessential number can verify them (see "Acceptance").
- **A logout cannot be seen by the gate.** Seeing it would need the session file, which holds the session keys and is never opened (see "Freshness"). The silence rule is the only signal.
- **The `wacli.db` columns beyond the three in the integration docs are assumed.** A mismatch ends as `stale`, never empty, and acceptance step 2 checks it before anything is registered.
- **Whether a read-only reader stays valid across wacli releases** is not established: the reader is pinned to v0.26.1, and a newer release needs its schema checked first.

### Account risk

Any bridge is an unofficial client of WhatsApp, and the risk to the account is the operator's, not the gate's:

- [WhatsApp's linked-device guidance](https://faq.whatsapp.com/378279804439436) says a linked device is logged out if the primary device has not been used for 14 days, and warns that linking an unofficial app or site may result in a temporary or permanent ban. The [EEA terms](https://www.whatsapp.com/legal/terms-of-service-eea) restrict unauthorized use and collection of data and reverse engineering. **Read-only ingestion is not an exemption**, and no reliable ban rate exists. The whatsmeow reports [#1203](https://github.com/tulir/whatsmeow/issues/1203) (a 401 logout) and [#810](https://github.com/tulir/whatsmeow/issues/810) (account warnings) are anecdotes, not a probability.
- Pair only a number whose loss is acceptable.
- The bridge appears in the phone's Linked devices list. After a logout, or the 14 days, the bridge stops receiving until the operator pairs again, and the gate sees only the resulting silence.
- Whether wacli sends a read receipt is not established by this research: marking a chat read is an explicit call in whatsmeow, but the acceptance run checks the sender's phone instead of assuming it.

### The layout the gate expects

The directory given as `--source` is wacli's store directory. If it holds a `wacli.db`, the reader uses the wacli layout; otherwise it reads the `lharries` fixture layout (below).

**wacli v0.26.1, `<store>/wacli.db`**, table `messages`, the columns the reader selects:

| Column | Used as |
|---|---|
| `msg_id` | the message's identity (with the chat) |
| `chat_jid` | the conversation (`thread_handle`); a chat ending `@broadcast` is left out |
| `sender_jid` | the sender (`sender_handle`) |
| `ts` | the time: a Unix time (named in the integration docs); **seconds is the reader's assumption**. A value that is not seconds (milliseconds, say) cannot be placed, so that row is skipped and counted, and the account is `incomplete`, never silently empty |
| `from_me` | `0` is received; `1` is the operator's own and left out; anything else is skipped and counted |
| `display_text` | the text, for the classifier only (named in the integration docs) |
| `media_type` | attachment presence only; its value is never served |

`msg_id`, `ts` and `display_text` come from the v0.26.1 integration docs. **The other four column names are the reader's assumption, from the author's knowledge of the project, and were not checked against the real file.** If any is missing or differs, the query fails and the account is `stale` with the fixed outage error, never empty and never partial. Names, file names, file types, media paths and keys (`chat_name`, `sender_name`, `filename`, `mime_type`, `direct_path`, `media_key` and the rest) are never selected, and `session.db` is never opened.

**`lharries/whatsapp-mcp` (fixture layout only)**: `<store>/messages.db` has `messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, ...)`, with `timestamp` the text the Go SQLite driver writes for a `time.Time` (`2026-01-05 18:00:00.123456789+01:00`; [driver v1.14.24](https://github.com/mattn/go-sqlite3/blob/v1.14.24/sqlite3.go)); `<store>/whatsapp.db` has `whatsmeow_device`, and no row there is `blocked`. This layout is the only one in which the gate reads a session file, and only for that row.

## What an item is

- Only **received** messages are items (`from_me` is `0`). A NULL or other flag does not establish that a message was received, so such a row is skipped and counted. The operator's own messages (`1`) are left out silently, and so are status updates and broadcast lists (chats ending `@broadcast`).
- `thread_handle` stands for the chat (a direct chat or a group, by its JID) and `sender_handle` for the sender as the bridge records it; the gate turns both into opaque handles. Chat names, contact names, file names, media paths and keys and every other column are never selected (`whatsappdb.WACLI` and `whatsappdb.WHATSAPP_MCP` hold the queries).
- `read_status` is always `unknown`: the gate keeps no read state and asks WhatsApp for none. `has_attachments` is true when `media_type` is set; nothing of the media is read or downloaded.
- The text goes to the quarantined classifier in memory and nowhere else; the gate stores, logs and serves none of it. A message that cannot be understood (no ID, chat or sender, a time that is not a number) is skipped and counted (`incomplete`). A row whose time cannot be read cannot be placed in the window, so it counts as skipped even if it is old. A row whose sender flag, chat or sender is unreadable counts as skipped when its time puts it in the window. Only a row with a real time outside the window, a broadcast or one of the operator's own is left out silently. So does any excess over 50,000 messages in the window.
- The 30-day window is counted back from the gate's clock. A bridge has history only from pairing (plus whatever history WhatsApp sent to the new linked device, which is the bridge's to ingest), so right after pairing the window is shorter than 30 days; nothing older ever existed here.
- The store is read at every tool call, like every source, and only the window's rows are kept.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`. For WhatsApp it is **`gateway`**, not `provider`: the bridge's session holds the keys of a linked device, which can send, react, delete and mark read, wacli has commands that do so, and the store files are writable by their owner. What holds the line is the gate, and that agents cannot reach the bridge:

- The gate has no write tool and exposes no operation that sends, reacts, deletes, marks read or pairs (ADR 0003). Pairing is not an MCP operation or a `glovebox` command: it is done on the bridge itself.
- **The gate runs no wacli command and opens no socket of the bridge.** It opens one file, `wacli.db`, with `chatdb.open_read_only`: `mode=ro`, `query_only`, and an authorizer that refuses everything except reading, so an `UPDATE`, `ATTACH`, `PRAGMA` or schema change fails inside SQLite. It never opens `session.db`. Tests put a fake `wacli` first on the gate's PATH and assert it is never run, make `session.db` unreadable and absent and assert nothing changes, attempt each write on the connection, and check that the rows and the session file are unchanged after reads.
- With an `http(s)` source (the test tier's stand-in, or a bridge on another host) the gate makes one request, `GET` of the configured location, and no other method; a test records every request the stand-in receives and asserts that. A source on another host needs `--credentials` (a file holding its bearer token, mode `0600`, sent only over https), as for iMessage.
- **The bridge session could write.** Agents cannot reach it: they run as other Linux users, possibly on other hosts, and reach only the gate's MCP endpoint with an agent token. Anything that can run as the gate's or the bridge's user can send as the operator; that is outside what the gate claims (ADR 0001). Do not run wacli's send or state-changing commands against this account, and never run it under a user an agent can use.

## Freshness: what the gate can and cannot see

- **A missing, unreadable or non-listable store** (no `wacli.db`, a mode that keeps the gate out, a directory it cannot enter) is `blocked`, with the fixed outage error and the last sync time kept.
- **A logout is not detected.** wacli keeps its session in `session.db`, which holds the session keys; the gate never opens it, and nothing else in `wacli.db` shows a logout. So an unpaired or logged-out bridge, a bridge that stopped and a bridge that lost its connection all look the same: the history stops growing. The one sign the gate can see is silence. The account is `stale` when the history shows no activity of any kind (a received or sent message) in the last **72 hours**, and when it holds no messages at all, which is also what an account that was paired but never synced looks like. Set the limit with `GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS` (whole hours; `0` turns the check off; a bad value stops the service from starting). An operator who is quiet on WhatsApp for longer gets `stale` too, which is the safe side of the guess. Rows dated after the minute of the gate's clock count for nothing. The check applies to the local store only: a bridge answers for its own freshness. A fresh logout therefore reads `current` until the limit passes.
- A store the gate cannot understand (a layout change, a damaged file, a missing column) is `stale`, never empty.

## Build and run wacli

Do this as the gate's user, on the gate's host. Pairing and the commands below are the operator's; the gate has no part in them. **The command names and flags here are the project's, as the author knew them, and were not re-checked against v0.26.1: confirm each with `wacli --help` and the project's README at the `v0.26.1` tag before running it.**

1. **Install the pinned release.** Build the `v0.26.1` tag as its README describes (Go toolchain; `git clone --branch v0.26.1 --depth 1 https://github.com/steipete/wacli`), or use the release's own binary and compare its checksum with the release page. Record the version it reports.
2. **A private store directory, before the first run:**

   ```sh
   install -d -m 700 ~/glovebox-whatsapp
   umask 077
   ```

   wacli keeps its data in a store directory (the README names the flag or environment variable that sets it; the default is under the home directory). Point it at `~/glovebox-whatsapp`, so that `wacli.db` and `session.db` are created there with mode `0600` inside a `0700` directory.
3. **Pair** (a nonessential number, authorized by you): `wacli auth`, then scan the QR code it prints under Settings, Linked devices on the phone.
4. **Keep it syncing**: `wacli sync --follow` as the gate's user, for example under a LaunchAgent or a systemd user unit. The gate reads whatever that process has written.
5. **Check the layout, read-only**, before registering the account (the gate itself is not involved):

   ```sh
   sqlite3 -readonly ~/glovebox-whatsapp/wacli.db ".schema messages"
   ```

   The columns of "The layout the gate expects" must all be there. If one differs, stop and report: `whatsappdb.py` needs the real column names first.

## Local history, and who can read it

- As far as wacli's design shows (check it at acceptance), wacli keeps **everything it receives, forever**: `wacli.db` holds the text of every message it has seen (and chat and contact names, file names and media paths), and `session.db` holds the **session keys**. Neither is pruned by wacli, and the 30-day window is a limit of the gate, not of this history. Media is stored only if wacli is asked to download it; the gate never asks.
- The store directory is owned by the gate's user with mode `0700` and the files `0600`, and wacli runs as that user. The agents' Linux users are other users, so they get `Permission denied`; the operator checks this at acceptance. If the host has agent accounts, none may be in a group that can read the directory.
- Glovebox stores no raw message text. Its database (`GLOVEBOX_DB`) holds handles, permitted fields, classifications and sync state; the SQLite connection keeps temporary tables in memory.
- To limit wacli's own history, the operator deletes old rows or the files while wacli is stopped; deleting `session.db` unpairs the device.

## The test tier

The seeded WhatsApp stand-in (`standins:9107`, `GLOVEBOX_STANDIN_WHATSAPP`) serves a fictional conversation at `GET /`:

```sh
glovebox account add whatsapp-test --kind whatsapp --source http://127.0.0.1:9107
glovebox token issue --account whatsapp-test --label test-agent
```

The tests (`tests/test_whatsapp.py`) drive it with a real MCP client: the mapping, `blocked` and `stale`, no request but `GET /`, no pairing tool, account scope, bearer authentication, and a hostile corpus in every field the bridge, a sender or a chat participant controls (bodies, captions, contact and group names, quotes, reactions, filenames, content types, and the bridge's error text). `tests/test_whatsapp.py` also builds `messages.db` and `whatsapp.db` of the fixture layout; `tests/test_wacli.py` builds a `wacli.db` with the layout above and checks the mapping, the unreadable-row accounting, silence, `blocked` and `stale`, that the session file is never opened and no wacli command is run, the connection's read-only guarantee, the hostile corpus, and that no text is stored.

## Acceptance (operator-only)

Run once at merge, as the gate's user on the gate's host, **in an isolated gate: a scratch database, another port, and a checkout of your own. Not the shared test tier and not the production install.** If pairing is not possible, record the source as `blocked` with the reason; the ticket then closes as blocked, not as delivered.

1. **Install wacli v0.26.1 and pair** as in "Build and run wacli" (steps 1 to 4), with the store in a `0700` directory. Record the version it reports and the date next to the result.
2. **Check the layout**, read-only (step 5 of "Build and run wacli"). Also look at the real values: `sqlite3 -readonly <store>/wacli.db "select typeof(ts), typeof(from_me), count(*) from messages group by 1, 2"` should show `integer` for `ts` and `from_me`. If `ts` is in milliseconds or `from_me` is not 0 or 1, stop and report.
3. **An isolated gate** on a free port with a scratch database:

   ```sh
   export GLOVEBOX_DB=$(mktemp -d)/acceptance.db GLOVEBOX_PORT=18765
   <checkout>/.venv/bin/glovebox account add whatsapp --kind whatsapp --source <store directory>
   export GLOVEBOX_CHECK_TOKEN=$(<checkout>/.venv/bin/glovebox token issue --account whatsapp 2>/dev/null)
   <checkout>/.venv/bin/glovebox serve &
   ```

4. **Live messages appear as items.** `<checkout>/.venv/bin/python scripts/imessage_check.py --url http://127.0.0.1:18765/mcp` (the script is named for iMessage but asks for any account). Expect `read_only_enforcement: gateway`, status `current`, a recent last sync, and items that carry only handles, minute-precision `received`, `read_status: unknown` and `has_attachments`, with no text. `incomplete` means some rows could not be read (look at the values in step 2); `stale` means the layout did not match or the store shows no recent activity; `blocked` means the gate cannot open `wacli.db`.
5. **A newly received message.** Send a message to the paired number from another phone, wait a few seconds, run step 4 again: one more item with a newer `received` time.
6. **Reading sends no read receipt.** On the sender's phone the message from step 5 must still show two grey ticks (delivered, not read) after the gate has served it. Do not open the chat on the paired phone. Also check, below the gate, that the count of the operator's own messages did not change: `sqlite3 -readonly <store>/wacli.db "select count(*) from messages where from_me = 1"` before and after.
7. **Lost session (the documented gap).** Unlink the device on the phone, restart wacli so it notices, and run step 4. The gate cannot see the logout, so expect `current` until the silence limit passes (72 hours by default; set `GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS=1` for the check, with no new messages arriving) and then `stale`, never `current` with no items. Record what you saw.
8. **The gate never ran wacli or opened the session.** While the gate is running, `ls -l <store>/session.db` shows an unchanged modification time between two runs of step 4, and no `wacli` process was started by the gate (`ps` shows only the one you started).
9. **Agents cannot read the history.** For each agent user that exists on this host: `sudo -u <user> cat <store>/wacli.db` and the same for `session.db` fail with `Permission denied`. Agents on other hosts have no account here.
10. Stop the isolated gate (`kill %1`) and delete the scratch directory. Leave wacli running if the account stays in use.

Record the result on the ticket: delivered (all steps pass), or `blocked` with the step that failed and the reason.
