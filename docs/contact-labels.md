# Contact labels: operator guide

An operator label is the name an agent sees for a contact (`sender_label`) or an account (`account_label`); the rules and the reason they are permitted are in the addendum to [ADR 0001](adr/0001-guarantee-and-non-claims.md). You set them on the gate host, never through MCP.

```sh
glovebox label add --contact ella@example.test --label "Ella"   # one contact, typed by hand
glovebox label remove --contact ella@example.test
glovebox label list
glovebox account label NAME "Work mail"                          # an account (--clear removes it)
```

## Importing labels from an address book

`glovebox label import FILE.vcf` fills contact labels from a vCard file you exported yourself. It is a one-time import that you run and confirm, not a link to an address book: nothing is read from the address book afterwards, and the gate never talks to iCloud.

1. **Export a selection.** On icloud.com/contacts, or in Contacts.app, select a group or the contacts you want named (not the whole book), then *Export vCard*. You get one `.vcf` file with one card per contact.
2. **Import it on the gate host.**

   ```sh
   glovebox label import contacts.vcf
   ```

   The command prints the plan and writes nothing yet. Each line is a contact key, the label and what would happen: `new`, `relabel (old → new)` or `same`. Entries it skipped follow, each with the reason. Answer `y` to write the plan; anything else, or no answer, writes nothing and exits 1. `--yes` skips the question.
3. **Check** with `glovebox label list`, then **delete the exported file**: it holds your contacts' addresses and numbers, and the gate has no further use for it.

What is read: vCard 3.0 and 4.0 (what iCloud writes). Per card, the display name (`FN`, else the given and family name of `N`) and every `EMAIL` and `TEL`; everything else (photos, notes, addresses, birthdays) is read past and never stored. A card with another version, or with no `END:VCARD` line, is skipped.

How each is keyed:

- **Mail addresses** get the same canonical key as `label add`, so `Ella@Example.test` and `ella@example.test` are one contact.
- **Phone numbers** become E.164 (`+491701234567`; spaces, dashes, brackets, a `(0)` after the country code and a `tel:` URI wrapper are dropped), the key the iMessage and Signal sources use for their senders. A number without a country code is skipped and listed: no default country is assumed. Fix the number in the address book and export again, or label it with `label add`.
- A **WhatsApp** contact is keyed by its messenger ID (`4915…@s.whatsapp.net`), which a vCard does not carry: the number labels the iMessage and Signal senders only. Type the ID with `label add`.

What is skipped, with the reason shown:

- a name that is not a valid label (over 40 characters, a space at either end, or a character outside letters, digits, space and `.`, `_`, `-`, `'`). The name is taken as the card spells it and never trimmed or rewritten; label that contact by hand with `label add`;
- a card with no name, or with no usable address or number;
- a number without a country code, and a value that is no address or number (an address with an empty name or domain part, such as `ella@` or `@example.test`, or with a bracketed value that is not an IP address, such as `ella@[192.0.2.999]`, is not an address);
- an address or number that appears in cards with different names (`Mom` and `Dad` sharing a landline): it is labeled for none of them, since either name would be a guess.

An import never removes a label. A contact that is already labeled is shown as `same` or `relabel` and replaced only if you confirm. The write is one transaction: all of it or none.

## Suggesting whom to label from your messages

An address book of 1,500 cards labels far too many people. `glovebox label suggest` proposes the few you actually write to, from the metadata of your own message sources, and writes labels only after you read the plan and confirm it. It is an offline command you start by hand: it is not part of the gate, reads nothing through it and runs on no schedule.

```sh
glovebox label suggest "~/Documents/glovebox-sidecar/iCloud Contacts.vcf" \
    --config ~/Documents/glovebox-sidecar/sidecar.json --default-region DE
```

Options: `--top N` (default 100, at most 250), `--default-region CC` (read a number with no country code as dialed in that region: `DE`, `AT`, `CH`, `NL`, `BE`, `FR`, `GB`) and `--yes` (write after showing the plan, without asking).

**The config file** is JSON that you write, and the command refuses it unless its mode is `0600`:

```json
{
  "gate_db": "~/glovebox.db",
  "window_years": 3,
  "sources": [
    {"kind": "imessage", "path": "~/Library/Messages/chat.db"},
    {"kind": "whatsapp", "path": "~/.wacli/wacli.db"},
    {"kind": "imap", "name": "mailbox.org", "source": "imaps://imap.mailbox.org",
     "credentials": "~/.config/glovebox/mailbox-mail.credentials"},
    {"kind": "imap", "name": "iCloud", "source": "imaps://imap.mail.me.com",
     "credentials": "~/.config/glovebox/icloud.credentials"},
    {"kind": "o365", "name": "work", "credentials": "~/Documents/glovebox-sidecar/o365-sidecar.json"}
  ]
}
```

