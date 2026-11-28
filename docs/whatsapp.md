# Source: WhatsApp

The `whatsapp` source serves the operator's received WhatsApp messages as messenger items: handles and permitted fields only, the rolling 30 days, read-only (ADR 0003, ticket 20). It is implemented and tested against the test tier's HTTP stand-in and a synthetic bridge store. **It has not been run against a real bridge or a paired account: that is the operator's acceptance run below, and until it passes the source is not delivered** (ADR 0003: a stand-in never counts as delivering a source). **The research below was not re-checked against live sources when this was written** (see "Research status"), so check it before pairing.

## The access method, and why

WhatsApp has no read API for a personal account. The only route is a **linked device**: a program that pairs with the operator's phone the way WhatsApp Web does (Settings, Linked devices, scan a QR code) and then receives the account's messages. The gate does not speak the WhatsApp protocol itself. A maintained bridge does, keeps its history in SQLite, and the gate reads that history read-only.

| Option | Verdict |
|---|---|
| **A bridge on `whatsmeow`, read through its SQLite store** (chosen; the layout of `lharries/whatsapp-mcp`'s Go bridge) | [whatsmeow](https://github.com/tulir/whatsmeow) (Go, MPL-2.0) is the library behind several bridges, among them mautrix-whatsapp, so it is the best-kept unofficial implementation known to the author. The `lharries/whatsapp-mcp` bridge (MIT) on top of it writes `messages.db` (chats and messages) and `whatsapp.db` (the whatsmeow session) into one directory. The gate opens both files read-only and calls **no bridge operation at all**: not its REST API (which has a send endpoint), not its sockets. The cost: the bridge is a small hobby project, its table layout is not a versioned interface, and the bridge process itself holds a session that could send. |
| The same bridge's REST API or its MCP server | Has `send` operations next to the read ones, and no read-only credential. Not adopted: a read-only gate that calls an API with write endpoints is one bug away from sending. |
| `mautrix-whatsapp` | A Matrix bridge (AGPL) that needs a Matrix homeserver; it would add a second system and keep message bodies in it. Not adopted. |
| A CLI built on whatsmeow (for example `steipete/wacli`) | Syncs a local store and can also send. Its schema was not known to the author, so no reader was written for it. A reasonable alternative if its store is mapped in `whatsappdb.py`. |
| Baileys (TypeScript) | Same class as whatsmeow, a library and not a store; it would need a bridge program written here. Not adopted. |
| WhatsApp Business Cloud API | For business numbers, delivers webhooks to the business and has no history of a personal account. Not usable. |

**Any of these is an unofficial client of WhatsApp.** The risk to the operator's account is the account's, not the gate's:

- WhatsApp's terms do not allow unofficial clients or automation, and accounts that use them can be restricted or banned, temporarily or for good. A linked device that only receives is the quietest use, and the risk is not zero. Pair the number only if losing it is acceptable (a second number is the safe choice).
- The bridge appears in the phone's Linked devices list. WhatsApp signs a linked device out after the primary phone has been offline for a long time (documented by WhatsApp as about 14 days); the session is then lost and the account is `blocked` until the operator pairs again.
- Neither whatsmeow nor the bridge sends a read receipt on its own: marking a chat read is an explicit call. The acceptance run checks this on the sender's phone instead of assuming it.

### Research status

Web access was not available while this was built, so the points above come from the author's earlier knowledge of these projects, **not** from release pages or commit logs checked on the day. For `whatsmeow`, `whatsapp-mcp` and any CLI considered, check before pairing: the date of the latest release or commit, whether open issues report logouts or bans, the license, and the bridge's table layout (below). Record what you find next to the acceptance result. If the layout differs, only `whatsappdb.py` changes: its two queries and two table names are all of it.

### The layout the gate expects

- `<store>/whatsapp.db` has a table `whatsmeow_device`. A row means a paired device; the whatsmeow store deletes it on logout. No row, a missing file or an unreadable one is **`blocked`**. A file without that table is a layout the gate does not know: `stale`.
- `<store>/messages.db` has `messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, ...)`. `timestamp` is the text the Go SQLite driver writes for a `time.Time` (`2026-01-05 18:00:00.123456789+01:00`); a time with no offset is not understood and the message is skipped and counted.

## What an item is

- Only **received** messages are items (`is_from_me` is false). The operator's own messages are left out silently, and so are status updates and broadcast lists (chats ending `@broadcast`).
- `thread_handle` stands for the chat (a direct chat or a group, by its JID) and `sender_handle` for the sender's number as the bridge records it; the gate turns both into opaque handles. Chat names, contact names, file names, media URLs and keys and every other column are never selected (`whatsappdb.MESSAGES_QUERY`).
- `read_status` is always `unknown`: the bridge keeps no read state, and the gate asks WhatsApp for none. `has_attachments` is true when `media_type` is set; nothing of the media is read or downloaded.
- The text goes to the quarantined classifier in memory and nowhere else; the gate stores, logs and serves none of it. A message that cannot be understood (no ID, chat or sender, a time without an offset) is skipped and counted (`incomplete`). A received row whose time cannot be read (empty, not a date, not text) or whose chat is empty cannot be placed in the window, so it counts as skipped even if it is old; only a row with a real date outside the window, a broadcast or one of the operator's own is left out silently. So does any excess over 50,000 messages in the window.
- The 30-day window is counted back from the gate's clock. A bridge has history only from pairing (plus whatever history WhatsApp sent to the new linked device, which is the bridge's to ingest), so right after pairing the window is shorter than 30 days; nothing older ever existed here.
- The store is read at every tool call, like every source, and only the window's rows are kept.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`. For WhatsApp it is **`gateway`**, not `provider`: the bridge's session holds the keys of a linked device, which can send, react, delete and mark read, and the store files are writable by their owner. What holds the line is the gate, and that agents cannot reach the bridge:

- The gate has no write tool and exposes no operation that sends, reacts, deletes, marks read or pairs (ADR 0003). Pairing is not an MCP operation or a `glovebox` command: it is done on the bridge itself.
- The gate never connects to the bridge. It opens two files with `chatdb.open_read_only`: `mode=ro`, `query_only`, and an authorizer that refuses everything except reading, so an `UPDATE`, `ATTACH`, `PRAGMA` or schema change fails inside SQLite. A test attempts each of them on both files, and another checks that the files are byte-identical after reads.
- With an `http(s)` source (the test tier's stand-in, or a bridge on another host) the gate makes one request, `GET` of the configured location, and no other method; a test records every request the stand-in receives and asserts that. A source on another host needs `--credentials` (a file holding its bearer token, mode `0600`, sent only over https), as for iMessage.
- **The bridge session could write.** Agents cannot reach it: they run as other Linux users, possibly on other hosts, and reach only the gate's MCP endpoint with an agent token. Keep the bridge's REST port, if it has one, bound to loopback or off, and never expose it. Anything that can run as the gate's or the bridge's user can send as the operator; that is outside what the gate claims (ADR 0001).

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

1. **Choose and record the bridge** (see "Research status": release date, license, layout). Build and run it as the gate's user, following its own README, with its store in a `0700` directory.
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
