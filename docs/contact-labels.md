# Contact labels: operator guide

An operator label is the name an agent sees for a contact (`sender_label`) or an account (`account_label`); the rules and the reason they are permitted are in the addendum to [ADR 0001](adr/0001-guarantee-and-non-claims.md). You set them on the gate host, never through MCP.

**The address book leads without a command (GLB-4.00, decided 2026-12-25; shipped by GLB-4.02 to GLB-4.05).** A sync that a LaunchAgent starts every 15 minutes applies renames and bounded removals from Contacts to the labels, so a card you rename on the phone is the label the gate serves soon after (within 30 minutes: one sync, plus the time the phone's change takes to reach the Mac). It also adds a number or address that a store ties to a person to their marked card, and makes a card in a group `Glovebox: to confirm` for somebody you had a two-way exchange with, which you confirm by typing the name and moving the card into `Glovebox`: both of those only where your config says `"sync": {"write_contacts": true}` (off by default; "The Contacts sync writes to Contacts" below). OpenClaw tells you, in counts, when changes are held, a read is incomplete, the permission is lost or the sync has stopped ("The scheduled sync", below). The spec is [`docs/prd/contacts-sync.md`](prd/contacts-sync.md). Everything the sync holds back, and everything it never does, is still answered on your terminal.

```sh
glovebox label add --contact ella@example.test --label "Ella"   # one contact, typed by hand
glovebox label remove --contact ella@example.test
glovebox label list
glovebox label list --origins                                   # each label's origin, and when it was last reconciled
glovebox account label NAME "Work mail"                          # an account (--clear removes it)
```

Each label has an **origin** (GLB-3.03): `contacts` for a label a confirmed reconciliation wrote from a card, `gate` for every other one (`label add`, `label suggest`, and every label from before origins existed). `label list --origins` prints it as a third column and ends with `last reconciled: never` or the time and the counts of the last confirmed reconciliation. Only a confirmed `label import` writes `contacts` (through `Access.apply_reconciliation`). Neither the origin nor the ties that a reconciliation records is served to an agent. Opening a database with this release migrates it, so on production take the backup first and know the way back: [Deploying a release that migrates the database](environments.md#deploying-a-release-that-migrates-the-database-back-up-first-and-how-to-roll-back).

## How an agent finds a contact by its label

The `sender_label` filter of `list_items`, `count_items` and `group_items` matches a label when every word of the filter equals a whole word of that label, ignoring case (GLB-2.08, ADR 0001 addendum). With the labels `Tobias Schuhmacher` and `Tobias Göritz`:

- `Tobias` finds both, and `tobias schuhmacher` or `Schuhmacher Tobias` only the first;
- `Tob` finds neither, and `Tobias Meier` finds neither, since every word must be in the label;
- words are cut at spaces and at `-_.'`, so `marie` finds `Anne-Marie`; a combining mark stays with its letter, so a part of a word written with marks finds nothing;
- a value must be in Unicode normal form C like a label, and one that is not is refused; `label add` stores the name you type in that form, so a label typed in decomposed form is found by its composed spelling.

Only the labels you wrote are searched. A name, address, subject or text a sender wrote is never compared, so a sender who calls themselves `Tobias` is not found unless you labeled that contact so. The word match gives an agent no prefix or substring search, and it covers the items of its token's accounts only. Two contacts that share a first name share the filter's answer, which is why a label with a surname tells them apart.

## Contacts: where the labels come from

Contacts on the Mac mini is the source of contact labels (GLB-3.00, decided 2026-12-21; the spec is [`docs/prd/contacts-source-of-truth.md`](prd/contacts-source-of-truth.md)), and since GLB-4.05 it leads without a command: **the sync** (`glovebox contacts sync`, started every 15 minutes by a LaunchAgent of your login, "The scheduled sync" below) keeps the labels of the people you named in step with their cards, and holds what is not safe to apply until you answer it on the terminal. Still no export file and no CardDAV: the sidecar reads the Mac's own copy of the book through the framework, and the gate reads no address book. `label import`, `label suggest`, `contacts duplicates` and `contacts handover` are the terminal commands that read it when you run them; they are how you answer what the sync holds, adopt a person, and make or group cards. A file argument is refused with one fixed line, as `--yes` is, so a run nobody answers changes nothing.

**Which command does what, in one table.**

| You want to | Who does it | Command |
|---|---|---|
| a card renamed on the phone to be the label the gate serves | the sync, within one run, nobody asked | none; `contacts status` shows the run |
| to know whether the sync is fine | the sync's record | `glovebox contacts status`; OpenClaw tells you when it is not `ok` |
| to release a hold (removals the sync would not apply) | you, on the terminal | `glovebox label import --config ...` (`--fewer-cards` after a read with markedly fewer cards) |
| to keep a label whose card is gone | you | `glovebox label add --contact ... --label ...` |
| to adopt a person, label somebody the sync never labels | you, on the terminal | `glovebox label suggest --config ...` or `label add` |
| a person I added to Contacts by hand | you, on the terminal | `label suggest --config ...` or `label add` |
| to give a labeled number a card | you, answered `y` | `glovebox label import` (the `new card` line) |
| to make your own adopted cards writable by the sync | you, once | `glovebox contacts handover --config ...` |
| to stop the sync on purpose, and the way back | you | `launchctl bootout ...`, then `glovebox contacts status --unscheduled` ("The scheduled sync") |

How a card's numbers and addresses are keyed (the same for every command):

- **Mail addresses** get the same canonical key as `label add`, so `Ella@Example.test` and `ella@example.test` are one contact.
- **Phone numbers** become E.164 (`+491701234567`; spaces, dashes, brackets, a `(0)` after the country code and a `tel:` wrapper are dropped), the key the iMessage and Signal sources use for their senders. A number without a country code is read only with a `default_region` (a guess, which the plan marks); without one it is counted and left alone.
- A **WhatsApp** contact is keyed by its messenger ID (`4915…@s.whatsapp.net`), which a card does not carry: the number labels the iMessage and Signal senders, and the IDs a store ties to that number (a tie, below) follow the card. A LID or an ID with no number is labeled in the gate alone, with `label add` or `label suggest`.

What is left alone, and counted:

- a name that is not a valid label (over 40 characters, a space at either end, or a character outside letters, digits, space and `.`, `_`, `-`, `'`). The name is taken as the card spells it and never trimmed or rewritten; label that contact by hand with `label add`;
- a card with no name, or with no usable address or number;
- a number without a country code, and a value that is no address or number (an address with an empty name or domain part, such as `ella@` or `@example.test`, or with a bracketed value that is not an IP address, such as `ella@[192.0.2.999]`, is not an address);
- an address or number that appears in cards with different names (`Mom` and `Dad` sharing a landline): it is labeled for none of them, since either name would be a guess. (`glovebox label suggest` lists such an identity, when you wrote to it on at least one day, and asks you which name it is, one identity at a time: see "People on a card who were not proposed".)

The reconciliation removes a label only as the plan below says (a label whose origin is Contacts, on a number or address that is on no card, after a complete read, and only if you confirm), and every write is one transaction: all of it or none.

The first run on your book is the operator's acceptance step, and it was made at the cutover (GLB-3.09). The commands below are the whole workflow: `glovebox label import` reconciles the labels with the cards, `glovebox contacts check` shows the permission and the containers, `label suggest` takes its people from Contacts, a person on no card can be given a card, and `glovebox contacts duplicates` groups the cards that look like one person for you to merge. The reader has no call that writes. What a terminal command writes to Contacts is **only** a confirmed new card, in the one container the config pins, and the groups `Glovebox: duplicates N` (and their removal) of `contacts duplicates`, in the same container, and, since GLB-4.03, the one date that `contacts handover` adds to a card that exists; none of them deletes a card. (The sync writes to Contacts only where `write_contacts` is on, below.) A new card is the first write of Glovebox outside its own database: run it first in a test container, as the acceptance steps say (`docs/environments.md`, "Adding cards to Contacts" and "Grouping duplicates"), starting with a backup of the gate's database.

**What counts the cards, and why the numbers can differ by one.** Three commands each count "cards", and they do not count the same thing (GLB-4.03's round 2 read 1,610 cards in the handover where `contacts check` said 1,609):

- `contacts check` counts, **for each container**, the cards stored in that container, by identifier, one line for each.
- `contacts handover` and `contacts duplicates` print `contacts: <the pinned container>, N cards read`. The words name the pinned container, but **N is the cards of every container the reader listed**, not only of the pinned one (a non-test config reads them all, to count the adopted cards of another container, `in another container, not marked`). A second container with one card, "On My Mac" for example, is exactly the difference of one. The number to compare with `check` is **the sum of the cards of all its containers**.
- `label import` and the sync print `N cards read` for the unified book (a non-test config): a person whose cards were linked as one counts once, across containers, so this number is lower than the other two wherever cards are linked.

What this note cannot say, because no node can read the mini's containers, is whether a second container there holds exactly one card: that is the one yes or no the operator's run asks. Until it is answered, the one-card difference is explained by the mechanism and not yet confirmed as its cause. If the sum of the containers' cards in `contacts check` equals the handover's number, the two agree and nothing is missing (`docs/environments.md`, "Handing the adopted cards over", step B2 asks you to report that). If they still differ, report both sums: then it is a card made or deleted between the two commands, or something this note does not know, and it is a finding. Nothing was written by either command to cause it.

### What the group `Glovebox` is, and is not

An empty group `Glovebox` does not mean that nothing is read or labeled.

- **It is not the scope of the read.** Every run of the sync reads the whole book, every card of every container.
- **It is not the scope of the labels.** The sync labels only **adopted** cards (a card with an identity that has a label in the gate), wherever they are and whether or not they are in the group.
- **It is the cards Glovebox made and the candidates you confirmed.** A card a terminal command made lands there, and so does a candidate card you named and moved there ("The Contacts sync writes to Contacts" below). It can be empty, for instance when Glovebox has made no card and no candidate is waiting, and that is normal.
- **A person you add by hand is not adopted.** A card you made in Contacts by hand, in or out of the group, is not labeled and not adopted by itself. Adopt the person on the terminal with `glovebox label suggest --config ...` or `glovebox label add`; from then on the sync keeps the label in step with the card.
- **The identity on a card is no longer a candidate.** A candidate is a number or address on no card, so once a card holds it the sync offers no candidate card for it.

### Reading Contacts

The reader needs the macOS framework: `.venv/bin/pip install -c constraints.txt -e ".[contacts]"` on the Mac, once (elsewhere the commands stop with one fixed line saying so). Run the commands in Terminal.app on the Mac itself, not over SSH: the first one that reads asks macOS whether Terminal may access your contacts, and a session with no window cannot show the question. Anything but full access (denied, restricted, limited to a selection, never answered) is one fixed line, and nothing is read or proposed; the line says where to switch it on (System Settings, Privacy & Security, Contacts) and that `tccutil reset AddressBook com.apple.Terminal` makes macOS ask again.

```sh
glovebox contacts check [--config PATH] [--ids]
```

prints the permission status and, for each container (an account such as iCloud, or "On My Mac"), its type, its number of cards and groups and whether it is the system's default: fixed words and counts, never a card. A card is counted by its identifier and no field of one is read; nothing is written (a test config's `gate_db` is looked at read-only, for the live-account check below, and never made). `--ids` adds each container's identifier, on a terminal only, because the config pins a container by it. With `--config` it also says which container the pin names, and refuses what a run would refuse.

**The config** is the file `label suggest` reads (mode `0600`), with a `contacts` section beside `gate_db`:

```json
{
  "gate_db": "~/glovebox.db",
  "contacts": {"container": "IDENTIFIER", "test": false, "default_region": "DE", "marker": "date_field"}
}
```

- **`container`** is the pin, the identifier `contacts check --ids` shows. There is no default: with none, or with one that matches no container (the iCloud account signed out, the account removed), nothing is read. A missing account is never read as "every card was deleted".
- **`test`** marks a container that holds only the fictional cast. A marked container must not be the system's default and holds at most 50 cards, or the run is refused, so that iCloud cannot be marked a test container by mistake. A test run reads that container alone (no card of the book is fetched), and it refuses a `gate_db` that holds an account of a live source kind (anything but the `fixture_` kinds): against the service's database every real label would be "on no card" and the plan would propose to remove it. A `gate_db` that does not exist yet is a scratch database to be made.
- **`default_region`** is the region a number without a country code is read in (`--default-region CC` overrides it for a run); the plan's first line names the region used.
- **`marker`** is where the mark `added by Glovebox` of a card Glovebox made is looked for: `date_field` (a date field with that label; the default, readable without any entitlement) or `note` (a note needs an entitlement that a command started from Terminal cannot carry: use it only if the probe found it readable). Only whether the mark is there is kept, never the rest of a note. A card Glovebox makes (below) carries the mark in this form, as the note `added by Glovebox 2026-12-21` or a date field with that label, dated by the day of the run in UTC.
- A key this section does not know is refused, so that a slip in `test` cannot leave a production config behind.

With `--config`, `label import` uses the config's `gate_db` and not `GLOVEBOX_DB`, as `label suggest` does; without it, and without a pin, it stops with one fixed line. The first line of its plan names the container in fixed words (`the default CardDAV container`, `the test container (local)`), never its name or identifier.

`glovebox label import --config PATH [--default-region CC] [--fewer-cards]` reads the whole book and the gate's labels and shows what would change, in sections, after the whole plan:

| Line | When | Asked |
|---|---|---|
| `new` | an identity of an adopted card has no label | `apply 1 new, 1 renamed, 3 that follow their card? [y/N/p]` |
| `rename (old → new)` | an identity's label is not its card's label (a card the operator merged or renamed, and the WhatsApp IDs and the LID tied to it) | the same question |
| follows its card | the label is already the card's and the gate wrote it: confirming makes its origin `contacts`. Counted, not listed | the same question |
| `remove` | a label whose origin is `contacts`, on a number or address that is on no card, with the other labels Contacts wrote for that number (its WhatsApp IDs, the identities tied only to it). A label the gate wrote for the same number (`label add`) is never removed: it stays, and is offered a card | `remove 1 label? [y/N/p]` |
| `new card` | a label the gate wrote, on a number or address that is on no card | `add 1 card to "Glovebox" in <the container>? [y/N/p]`: a `y` makes the card (below); with no `--config` there is no container to add to, and a `y` says so |
| `added by Glovebox, no label` | a card carries Glovebox's mark and none of its identities has a label | one line at a time, never in bulk |
| kept as stored | an identity on two cards, one tied to two cards, a card whose name is no valid label, a person who is only an ID | counted, nothing asked |

Only **adopted** cards are in the plan: a card with an identity that has a label in the gate. A card is never labeled because it is in the book, and nothing is joined by a name: an identity on two cards belongs to neither. A card's label is its given and family name as the card spells them (the company only if both are empty, never the nickname), and a name that is no valid label is counted and never trimmed.

- **Names on a terminal only.** When the input and the output are not both a terminal, the plan is its counts (the first two lines, one count per section, the last two lines), nothing is asked and nothing is written.
- **No `--yes`.** The flag is refused with a fixed line, so a run nobody answers changes nothing.
- **Anything but `y` declines**, for that section only; nothing is remembered and the next plan holds the same lines. `p` asks the lines of a section one at a time. The exit status is 1 when you were asked and confirmed nothing.
- **A stale plan writes nothing.** After the last answer the book and the labels are read again; if the plan differs, nothing is written and the command says to run again. The write is one transaction that checks each line's label and its origin, so a label you typed with `label add` in the meantime, even with the same text, is never overwritten or removed.
- **An incomplete read proposes no removal.** Permission denied, a missing container, no pinned container or an enumeration that stopped are one fixed line and nothing is read. A read with fewer containers than the last confirmed reconciliation saw, or with more than a tenth fewer cards, proposes everything but removals and says so; `--fewer-cards` shows them. A card that could not be read, or a number in national form with no `--default-region` to join it by, holds the removals back too (`--fewer-cards` does not lift that), and a run that held its removals back keeps the card counts of the last confirmed reconciliation instead of lowering them.
- **`label add` and `label remove`** write the gate alone and never open Contacts. A label typed with `label add` has the origin `gate`, and the next plan proposes the card's name for it; for a card whose name is no valid label the typed label stays. `label remove` takes the label away, and the next plan proposes it again as `new` while another identity of the card keeps its label.

### The Contacts sync: `glovebox contacts sync` (GLB-4.02)

```sh
glovebox contacts sync   --config ~/Documents/glovebox-sidecar/sidecar.json [--scheduled]
glovebox contacts status [--config ...] [--unscheduled]
```

One run applies a change you made in Contacts to the gate's labels **without a question**, holds what is not safe to apply, and records its state. It reads Contacts as `label import` does (the same read, the same refusals; a `--scheduled` run that is denied, not asked or limited says it is the program that runs the scheduled sync, the Python interpreter behind `.venv/bin/glovebox`, that needs the grant, not Terminal: GLB-4.07) and **writes nothing to Contacts** unless `write_contacts` is on (GLB-4.04, the next section); the only thing it writes otherwise is the gate's database. A LaunchAgent starts it every 15 minutes with `--scheduled` (GLB-4.05, "The scheduled sync" below), and you can start it by hand in Terminal.app at any time. It asks nothing, takes no `--yes`, and prints **counts and fixed words only**, on a terminal too: no name, number, address or identifier is in its output, its record or its log.

```
contacts sync: the default CardDAV container, 1608 cards read, complete
to the gate: 1 renamed, 0 new, 2 follow their card, 1 removed
held for you: 0 removals, 0 renames
state: ok
```

| Line of the `label import` plan | What the sync does |
|---|---|
| `rename` (a label is not its card's name) | applies it, unless a run has more than 10 rename lines: then all of them are held |
| `new` (an identity of an adopted card has no label) | applies it |
| `follows its card` | applies it: the origin becomes `contacts` |
| `remove` (a label from Contacts on a number or address that is on no card, with the IDs tied to it) | applies it only after a complete read, only when two complete reads in a row, at least 10 minutes apart, both missed it, and only within the threshold below; otherwise it waits or is held |
| `new card`, `added by Glovebox, no label`, and what is kept as stored | never: they stay the questions of `label import` on the terminal |

- **Nothing is taken for gone on one read.** The first read that misses a number or address records it (a keyed digest and the minute, never the number); a read that finds it again forgets it, **a read that is not the whole book too** (it cannot say what is missing, so it records no new miss, but a number it does see is no longer missed); the second read, at least 10 minutes later, removes the label. A card the Mac's copy of the book lacks for a few minutes keeps its labels.
- **The threshold is 5 removal lines in any 24 hours**, this run's included. A batch that would pass it is held whole, never its first five; a smaller one held only for what was applied earlier is applied by the first run after the 24 hours.
- **A read that is not the whole book holds every removal** and the state is `incomplete_read`: a card that could not be read, a number in national form with no region, fewer containers than the baseline, or more than a tenth fewer cards. The baseline is the last reconciliation you confirmed, raised by what a complete run read; **it only rises by itself**, so a book that shrinks slowly cannot walk the tenth down run by run. Only a `label import` you confirm lowers it.
- **A hold is answered on the terminal**, with the command that exists: `glovebox label import --config ...` shows the held lines with their names and asks `remove N labels? [y/N/p]` (`--fewer-cards` after a read with markedly fewer cards). An `n` changes nothing and the hold stays; to keep a label whose card is gone, type it again with `label add` (origin `gate`: it becomes the terminal's `new card` question). A held rename has no such answer: Contacts leads, so it waits until it is applied or the cards change.
- **The write is one transaction.** Each line carries the label and the origin the run read, and a `label add` that lands in between fails the transaction whole; a failed run changes nothing and the next one tries again. A run that changes nothing writes nothing but the record of the run. Two runs in a row leave the state of one.
- **One run at a time.** The run holds the lock of the pinned container (a file beside the gate's database) for its whole length. A run that finds it held ends, writes nothing, not even the record, and says so; `contacts duplicates`, the confirmed writes of `label import` and the card writers refuse while a run holds it.
- **Who wrote the name.** Until now you read every `new` and every `rename` before it was written. From now on a name somebody else wrote into the card of an adopted person (a shared card you accepted, an account that syncs a directory, another device) becomes that person's `sender_label` within one run, with nobody asked. Bounded by: only adopted cards; the label rule (1 to 40 letters, digits, spaces and `-_.'`, never trimmed); the identity decides whom a label names, never the name; more than 10 renames in a run are held; `label list --origins` shows every label. Nothing tells your edit from another author's.

**The state** is a closed list; where more than one holds, the first of these is the state: `stopped` (a *scheduled* run has been and the last one is more than 45 minutes old; derived from the clock by whoever reads it, and never after runs by hand only), `permission_lost` (any status but full access), `blocked` (the pin, the container, the framework or the gate's write failed), `incomplete_read`, `held`, `ok`, `never`. `glovebox contacts status` prints it with the minutes of the last run, the last scheduled run and the last complete run, the counts of the last run, what is held and since when, and the removals applied in the last 24 hours (`--config` names the gate database, else `GLOVEBOX_DB`; `--unscheduled` forgets the last scheduled run and nothing else, the way back from a sync taken out of the scheduler on purpose). `label list --origins` ends with `last complete contacts sync` once there is one. Run by hand, without `--scheduled`, the sync never makes itself look stopped.

**The tool.** An agent reads the state as counts through `get_contacts_sync` (a read operation of its own, which a token can be limited to; a token issued before this release must be reissued to name it): the state, the minute of the last complete run, the minute the present hold began, and the counts of held removals, held renames and waiting candidates (`0` until the sync has made a candidate card, which needs `write_contacts`, GLB-4.04). No name, identity, label or card, and no argument; `stopped` is derived by the gate from its clock. An OpenClaw automation that polls it and tells you when the state is not `ok` is yours to set up (`docs/environments.md`, "The Contacts sync: the LaunchAgent (GLB-4.05)", which says what it must ask and say).

**A run has 5 minutes.** `glovebox contacts sync` starts the run as a worker, a process of its own, and waits for it from its own start; a run that outlasts the 5 minutes, for any reason, including a call into the macOS framework that never returns and a stall before the book or the database is open, is **killed, with the `osascript` it started**, recorded as `blocked` and said so in one fixed line (`the Contacts sync ran longer than 5 minutes and was stopped`). The operating system lets the lock go with the process, so the next run starts at once. launchd starts no second run of a job that is still running, so without the limit one hang would stop the schedule. **What the kill leaves** is what a crash would: a change to the gate's labels is one transaction, so a run killed inside it changes nothing, and one that had already committed it keeps it (the run's record then says `blocked`, though the labels were applied); a save to Contacts that was made and not yet settled in the gate's written record is joined by the next run, which never makes a card twice. Nothing is half written to a label. The same is done for a run that a signal ended (a crash of the framework), with the line `the Contacts sync ended without finishing`.

**Operator-run:** the first runs, in a test container and then on the book, are the operator's steps (`docs/environments.md`, "The Contacts sync: the operator's run (GLB-4.02)"), and begin with a mode-`0600` backup of the gate's database. This release migrates the database (four tables of the record): the backup of "Deploying a release that migrates the database" comes first.

### The scheduled sync: the LaunchAgent (GLB-4.05)

`deploy/launchd/glovebox.prod.contacts-sync.plist` is the template of a LaunchAgent, label `glovebox.prod.contacts-sync`, that you install in `frogger`'s login on the Mac mini (`docs/environments.md`, "The Contacts sync: the LaunchAgent (GLB-4.05)": install, the permissions, what to check after a deployment and after a Homebrew upgrade, how to stop it). It runs `glovebox contacts sync --config ... --scheduled` at every login (so after a reboot with automatic login, with nobody at the screen) and every 15 minutes, in the GUI session, and nothing else: it is not the gate's agent, and the gate gets no Contacts permission. Its log, `~/Library/Logs/glovebox/contacts-sync.log`, is counts and fixed words: each run starts with one line `contacts sync: scheduled run at MINUTE`, then what you saw above. Only a `--scheduled` run counts for `stopped`: a run you start by hand never makes the sync look stopped afterwards.

**What reaches you, and what you do about it.** OpenClaw reads the state (`get_contacts_sync`) and tells you in counts, never a name. Each notice has one answer, on the terminal of the Mac mini:

| Notice | What it means | What you do |
|---|---|---|
| **held**: N removals, N renames wait | more than 5 removal lines in 24 hours, or more than 10 renames in a run, were found and not applied | `glovebox label import --config ...` shows them with their names; answer `y` to apply, `n` to keep the hold (it stays until you answer or the cards change). To keep a label whose card is gone, `label add` it again |
| **incomplete read** | the last read was not the whole book (a card that could not be read, fewer containers or more than a tenth fewer cards than the baseline), so no removal was applied | often a Contacts account that was still syncing: wait for the next run. If the book really shrank, `glovebox label import --config ... --fewer-cards` shows the removals and asks |
| **permission lost** | macOS no longer lets the job read Contacts | System Settings, Privacy & Security, Contacts: the program the agent runs, switched on again. After a Homebrew upgrade the program has a new path: see the runbook |
| **blocked** | the pin, the container, the framework, the gate's write or the 5-minute limit failed | `glovebox contacts status`, then the log; fix the cause (a container that is not there, the iCloud account signed out) and the next run goes on |
| **stopped** | no scheduled run for over 45 minutes: the Mac is off or logged out, the agent is not loaded, or a run hangs | `launchctl print gui/$(id -u)/glovebox.prod.contacts-sync`, then the runbook. If you took it out on purpose: `glovebox contacts status --unscheduled` |

A hold is never released by a notice, and the notice releases nothing: the terminal commands above are the only way to answer one, and they ask, with names, on a terminal only.

### Duplicates: `glovebox contacts duplicates` (GLB-3.08)

```sh
glovebox contacts duplicates --config ~/Documents/glovebox-sidecar/sidecar.json [--cleanup]
```

Finds the cards that are probably one person and puts each set into a temporary group in Contacts, so that you can select the cards of a group there and choose Card, Merge Selected Cards. **The command never merges, never changes a card and never deletes one.** After a merge, `label import` gives the merged card's identities its name.

- **Sets.** Two cards belong together when they share a phone number (international or national form, read in the config's `default_region`), a mail address (case-insensitive), or when the gate ties one messenger-only identity to identities on both of them (`same messenger identity`; a tie counts only while its identity still has a label, and ties are written only by a confirmed reconciliation, so they come with the ticket that lets `label suggest` write them and there are none before that: until then this reason never applies). A set is everything connected that way, so three cards of which the first two share a number and the last two an address are one set. A card is in one set only, and nothing is joined by a name.
- **Shared identities are not duplicates.** A family's landline and a company's switchboard connect cards of different people, and the command cannot tell. A set of **more than 5 cards** is listed as a shared identity and gets no group; for the others you decide, with `p`, set by set. A set with fewer than two cards in the pinned container (the others are in another account) is listed and not grouped: a group holds the cards of the pinned container only.
- **The plan.** On a terminal: each set under its number with its cards' names and, for each connection, its reason (`same number`, `same address`, `same messenger identity`), never a number, an address or an ID; before it the count of sets, of cards in them and of earlier groups. Anywhere else (input or output not a terminal) it is those three counts and nothing else, and nothing is asked, written or removed. There is no `--yes`.
- **The groups.** `remove 2 earlier groups and create 4 in the default CardDAV container? [y/N/p]`: a `y` removes every group named `Glovebox: duplicates N` in the pinned container and then makes one for each set it found now, named by the set's number in the plan (a set that was skipped leaves a gap), unless a group that stays holds that name: see "A group that will not go" below. `p` asks for the removal of the earlier groups first and then for each set; if you keep the earlier groups, a set whose group name is one of them is not made again. Anything but `y` writes nothing, and the exit status is 1 when you were asked and confirmed nothing.
- **The names are reserved.** A group named `Glovebox: duplicates` and a number is the command's, whoever made it, and is removed by the next confirmed run. Never name a group of your own like that. No other group is ever touched: not `Glovebox` (the group of ticket 7), not a group you made, and not a group of another container.
- **Reruns.** The state after a confirmed run depends on the cards and your answers alone. A set you merged is gone and its group with it; a set not yet merged gets its group again. Removing a group removes no card, which the operator's test-container run checks by counting cards before and after.
- **A group that will not go.** After you merge cards of a group in Contacts, the framework can refuse to delete that group (a Core Data error, `134092`, seen on the mini in the first test-container run). When a deletion fails, the command takes the cards out of that group (no card is changed) and asks for the deletion again. That is its answer to the refusal; it is proved over a fake of the framework, and the operator's repeat of runs A6 and A7 (`docs/environments.md`) is what shows that the real one accepts it. It does not stop at the first group that fails: it removes the others, makes the groups it can, and says in counts what is left (`1 group could not be removed (kept as it is), framework error codes 134092`; `1 group not made` is said only for a group whose save failed). A group that stays is never changed and keeps its name, so no second group of that name is made: **a set whose number that name carries is made under the next free number** instead, and the run says so (`set 1 made as Glovebox: duplicates 3`). A set whose own number is free keeps it, so with group 1 kept and sets 1 and 2 to make, set 2 is group 2 and set 1 is group 3; no number that a kept group or another group of the run holds is used. If it was emptied and the deletion still failed it stays empty; delete it in Contacts by hand (it holds no card of its own) and run again. A rerun is **not** promised to remove it: it asks again, and if it fails the same way the numbers say so, and the other groups are made again under the same numbers, so that nothing piles up. `--cleanup` answered `y` removes every group Contacts allows and says in the same counts what stays. Why Contacts refuses, and whether a note on a merged card has to do with it, is open and under test (`docs/prd/contacts-source-of-truth.md`, "A group that Contacts will not delete"): do not read the error number as a cause. An interrupt (Ctrl-C) during the writes leaves what was done and releases the lock; `--cleanup` removes the groups that are there.
- **One run at a time.** The final check of the plan and the writes are made under a lock on the pinned container (a file beside the gate's database, or in the temporary directory, `TMPDIR`, for a config that names no database, named by a hash of the pin, released when the command ends however it ends; the Contacts sync below holds the same one). A second `contacts duplicates` that confirms while another command, the sync included, is writing is refused with `another command is changing this container or its labels` and writes nothing; one that confirms after the other has finished finds its plan stale and writes nothing either. `--cleanup` takes the same lock.
- **`--cleanup`** asks `remove 4 groups? [y/N]`, removes the groups of that name and makes none, and reads no card and no gate database.
- **Read and written.** The cards of every container are read (a test container's alone), only the fields `label import` reads and each card's identifier; the gate's database is opened read-only, for the labels and ties, and is never written, made or migrated (a config that names none is refused, so that the service's database is never reached by accident); and what is written to Contacts is exactly a group and its members in the pinned container, and the removal of such a group, each save made for the pinned container (there is no default). After your last answer the book is read again and the plan computed again: if it differs, nothing is written (`the address book changed while the plan was open: run again`). Cards that are linked in Contacts count as separate cards of their containers, so a person whose cards you linked may show as a set; merging them or leaving them is yours.

**Operator-run:** the first writes to Contacts, in a test container and then in iCloud, are the operator's steps (`docs/environments.md`, "Grouping duplicates (GLB-3.08)"). The first step of that run, and of any other that can write to the gate or to Contacts, is a mode-`0600` backup of the gate's database.

### The handover: `glovebox contacts handover` (GLB-4.03)

```sh
glovebox contacts handover --config ~/Documents/glovebox-sidecar/sidecar.json
```

Hands your own **adopted** cards over to Glovebox, on the terminal and by your answer, so that the sync of a later release may add numbers and addresses to them (`docs/prd/contacts-sync.md`, "The handover"). **It never runs by itself**: the sync never marks a card, and "one-time" is read as "never by itself", so it can be run again, and it always asks. It has no `--yes`, and off a terminal (input or output not a terminal) it prints its counts and writes nothing. **It changes nothing of a card but one date**: the mark `added by Glovebox`, dated the day of the run, is added to the card's dates. The name, numbers, addresses, notes, photo, postal addresses, birthday and every other date of the card stay as they are, and no card is deleted, merged or linked.

- **What the mark now means.** Until now it said "Glovebox made this card". From the handover on it says "Glovebox may add numbers and addresses to this card". It is still no authority for a label. **Taking a card back is deleting that date in Contacts**: the sync then adds nothing to it, and the next handover offers the card again, which is what `p` is for.
- **Which cards.** The adopted cards of the pinned container that carry no mark (an adopted card is one with an identity that only it holds and that the gate has a label for, or one a messenger-only ID is tied to alone: the rule of `label import`, never a name). An adopted card of another container is counted and never marked, because every write is made in the one pinned container; a card that carries the mark is not marked twice, and a card that is not adopted is never marked.
- **The plan.** On a terminal, the counts and then the names:

  ```
  contacts: the default CardDAV container, 1608 cards read, region DE
  adopted cards: 145 (33 carry the mark, 112 do not)
  duplicates groups for marked cards that share a number or address with another card (11 sets, 0 have a group)
   to mark as writable by Glovebox (112)
   in another container, not marked (0)
  kept as they are: 6 numbers or addresses in the gate only
  same label on a marked card and another adopted card, not joined (2)
  ```

  The numbers and addresses in the gate only are left as they are: no card is made and no label changes. **The same label on a marked card and another adopted card** is a count for your eye, with the label on the terminal: two cards for one person, one with the number and one with the address, share nothing a store tied together, so nothing is joined by it, and merging them is yours. Off a terminal the plan is those seven lines, with no name, number, address or identifier.
- **The groups, asked first.** `create 11 groups in the default CardDAV container? [y/N/p]` makes `Glovebox: duplicates N` for the sets of `contacts duplicates` (a shared number, a shared address, a tie to both) in which a card carries the mark when the run begins, under free numbers. It **never removes a group**, and never makes one for a set that has one: a group of a reserved name that already holds at least two of its cards. The set limits of `contacts duplicates` hold (more than 5 cards is a shared identity, fewer than two cards in the pinned container is not grouped), and the sets that are left out for them are counted. `p` asks each set. After you merge a pair, the merged card carries the mark and is writable. A group is made in two steps: the framework makes the empty group, and Contacts adds each card (below). **Before any card is marked the group is read back** in the pinned container: it counts as made only if it is there exactly once, under its number, with every card it was to hold. A group that is not (a save that returned and kept nothing, a card that did not join, a read that failed) is counted `not made`, **no card is marked**, and the group that was made stays as it is (empty or partial, never removed and never made again under its name: the run again makes the set's group under the next free number, and `contacts duplicates --cleanup` removes the leftover).
- **The marks.** `mark 112 cards in the default CardDAV container as writable by Glovebox? [y/N/p]`. Each card is one save of its own, the book is read before and after it, a card is marked only while it is still adopted and unmarked on the read just before its save (a card that stopped being adopted since the plan was shown, because another card took its identity or it lost it, is not marked and stops the run), and **what is there decides, never what a save answered**: a card is counted as marked when it carries the mark and is, in every field the command reads, the card it was. A mark is added through the Contacts application (below), so a card with a note, a photo and a postal address is marked like any other and keeps all three; nothing the command does asks for the note. The first failure stops the run and says how many are marked (`marked 3 of 5 cards`); the cards that are marked stay, and a run again offers the ones that are left. `p` asks card by card (`y` marks it, anything else skips it, `q` or the end of the input stops asking), which is how the first five cards are marked, looked at in Contacts and on the phone, and followed by the rest.
- **Reruns.** Nothing is remembered but what the cards and the groups say. A second run after a whole first one offers nothing (`nothing to change`), and one after an interrupted first one offers what is left: the cards that carry no mark, and the sets that have no group. Anything but `y` or `p` writes nothing, and the exit status is 1 when you were asked and confirmed nothing.
- **One run at a time, and a plan that moved.** After your last answer the book is read again and the plan computed again, under the lock of the pinned container that `contacts duplicates` and the sync take too: if the plan differs, or another command holds the lock, nothing is written. The groups are made and read back first; if one is not made, the counts are printed and no card is marked.
- **Read and written.** The cards of every container are read (a test container's alone), with the fields `label import` reads and each card's identifier; the gate's database is opened read-only, for the labels and ties, and never written (a config that names none is refused). What is written to Contacts is the empty groups above (the framework's save) and, **through the Contacts application**, the one date `added by Glovebox` and each card's membership of a reserved group. The framework cannot do those two: it refuses every save of a card that carries a note, a group membership included (Core Data error 134092: since macOS 13 the note needs an entitlement that a Python process cannot have, even when only the dates change). So the command runs one fixed script of the repository, `contacts_app.applescript`, with `osascript`: the card and the group are **identifiers in the arguments, never in the text of the script and never a name**, the framework proves first that the card is in the pinned container and the group is a reserved one of it, the script reads no field of a card (no note, no name) and prints `ok`, and the framework reads the result back (what is there decides). It waits up to 10 minutes for Contacts to load a large book. A config whose `marker` is `note` is refused: the handover adds a date field, which that config would never read back.
- **A precondition: Terminal may control Contacts.** The first call shows one macOS dialog (System Settings, Privacy & Security, Automation, Terminal, Contacts); until it is allowed every mark and every membership fails and the run stops with the counts and a line that says so. It is a permission of Terminal, not of the gate, and a LaunchAgent would need its own (GLB-4.04 probes that first).

**Operator-run:** the first writes to Contacts of this command are the operator's steps, in a test container and then in iCloud (`docs/environments.md`, "Handing the adopted cards over: the operator's run (GLB-4.03)"), and begin with a mode-`0600` backup of the gate's database and, for iCloud, a Contacts archive. Reports are counts and yes or no, never a name, a number or an identifier.

### The Contacts sync writes to Contacts (GLB-4.04)

Until GLB-4.04 the sync only moved what you changed in Contacts to the gate. With one switch in the config it also writes to Contacts, so that a person you wrote with becomes a card you can name. **It is off by default**: add this to the sidecar's config (mode `0600`) and nothing is written to Contacts until you do.

```json
"sync": {"write_contacts": true}
```

With `write_contacts` false or missing, `glovebox contacts sync` behaves as in GLB-4.02. An unknown key in `sync` is refused. It is your choice per config, so the test container's scratch config can have it on while the production one has not. It is switched on for the first iCloud write only after the operator's run (`docs/environments.md`, "The gate to Contacts: the operator's run (GLB-4.04)"), which starts with a backup of the gate's database. The LaunchAgent of GLB-4.05 runs whatever the config says, so the switch is the config's and not the agent's.

**What it writes, only after a read of the whole book, only in the pinned container, and only from `imessage` and `whatsapp`** (no mail, no Signal Desktop):

- **A number added to a marked card.** Where a store's own record ties a number to a person whose card carries the mark `added by Glovebox`, and that number is on no card, the sync appends it to that card. The ties are a closed list of facts a store recorded: a tie the gate holds, a WhatsApp LID joined to a number by the LID map, the sender IDs of one WhatsApp one-to-one chat, and a number that an ID spells (`15550101@s.whatsapp.net` is `+15550101`). Never a name. One save for one card, only appended (nothing of the card is changed or removed), the book read before and after, and what is there decides. At most 10 existing cards change in a run, the rest wait for the next. A number that already has a different label is not written (Glovebox does not decide which name is right) and is counted as a conflict; a card that is not marked, or is in another container, is counted as `not writable`. A number that a store ties to a person on **another** card changes no label: the second tie is recorded and both cards go into a group `Glovebox: duplicates N` for you to merge or leave. The group stays until you remove it with `contacts duplicates --cleanup`, and the sync makes it again if you delete it while the conflict stands.
- **A candidate card.** A number or address that is on no card and has no label, with which you had a **two-way exchange** in the last 90 days (you wrote on at least one day and at least one message came back), and that the sync has not offered before. Best score first, at most 3 new candidate cards in a run and at most 20 waiting at once. The card is in the group `Glovebox: to confirm` and holds **no name**, so that Contacts shows it by its number or address; the number in E.164 or the canonical address; the mark, dated by the day of the run in UTC; the hint if there is one; and nothing else.
- **The hint.** For a WhatsApp number the sync may read the name the sender chose for themselves (WhatsApp's `push_name`, else `business_name`). If it is 1 to 40 letters, digits, spaces and `-_.'` in Unicode normal form C, it is written to one related name of the card, labeled exactly `name chosen by sender (Glovebox hint)`; a name that fails the rule is not written at all and the card has no hint. It is there to tell you who the number is. It is **never the name**, and nothing reads it as one: a card that is named only in its hint is not confirmed. It is text the sender chose, on your card and on your phone, so read it as such. It is in no output, log, file or database of Glovebox. In a run that makes no candidate card no name column is read at all.
- **The label, after you name it,** and the removal of the hint (below).

**Name it and move it, on the Mac or the phone.** A candidate card waits in `Glovebox: to confirm`, which is empty most of the time and that is normal.

1. Open the card and type the name: the given name, and the family name if you like. It must be a valid label (1 to 40 letters, digits, spaces and `-_.'`).
2. Put the card into the group `Glovebox`.
3. Within one run (the LaunchAgent of GLB-4.05 starts one every 15 minutes) the sync labels the card's numbers and addresses with that name, origin `contacts`, takes the card out of `Glovebox: to confirm` and removes the hint (the related names with exactly that label; every other related name of the card stays). The card is an ordinary card from then on.

| What you did | What the sync does |
|---|---|
| Typed a name, did not move the card | waits, counted as `waiting` |
| Moved the card, typed no name or a name that is no valid label | waits, counted as `named with no valid label`; the name is never trimmed or rewritten |
| Typed a name and moved the card | labels it |
| Merged it into the card of somebody you already have (an adopted card) | the number is labeled as a new identity of that card and the hint is removed |
| Merged it into a card that is not adopted | waits until you move that card into `Glovebox`, then labels every number and address it holds |
| Labeled that number on the terminal meanwhile (`label add`, `label suggest`) | closed: the label is the terminal's and the hint is removed |
| Did nothing | the card waits as long as you like; it counts toward the 20 |

The record, not the mark, is what decides. The sync labels a card only when the gate's own record says the sync offered it and it is still waiting. A marked card in `Glovebox` that the record does not know, however it got there, is never labeled; the mark's words on somebody else's card buy nothing. You adopt such a card on the terminal, as before.

**Declining.** Delete the candidate card, or take its number off it. After two complete reads in a row at least 10 minutes apart both miss it, the record says `declined` and the sync **never offers that number or address again**, and removes the hint where one is left. An incomplete read declines nothing. A declined person can still be named on the terminal with `label suggest` or `label add`.

**What is never written twice.** The sync keeps, in the gate's database, a keyed digest, a kind (`candidate` or `addition`) and a state for every number or address it wrote to Contacts (the table `contacts_written`; no name, no card, nothing served to an agent). A number it added to a card and you took off again, and a candidate you deleted, are not written again. The intent is recorded before the save, so a run that dies between the two leaves a record the next run settles: never a second card and never a card the record does not know. The record is also what shows that a nameless card is Glovebox's own after a restart, from what is on the card and in the record alone; a card or a group that only looks like it is not touched by the cleanup of the test container.

**Where the counts are.** The run prints counts and fixed words, no name, number, address or identifier. The two lines this adds to the run's output, with invented counts:

```
candidates: 1 confirmed, 0 declined, 3 waiting, 0 named with no valid label
to Contacts: 1 numbers added, 1 candidate cards, 0 duplicates groups
```

**The group iCloud renames, and the read-back of a candidate card (GLB-4.06).** After an edit on the phone iCloud showed the group `Glovebox: to confirm` as `"Glovebox: to confirm"`, in literal double quotes, and the run after it made a second group. The sync now takes a group for its own when its name is exactly `Glovebox: to confirm` or that one quoted form **and**, for the quoted one, every card in it is a card the sync made (a marked card of which every number and address has a candidate record in the gate, in any state, so that a card you have named is still one until it leaves; a card you gave a number of your own is not; an empty quoted group is taken, as an empty group of the exact name always was). A quoted group that holds any other card is yours and is left alone (a group of the exact name is made beside it). Several groups of the sync's are read as one for who is in them, a card that is confirmed leaves each of them, and a new card goes to the one group of the exact name, else to the quoted group with the lowest identifier (iCloud quotes a group again after every edit on the phone, so the exact one may not stay); two groups of the exact name stop the writes (`the group could not be found or made`) as before, and a group is made only where there is none at all. A new candidate card is checked by reading the book again: found by its number or address on exactly one card, in the pinned container, with the mark and no name. A part that fails stops the run's writes with a fixed word of its own (`the new candidate card was not found by its number or address`, `... is on more than one card`, `... is not as it was made`) and the record stays `intended`, which the next run settles as soon as a marked card of the pinned container holds the number or address (GLB-4.05, below). The hint is **not** part of that proof: a hint that the book does not show afterwards is counted (`candidate cards whose hint was not read back: N`) and does not stop a card that is the sync's own.

**A record that stayed `intended`, and the quoted group beside the exact one (GLB-4.05).** On the first iCloud book one candidate's record stayed `intended` on four runs although its card was there. The settling wanted the card to be exactly as the sync had made it (marked, no name, alone on its number), and a card the container changed after the save, or that you touched on the phone, never is again. **That is the cause the code allows, found from the code and not yet seen on your book:** the run that first read the card back had stopped on a difference of that kind, and no later run could settle what the card would not become. Repeating step 2 of "The gate to Contacts", C, on this release shows whether it was so. (The tests of GLB-4.06 put such a card back by hand before the next run, which a real book does not, so they could not show it; `tests/test_outward_settle.py` leaves it as it is.) **What settles it now:** a marked card of the pinned container holds the number or address, outside `Glovebox`: the record is `waiting`, whatever the card looks like since, named or not, in a group or in none, one card or two for one number (a save the container did not show in time can leave a second one; delete the extra in Contacts). The checks of the save were made when it was made. From `waiting` the rest is as always: named and moved into `Glovebox` is `confirmed`, deleted and gone for two reads 10 minutes apart is `declined`. **What still stays `intended`:** a record whose number is held only by a card that is not marked, or is in another container: nothing says the sync made it, so the run says `candidates left unsettled: N on a card that is not marked or not in the pinned container` and changes nothing. That record is never offered again, never counts toward the 20 that wait and is never `declined`; its card keeps its hint, since the sync tidies only a card it can prove is its own. Delete the card in Contacts, or mark it by hand, to end it. **The quoted group** `"Glovebox: to confirm"` that holds run-1 candidates beside the exact group **stays, by design, and needs no step of yours**: the sync adopts it while every card in it is one it made, reads its members as candidates like those of the exact group, takes a card out of it once the card is confirmed, and sends new cards to the group of the exact name. It never removes a group, so an empty quoted group stays; if you want one group, move its cards into the exact one in Contacts and delete the empty group by hand, which is cosmetic.

A line `left alone: N numbers with another label, N cards not writable` follows when either count is not zero, a line `added to no card: N numbers that two cards ask for` when stores tie one new number, through identities of two different marked cards, to both (GLB-4.06: the number is added to neither card and nothing is recorded for it, the conflict is counted once however many identities ask, the cards get a duplicates group as for any other conflict, and the run's other additions go on; it is counted again on every run while the conflict stands, and the number is added when it no longer does, the operator having merged the two cards or a store having changed its record), and `a write to Contacts was stopped: ...` (a fixed phrase) when a write failed and the run stopped.

`glovebox contacts status` shows the last run's counts, and `get_contacts_sync` serves the number of waiting candidates to an agent whose token names it (counts only). An empty `Glovebox: to confirm` and `0 waiting` mean that nothing is offered at the moment, not that something broke; a run that could not read the whole book, or lost the permission, says so in its state and writes no candidate.

**Cards with a note, and the Automation permission.** The framework cannot save a card that carries a note (Core Data error 134092), and a card of yours may have one. So appending a number to a card, taking a card out of `Glovebox: to confirm` and removing the hint go through the Contacts application, with the one fixed script of the repository run by `osascript` (the handover's route), the card and the group as identifiers in the arguments. The candidate card itself has no note and is made by the framework. It needs Terminal allowed to control Contacts (System Settings, Privacy & Security, Automation: one dialog, the same as for the handover). The scheduled sync of GLB-4.05 is not Terminal: its process needs its own permission, which the `/bin/sh` probe of GLB-4.04 did not prove for the real interpreter, so you check it on the installed agent (`docs/environments.md`, "The Contacts sync: the LaunchAgent (GLB-4.05)", "The grant"). If it cannot get it, a card with a note is left as it is and counted (`left as they are: N cards the application would not change`), and never written some other way; the run goes on with the other cards.

**Numbers only, no mail address.** The iMessage link, a thread that joins a number and an address, is **not built**, because nothing shows that the Messages database records it as a fact of its own (`docs/imessage.md`, "The iMessage link of the Contacts sync (GLB-4.04)"). Every hard link that is built ends in a number, so the sync adds numbers to cards and never a mail address. A mail address becomes a card only by your own act on the terminal, as before.

**What is still yours.** Candidate cards are offered only for people you wrote with and who answered; mail senders and Signal contacts stay with `label suggest`. Nothing is joined by a name. A card is never labeled because it is in the book. The notes of ADR 0001's addendum GLB-4.00 apply: the sync cannot tell your edit from another author's, and a hint is a stranger's text.

**Operator-run:** the first runs, in a test container with synthetic stores and then in iCloud with `write_contacts` on, are your steps (`docs/environments.md`, "The gate to Contacts: the operator's run (GLB-4.04)"). They begin with a mode-`0600` backup of the gate's database and, for iCloud, a Contacts archive. This release migrates the database (one table, `contacts_written`): the backup of "Deploying a release that migrates the database" comes first. Reports are counts and yes or no, never a name, a number or an identifier.

### Suggesting from Contacts: `label suggest` (GLB-3.06)

```sh
glovebox label suggest --config ~/Documents/glovebox-sidecar/sidecar.json
```

takes the people from the live book (the config needs the `contacts` section above, and `--default-region` overrides its region); everything else is `label suggest` as the next section describes it, the ranking, the sections and the questions included. What to know:

- **`--yes` is refused** with a fixed line before anything is read, as for `label import`: every change is confirmed on a terminal or by an answer on the input. So is a file argument.
- **The reconciliation's counts come first**, as `label import` prints them on a pipe: the first two lines, one count for each section and the last two lines, no name and no number. Where they are not all zero, the command says to run `label import` to apply them: `label suggest` itself only adds labels, never changes or removes one that exists.
- **Ties are written with a confirmed person.** A *tie* is what a store recorded about a chat: a messenger-only ID (a LID, a Signal service ID) and the number it was found beside. The plan shows them (`ties: ID to +NUMBER`) on the row or the line they belong to, and they are written in the same transaction as the labels, with that line's confirmation, so that a later rename of the card, applied by `label import`, reaches the ID. A tie is a fact a store gave and never a guess: an ID that no store ties to a number, or that two stores tie to different numbers, has none, and a number that two cards hold is on neither (no tie is written for it).
- **A person who is only an ID stays in the gate.** A LID no map joins has no number a card could hold: it is labeled in the gate alone, as before, and the plan counts it under "in the gate only".
- **A person on no card is labeled in the gate, and can be given a card.** The label is written under the number and the IDs found beside it, with the ties of those IDs to the number. After the last label question a person who has a number or an address a card can hold is offered a card, in one question (below); a person who is only an ID has none, and the question is not asked for them. Declined, the person is labeled in the gate alone, as before.
- **A tie that a store newly gives is listed and asked.** An ID that already has a label, for example one you typed with `label add` before the cutover, has no tie until `label suggest` reads a store that ties it to a number of a card. For a person within `--top` the tie is on the plan's row and is written with the bulk answer; for anyone else it is a line of its own under "labeled IDs that a store now ties to a card", `t1 Name, 1 ID: record the tie(s)? [y/N]`, asked on a terminal only. Anything but `y` leaves it, and it is listed again next time. `q` at a label question, or the end of the input at the bulk question or a label question, stops every question after it, these included: what was confirmed before it is still written, and nothing after it is. The ID keeps the label it has: the next `label import` plan shows whether the card's name differs, as a rename you confirm.
- **An ID tied to two cards** (a contact who changed their number: the map now names another card's) gets the second tie when you confirm it, and from then on `label import` counts it under "tied to two cards" and renames it for neither.
- **The labels written here have the origin `gate`.** The next `label import` shows them as `follows its card`, and confirming that makes their origin `contacts`. No reconciliation is recorded: `label list --origins` shows the same `last reconciled` line before and after.
- **The safeguards are unchanged**: a name a messenger holds is shown on a terminal only, offered by its key on that one line (`!` and a letter for a name the contact chose) and never in the bulk answer; a mail sender on no card is labeled by a typed label alone; a provider's display name is discarded when the address is read.

### New cards in Contacts (GLB-3.07)

A person you confirmed who is on no card, and has a number or an address, can be given a card. It is the first thing Glovebox writes outside its own database, so it is confined: the config's pinned container only (a save with no container is refused, and the framework's default container is never used), and exactly four kinds of thing in the whole sidecar, of which this part uses three: a group it names itself (`Glovebox`), a card, and the card's place in that group. It never changes, merges, links or deletes a card.

Two ways reach it, and both ask first, on a terminal only (never in a bulk answer, never with `--yes`, and never on a pipe, where nothing is asked or written):

- **`label import`**: the `new card` lines of the plan (a label the gate wrote, for a number or address on no card). `add 1 card to "Glovebox" in the test container (local)? [y/N/p]`; `p` asks each line. The card is made for that one number or address: two lines are two cards, since nothing is joined by a name.
- **`label suggest`**: after the last label question, one more: `add 2 cards for the people confirmed on no card to "Glovebox" in ...? [y/N/p]`. It is asked only for people confirmed at a line of "not on a card" who have a number or an address; `q`, or the end of the input, before it stops it. A person who is only an ID gets no card (a name alone could only ever be joined by the name).

**What a card holds**: the confirmed label split at its first space into the given and the family name (a label with no space is the given name), so that read again it is the same label character for character; the E.164 numbers and canonical addresses of that person (the ones a source recorded, and the number the sources tie the person's IDs to); and the mark, `added by Glovebox` and the date of the run, in the form the config's `marker` names. **Nothing else**: no LID, Signal service ID or device ID, no message, no nickname or company, no name that was not the one you confirmed. A contact-chosen name you took with its `!` key goes onto the card as your choice, and from there to iCloud and the phone.

**Contacts first, then the gate.** The two stores share no transaction, and nothing shows that Contacts saves a request all or nothing, so Glovebox does not assume it:

1. The book is read afresh. A person any of whose numbers or addresses is on a card now gets **no card** (no card twice); a card an interrupted run made is found here. A card that could not be read stops the run: whoever is on it would be invisible. `label suggest` also reads the book and the labels again after your last answer, as `label import` does, and a plan that differs writes nothing, to Contacts or to the gate.
2. The group `Glovebox` of the pinned container is found, or made by a save of its own and listed again. Two groups of that name, or none after the save, stop the run before any card.
3. Each card is a save of its own (the card and its place in the group), and the first failure stops the run. The pinned container, and for a test container its guard, are checked on a fresh listing before each save.
4. The book is read once more, and each card is looked for by its numbers and addresses, its mark and its label. **What is there decides, never what a save answered.**
5. Only when every card is there is the gate written, in the same one transaction as before: the labels the gate wrote for that number or address (and the IDs tied to it alone) take the origin `contacts`, which a `label import` confirms; a `label suggest` also labels the number or address the card holds that its label was not confirmed under, with the origin `gate`. The reconciliation's card count includes the cards just made.

If a card could not be made, **nothing is written to the gate at all**, the output says how many of the cards are there (a count, no name) and to run again, and the next run converges:

| What happened | State | The next run |
|---|---|---|
| Nothing was saved (refused, or it could not be made) | no card, the gate unchanged | the same plan, or the same people proposed again |
| Some cards were saved, a later one failed | those cards exist and carry the mark, the gate unchanged | a `label import` shows each as `follows its card` (it has the label) or `added by Glovebox, no label` (it has none: `label suggest` did not write it), asked line by line, and `label suggest` proposes it as a person on a card; people with no card come back as `new card` lines or as people on no card. **No second card is made for a person who has one** |
| A card was saved and its place in the group was not | the card is in the container, outside the group | counted in the output of the run that made it, also where that run failed (`not confirmed in the group`). It is not put in again: you may have taken it out, and a later run cannot tell the two apart |
| Cards saved, the gate's write lost or refused (a `label add` landed meanwhile, a database that cannot be written) | cards exist, the gate unchanged | the same as above; the command says that the cards stay in Contacts |
| Ctrl-C during the saves | anything above | the same; the command says nothing was written to the gate |

A card Glovebox made is an ordinary card in Contacts from then on: you edit its name there, and the next `label import` renames the labels. Deleting a card, or its mark, is yours to do in Contacts; a marked card with no label is listed at every run, one line to skip, until you do.

## Suggesting whom to label from your messages

An address book of 1,500 cards labels far too many people. `glovebox label suggest` proposes the few you actually write to, from the metadata of your own message sources, and writes labels only after you read the plan and confirm it. It is an offline command you start by hand: it is not part of the gate, reads nothing through it and runs on no schedule.

```sh
glovebox label suggest --config ~/Documents/glovebox-sidecar/sidecar.json --default-region DE
```

Options: `--top N` (default 100, at most 250), `--default-region CC` (read a number with no country code as dialed in that region: `DE`, `AT`, `CH`, `NL`, `BE`, `FR`, `GB`), `--more N` (how many lines each of the two sections that follow the list, "on a card, not proposed" and "not on a card", the plan lists and asks about: default 50, at most 250, `0` leaves both out), `--find TEXT` (list only the lines of those sections that `TEXT` names, see "People on a card who were not proposed", "Identities that are on no card" and "Mail senders on no card"), `--include-bulk` (also list the mail senders that look like newsletters or no-reply addresses, which are hidden and counted by default; it works with `--find` and `--more`, see "Mail senders on no card"). There is no `--yes`: it is refused with a fixed line, and the list within `--top` is written only after you answer the question that follows the plan.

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

`gate_db` is the gate's database: it is opened read-only to read the labels that exist, and, after a write, to count the stored items each label matches (see "After the write"), and it is written only through the write path of `label import`, after you confirm. `window_years` defaults to 3. The sources come only from this file; the gate's accounts are never used as a source (the one thing read from them is which login files they use, for the Office 365 check below). The terminal needs Full Disk Access to read `chat.db`. Every source may carry a `name`, which the plan shows beside its kind.

**What is read.** For each message, who it went to or came from, which way and when. Never its text, a caption, a file or the name of a chat or a message. The name a contact holds is read from the columns "Names the messengers hold" lists, for the chats of the window, on a terminal only (see "Names on the plan"). iMessage: chats with exactly one handle only. WhatsApp: one-to-one chats, which are the `@s.whatsapp.net` chats and the `@lid` chats (an ID that hides the number), and for each of them the sender IDs of the messages received in it (the other IDs the store records for that chat). Signal Desktop: one-to-one chats only (see below). Mail: see below. A group chat never counts, and the events stay in memory for the run. The one other thing opened is WhatsApp's `session.db`, for the LID map only (see "WhatsApp LIDs"). Of the gate's database the run reads the labels, the names of the accounts' login files and, after a write, the counts of "After the write: what each label matches", and no item.

**Mail sources** read headers, never bodies. A message in a Sent folder is a `sent` event for each of its recipients (To and Cc), but only if it went to 5 people or fewer; a message in the inbox is a `received` event for its sender, which is what the two-way rule asks for. The time of an event is when the server received or sent it (IMAP `INTERNALDATE`, Graph `sentDateTime` and `receivedDateTime`), not the `Date` the sender wrote. Every address is kept in memory for the run, on a card or not: whose it is is decided afterwards, by the canonical key (`Ella@Example.test` and `ella@example.test` are one address, as for a card's `EMAIL`), and an address on no card becomes a "mail sender on no card" (see "Mail senders on no card"). Of a message the sidecar asks for the address fields (`To`, `Cc`, `From`) and the server's date, nothing else: no subject, body, flag or other header. The address fields come whole, and the provider's answer can carry a display name in them (the name part of an IMAP address header, the `name` of a Graph `emailAddress`); as far as the code and the test stand-ins show, neither protocol can return the address without it (not checked against a live mailbox). The sidecar receives the name and discards it when it parses the field: only the address and the server's date are used, and no such name is kept in an event or a candidate, shown, searched by `--find`, offered, logged or written. That is non-use, not non-receipt. A header value that is not a mailbox address gives no event.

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
- **Query.** After a check that `messages(conversationId, type, sent_at)` and `conversations(id, type, e164, serviceId)` exist, it selects the chat, its `e164` and `serviceId`, the message `type` and `sent_at` for private conversations, and nothing else: `body`, `json` and every other column are never named. `incoming` counts as received, `outgoing` as sent; every other message type is ignored. A second question over the same copy asks for the names of the private conversations with a message in the window: the columns `name`, `profileName`, `profileFamilyName` and `profileFullName` that the schema has, and for each its flag in place of the name where there is no terminal (see "Names on the plan").
- **Schema check.** If a column is missing, the source fails closed, like any source that cannot be read: the plan says `FAILED, Signal Desktop schema not recognized, skipped` and the run goes on without it. So does a Keychain you deny, a key that does not open, a missing `sqlcipher` or a database it cannot read: each fails only this source, with its own fixed message. The name columns are optional: a Signal Desktop that lacks all of them, or whose question for them fails, still gives its events, and the source line ends `names not available`.
- **Matching.** `e164` matches a card's number (the events are on the channel `signal`), and where the row also has a `serviceId` that is the second key Signal records for that one conversation: a label for the person goes under both, since which of the two the Signal bridge reports for a sender is the sender's privacy setting. A conversation whose number Signal hides (it holds only a `serviceId`) gives its events under that `serviceId`, in lower case, and is listed under "Identities that are on no card" with `(number hidden)`: it has no number to match a card by. A `serviceId` that starts with `PNI:` stands for a number and never for a sender: a conversation that has only one is skipped and counted, and one beside a number is not a second key. That Signal Desktop's `serviceId` and the Signal bridge's `sourceUuid` are the same string, and that `PNI:` rows are what they are said to be, is from knowledge of the two programs and has not been checked on a real store (the operator's yes-or-no check is in "Names the messengers hold, and how their IDs are spelled" below): if a label under a `serviceId` matches nothing, that is where to look.

The source line of the plan gives the events, the dates, the period scanned, and `N conversations with a number, M with the number hidden`, and `K skipped (PNI or no usable ID)` where there are any. Take those counts, and the change in proposed contacts compared with a run without the entry, and keep no message data anywhere. Then take the entry out of the config again.

### WhatsApp LIDs

WhatsApp may record a chat under a LID (`98765432101234@lid`) instead of the number. A LID chat is a full identity for a label, since the gate labels a sender by the ID the bridge recorded, but a card knows only the number. whatsmeow, which wacli is built on, keeps the map from a LID to its number in `session.db`, beside `wacli.db`, and `label suggest` reads that map so that the LID chat is joined to its number before anything is matched, deduplicated or ranked: a LID that is joined to a number on a card counts for that person, and is labeled with them; a LID that is joined to a number on no card becomes one candidate with that number's other identities.

`session.db` holds the session keys, so this is an exception that holds for this command only (ADR 0001, addendum GLB-2.01; `docs/whatsapp.md`). It is opened only when `wacli.db` has a LID chat, as a SQLite URI with `mode=ro&immutable=1` (never created; no journal, WAL or shared-memory file is written, whatever the bridge is doing, so a mapping the bridge wrote a moment ago and has not yet checkpointed is not seen; SQLite leaves the result undefined if the file changes while it is open, so a read during which the file's size or modification time changed joins nothing), and read through a connection whose authorizer allows `SELECT` and a read of the columns `lid` and `pn` of the map table, and nothing else. No wacli or whatsmeow client is started, and nothing of the file is kept. If there is no `session.db`, it is not in the expected form (the table and column names match the live file's schema, as the operator reported on 2026-12-18; `docs/whatsapp.md`), it cannot be read, or a LID has two numbers in it, nothing is joined and the LID chat stays a candidate of its own, marked `(number hidden (LID))`. Each value is checked whole: `pn` is the digits of a number or a number's WhatsApp ID (`<digits>@s.whatsapp.net`), so a LID in the `pn` column is no number, and `lid` is the digits or `<digits>@lid`. A LID that one map gives two numbers is not joined by another store either. If two stores (two WhatsApp sources) tie one LID to different numbers, or two chats record one ID under different numbers, it has no number at all, whatever the order of the sources, and no card gets its days or its label (`number hidden (conflicting numbers)`, and the plan counts them on a line of their own; this is also what a LID that one map gives two numbers is marked with, in place of `number hidden (LID)`); the source line says which (`LID map unavailable (…)`) and how many LID chats were joined.

### Names the messengers hold, and how their IDs are spelled

This part records what the stores hold, who wrote each field, which of them `label suggest` reads (the columns in the tables below that name a "Read as" kind; "Names on the plan" says what it does with them) and which spellings are still to be checked on the real stores (`docs/prd/label-suggestions-unmatched.md`, tickets 3 and 4, GLB-2.03, GLB-2.04). Two kinds of evidence are kept apart, and neither holds a value or an ID of a real store.

**Public schema evidence** is the text of a published schema. The session that wrote this had no web access, so the operator fetched each text and relayed it on 2026-12-18.

- WhatsApp (wacli v0.26.1 `contacts`, whatsmeow's `whatsmeow_contacts` and `whatsmeow_lid_map`): `docs/whatsapp.md`, "The names the stores hold".
- Signal Desktop, `signalapp/Signal-Desktop@2ad75a9dd52da7ff64b042232400183c406ed4a3`, `DATABASE_SCHEMA.md`:

  ```sql
  CREATE TABLE conversations (
    id STRING PRIMARY KEY ASC, json TEXT, active_at INTEGER, type STRING, members TEXT,
    name TEXT, profileName TEXT, profileFamilyName TEXT, profileFullName TEXT,
    e164 TEXT, serviceId TEXT, groupId TEXT, profileLastFetchedAt INTEGER,
    expireTimerVersion INTEGER NOT NULL DEFAULT 1, bubbleColorPreset TEXT,
    customChatColorId INTEGER REFERENCES customChatColors (id) ON DELETE SET NULL
  )
  ```

  Further name attributes of a conversation live only inside its `json` column (`ts/model-types.std.ts` of the same commit, lines 451 to 481): `name`, `systemGivenName`, `systemFamilyName`, `systemNickname`, `nicknameGivenName`, `nicknameFamilyName`, `profileName`, `profileFamilyName`, `serviceId`, `pni` and `e164`. So `name`, `profileName` and `profileFamilyName` are each both a column and a key of `json`; the nickname and system names are keys only. The Signal fixture of `tests/signal_desktop_fixtures.py` creates this table, and `tests/test_name_schemas.py` compares it with the block above.

**Who wrote each Signal field.** As on the WhatsApp side, the authorship is the reading the operator relayed, **not confirmed against the Signal sources**, and a field that proves to be something else moves toward "contact-chosen" or "never read", never the other way without the operator.

| Field | What it holds | Authorship | Shown beside the name | Read as |
|---|---|---|---|---|
| `name` (column, and a key of `json`) | the contact's name from the phone's contacts, synced by Signal | the operator's own | `your phone's contacts` | `Signal contact name` |
| `systemGivenName`, `systemFamilyName`, `systemNickname` (only in `json`) | the parts of the phone's contact card | the operator's own | `your phone's contacts` | not read |
| `nicknameGivenName`, `nicknameFamilyName` (only in `json`) | the operator's own nickname for the contact, set inside Signal | the operator's own | `your phone's contacts` | not read |
| `profileName`, `profileFamilyName`, `profileFullName` (columns; `profileName` and `profileFamilyName` are also keys of `json`) | the name the contact set in their Signal profile | contact-chosen | `chosen by the contact` | `Signal profile name` |

Authorship says whose words a name is, and the plan shows it beside the name. The operator's own is a name the operator or their phone wrote, the contact's is attacker-writable text that the label rule does not make safe. How a name is accepted is the one rule of "Names on the plan" below, the same for every field here and for WhatsApp's: the label rule first, shown only on a terminal, a key on that one contact's line (a different key for the contact's own words) or a label you type, never automatically or in bulk.

The nickname and the system parts are not columns, so a query that names columns cannot reach them, and they are not read: taking one key out of `json` in SQL (`json_extract(json, '$.nicknameGivenName')`) would return only that value, but it would be the one place a query names a key of a column that holds more than names, and that is a decision for the operator, not one to take silently. The four plain name columns are read where the schema has them. The source's schema check (above) still requires only the event columns, so a Signal Desktop that lacks a name column still gives its events, with `names not available` on its source line where it has none of them.

**Operator-run findings** are what only the operator can read on the real stores, reported as yes or no or as a list of column names, never with a value or an ID. Every query below prints names of columns, counts or a fixed word, and no identifier. Run the Signal Desktop ones in a scratch copy the way the source does it (the key on stdin, never in an argument), and delete the copy.

| Finding | Status | Query |
|---|---|---|
| `contacts` of the real `wacli.db` is the pinned DDL | reported: yes, column for column, `user_version` 0, plus three `retrieval_contacts_*` triggers (operator, 2026-12-18) | `sqlite3 -readonly wacli.db ".schema contacts"` |
| The whole `.schema` of the real `wacli.db`, not only `contacts` | **open** beyond `contacts` (`messages` is the check of "Check the layout" in `docs/whatsapp.md`) | `sqlite3 -readonly wacli.db ".schema"` |
| `session.db` holds `whatsmeow_lid_map (lid, pn)` and `whatsmeow_contacts` as recorded | reported: yes (operator, 2026-12-18) | `sqlite3 -readonly session.db ".schema whatsmeow_lid_map" ".schema whatsmeow_contacts"` |
| The column list of Signal Desktop's `conversations` | **open** | `select group_concat(name, ', ') from pragma_table_info('conversations');` |
| `sender_jid` of a received message of a one-to-one WhatsApp chat is its `chat_jid`: yes or no, for number chats and for LID chats | **open** | `sqlite3 -readonly wacli.db "select substr(chat_jid, instr(chat_jid, '@')), case when sum(sender_jid <> chat_jid) = 0 then 'yes' else 'no' end from messages where from_me = 0 and sender_jid is not null and (chat_jid like '%@s.whatsapp.net' or chat_jid like '%@lid') group by 1;"` |
| `PNI:` rows occur in Signal Desktop's private conversations: yes or no | **open** | `select case when count(*) > 0 then 'yes' else 'no' end from conversations where type = 'private' and upper(serviceId) like 'PNI:%';` |
| A hidden-number sender's ID in the Signal bridge is spelled as Signal Desktop's `serviceId`: yes or no | **open** | shapes first: in `history.db` `select case when sender glob '+[0-9]*' then 'number' when sender glob '[0-9a-fA-F]*-*-*-*-*' then 'uuid' else 'other' end, count(*) from messages group by 1;` and in the copy `select case when e164 is not null and e164 <> '' then 'number' when serviceId glob '[0-9a-fA-F]*-*-*-*-*' then 'uuid' else 'other' end, count(*) from conversations where type = 'private' group by 1;`. Then, for one person with a hidden number who is in both, compare the bridge's `sender` and Desktop's `serviceId` on screen, and answer yes if they are the same string once both are in lower case, and no if they differ in any other way (a prefix, a brace, a different ID). Copy neither |

What the answers change. A yes on `sender_jid` means a label under a chat's ID is the label the gate sees on its messages. A no means it is not always, and the label has to be written under the senders too, which "The other IDs of a chat" does. A no on the bridge's spelling means a label under a `serviceId` matches nothing, and the ticket that labels a hidden-number chat has to key it by what the bridge records.

### People on a card who were not proposed

After the list within `--top`, the plan has a section for the people of the address book it did not propose, so that nobody is lost without a line. It lists a person who has at least one contact day and at least one identity without a label, and who is not in the list above, and an identity that two or more cards share. One contact day is enough to be listed (someone who only wrote to you is not). The eligible ones come first, then the others, each group best score first, and every line says why it was not proposed, so that being ranked below the cut is never mistaken for not being eligible:

```
on a card, not proposed (4 shown of 4):
 s1  +4915550103, 4915550103@s.whatsapp.net, on 2 cards
     6 contact days, last 2026-01-03, received: yes, score 4.95
     a) Dave Dunn
     b) Dave Work
 c1  Erin Eng  0.71  3 contact days  imap  eligible: rank 251, below --top 250
 c2  Carol Cole  2.90  4 contact days  imessage  not eligible: nothing received
 c3  Bob Berg  1.84  2 contact days  whatsapp  not eligible: 2 of 3 contact days
```

- `eligible: rank 251, below --top 250`: the person meets the rule and is the 251st eligible person. Raise `--top` (at most 250), or label them here.
- `not eligible: 2 of 3 contact days`, `not eligible: nothing received`, or both: the person misses a rule of "How people are ranked" below. A person who only has one contact day is listed all the same: the plan does not hide who you wrote to once.
- **A shared identity** is the number or address that two or more cards hold (`Mom` and `Dad` sharing a landline), which `label import` and the list within `--top` leave out of both cards, since either name alone would be a guess. Here it is listed once, with the contact days of all the identities of that number (its WhatsApp ID, the other IDs its chats record), and the name of each card that holds it under a letter of its own (every distinct name, each with a key: the letters `a` to `z` without `q`, which stops asking, then `#26`, `#27` and so on, which is no label and so is never mistaken for one you typed). The line shows the shared number or address even where it already has a label (marked `(labeled)`), so that you can find the line by it; a label is written only under the identities that have none, such as an opaque ID that a chat of the number records. Your choice for that line is no guess: it is a name you picked, one line at a time.
- A line counts once in `(N shown of M)`, a person or a shared identity alike, and each kind is numbered on its own (`c1`, `s1`) in the order shown. `--find TEXT` chooses the lines whose name, identities (those of a card that already have a label too, so a person whose phone is labeled and whose email is not is found by the phone and only the email is written), digits of a number (a number in national form is rewritten as `--default-region` says) or card names have `TEXT` in them, before `--more N` cuts the section.

**Questions.** On a terminal only (stdin and stdout both), after the question of the list within `--top`, and before the questions about identities on no card, each line is asked:

```
c1 Erin Eng, 3 identities: label? [y = Erin Eng / type another / Enter = skip / q = stop asking]
s1 +4915550103 (+1 more): label? [a = Dave Dunn / b = Dave Work / type another / Enter = skip / q = stop asking]
```

`y` takes the card's own name for the person, a letter (or `#26` and on) takes that card's name for a shared identity, anything else is the label you type (read in Unicode normal form C and checked against the label rule; asked again if it fails). Enter skips the line, `q` stops asking and keeps what was confirmed. An answer of one character is a command only where the line offers it, so a label that is one character such as `y` is typed `=y`. The note on a label that already names another contact, the one write at the end, the interrupt and the exit status are as for "Identities that are on no card" below. A person who is not proposed is **never** written by the bulk answer, which writes the list within `--top` and nothing else: the other sections need a terminal and an answer per line. A label goes under the identities on the line: for a person, the card's identities that have none and the other IDs their chats record (as for the list within `--top`); for a shared identity, those that no one has labeled yet, with the other IDs that its chats record.

### Identities that are on no card

After the list within `--top`, and after "People on a card who were not proposed", the plan has a section for the one-to-one messenger chats of the window whose identity belongs to no person of the address book and has no label: a WhatsApp number or `@lid` chat, a Signal conversation (by its number, or by its `serviceId` where the number is hidden) and an iMessage handle. A card that was skipped (it cannot be read, or its name is no valid label) is no person, so its numbers are listed here. An identity that two or more cards share is on a card and is not listed here: it is in "People on a card who were not proposed". The identities of one number are one candidate: `+4915550101` in iMessage and Signal, its WhatsApp ID and a LID joined to it count their contact days together. The addresses that mail was received from and that are on no card are listed in the same section, and are the subject of "Mail senders on no card".

```
not on a card (3 shown of 3):
 u1  imessage +4915550101, whatsapp 4915550101@s.whatsapp.net, whatsapp 98765432101234@lid
     6 contact days, last 2026-01-10, received: yes, score 5.96
 u2  signal 0c0ffee0-aaaa-4bbb-8ccc-0123456789ab (number hidden)
     2 contact days, last 2026-01-04, received: yes, score 1.98   not eligible: 2 of 3 contact days
 u3  whatsapp 55555555555555@lid (number hidden (LID))
     1 contact days, last 2026-01-05, received: no, score 0.99   not eligible: 1 of 3 contact days, nothing received
```

A candidate needs one contact day to be listed (someone who only writes to you is not); the eligible ones come first, then the others, each group best score first, and each line says which rule it misses. The count `unmatched messenger IDs` counts every such identity of the window once, listed or not: the other IDs a candidate lists (a WhatsApp sender ID, a Signal conversation's second key) and the IDs of a chat that has no contact day are in it, and neither `--find` nor `--more` changes it. `--more N` cuts each of the two sections (50 lines by default, at most 250; `0` leaves both out) and says how many are not shown. **`--find TEXT`** chooses what is listed before the cut: the candidates with `TEXT` in one of their IDs, in their number (digits only, so `0155 5010` finds `+4915550101`; a number in national form is rewritten as `--default-region` says) or in the name of a card that holds their number, with case ignored. That includes a card that was skipped because its name is no valid label: the name finds the line and is never shown or offered. `--find` changes nothing that `--top` writes.

**Questions.** When both standard input and standard output are a terminal, the plan is printed first, then the question of the list within `--top` (`write N label(s) for M contact(s)? [y/N]`; a `no` goes on), then one question per line of "People on a card who were not proposed", then one per line of this section:

```
u1 +4915550101 (+2 more): label? [type a label / Enter = skip / q = stop asking]
```

You type the label, or take a name the line offers (below the line, under a key: "Names on the plan"), read in Unicode normal form C and checked against the label rule (one that fails is asked again with the rule). A line that offers nothing is typed. Enter skips the line, `q` stops asking and keeps what was confirmed. An answer of one character is a command where the line offers it, and every such character is also a valid label, so a label that is one character is typed with `=` in front (`=q`); a leading `=` is taken off any answer, so `=Bob` is the label `Bob`. If the label already names another contact, the line says so (`also the label of 1 other contact`), since two contacts with one label are one name to the agent; it is still accepted. The labels in the gate are counted by identity, where a number and its WhatsApp ID are one contact and an address and a number of one person are two, so the count can be higher than the number of people. A label goes under every identity listed on its line, which is every ID a source recorded for that candidate. Anywhere else, in a pipe or a file, both sections are only printed and nothing in them is asked or written.

**One write.** Everything confirmed (the answer to the question of the list within `--top` and every label chosen or typed for a line) is written once, at the end, in one transaction that only adds: a contact that another command labeled meanwhile keeps its label, and the count reports what was written and what was left. An interrupt (Ctrl-C) writes nothing, the list within `--top` and the labels already typed included. The end of the input (Ctrl-D) stops the questions as `q` does and keeps what was confirmed. The exit status is 1 when you were asked and confirmed nothing, 0 when something was written or there was nothing to propose.

**After the write: what each label matches.** A label reaches a message through the identity the gate recorded for its sender, so a label under another spelling matches nothing and says nothing about it. Right after the write, the run counts, in the gate's database, the stored items whose sender is each identity it labeled (`items.contact_digest` against the digest stored with each label), in one read, and prints:

```
stored items each label matches, counted in the gate's database after the write:
  Ella Aaltonen: 2 items under 1 of 1 identity
  Bob Sample: 0 items under 0 of 1 identity
  earlier labels: 170 identities, 182 items, 12 identities with no item
```

One line for each label just written, however many contacts you confirmed under it (two contacts labeled `Dave Work` are one line that totals both): its items, and under how many of the identities written for it a stored item sits. `0 items` means that no stored item has that sender under the identity written, and it is the line to look at: the label may sit under another key than the gate sees (a number where the gate recorded a WhatsApp ID), or the contact has no message in the gate's 30 days. The last line is one total for every label that was there before the run, however it got there: how many identities, how many items they match and how many of those identities match none. What is new is what the write's own transaction inserted, not what the plan asked for: an identity that another command labeled first, even with the same label text, is skipped by the write (`already labeled meanwhile`) and is in the earlier total only. An item has one sender, so it is counted once, under one identity, and an identity named by two lines of the plan is counted for the label that was stored. Nothing is counted when nothing was written. A count that cannot be read is said in one line and changes neither the write nor the status.

This is counts only. The run reads, from the gate's database opened read-only, the identity, digest and label of each label and the digest of each item, and nothing else: no item, text, sender, handle or account. It prints your own labels and numbers, never a digest or an item's content, and it is the same output on a terminal, in a pipe. The count is as of each account's last successful read: a message the gate has not read yet is not in it.

**The other IDs of a chat.** A person's label is also written under the other IDs their one-to-one chat records, for the people of the list within `--top` as well: the `sender_jid`s of the messages received in their WhatsApp chat (a device, `4915…:12@s.whatsapp.net`, or a LID), both the number and the `serviceId` of their Signal conversation, and the LID of a chat that `session.db` joins to their number. Only IDs of that one chat: an ID that two chats record, or a chat of its own, is left out, and so is one that has a label, is on a card or spells the number of another person. Such an ID takes its chat's number only once the sources are merged: if a chat's own number is disputed (a LID that one map gives two numbers, or two stores tie to different numbers), it gives no number to the IDs recorded in it either. The plan line says how many identities that is and names the additional ones (`chat IDs:`). A person whose card identities all have a label is still shown as already labeled and gets none of these.

**How people are ranked.** One person is one card; the events of all its addresses and numbers count together. A *contact day* is a distinct channel and calendar day (UTC) on which you sent the person a message. Each contact day inside the window scores `0.5 ** (age_days / 365)`, so a day a year ago counts half, and the score is their sum. A person is eligible with at least 3 contact days and at least one message received from them in the window. The best `--top` eligible people are proposed; the eligible ones below the cut and the people who are not eligible are listed after them, with the reason, and asked about one at a time.

**Identities.** Addresses and numbers are spelled as `label add` spells them. With `--default-region`, `0170 1234567` becomes `+491701234567` and `0049 …` becomes `+49…`, for matching only; the plan marks every rewritten number and the label is stored under the rewritten one, but only if the rewrite matched: messages were found under the number, or its WhatsApp ID is in `wacli.db`. A guess that matched nothing is never written. For each number in international form the WhatsApp ID `<digits>@s.whatsapp.net` is labeled too, but only when that ID occurs anywhere in `wacli.db`, however old its messages (that only checks the ID: messages outside the window add no contact day). WhatsApp chats under an `@lid` ID are joined to a number where `session.db` gives it (see "WhatsApp LIDs"), and are otherwise listed under "Identities that are on no card"; a chat under any other kind of ID is skipped and counted on the source line. An address or number on two cards is dropped from both, counted, and (with at least one contact day) listed under "People on a card who were not proposed", where you choose a name for it; one that already has a label is left alone and counted; a person whose identities all have labels is listed as already labeled and not proposed. Labels are only ever added.

**The plan** goes to your terminal only: rank, label, score, contact days, channels, number of identities, rewritten numbers and added WhatsApp IDs, then the score at the cut line, then counts (cards read and matched, already labeled, duplicates dropped, unmatched messenger IDs (every one-to-one messenger identity of the window that is on no card and has no label), and, where a mail source was read, unmatched mail senders and how many likely newsletter or no-reply senders are hidden (or, with `--include-bulk`, listed; see "Mail senders on no card"), and per source, named by its place in the config (`source 2 (imessage)`, never its path), the events read, their dates, the period that was scanned (shown also when nothing was found) and how long the read took; a source that could not be read shows `FAILED` and why instead, whatever its kind), and then the sections "on a card, not proposed" and "not on a card". The write only inserts: a contact that another command labeled while the plan was open keeps its label, and the count reports what was actually written. At the end it prints the `rm` lines for what you made for the run: each Office 365 login of the config (`rm /Users/you/Documents/glovebox-sidecar/o365-sidecar.json`, the path as expanded; never a file that is the gate's); delete them. The sidecar's Office 365 login is not kept between runs.

### Mail senders on no card

Mail already counts for the people of the address book: a Sent folder gives the contact days of a card's `EMAIL` and the inbox gives its replies. Since GLB-2.11 the section "not on a card" also lists the **mail senders on no card**: an address that mail was received from, that no person of the address book has and that has no label, that you wrote to on at least one contact day. In a mailbox of thousands of stored mails and few cards, this is most of the people you correspond with (the operator's report of 2026-12-20: 3,719 of 3,909 stored items unlabeled, 2,101 of them IMAP and 1,040 `o365_mail`).

```
not on a card (2 shown of 2):
 u1  imap pat@sender.example
     5 contact days, last 2026-01-09, received: yes, score 4.88
 u2  o365 rita@firm.example
     1 contact days, last 2026-01-05, received: yes, score 0.99   not eligible: 1 of 3 contact days
```

- **The same rules as any candidate.** A contact day is a distinct day (UTC) on which you sent a message to the address, from the server's date; the score, the half-life and "eligible: 3 contact days and a message received" are those of "How people are ranked", and a sender with one contact day is listed and marked `not eligible`, as the others are. Two things are particular to a mail sender: mail must have been received from the address (an address you wrote to that never wrote back is not listed), and its only identity is the address, in the canonical spelling `label add` uses. A card's address stays with its person: an address of a card, or one that two cards share, is never listed here (the shared one is in "People on a card who were not proposed"), an address with a label is never offered, and the address of a card that was skipped (an unreadable one, or a name that is no valid label) is a mail sender like any other. An address that a messenger also recorded (an iMessage Apple ID) is one candidate with its messenger identity: its mail days count with its messenger days, it is counted in `unmatched messenger IDs`, and it is never hidden as bulk. Your own address (a copy you sent to yourself, a Bcc) is listed like any other once it has a contact day and a received message: skip it.
- **Only the address and the server's date.** For these senders, as for the people of the cards, the sidecar asks for the address fields and the date the server gives, and never for a subject, a body, a flag or another header, and uses nothing else of them: a display name that comes inside an address field is discarded when the field is parsed (see "Mail sources"). The line shows the address and nothing a sender wrote about themselves; there is no name to offer, so **every label here is typed**.
- **Typed, one line at a time.** The line is asked on a terminal only, and the answer is the label you type (`type a label / Enter = skip / q = stop asking`), as in "Identities that are on no card". Never in the bulk answer, never in a pipe, and no sender is imported, accepted or suggested a name for in any other way. The label is written under the address, through the write path of `label import`, in the one transaction at the end that only adds: a label that exists, or that another command gave meanwhile, is never overwritten. A label for a sender whose mail the gate has not stored matches no item, which the count after the write says (see "After the write: what each label matches").
- **Counts.** `unmatched mail senders: N` is every address on no card that mail was received from in the window, listed or not, hidden or not, with a contact day or not; `unmatched messenger IDs` counts the messenger identities as before, and neither `--find` nor `--more` changes either. They are printed only when a mail source was read.

**Likely newsletters and no-reply senders are hidden.** Most of the addresses in an inbox are not people, and a plan with every shop, list and notification in it would bury the few that matter. A sender whose **address alone** matches one of the rules below is left out of the section by default and counted apart:

```
mail senders hidden as likely newsletters or no-reply: 14 (--include-bulk lists them)
```

That number is the count of distinct addresses that would otherwise be listed (a received message and at least one contact day) and are hidden. It is not a count of pages: `--more` and `--find` do not change it, and a sender who was never written to is not in it, since it would not be listed either. The rules read the address and nothing else (no header such as `List-Unsubscribe`, no subject, no name), so each is a guess, and every one is documented here and in `src/glovebox/suggest/bulk.py`, `bulk_rule`:

| Rule | An address is hidden when | Examples |
|---|---|---|
| `no-reply address` | its local part, with dots, hyphens and underscores taken out, starts with `noreply` or `donotreply` | `noreply@`, `no-reply@`, `no_reply@`, `do.not.reply@`, `donotreply+8841@` |
| `system or list address` | its local part before any `+tag` is `bounce`, `bounces`, `newsletter`, `newsletters`, `notification`, `notifications`, `notify`, `news`, `alert`, `alerts`, `mailer`, `mailer-daemon` or `postmaster`, alone or followed by a hyphen, an underscore or a digit and anything after it | `newsletter@`, `news-weekly@`, `bounce+4f9a@`, `bounces-4f9a@`, `postmaster@` |
| `bulk-mail domain` | its domain is, or is a subdomain of, `amazonses.com`, `createsend.com`, `mailchimp.com`, `mailgun.org`, `mailjet.com`, `mandrillapp.com`, `mcsv.net`, `rsgsv.net`, `sendgrid.net` or `sparkpostmail.com` | `anna@mail.mcsv.net` |
| `bulk-mail subdomain` | its domain has three labels or more and the first is `bounce`, `bounces`, `mailing`, `marketing`, `news`, `newsletter`, `newsletters` or `notifications` | `anna@news.club.example` |

Nothing else is hidden: `info@`, `support@`, `anna.noel@`, `news.hansen@` (a dot does not continue the word) and `anna@news.example` (two labels) are shown. The case is ignored.

**Finding a person the rules hid.** A person can have such an address (`news@family.example`). `--include-bulk` lists the hidden senders again, among the others by their standing and marked with the rule that caught them, and the count line says `mail senders listed as likely newsletters or no-reply: N` in place of the hidden count. It works with `--find` and `--more` like any other listing:

```sh
glovebox label suggest --config sidecar.json --include-bulk --find family
```

```
not on a card, matching "family" (1 shown of 1):
 u1  imap news@family.example
     4 contact days, last 2026-01-08, received: yes, score 3.96
     likely newsletter or no-reply (system or list address): listed because of --include-bulk
```

Without `--include-bulk`, a run with `--find` says how many hidden senders match, so that you know to ask (`hidden mail senders matching "family": 1 (--include-bulk lists them)`). `--include-bulk` changes nothing that `--top` writes, and it never makes a sender part of the bulk answer: the line is typed like any other.

### Names on the plan (terminal only)

A candidate of "Identities that are on no card" is hard to tell by its ID, so on a terminal the line also shows the names a messenger holds for that contact (GLB-2.04): WhatsApp, from the `contacts` of `wacli.db` (`full_name` and `first_name`, which are the phone's address book; `push_name` and `business_name`, which the contact or a business set for itself) for the chat's ID and, for a LID chat that `session.db` joins to a number, the number's ID; Signal Desktop, from `conversations` (`name`; `profileName`, `profileFamilyName`, `profileFullName`), for the number and the `serviceId` of the conversation. iMessage holds no name, and the people on a card have their card's name: neither gets a name. Only the chats of the window are asked about, and `system_name` and the names that `wacli.db` renders in `messages` are never read.

```
 u1  whatsapp 4915550101@s.whatsapp.net (number +4915550101)
     4 contact days, last 2026-01-10, received: yes, score 3.99
     a) Bob Sample  WhatsApp contact name: your phone's contacts
     !a) Bobby  WhatsApp push name: chosen by the contact
     another name is held that is no valid label: not shown
u1 4915550101@s.whatsapp.net: label? [a = Bob Sample / !a = Bobby / type another / Enter = skip / q = stop asking]
```

- **The label rule first.** A name is read in Unicode normal form C and checked against the label rule (`label import`'s rule: 1 to 40 letters, digits, spaces and `.`, `_`, `-`, `'`, no space at an end) the moment it is read, and only a name that passes is kept. One that fails (an emoji, a control or format character, a space at an end, more than 40 characters) is hidden entirely, never printed or escaped, and the line says only that a name is held and is no valid label. The rule admits letters of every script, so a look-alike or a blank-looking name can pass: read the author beside it.
- **Source and author beside every name.** `WhatsApp contact name`, `Signal contact name` (`your phone's contacts`: the address book your phone synced to the messenger, which can hold a card somebody else wrote, as a synced book does), and `WhatsApp push name`, `WhatsApp business name`, `Signal profile name` (`chosen by the contact`: text the contact wrote, which the label rule does not make safe). A name two fields hold is shown once with both sources, and under the operator's own where the contact's holds the same text.
- **A key for each name, on that contact's line only.** A name from your phone's contacts is a letter (`a`, `b`, ... without `q`), a name the contact chose is `!` and a letter (`!a`, `!b`, ...). `!` is no part of a label, so a key is never taken for a label you typed. Press the key, or type a label of your own instead: either way what is stored is your label, written under the identities of that line like any typed one, and the name is gone when the command ends. A key means nothing on another line. **A name is never taken for you**: not by the bulk answer, not as the best match. Pressing `!a` stores a string the contact wrote, unchanged: do it for a contact you know, and type a label otherwise.
- **A terminal only.** Names are read, shown, offered and searched only when standard input and output are both a terminal. In every other run (a pipe or a file) the stores are asked, in place of each name column, whether it holds a name: the name itself is never selected, so it is in no output, no log and no file, and each line says `a name is held (shown on a terminal only)` where one is. A name is never put into a line editor's history, an argument, the environment or the input of another process, and a failure is fixed text that holds none.
- **`--find TEXT`** also looks in the names that may be shown, on a terminal, so `--find Bobby` finds the line whose push name is `Bobby`. A name that failed the rule is not searched, and without a terminal no name is.
- **A store that cannot give names.** A `wacli.db` whose `contacts` is not the table of the pinned DDL (`docs/whatsapp.md`), or a Signal Desktop with no name column, still gives its events: the source line ends `names not available` and the plan lists its chats as before.

## Why a label matches no stored item (operator-run)

After the write of 2026-12-19, `label suggest` reported earlier labels as 170 identities, 182 items and 146 identities with no item (GLB-2.06). A label with no item is not by itself a mistake: the contact may have written nothing in the gate's 30 days. It is a mistake when the label sits under a spelling of the key that the gate never stores. `glovebox label diagnose` tells the two apart where the gate's own database can, and says so where it cannot. It changes no label and never reads a source.

**The command.** On the gate host, as the gate's own user, with the service's `GLOVEBOX_DB` set (source `gate.env` first, as for `answered stats`):

```sh
.venv/bin/glovebox label diagnose
```

It takes no option and prints tab-separated tables of counts, nothing else. With no `GLOVEBOX_DB`, a file that does not exist or cannot be read (a directory it may not search), one that is not the gate's database, one with no labeled identity, or labels without the gate's digest key, it prints one fixed line to stderr and exits 1, never an empty table, and it never creates the default `glovebox.db`. It exits 1 too if one of its own sums does not come out (a row of the `check` table says `FAILED`).

**What is read.** The gate's database, opened read-only and `query_only`, in one transaction, through an authorizer (`src/glovebox/readonly.py`, which `label suggest`'s count after the write uses too) that allows `SELECT`, the transaction statements, the `count` function and these columns, and nothing else: `contact_labels.identity` and `.digest` (never the label text), `items.contact_digest` and `.source_kind`, `accounts.source_kind` and the gate's digest key in `meta`. The key is used in memory to compute the digest of each other spelling of a labeled identity, the way the gate computes it for a stored item, and is never printed. No item, text, handle, sender, account name or label is read, and no identity, name or digest is printed, logged or put in an error.

**The tables.**

- `totals`: labeled identities, how many have a stored item and how many have none; stored items, those under a labeled identity, those under a digest no label has, and those whose sender has no spelling (`contact_digest` empty). A digest belongs to one label, so no item is counted twice; the `check` table says that each sum comes out by a second route.
- `kind`: the identities by kind: `phone`, `mail`, `whatsapp_jid` (a device ID included), `whatsapp_lid`, `signal_service_id` and `other` (a key of no kind named, a WhatsApp group, broadcast or `@c.us` ID, a name), with how many have an item, how many have none and the items under them.
- `possible_sources`: for the identities with no item, which source kinds could deliver a sender of that kind (a number is an iMessage handle or a Signal number; a mail address a mailbox's sender or an iMessage handle), which of them the gate holds an account of, and whether that is more than one account (`ambiguous: yes`: the database cannot say which source a label was written from, and no label records one).
- `standing`/`reason`: why each identity with no item has none, each in the first reason that holds:

  Each identity is in exactly one row. The table lists the expected reasons, then the evidenced, then the undetermined; they are tried in this order: `digest_not_the_identitys`, `alternate_key_labeled`, the three `mismatch_` reasons (the first spelling with an item, the canonical spelling before the number's other spellings, those before the other messenger's key), `not_canonical`, `no_account_for_source`, `source_holds_no_items`, and last the two `absent_` rows.

  | standing | reason | meaning |
  |---|---|---|
  | `expected` | `no_account_for_source` | the gate holds no account of any kind that could deliver this kind of identity |
  | `expected` | `alternate_key_labeled` | the same sender is stored under another form of the key and that form is a label with items: the contact is served |
  | `evidenced` | `mismatch_number_spelling` | the same sender is stored under another spelling of the number in the same messenger's key (`+49…` and `49…`; a device ID and its bare WhatsApp ID) and that spelling is no label |
  | `evidenced` | `mismatch_other_protocol_key` | the same number is stored under the other messenger's key (a number where the gate has a WhatsApp ID, or the reverse) and that key is no label: the label sits under a key the contact's messages do not carry |
  | `evidenced` | `mismatch_canonical_spelling` | the identity is stored as typed and its canonical spelling has items |
  | `evidenced` | `not_canonical` | the identity is not in the spelling the gate canonicalises to, so no item is ever stored under it (a label written under the rules of an earlier version can be so) |
  | `evidenced` | `digest_not_the_identitys` | the stored digest is not the key's digest of the identity: the row cannot match whatever arrives |
  | `undetermined` | `source_holds_no_items` | the gate holds such an account, and every one has stored no item: it may not have been read |
  | `undetermined` | `absent_no_mismatch_found` | no other form tried has an item; absence alone, never read as a mismatch |
  | `undetermined` | `absent_not_testable` | a LID, a service ID or an unrecognised key has no other form to try; absence alone |

- `source`: the gate's accounts and stored items by source kind (kinds only, no account name).
- `check`: the sums, each `ok` or `FAILED`.

**What it cannot say**, and prints as `not determinable here` each time. When each label was written: `contact_labels` has no creation time, so the earlier cohort of 170 cannot be told from labels added since (the `cohort:` line says how many labels there are now; compare it with 170). Whether an absence is no message received in the 30-day window or mail sent only: the gate keeps the sender's digest of a received message and, of a sent one, only its thread and minute, so both stay among the undetermined reasons and are never counted as expected. A LID or a Signal service ID against a number: the LID map and Signal's store are read by `label suggest`, not by the gate. Only the number forms are tried (`+N`, `N`, `N@s.whatsapp.net`, and the bare ID of a device ID); an address is tried in its canonical spelling only, so a different address of the same person is an absence, not a mismatch.

**Return only the aggregate tables** (`totals`, `kind`, `possible_sources`, `standing`/`reason`, `source` and `check`, as printed). They hold no identity.

### Findings

Known totals, from the write of 2026-12-19 (GLB-2.06): 170 earlier identities, 182 items, 146 identities with no item, so 24 earlier identities hold the 182 items. The break-down of the 146 by kind, possible source and reason below is **pending**: the command has not been run against the real database, and nothing here is inferred from the totals above.

| standing | reason | identities |
|---|---|---|
| `expected` | `no_account_for_source` | pending |
| `expected` | `alternate_key_labeled` | pending |
| `evidenced` | `mismatch_number_spelling` | pending |
| `evidenced` | `mismatch_other_protocol_key` | pending |
| `evidenced` | `mismatch_canonical_spelling` | pending |
| `evidenced` | `not_canonical` | pending |
| `evidenced` | `digest_not_the_identitys` | pending |
| `undetermined` | `source_holds_no_items` | pending |
| `undetermined` | `absent_no_mismatch_found` | pending |
| `undetermined` | `absent_not_testable` | pending |

The kind and possible-source breakdowns are pending the same way. Only the aggregate tables the operator returns go in here.

### Proposed fixes (not made)

None of these is done by this change, and none changes a label. For an evidenced mismatch, the operator adds the label under the key the gate stores (`label add --contact …`); whether the gate should instead match a number across its forms is a change to the canonical identity of ADR 0001's addendum, to decide once the counts show how many labels it would reach. For a row that cannot match (`digest_not_the_identitys`, `not_canonical`), remove and add it again through `label`. To tell "no message in the window" from "sent mail only" for the undetermined rows, `label suggest` would need to report, as counts, how many unmatched labels have a received event in its window; to separate cohorts, `contact_labels` would need a creation time. Each is a ticket of its own.