`gate_db` is the gate's database: it is opened read-only to read the labels that exist, and written only through the write path of `label import`, after you confirm. `window_years` defaults to 3. The sources come only from this file; the gate's accounts are never used as a source (the one thing read from them is which login files they use, for the Office 365 check below). The terminal needs Full Disk Access to read `chat.db`. Every source may carry a `name`, which the plan shows beside its kind.

**What is read.** For each message, who it went to or came from, which way and when. Never its text, a name, a caption or a file. iMessage: chats with exactly one handle only. WhatsApp: `@s.whatsapp.net` chats only. Signal Desktop: one-to-one chats only (see below). Mail: see below. A group chat never counts, and the events stay in memory for the run.

**Mail sources** read headers, never bodies. Only addresses that are on a card are kept. A message in a Sent folder is a `sent` event for each of its recipients (To and Cc), but only if it went to 5 people or fewer; a message in the inbox is a `received` event for its sender, which is what the two-way rule asks for. The time of an event is when the server received or sent it, not the `Date` the sender wrote.

- `imap` (mailbox.org, iCloud, any IMAPS server): `source` is `imaps://HOST` and `credentials` is a file in the format of the gate's IMAP accounts (user name on the first line, password on the second; the same app-password files can be used, as reading from a second process does not disturb them). The Sent folder is the one the server marks `\Sent`: `LIST (SPECIAL-USE)` where `CAPABILITY` names `SPECIAL-USE` (mailbox.org), and a plain `LIST "" "*"` where it does not or where the server answers that command with `BAD` (iCloud); `sent_folder` names it instead, as the server lists it. If there is none, the source fails and the run goes on without it. The sidecar sends `LOGIN`, `CAPABILITY`, `LIST`, `EXAMINE` (never `SELECT`), `UID SEARCH SINCE`, `UID FETCH` of header fields and `INTERNALDATE`, and `LOGOUT`, and nothing else: no body fetch, no `STORE`. Messages are fetched 1,000 UIDs to a command and progress is printed on stderr per folder. A large inbox takes minutes: expect that for iCloud's, which holds about 113,000 messages.
- `o365` (Office 365 through Microsoft Graph): sign in for the sidecar once per run, into a file of its own, with the registration and tenant your gate's `work-mail` account uses (no new consent; the login asks for `Mail.Read` only and a token that could write is refused):

  ```sh
  glovebox o365-login --client-id CLIENT_ID --tenant TENANT \
      --credentials ~/Documents/glovebox-sidecar/o365-sidecar.json
  ```

  **Never point `credentials` at the gate's login file.** The gate rewrites that file at every token refresh, because Microsoft rotates refresh tokens, and a second process refreshing from it could make `work-mail` go `blocked`. The sidecar compares `credentials` (by name, through links, and as the same file) with every `credentials_file` in the gate's `accounts` table and refuses a match, without reading or changing the file. It writes refreshed tokens only to its own file. It asks Graph for `toRecipients`, `ccRecipients` and `sentDateTime` of Sent Items and `from` and `receivedDateTime` of the Inbox, 1,000 to a page, follows `@odata.nextLink`, and waits out a `429` or `503` as `Retry-After` says (up to 3 times, never retrying earlier). A `Retry-After` of more than 300 seconds is not waited for: that source fails at once. A `Retry-After` that is not a number of seconds (an HTTP date, say) is read as missing, and the wait is 5 seconds. `body`, `bodyPreview` and `subject` are never requested. The entry has no address to set: the source always reads `https://graph.microsoft.com/v1.0`, and a `source` key in it is refused.

