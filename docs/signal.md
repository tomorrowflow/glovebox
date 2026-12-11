# Source: Signal

The `signal` source serves the operator's received Signal messages as messenger items: handles and permitted fields only, the rolling 30 days, read-only (ADR 0003, ticket 18). It is implemented and tested against the test tier's HTTP stand-in and against the real bridge process with a stand-in for `signal-cli`. **It has not been run against a real Signal account: that is the operator's acceptance run below, and until it passes production has no Signal source** (ADR 0003: a stand-in never counts as delivering a source).

## The access method, and why

Signal gives a linked device each message once, as it arrives, and keeps no history for it. The gate keeps no raw text (ADR 0004), so something outside the gate has to hold the 30-day window. That is the **bridge** (`src/glovebox/signal_bridge.py`): a small separate process on the gate's host that runs the maintained `signal-cli` linked to the operator's account, keeps what it receives for 30 days in a local history, and answers the gate's `GET /` with the messenger document of `glovebox.sources.parse_conversations`. Device-dependent bridges may run separately (ADR 0005).

| Option | Verdict |
|---|---|
| **`signal-cli`** ([AsamK/signal-cli](https://github.com/AsamK/signal-cli)) in JSON-RPC mode, behind the Glovebox bridge (chosen) | The widely used unofficial command-line client, built on Signal's own `libsignal` and written as a linked device (`link`). Its `jsonRpc` mode pushes each received message as a JSON notification and takes requests only on its input, to which the bridge writes one read-only query and nothing else (below). It keeps no message history of its own, so the bridge adds the window and nothing else. |
| `signal-cli-rest-api` ([bbernhard](https://github.com/bbernhard/signal-cli-rest-api)) | Wraps signal-cli in an HTTP service. Its receive endpoint hands each message over once (nothing to read later), and the same API exposes send, react and delete. Adds a listening write-capable endpoint and no history. Not adopted. |
| `mautrix-signal` ([mautrix](https://github.com/mautrix/signal)) | A maintained Matrix bridge; needs a Matrix homeserver and its own database, stores messages there and can send. A second product to run for no gain. Not adopted. |
| `signald`, `presage` | `signald` is no longer maintained and `presage` is a pre-1.0 Rust library without a ready-made receiver. Not adopted. |
| Reading Signal Desktop's database | Needs the desktop app signed in and running, an encrypted SQLite file whose key sits in the app's config, and a private schema. Unofficial and more brittle than a linked device. Not adopted for the gate. The one exception is the opt-in `signal_desktop` source of the manual `glovebox label suggest` run, which reads only message metadata for a one-off history (`docs/contact-labels.md`). |

**Maintenance state of the chosen library, checked on 2026-11-28** (by the operator, from GitHub; the agent sessions that wrote this could not reach it): the latest `signal-cli` release is [`v0.14.10`](https://github.com/AsamK/signal-cli/releases/tag/v0.14.10), published 2026-11-07 17:09 UTC, and the latest commit on the default branch is [`d6ee1a8`](https://github.com/AsamK/signal-cli/commit/d6ee1a8d5572341be4583c1946f26a9f9c4d7659), committed 2026-11-14 11:02 UTC: a release three weeks old and a commit two weeks old, so it is actively maintained. This is the only maintenance fact checked. **The other rows are unverified:** their verdicts (`signal-cli-rest-api`, `mautrix-signal`, `signald` and `presage`, Signal Desktop) come from what the projects documented as of mid-2026, not from a check, and none of them is adopted, so the choice does not rest on them. The operator re-checks the version at acceptance step 0. This does not replace the real-account acceptance run. Two facts hold whatever the state: Signal's servers refuse clients that fall too far behind the current protocol, so a `signal-cli` that is not kept up to date stops receiving (the account then reads `stale` or `blocked`, never empty), and `signal-cli` is not a Signal product: Signal tolerates linked third-party clients but does not endorse them, so a protocol change can break it without notice. Re-check after every `signal-cli` upgrade that a newly received message appears.

## What an item is

- Only **received** messages are items: a data message from someone else with text, an attachment or a sticker. Reactions, typing, receipts, calls, stories, the operator's own messages (which arrive from other devices as sync messages, and are read for `answered` only, below) and anything else are left out of the items silently. A message with neither text nor attachment, or whose sender is neither a number nor an ID, is left out as well.
- `thread_handle` stands for the conversation: one per group (`group:<group ID>`) and one per person (`dm:<sender>`). `sender_handle` stands for the sender's number, or Signal ID where Signal hides the number. The gate turns both into opaque handles. The bridge reads only these, the text and attachment presence out of what `signal-cli` prints (`parse_envelope`): profile and contact names, group names, quotes, link previews, reaction emoji, mentions, file names and content types are never read, let alone sent on.
- `received` is when the **bridge** received the message, not the sender's own timestamp, which the sender controls. A message that queued while the bridge was down arrives, and is dated, when the bridge is next up. The sender's timestamp is only the key that tells a repeated delivery, an edit or a delete which message it concerns.
- **`answered`.** What the operator writes on their phone or another device reaches this one as a sync message (`syncMessage.sentMessage`). The bridge keeps of it only the conversation (the group, or the destination's number or ID, named as an incoming message names it) and the time it was told, in a table of its own in `history.db` (`sent`, no text, no sender) for the same 30 days and the same disappearing timer, and serves it to the gate as a message with `"from_me": true` and no text. The document says `"outgoing_included": true`, which is what lets an item be `answered: no` and not `unknown`. An item is `answered: yes` when the operator wrote in its conversation in a later minute, in a group too, whoever wrote the item; the same minute does not count. A reaction, a deletion or a message with neither text nor attachment is no message of the operator. Things to know: the window of sent messages starts with the bridge as the received ones do, so a message the operator wrote before the bridge was paired or running is not known; the time is the one the bridge was told, as for received messages, so the two are in order; and a reply in another conversation leaves the item `no`: a person is named by the number where the envelope shows one, else by the Signal ID, for both directions alike, so if the incoming envelope shows only the ID and the sync message shows the number (or the reverse), the two are different conversations and the item stays `no`. The `key` of a sent message is the conversation and the sender's timestamp of the message, which tells a repeated delivery apart and holds no text. The document carries one sent message per conversation and minute. Edits of the operator's own messages change nothing.
- `read_status` is always `unknown`: a linked device has no read state to give. Attachments are never downloaded (`--ignore-attachments`); only their presence is a flag.
- Edits replace the text of the message they edit, a delete by the sender removes the message, and a disappearing message leaves the history when its timer ends, never later than 30 days. These affect the bridge's own history only.
- The text goes to the quarantined classifier in memory and nowhere else; the gate stores, logs and serves none of it. A message the document cannot carry (over the 3 MiB the bridge answers with, newest first) is sent as an empty object, which the gate counts as missing: the account is `incomplete`. So is a message the bridge could not keep: a notification whose write to the history failed (a locked or full disk) or that raised an unexpected error while being handled costs that message only, never the reader (the bridge logs the error's type on its own stderr, never any text), and the account is `incomplete` for as long as the message would have been inside the window (the count is held in memory, so a bridge restart forgets it).
- **The window counts from pairing.** Signal sends a newly linked device no earlier messages, so the history starts when the bridge first receives, and fills to 30 days.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`. For Signal it is **`gateway`**: the linked-device session that `signal-cli` holds could send, react, delete and send read receipts, and nothing in Signal limits it. What holds the line:

- The gate has no write tool and exposes no operation that sends, reacts, deletes or marks read (ADR 0003). It reaches the bridge with `GET /` only, with a bearer token; a test records every request a bridge stand-in receives and asserts that.
- The bridge writes `signal-cli` one kind of request and no other: `listDevices`, signal-cli's own query for the account's linked devices, sent at start and every 5 minutes to prove the session is still linked (below). It asks Signal's server for a list; it sends no message, receipt, reaction or deletion and changes nothing on Signal's side (whether `signal-cli` notes the answer in its own local account file is not something this session could verify; acceptance step 6 compares that directory before and after). It runs `signal-cli ... jsonRpc --ignore-attachments --ignore-stories`; a test with a stand-in for `signal-cli` asserts that every line the bridge writes to its input is exactly that request, however often the gate reads. It never calls `sendReceipt`, `sendReaction`, `remoteDelete` or any other method, and it does not pass `--send-read-receipts`. The gate's own rule is unchanged: it reaches the bridge with `GET` only.
- The bridge answers only an authenticated `GET /` and refuses every other method and path (a test asserts it), listens on this host only (it refuses a non-loopback address), and takes its token from a file that only its user may read (mode `0600`).
- **Agents cannot reach the bridge or the session.** The bridge holds the raw text and a session that could write (ADR 0004, 0005); agents reach only the gate's MCP endpoint with an agent token and run as other Linux users on other hosts. The bridge is as trusted as the gate: anyone who can run code as the gateway's user can send as the operator.
- **Receipts.** A linked device tells the sender that a message was *delivered* when it receives it; that is how linked devices work and cannot be separated from receiving. A *read* receipt is sent only on an explicit request, which neither the gate nor the bridge makes. The acceptance run checks the sender sees "delivered" and not "read".

## Lost session, outage, and the account status

The bridge answers the gate with a status the gate already maps (ticket 08), never with an empty document in place of a failure:

| Bridge state | Bridge answers | Account status |
|---|---|---|
| The number is not in `signal-cli`'s account list (never linked, or the data removed) | 403 | `blocked` |
| `signal-cli` reported a lost session, on stderr or as the answer to the probe (it says `not registered`, `authorization failed` or `unregistered`; the text is dropped) | 403 | `blocked` |
| `signal-cli` is not running (crashed, upgrading; the bridge restarts it every 5 seconds), or no probe has succeeded in the last 15 minutes: not answered, answered with an error that does not say the session is gone, or not yet sent after a start | 503 | `stale`, last sync kept |
| The gate's token is missing or wrong | 401 | `blocked` |
| The bridge is down or unreachable | no answer | `stale`, last sync kept |

**How a lost session is told from a quiet account.** A linked device that nobody writes to looks the same as a revoked one from the outside, so the bridge does not infer anything from silence. Its `listDevices` probe is the proof: an account is `current` only while a probe has succeeded in the last 15 minutes (3 intervals), whatever the history holds, and a quiet account whose probe succeeds is `current` with an empty document. A probe answered with an error that names a lost session is `blocked`; every other failure to get a good answer, however the session actually is, is `stale` and never `current`. A failed answer (an error that does not say the session is gone, or a result that is not a device list) ends the validity of the success before it at once, so the account is `stale` from that answer until a new probe succeeds, not for the rest of the 15 minutes. A lost session stays `blocked` until a probe succeeds (so after relinking with `link`, restart the bridge so that signal-cli reads the new session), and a stderr line that merely looks like a loss is cleared by the next good probe sent after it (a probe already out when the line appeared is dropped, so its answer cannot lift the loss).

**What the tests cannot show.** The stand-in for `signal-cli` imitates the probe's answer and the words of a loss; the shape of a real `listDevices` result and error, and the words a removed device produces, are checked only by acceptance step 8. If the real error does not contain a marker, the account reads `stale` (never `current`) and the markers in `SESSION_LOST_MARKERS` need extending to get `blocked`. A message whose sender is neither a number nor an ID, and the operator's own messages (sync messages from other devices), are not items, as with iMessage.

## Local history, and who can read it

The bridge's data directory (default `~/.local/share/glovebox-signal`, `--data-dir`) is created mode `0700` and refused if it is open to group or others. Two things live there:

| What | Where | How long |
|---|---|---|
| The bridge's history of the operator's own messages (`sent`): per message the conversation and the bridge's receive time, never text | `history.db`, same file, same mode | As the received ones: at most 30 days, shorter for a disappearing message, dropped by the same minute-by-minute pruning |
| The bridge's history: per message the sender, the conversation, the bridge's receive time, whether it has attachments and **the text** (cut to 16,000 characters) | `history.db` (SQLite, mode `0600`, `secure_delete` on, so deleted text is overwritten) | At most 30 days, shorter for a disappearing message; gone at once when the sender deletes it. Expired text is dropped when the bridge starts and then every minute, whether or not anything arrives or is read, so a blocked or idle bridge keeps nothing past its time |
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

The seeded Signal stand-in (`standins:9105`, `GLOVEBOX_STANDIN_SIGNAL`) serves a fictional chat at `GET /`; the operator adds it with `glovebox account add signal-test --kind signal --source http://127.0.0.1:9105`. `tests/test_signal.py` drives it, and a recording bridge, with a real MCP client: the mapping, `blocked` and `stale`, no request but `GET /`, bearer authentication, and a hostile corpus in every field (bodies, profile and group names, quotes, previews, reactions, file names, content types and bridge error text). `tests/test_signal_bridge.py` runs the real bridge, with a stand-in for `signal-cli` behind it and a gate in front: envelope reading, the 30-day window, disappearing messages, edits and deletes, file modes, a `signal-cli` input that holds only the `listDevices` probe, a lost session found by stderr and by the probe alone, a quiet account that stays `current`, a probe that fails without saying why (`stale`), expired text leaving the history file with no message and no read (and at a restart), and corpus strings in every field of the envelopes.

## Acceptance (operator-only)

Run once at merge, as the gate's user, **in an isolated gate: a scratch database, another port, and a checkout of your own, not the shared test tier and not production.** If pairing is not possible, record the source as `blocked` with the reason; the ticket then closes as blocked, not as delivered.

0. **Maintenance.** `signal-cli --version`; note the version and the date of its latest release on GitHub. If it is months old, upgrade first.
1. **Pair** (setup step 1) and check the new device in Signal's Linked devices list.
2. **Run** the bridge and an isolated gate with a scratch database (`GLOVEBOX_DB=$(mktemp -d)/acceptance.db GLOVEBOX_PORT=18765`), add the account (setup step 4) and issue a token (`glovebox token issue --account signal`).
3. **Items.** Before any message arrives, the account must already read `current` with no items: that is the `listDevices` probe succeeding against the real `signal-cli`. If it reads `stale` and stays so, the probe's real answer is not what the bridge expects: record what `signal-cli` returns for `listDevices` (no message text) and stop. Then, from another phone, message the operator in a direct chat and in a group. Run `GLOVEBOX_CHECK_TOKEN=... .venv/bin/python scripts/imessage_check.py --url http://127.0.0.1:18765/mcp` (the script asks any gate, whatever the source). Expect `read_only_enforcement: gateway`, status `current`, and one item per message with only handles, a minute-precision `received`, `read_status: unknown` and `has_attachments`, no text. Send an attachment and see the flag.
4. **A new message** appears on the next run.
5. **No read receipt.** On the sending phone, the message shows as delivered and not read while it is unopened on the operator's own phone and has been listed through the gate several times. Do not open the chat on the operator's phone, which sends the read receipt itself.
6. **Nothing sent.** `ps` shows `signal-cli` running with only `jsonRpc --ignore-attachments --ignore-stories` after the global options, and the chat on the other phone shows nothing from the operator: no message, reaction or deletion. (The bridge's `listDevices` probe is a query; it shows nowhere on the other phone. List the files of `signal-cli/` with their times before and after a probe and record any that changed.)
7. **History unreadable.** `ls -la` the data directory and `signal-cli/` (including its message cache) and look for the text of a message you sent. For each agent user on this host, `sudo -u <user> cat <data-dir>/history.db` fails with `Permission denied`. Agents on other hosts have no account here.
8. **Lost session.** Remove the Glovebox device in Signal's Linked devices, wait six minutes (one probe interval plus a margin), run step 3: the account must read `blocked` (the probe said the session is gone) or `stale` (it failed otherwise, and `SESSION_LOST_MARKERS` needs the words it used), never `current`, with or without messages in the history. Record what it read and what `signal-cli` printed (not any message text). If it stays `current`, do not accept the source.
9. Stop the bridge and gate, delete the scratch gate, and relink if you want to keep using the account.

Record the result on the ticket: delivered (steps 0 to 8 pass), or `blocked` with the step that failed and the reason.
