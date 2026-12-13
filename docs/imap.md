# Source: generic IMAP mail, and iCloud mail

The `imap` source serves the inbox of any IMAPS server as mail items: handles and permitted fields only, the rolling 30 days, never changing the mailbox (ADR 0003). It is the reader of the `mailbox_org_mail` source under another name (`src/glovebox/imapmail.py`, one implementation): what `docs/mailbox-org-mail.md` says of items, the read window, the time limit, the read-only commands and the failure statuses holds here unchanged. Use `imap` for iCloud, Gmail with an app password or any other IMAPS server; `mailbox_org_mail` stays for mailbox.org.

It is tested against an IMAP server stand-in (`tests/imap_standin.py`, `tests/test_imap.py`). **It has not been run against a real iCloud mailbox: that is the operator's acceptance run below, and until it passes the source is not delivered** (ADR 0003: a stand-in never counts as delivering a source).

## iCloud setup (operator-only)

Do this on the gateway host as the gateway's own user, with `GLOVEBOX_DB` set as for any account (`docs/environments.md`, "Production").

1. Sign in at [account.apple.com](https://account.apple.com), under Sign-In and Security, App-Specific Passwords, and generate one for the gate. Apple ID two-factor authentication is required for this. The password is individually revocable there.
2. Put the login in a credentials file that only the gateway's user may read, with `chmod 600`: two lines, the user name on the first and the app-specific password on the second, and nothing else. The user name is the Apple ID's email address (an `@icloud.com` address also works):

   ```
   operator@icloud.com
   abcd-efgh-ijkl-mnop
   ```

3. Add the account:

   ```sh
   glovebox account add icloud --kind imap --source imaps://imap.mail.me.com \
     --credentials ~/.config/glovebox/icloud.credentials
   glovebox token issue --account icloud --label <agent>
   ```

   `account add` refuses a missing credentials file, a file of any other shape, a source that is not `imaps://HOST[:PORT]` (a plain `imap://` source is accepted only for this host) and a source with a path or credentials in it. The server's certificate is verified.
4. Check: `glovebox account list` shows `ok`, and an agent's `list_accounts` shows the account with status `current` after its first read.

For another server, only the source and the login change: Gmail would take `imaps://imap.gmail.com` and an app password of the Google account (2-step verification required). No server but iCloud's is part of the acceptance run, and Gmail has not been tried.

## Read-only enforcement: gateway-only

Every account entry reports `read_only_enforcement`, and for `imap` it is **`gateway`**. An app-specific password at account.apple.com cannot be limited to mail or to reading: it opens the iCloud mail account to any IMAP client that has it, with the same rights as the Apple ID's mail. The same holds for the app passwords of other providers. What holds the line is the gate (ADR 0003): after the login it sends only `CAPABILITY` and `LIST` (to find the Sent folder, below), `EXAMINE`, `UID SEARCH`, `UID FETCH` with `BODY.PEEK` items and metadata, and `LOGOUT`, so it never sets `\Seen`. Keep the credentials file at mode `0600`, and revoke the app-specific password at account.apple.com when the gate is retired.

## iCloud's mis-sized literal

iCloud adds an `Original-recipient: rfc822;…` header to the messages it delivers but announces the size of a fetched literal without it. The library then reads that header line as a response and aborts, which made every read of an iCloud mailbox `stale`. The reader therefore:

- asks first for each message's `RFC822.SIZE` and fetches a message that fits the 64 KiB cap whole (`BODY.PEEK[]`), and only a larger one as a range from the start (`BODY.PEEK[]<0.65536>`), a range reaching past the end of a message being what the server mis-sizes. The 64 KiB bound does not rest on `RFC822.SIZE`: while the text is fetched, the connection refuses to read any literal that the server announces as larger than 64 KiB, before reading a byte of it. The connection is dropped, a new one is opened, and the batch is fetched again one message at a time; the message that is longer than its size said is fetched as a range, so it is read as its first 64 KiB. That costs two new logins in a batch (one for the batch, one for the message alone) and one for a mailbox of a single message. Only what already arrived with the announcement, one read of the library's buffer and what the operating system holds for the socket, is more than that; a test counts the bytes the client socket receives over a whole read and finds fewer than the oversized message holds;
- treats a response the library cannot take **while it fetches the text** as the fault of the messages it was asked for: the metadata of the same messages had just been answered, so the server is working. The connection is unusable after it, so the read opens a new one (login and `EXAMINE` again), retries the batch a message at a time and skips the message that breaks it, counted in `skipped_items` (the account is `incomplete`, not `stale`). This holds for a mailbox of one message too: it reads as `incomplete` with one skip;
- still treats as an outage (`stale`) a connection that went away, including one that goes away while the text is fetched, and a response that breaks the connection while it fetches the metadata, which means the server cannot answer for the messages at all. A metadata response the library cannot parse but that leaves the connection intact is, as before, a skip of that message. Each message that breaks the connection costs one new login, and the read's time limit bounds a mailbox with many.

The stand-in reproduces the mis-sized literal (`Mail.added_header`, `Mail.unsizable`), and the tests show that the read succeeds, that a message that cannot be sized at all is one skip, and that no fetch is without `PEEK` and no flag changed. How iCloud sizes a whole-message fetch is **not** known from the stand-in: step 2 of the acceptance run below is where that is confirmed.

## How a read works

A read is **incremental** (GLB-1.53). Fetching every message of the window at every tool call took 213 s for the 2,049 messages of the operator's 30 days (see "Measured on iCloud"), where logging in and searching took about a second, so a read now fetches only what the gate does not have:

1. `EXAMINE` the inbox, and `UID SEARCH SINCE` the window (a day early, as before). The UIDs found are named with the mailbox's `UIDVALIDITY`, `UIDVALIDITY:UID`, the key the gate's item handles are made from.
2. The gate says which of those keys it already holds for this account: every stored item of the account counts, whatever its classification and whatever classifier configuration it was made under. For those messages, and no others, flags-only `UID FETCH … (FLAGS)` commands, in batches of up to 1,000 known UIDs (the 2,049 stored messages of the iCloud test inbox take three), refresh the read state; the batching keeps each command line bounded: a message marked read or unread in another client shows so at the next read. Nothing else about a stored message is fetched again by a read: a delivered message does not change, so its sender, thread, time and attachments stay as they were stored. A **change of classifier configuration therefore does not make a read fetch any text again**: the stored items are served `pending` at once, and the background classifier fetches the text it needs (below).
3. The text of every other message is fetched, newest first, as before (metadata, then `BODY.PEEK[]` whole or as a range, a hundred messages to a command). A message received before the window (the day `SINCE` starts early) is dropped by its time before its text is asked for.
4. A stored message the server no longer lists, or whose time has left the window, drops out, as before.

A new `UIDVALIDITY` changes every key, so nothing is known and the whole window is read, as at the first read; the items stored under the old one drop out. A message the gate could not understand (`skipped_items`) is not stored, so it is fetched, and skipped, at every read.

The two readers of the mailbox skip different messages, and only the second looks at classification:

- **A read (a tool call)** skips every stored item, as above. It never needs the text of a stored item, because it never classifies (ADR 0002).
- **The background classifier** (`ReadTool._fetch_mailbox`, `answered=True`) skips a stored item only if it is classified under the account's current classifier configuration. The text is not stored (ADR 0004), so it fetches the text of the items that wait (not yet classified, `unavailable`, or classified under another configuration) itself, and of no others: a message classified earlier is never fetched again for it, and after a configuration change it fetches the text of the items to be classified again. Until it has been through the 2,049 messages of a first read, each of its passes reads the waiting ones' text again. A pass that runs out of time keeps the newest messages it fetched and classifies them, and the next pass fetches the rest. It never reads the Sent folder: the text of the operator's own messages is read by a read of its own, once no item waits (`ReadTool._fetch_outgoing`, below).

**A first read that runs out of time keeps what it fetched.** The first read of a large mailbox can still be longer than `GLOVEBOX_MAILBOX_READ_DEADLINE_SECONDS` (default 120 s, which is also all OpenClaw waits for a tool call). It ends as before, `stale` with `source_unavailable`, but the messages it had fetched, the newest first, are stored, and the next read continues with the rest. That holds in every retry path, not only between batches: a batch the library cannot parse, a batch whose text breaks the connection (iCloud's mis-sized literal) and a batch with a literal longer than its `RFC822.SIZE` says are each read again a message at a time, and each message is kept the moment its text is read, not when the batch ends. A retry omits the messages already kept, and the literal cap and the read-only commands are as above. The deadline is therefore not raised for a first read; reading 2,049 messages at the measured pace takes two to three calls, and every one after them is a refresh of flags. (The alternative, a documented one-off higher deadline, would leave the first agent question waiting beyond what the client waits; this one never makes a read wait.) What a failed read kept is stored without removing the stored messages it did not come to: a message deleted meanwhile drops out at the next read that completes, and the account stays `stale` until one does.

Only the commands of the read-only guarantee are sent (`CAPABILITY` and `LIST` for the Sent folder, `EXAMINE`, `UID SEARCH`, `UID FETCH` with `FLAGS` or peeking items, `LOGOUT`), and none sets `\Seen`. `CONDSTORE`/`QRESYNC`, which would let a server say what changed since the last read, are not used: the operator's servers may not offer them, and the flags-only fetches that refresh a month of messages are a few small commands.

## `answered`: the operator's replies (GLB-1.68)

After the inbox, every read that stores (not the background classifier's fetch of text) looks at the operator's **Sent folder** for two purposes: whether an item was answered, and which messages the operator wrote, so that the worker can read them for a promise (`by_me` commitments, below and `docs/inference.md`). Nothing of what a read reads becomes an item, and no text is stored or read by it: the text is read by the worker alone.

- **Finding the folder** is `imapmail.find_sent_folder`, the function `glovebox label suggest` uses (GLB-1.61): the folder the server flags `\Sent` (RFC 6154), by `LIST (SPECIAL-USE) "" "*"` where `CAPABILITY` says the server has it, else, and where the server refuses that selection as iCloud does with `BAD`, by a plain `LIST` in which the flag is looked for. A folder is never guessed from its name, and there is no setting to name one for the gate. A server that flags none leaves every item `answered: unknown`.
- **Reading it** is `EXAMINE` of that folder, `UID SEARCH SINCE` the window (a day early, as for the inbox), and `UID FETCH` of `INTERNALDATE` and `BODY.PEEK[HEADER.FIELDS (REFERENCES IN-REPLY-TO MESSAGE-ID)]`, a thousand UIDs to a command: the minute the server recorded, the thread ids of two headers and the message's own ID. No body, subject, recipient, flag or other header is asked for. The whole window is read at each read that stores, since the operator's messages are replaced as a whole like the items (it is three small headers a message, not text); a read that outlasts the deadline is an outage as before.
- **One thread for a message and its reply.** An incoming message's thread is its first `References` ID, else its `In-Reply-To`, else its own `Message-ID`. A reply names the ancestors of its parent and the parent itself, so the thread of the message it answers is among the IDs of its two headers however that message's own headers were written (one that names only its parent, say, a reply in a long thread): the gate keeps each reply under every ID it names, the first eight and the last eight of them (`imapmail.REPLY_IDS_KEPT`; a long thread's list is long), spelled as the inbox spells them. A message that names none starts a thread and answers nothing: it is kept for its commitment alone, in the thread of its own `Message-ID` (the one a reply to it names as its root), and is never one of the replies `answered` counts. `tests/test_answered_imap.py` proves it with a reply that names the whole thread, one that names its parent alone, and an incoming message that names only its parent.
- **When it cannot say.** A Sent folder that is not flagged, or that is refused, or whose answer cannot be read is no reason to fail the inbox: the account stays as current as its inbox and every item is `answered: unknown`, which is the truth. A message whose time or headers cannot be read may be the very reply that answers an item, so it puts the whole window in doubt: an item with no reply found is then `unknown`, not `no`. A read that runs out of time is another thing, and an outage.
- **The text, for `by_me` (GLB-1.74).** Each message of the window also stands for a commitment that waits for its text, named by its place in the folder (`UIDVALIDITY:UID`, `SentMessage.key`). The worker reads the text itself, behind the incoming items, with a read of its own (`ReadTool._fetch_outgoing`, `read_inbox(settled=...)`): the same connection steps, `EXAMINE` of the Sent folder and `UID FETCH` with `BODY.PEEK` as for the inbox (whole up to the cap, a range past it, newest first, a hundred to a command, the same retry a message at a time), of the newest 100 messages whose commitment is not made under the current configuration (`imapmail.SENT_TEXTS_PER_READ`: the worker holds the read lock while it reads, so a backlog is taken in pieces, each classified before the next is fetched) and of no others, and nothing of the inbox. A read cut off by `GLOVEBOX_MAILBOX_READ_DEADLINE_SECONDS` keeps what it fetched, which the worker classifies before the next read fetches the rest. A message with no words to read is `unknown` and not asked about; a message the server cannot deliver at all is skipped and read again at another time. Every command is still read-only and no flag changes (`tests/test_commitments_imap.py` checks the commands, the fetch items and the flags). A Sent folder that cannot be read makes no commitment, and does not drop the ones already stored (`SourceMailbox.outgoing_unread`): the window is not read again for a promise at the next read. The classifier sees the text and nothing keeps it.
- **Not a promise of more than there is.** A reply in a thread whose headers the sender's client dropped (no `References`, no `In-Reply-To`), or on another channel, leaves the item `no`. The rules of the field are in `CONTEXT.md`.

## Measured on iCloud

The isolated acceptance gate on the Mac mini (GLB-1.39, 2026-12-05, checkout `864be8d`): an INBOX of 112,894 messages, 2,049 of them in the 30-day window; login 0.7 s, `SEARCH` 1.1 s.

| Read | Before (every read fetches the window) | After (incremental) |
|------|----------------------------------------|---------------------|
| First, default 120 s limit | `stale`, nothing kept | `stale`, the newest messages kept, the next read continues |
| First, limit 1800 s | 213 s, `current`, `skipped_items` 0 | to be measured |
| Second, nothing changed | 210 s | to be measured (target: well under 30 s) |

The "after" column is the operator's measurement on the gate (step 6 below); the stand-in tests show what the read asks the server for (no text, flags-only fetches), not how long iCloud takes to answer it.

## Acceptance on the real iCloud mailbox (operator-only)

Run once at merge, **in an isolated gate: a scratch database, another port, and a checkout of your own**, with the real account. If the account cannot be set up, record the source as `blocked` with the reason.

1. Add the account as above and issue a token. Through an agent connection call `list_accounts`, then `list_items`: confirm live mail appears as items with handles and the permitted fields, status `current`, and a plausible count for the last 30 days.
2. Check `skipped_items`: it should be `0`. A count above zero with status `incomplete` means iCloud still mis-sizes some messages even when they are fetched whole; report it, with the number of such messages, instead of accepting the source.
3. Send yourself a mail and call `list_items` again: it appears, `unread`.
4. Note which messages are unread in the Mail app, call `list_items`, `count_items` and `group_items` several times, and confirm **every message that was unread is still unread**.
5. Confirm that `read_only_enforcement` is `gateway`.
5a. **`answered` (GLB-1.68).** Pick an unanswered message that asks for something, check that `list_items` shows it `answered: no`, reply to it from any mail client, and call `list_items` again: it is `answered: yes`, and a message received after your reply is still `no`. Confirm in the Mail app that nothing was moved, flagged or marked read, and that no message of the Sent folder is an item. If every item is `unknown`, the server flags no Sent folder in its `LIST`: report it, with the account's kind, instead of accepting the source for `answered`.
5b. **`by_me` commitments (GLB-1.74).** Write to someone from any mail client with a promise in it ("I'll send you the figures by Friday"), and call `list_commitments` after the worker has been through the waiting items: the row is there with `direction: by_me`, the due minute and the thread of the message it was sent in (the other side's sender where the thread has a mail of theirs). Confirm that nothing in the Sent folder was moved, flagged or marked read. **Measure the throughput of the first live pass:** with only this account served, take the last `outgoing messages read: N in S seconds` line of the log when no message waits any more and record N, S and S / N in `docs/inference.md` ("Operator-run: throughput"), and say how long the first read of the Sent folder's text took on the server's side. If `list_commitments` never shows a promise you know is in the window, report the account's kind: a server whose Sent folder is not flagged makes no commitments.
6. Time the incremental read (GLB-1.53): call `list_items` until the account is `current` (with the default limit a large inbox takes several calls, each `stale` one keeping what it fetched), then time one more call with nothing changed, and one after marking a message read in the Mail app (it shows `read`). Record the seconds in "Measured on iCloud". The second call should be well under 30 s.