A source that cannot be read (a refused login, an unreachable server, a missing Sent folder, a login file that is the gate's) fails alone: the plan names it (`source 3 (o365 work): FAILED, …`, with fixed text that never holds a path or what a server said) and the others are used. If no source can be read, nothing is proposed and the exit status is 1. A wrong entry in the config (a missing field, a bad address, a `source` on an `o365` entry) stops the run before anything is read. The same holds for every kind of source, Signal Desktop included.

### Signal Desktop (opt-in, a one-off run)

The Signal bridge (`docs/signal.md`) has history only since the account was linked, and `signal-cli` cannot receive older messages. Signal Desktop, linked with Link & Sync, holds about 45 days. Add it to the config only for the run where you want it:

```json
{"kind": "signal_desktop", "path": "~/Library/Application Support/Signal"}
```

It runs only when listed, and it is for this manual run: `docs/signal.md` still rejects reading Signal Desktop continuously. Its database holds every message text, so the source is narrow by construction:

- **Key.** It asks the login Keychain for the "Signal Safe Storage" password (`security find-generic-password -s "Signal Safe Storage" -w`; macOS shows an Allow dialog you confirm) and opens `config.json`'s `encryptedKey` with Chromium's macOS scheme (AES-128-CBC, PBKDF2-HMAC-SHA1 of the password with salt `saltysalt`, 1003 iterations). The key lives in memory only: it is given to `sqlcipher` on stdin and is never in an argument, the environment, a log or a file.
- **Database.** `sql/db.sqlite` (and `-wal`, `-shm` if present) is copied into a fresh folder with mode `0700` and opened there with the `sqlcipher` command (`brew install sqlcipher`); the folder is removed whatever happens. Signal Desktop can stay open.
- **Query.** After a check that `messages(conversationId, type, sent_at)` and `conversations(id, type, e164, serviceId)` exist, it selects the chat, its `e164`, the message `type` and `sent_at` for private conversations, and nothing else: `body`, `json` and every other column are never named. `incoming` counts as received, `outgoing` as sent; every other message type is ignored.
- **Schema check.** If a column is missing, the source fails closed, like any source that cannot be read: the plan says `FAILED, Signal Desktop schema not recognized, skipped` and the run goes on without it. So does a Keychain you deny, a key that does not open, a missing `sqlcipher` or a database it cannot read: each fails only this source, with its own fixed message.
- **Matching.** `e164` matches a vCard `TEL` (the events are on the channel `signal`). A conversation whose number Signal hides (it holds only a `serviceId`) cannot be matched: it is counted as unmatched and gives no event.

The source line of the plan gives the events, the dates, the period scanned, and `N conversations with a number, M unmatched (no number)` (the first are the ones that can be matched to a card's `TEL`, the second are the hidden-number chats). Take those counts, and the change in proposed contacts compared with a run without the entry, and keep no message data anywhere. Then take the entry out of the config again.

**How people are ranked.** One person is one card; the events of all its addresses and numbers count together. A *contact day* is a distinct channel and calendar day (UTC) on which you sent the person a message. Each contact day inside the window scores `0.5 ** (age_days / 365)`, so a day a year ago counts half, and the score is their sum. A person is eligible with at least 3 contact days and at least one message received from them in the window. The best `--top` eligible people are proposed.

**Identities.** Addresses and numbers are spelled as `label add` spells them. With `--default-region`, `0170 1234567` becomes `+491701234567` and `0049 …` becomes `+49…`, for matching only; the plan marks every rewritten number and the label is stored under the rewritten one, but only if the rewrite matched: messages were found under the number, or its WhatsApp ID is in `wacli.db`. A guess that matched nothing is never written. For each number in international form the WhatsApp ID `<digits>@s.whatsapp.net` is labeled too, but only when that ID occurs anywhere in `wacli.db`, however old its messages (that only checks the ID: messages outside the window add no contact day). WhatsApp chats under an `@lid` or other ID cannot be matched to a number and are only counted as unmatched. An address or number on two cards is dropped from both and counted; one that already has a label is left alone and counted; a person whose identities all have labels is listed as already labeled and not proposed. Labels are only ever added.

**The plan** goes to your terminal only: rank, label, score, contact days, channels, number of identities, rewritten numbers and added WhatsApp IDs, then the score at the cut line, then counts (cards read and matched, already labeled, duplicates dropped, unmatched messenger IDs, and per source, named by its place in the config (`source 2 (imessage)`, never its path), the events read, their dates, the period that was scanned (shown also when nothing was found) and how long the read took; a source that could not be read shows `FAILED` and why instead, whatever its kind). The write only inserts: a contact that another command labeled while the plan was open keeps its label, and the count reports what was actually written. At the end it prints the `rm` lines for what you made for the run: the vCard and each Office 365 login of the config (`rm /Users/you/Documents/glovebox-sidecar/o365-sidecar.json`, the path as expanded; never a file that is the gate's); delete them. The sidecar's Office 365 login is not kept between runs.
