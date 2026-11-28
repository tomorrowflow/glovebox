# Source: Signal

The `signal` source serves the operator's received Signal messages as messenger items: handles and permitted fields only, the rolling 30 days, read-only (ADR 0003, ticket 18). It is implemented and tested against the test tier's HTTP stand-in and against the real bridge process with a stand-in for `signal-cli`. **It has not been run against a real Signal account: that is the operator's acceptance run below, and until it passes production has no Signal source** (ADR 0003: a stand-in never counts as delivering a source).

## The access method, and why

Signal gives a linked device each message once, as it arrives, and keeps no history for it. The gate keeps no raw text (ADR 0004), so something outside the gate has to hold the 30-day window. That is the **bridge** (`src/glovebox/signal_bridge.py`): a small separate process on the gate's host that runs the maintained `signal-cli` linked to the operator's account, keeps what it receives for 30 days in a local history, and answers the gate's `GET /` with the messenger document of `glovebox.sources.parse_conversations`. Device-dependent bridges may run separately (ADR 0005).

| Option | Verdict |
|---|---|
| **`signal-cli`** ([AsamK/signal-cli](https://github.com/AsamK/signal-cli)) in JSON-RPC mode, behind the Glovebox bridge (chosen) | The widely used unofficial command-line client, built on Signal's own `libsignal` and written as a linked device (`link`). Its `jsonRpc` mode pushes each received message as a JSON notification and takes requests only on its input, which the bridge never writes to. It keeps no message history of its own, so the bridge adds the window and nothing else. |
| `signal-cli-rest-api` ([bbernhard](https://github.com/bbernhard/signal-cli-rest-api)) | Wraps signal-cli in an HTTP service. Its receive endpoint hands each message over once (nothing to read later), and the same API exposes send, react and delete. Adds a listening write-capable endpoint and no history. Not adopted. |
| `mautrix-signal` ([mautrix](https://github.com/mautrix/signal)) | A maintained Matrix bridge; needs a Matrix homeserver and its own database, stores messages there and can send. A second product to run for no gain. Not adopted. |
| `signald`, `presage` | `signald` is no longer maintained and `presage` is a pre-1.0 Rust library without a ready-made receiver. Not adopted. |
| Reading Signal Desktop's database | Needs the desktop app signed in and running, an encrypted SQLite file whose key sits in the app's config, and a private schema. Unofficial and more brittle than a linked device. Not adopted. |

**Maintenance state: not re-verified.** The session that wrote this could not reach GitHub or the release pages, so the table above is from what the projects documented as of mid-2026 and **no release date or commit date is quoted on purpose**. The operator confirms before pairing (acceptance step 0) that `signal-cli` has a release from the last few weeks, and records the version. Two facts hold whatever the state: Signal's servers refuse clients that fall too far behind the current protocol, so a `signal-cli` that is not kept up to date stops receiving (the account then reads `stale` or `blocked`, never empty), and `signal-cli` is not a Signal product: Signal tolerates linked third-party clients but does not endorse them, so a protocol change can break it without notice. Re-check after every `signal-cli` upgrade that a newly received message appears.

## What an item is

- Only **received** messages are items: a data message from someone else with text, an attachment or a sticker. Reactions, typing, receipts, calls, stories, the operator's own messages (which arrive from other devices as sync messages) and anything else are left out silently. A message with neither text nor attachment, or whose sender is neither a number nor an ID, is left out as well.
- `thread_handle` stands for the conversation: one per group (`group:<group ID>`) and one per person (`dm:<sender>`). `sender_handle` stands for the sender's number, or Signal ID where Signal hides the number. The gate turns both into opaque handles. The bridge reads only these, the text and attachment presence out of what `signal-cli` prints (`parse_envelope`): profile and contact names, group names, quotes, link previews, reaction emoji, mentions, file names and content types are never read, let alone sent on.
- `received` is when the **bridge** received the message, not the sender's own timestamp, which the sender controls. A message that queued while the bridge was down arrives, and is dated, when the bridge is next up. The sender's timestamp is only the key that tells a repeated delivery, an edit or a delete which message it concerns.
- `read_status` is always `unknown`: a linked device has no read state to give. Attachments are never downloaded (`--ignore-attachments`); only their presence is a flag.
- Edits replace the text of the message they edit, a delete by the sender removes the message, and a disappearing message leaves the history when its timer ends, never later than 30 days. These affect the bridge's own history only.
- The text goes to the quarantined classifier in memory and nowhere else; the gate stores, logs and serves none of it. A message the document cannot carry (over the 3 MiB the bridge answers with, newest first) is sent as an empty object, which the gate counts as missing: the account is `incomplete`.
- **The window counts from pairing.** Signal sends a newly linked device no earlier messages, so the history starts when the bridge first receives, and fills to 30 days.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`. For Signal it is **`gateway`**: the linked-device session that `signal-cli` holds could send, react, delete and send read receipts, and nothing in Signal limits it. What holds the line:

- The gate has no write tool and exposes no operation that sends, reacts, deletes or marks read (ADR 0003). It reaches the bridge with `GET /` only, with a bearer token; a test records every request a bridge stand-in receives and asserts that.
- The bridge itself sends `signal-cli` nothing. It runs `signal-cli ... jsonRpc --ignore-attachments --ignore-stories`, keeps that process's input open and never writes to it; a test with a stand-in for `signal-cli` asserts that the input stays empty however often the gate reads. It never calls `sendReceipt`, `sendReaction`, `remoteDelete` or any other request, and it does not pass `--send-read-receipts`.
- The bridge answers only an authenticated `GET /` and refuses every other method and path (a test asserts it), listens on this host only (it refuses a non-loopback address), and takes its token from a file that only its user may read (mode `0600`).
- **Agents cannot reach the bridge or the session.** The bridge holds the raw text and a session that could write (ADR 0004, 0005); agents reach only the gate's MCP endpoint with an agent token and run as other Linux users on other hosts. The bridge is as trusted as the gate: anyone who can run code as the gateway's user can send as the operator.
- **Receipts.** A linked device tells the sender that a message was *delivered* when it receives it; that is how linked devices work and cannot be separated from receiving. A *read* receipt is sent only on an explicit request, which neither the gate nor the bridge makes. The acceptance run checks the sender sees "delivered" and not "read".

## Lost session, outage, and the account status

The bridge answers the gate with a status the gate already maps (ticket 08), never with an empty document in place of a failure:

| Bridge state | Bridge answers | Account status |
|---|---|---|
| The number is not in `signal-cli`'s account list (never linked, or the data removed) | 403 | `blocked` |
| `signal-cli` reported a lost session (it prints `not registered`, `authorization failed` or `unregistered`; the text is dropped) | 403 | `blocked` |
| `signal-cli` is not running (crashed, upgrading, not started yet; the bridge restarts it every 5 seconds) | 503 | `stale`, last sync kept |
| The gate's token is missing or wrong | 401 | `blocked` |
| The bridge is down or unreachable | no answer | `stale`, last sync kept |

A lost session stays `blocked` until a run of `signal-cli` goes 30 seconds without reporting it; after relinking with `link`, restart the bridge. The strings `signal-cli` prints on a removed device are the one thing here that the tests only imitate: the acceptance run removes the linked device in the Signal app and records what the account then reports (step 8). **Known limits of that detection.** The bridge never sends `signal-cli` a request, so it has no liveness probe: a `signal-cli` that is running but cannot reach Signal, or a revoked device that prints none of the markers, still reads `current` with the history it has. Conversely, any stderr line containing a marker blocks the account until a restart. Both are why step 8 of the acceptance run exists, and why the markers are the first thing to adjust if it fails. A message whose sender is neither a number nor an ID, and the operator's own messages (sync messages from other devices), are not items, as with iMessage. A quiet account is not an outage: a bridge that is running and has no messages answers an empty document and the account is `current`.

## Local history, and who can read it

The bridge's data directory (default `~/.local/share/glovebox-signal`, `--data-dir`) is created mode `0700` and refused if it is open to group or others. Two things live there:

| What | Where | How long |
|---|---|---|
| The bridge's history: per message the sender, the conversation, the bridge's receive time, whether it has attachments and **the text** (cut to 16,000 characters) | `history.db` (SQLite, mode `0600`, `secure_delete` on, so deleted text is overwritten) | At most 30 days, shorter for a disappearing message; gone at once when the sender deletes it |
| `signal-cli`'s own state: the linked device's keys and sessions, contacts, group membership and profile names. It keeps no message history; it also holds a short-lived cache of messages it has received and not yet processed, which the acceptance run looks at | `signal-cli/` inside the data directory | The session lives until the device is unlinked; the cache only briefly |

Glovebox itself stores no raw message text: its database (`GLOVEBOX_DB`) holds handles, permitted fields, classifications and sync state; tests check the stored files and the log for every corpus string. The bridge and `signal-cli` run as the same Linux user as the gate. The agents run as other users on other hosts; the acceptance run checks that they cannot read either location (step 7) and that nothing else on the host does.

## Operator setup

Needs `signal-cli` (a JDK, or its native build) and a phone with Signal.

```sh
# 1. Pair. This is operator-only and outside MCP: no tool, token or agent can start it.
python -m glovebox.signal_bridge link --device-name Glovebox
#    signal-cli prints sgnl://linkdevice?...; render it as a QR code (for example with
#    `qrencode -t ansiutf8`) and scan it in Signal, Settings, Linked devices, +.

# 2. One secret, shared by the bridge and the gate's account (mode 0600).
umask 077 && head -c 32 /dev/urandom | base64 > ~/signal-bridge-token

# 3. The bridge, kept running (a LaunchAgent or service of the gate's user).
python -m glovebox.signal_bridge serve --account +4915112345678 --token-file ~/signal-bridge-token

# 4. The account in the gate.
glovebox account add signal --kind signal --source http://127.0.0.1:9205 --credentials ~/signal-bridge-token
```

The source must be the bridge's address. A bridge on another host needs `--credentials` and an `https` source (the same rule as the iMessage bridge); the bridge in this repository serves this host only.

## The test tier

The seeded Signal stand-in (`standins:9105`, `GLOVEBOX_STANDIN_SIGNAL`) serves a fictional chat at `GET /`; the operator adds it with `glovebox account add signal-test --kind signal --source http://127.0.0.1:9105`. `tests/test_signal.py` drives it, and a recording bridge, with a real MCP client: the mapping, `blocked` and `stale`, no request but `GET /`, bearer authentication, and a hostile corpus in every field (bodies, profile and group names, quotes, previews, reactions, file names, content types and bridge error text). `tests/test_signal_bridge.py` runs the real bridge, with a stand-in for `signal-cli` behind it and a gate in front: envelope reading, the 30-day window, disappearing messages, edits and deletes, file modes, an empty `signal-cli` input, a lost session, and corpus strings in every field of the envelopes.

## Acceptance (operator-only)

Run once at merge, as the gate's user, **in an isolated gate: a scratch database, another port, and a checkout of your own, not the shared test tier and not production.** If pairing is not possible, record the source as `blocked` with the reason; the ticket then closes as blocked, not as delivered.

0. **Maintenance.** `signal-cli --version`; note the version and the date of its latest release on GitHub. If it is months old, upgrade first.
1. **Pair** (setup step 1) and check the new device in Signal's Linked devices list.
2. **Run** the bridge and an isolated gate with a scratch database (`GLOVEBOX_DB=$(mktemp -d)/acceptance.db GLOVEBOX_PORT=18765`), add the account (setup step 4) and issue a token (`glovebox token issue --account signal`).
3. **Items.** From another phone, message the operator in a direct chat and in a group. Run `GLOVEBOX_CHECK_TOKEN=... .venv/bin/python scripts/imessage_check.py --url http://127.0.0.1:18765/mcp` (the script asks any gate, whatever the source). Expect `read_only_enforcement: gateway`, status `current`, and one item per message with only handles, a minute-precision `received`, `read_status: unknown` and `has_attachments`, no text. Send an attachment and see the flag.
4. **A new message** appears on the next run.
5. **No read receipt.** On the sending phone, the message shows as delivered and not read while it is unopened on the operator's own phone and has been listed through the gate several times. Do not open the chat on the operator's phone, which sends the read receipt itself.
6. **Nothing sent.** `ps` shows `signal-cli` running with only `jsonRpc --ignore-attachments --ignore-stories` after the global options, and the chat on the other phone shows nothing from the operator: no message, reaction or deletion.
7. **History unreadable.** `ls -la` the data directory and `signal-cli/` (including its message cache) and look for the text of a message you sent. For each agent user on this host, `sudo -u <user> cat <data-dir>/history.db` fails with `Permission denied`. Agents on other hosts have no account here.
8. **Lost session.** Remove the Glovebox device in Signal's Linked devices, wait a minute, run step 3: the account must read `blocked` or `stale`, never an empty `current`. Record what it read and what `signal-cli` printed (not any message text). If it stays `current`, the loss strings in `SESSION_LOST_MARKERS` need extending: do not accept the source until it does.
9. Stop the bridge and gate, delete the scratch gate, and relink if you want to keep using the account.

Record the result on the ticket: delivered (steps 0 to 8 pass), or `blocked` with the step that failed and the reason.
