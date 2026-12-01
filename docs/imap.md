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

Every account entry reports `read_only_enforcement`, and for `imap` it is **`gateway`**. An app-specific password at account.apple.com cannot be limited to mail or to reading: it opens the iCloud mail account to any IMAP client that has it, with the same rights as the Apple ID's mail. The same holds for the app passwords of other providers. What holds the line is the gate (ADR 0003): after the login it sends only `EXAMINE`, `UID SEARCH`, `UID FETCH` with `BODY.PEEK` items and metadata, and `LOGOUT`, so it never sets `\Seen`. Keep the credentials file at mode `0600`, and revoke the app-specific password at account.apple.com when the gate is retired.

## iCloud's mis-sized literal

iCloud adds an `Original-recipient: rfc822;…` header to the messages it delivers but announces the size of a fetched literal without it. The library then reads that header line as a response and aborts, which made every read of an iCloud mailbox `stale`. The reader therefore:

- asks first for each message's `RFC822.SIZE` and fetches a message that fits the 64 KiB cap whole (`BODY.PEEK[]`), and only a larger one as a range from the start (`BODY.PEEK[]<0.65536>`), a range reaching past the end of a message being what the server mis-sizes. The 64 KiB bound does not rest on `RFC822.SIZE`: while the text is fetched, the connection refuses to read any literal that the server announces as larger than 64 KiB, before reading a byte of it. The connection is dropped, a new one is opened, and the batch is fetched again one message at a time; the message that is longer than its size said is fetched as a range, so it is read as its first 64 KiB. That costs two new logins in a batch (one for the batch, one for the message alone) and one for a mailbox of a single message. Only what already arrived with the announcement, one read of the library's buffer and what the operating system holds for the socket, is more than that; a test counts the bytes the client socket receives over a whole read and finds fewer than the oversized message holds;
- treats a response the library cannot take **while it fetches the text** as the fault of the messages it was asked for: the metadata of the same messages had just been answered, so the server is working. The connection is unusable after it, so the read opens a new one (login and `EXAMINE` again), retries the batch a message at a time and skips the message that breaks it, counted in `skipped_items` (the account is `incomplete`, not `stale`). This holds for a mailbox of one message too: it reads as `incomplete` with one skip;
- still treats as an outage (`stale`) a connection that went away, including one that goes away while the text is fetched, and a response that breaks the connection while it fetches the metadata, which means the server cannot answer for the messages at all. A metadata response the library cannot parse but that leaves the connection intact is, as before, a skip of that message. Each message that breaks the connection costs one new login, and the read's time limit bounds a mailbox with many.

The stand-in reproduces the mis-sized literal (`Mail.added_header`, `Mail.unsizable`), and the tests show that the read succeeds, that a message that cannot be sized at all is one skip, and that no fetch is without `PEEK` and no flag changed. How iCloud sizes a whole-message fetch is **not** known from the stand-in: step 2 of the acceptance run below is where that is confirmed.

## Acceptance on the real iCloud mailbox (operator-only)

Run once at merge, **in an isolated gate: a scratch database, another port, and a checkout of your own**, with the real account. If the account cannot be set up, record the source as `blocked` with the reason.

1. Add the account as above and issue a token. Through an agent connection call `list_accounts`, then `list_items`: confirm live mail appears as items with handles and the permitted fields, status `current`, and a plausible count for the last 30 days.
2. Check `skipped_items`: it should be `0`. A count above zero with status `incomplete` means iCloud still mis-sizes some messages even when they are fetched whole; report it, with the number of such messages, instead of accepting the source.
3. Send yourself a mail and call `list_items` again: it appears, `unread`.
4. Note which messages are unread in the Mail app, call `list_items`, `count_items` and `group_items` several times, and confirm **every message that was unread is still unread**.
5. Confirm that `read_only_enforcement` is `gateway`.
