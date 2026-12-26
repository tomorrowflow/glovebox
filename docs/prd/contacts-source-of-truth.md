# Spec: Contacts.app as the source of truth for contact labels (GLB-3.00)

**Status (historical, as written on 2026-12-22; superseded by the status of 2026-12-25 below): decided by the operator on 2026-12-21 (answers Q1 to Q10, as recorded on the ticket); specified here; nothing is built. Open questions 1 and 2 were closed by the operator on 2026-12-22, on the report of the probe of ticket 1.** Every command, option, table and file this document names is planned unless it is said to be shipped. What the code does today is in "What is shipped today" and in the [contact-labels guide](../contact-labels.md), which stays the description of shipped behaviour until the tickets at the end change it. Vocabulary follows `CONTEXT.md`. The code was read at `2e3dea2`. No session of this ticket read the operator's Contacts, and none of its tickets' automated proofs may.

**Note of 2026-12-25 (GLB-4.00).** The operator decided that the address book leads without a command: an unattended sync every 15 minutes, cards that Glovebox completes, and candidates confirmed in Contacts ([spec](contacts-sync.md), planned, not built). Once its tickets ship, these rules of this spec no longer hold as written, each on purpose and each listed there under "What this spec supersedes": Q6 ("nothing without confirmation"); Q7, Q9 and Q10 ("on demand only: no service, no scheduled sync"); "It never changes a card" in "What the sidecar may write to Contacts", and "The sidecar never changes the dates of a card that exists"; "every write is confirmed"; "a read the operator did not confirm leaves no trace"; and interpretations 3 (adopted cards only: it stands for labels, and the handover widens which cards are written), 4 (no `--yes`: it stands for the commands here, and the sync is a command of its own) and 9 (a marked card without a label is never adopted: a candidate the sync offered and the operator named is). Until then this spec and the guide describe what the code does.

## The problem

The guide tells the operator to export a selection of the address book as a vCard file, import or rank it, and delete the file. In practice the operator exports the whole book to disk for every run and deletes it by hand, a file with every contact's addresses and numbers. And the result does not flow back:

- A label the operator confirms for somebody on no card (a WhatsApp, Signal or iMessage contact, a mail sender) lives in the gate's database only. The phone never learns the name, and the next export does not hold it.
- A name the operator corrects in Contacts reaches the gate only through another export, and `label suggest` never changes a label that exists (it only adds).
- The last extraction showed duplicate cards, and nothing helps to clean them up. An identity that two cards share is dropped from both.

These are the operator's reports; nothing in the repository can check them.

**Status of 2026-12-25 (GLB-3.10): shipped.** All ten tickets are merged and the vCard workflow is removed. This document is now the record of the decision and of how it was built: **everything below that names a vCard file, `src/glovebox/vcard.py`, `label import FILE.vcf`, `--contacts` as a flag, `--yes` as an option, or says that something is "planned" or "not built", is historical**, as written on 2026-12-21 and in the tickets' own notes. The commands are `label import`, `label suggest` and `contacts duplicates`, each reading Contacts live, with no `--contacts` flag; a file argument and `--yes` are refused with one fixed line each. The [contact-labels guide](../contact-labels.md) is the description of what the code does.

## What is shipped today (historical: the state at `2e3dea2`, before the tickets)

Read at `2e3dea2`, so that the planned behaviour below is never mistaken for it.

| Area | Shipped |
|---|---|
| Address book | A vCard file (3.0 or 4.0) the operator exported, read by `src/glovebox/vcard.py`: `FN` (else `N`), `EMAIL`, `TEL`. `glovebox label import FILE.vcf` and `glovebox label suggest FILE.vcf --config PATH` |
| Label of a card | `FN` (else the given and family name of `N`) as the card spells it, never trimmed; one that breaks the label rule is skipped |
| Writes | `label import` adds and relabels after one confirmation (`--yes` skips it) and never removes. `label suggest` writes through `label_import.write_label_identities(..., insert_only=True)`: it only adds |
| Storage | `contact_labels (identity, digest, label)`; no record of where a label came from, when it was written, or which identities are one person |
| Contacts | No part of Glovebox reads or writes Contacts. ADR 0001 (addendum GLB-1.47) says a live address-book source stays out |
| Duplicates | A shared identity is listed by `label suggest` and named one line at a time; nothing touches the cards |

## What is decided (operator, 2026-12-21)

The numbers are the operator's questions; the wording is the ticket's.

- **Q1, Q2. Contacts is authoritative.** The operator edits, merges and links cards in Contacts, and the gate's contact labels are derived from the cards at the next read, subject to Q6. A newly confirmed person who is on no card becomes a new card in a group "Glovebox" of the operator's iCloud account, so that it syncs to the iPhone. The Mac mini has one account, about 1,573 cards and two groups (operator's report; the probe of 2026-12-22 counted 1,575 cards and 1 group in the CardDAV container, beside a local one: ticket 1).
- **Q3, Q4. A small helper on the Mac mini uses Apple's Contacts framework** and reads all cards live. It recognises its own creations by a fixed, dated marker: a date field with a custom label, because the probe showed that the note cannot be written ("The marker, and what the probe found"). A new card holds the confirmed name, phone numbers, mail addresses and that marker, and nothing else: LIDs and Signal service IDs stay in the gate, and no message and nothing a sender wrote goes onto a card except a name the operator explicitly confirmed (ADR 0001).
- **Q5. `glovebox contacts duplicates`** groups cards that share a normalised phone number, a canonical mail address or a messenger identity, shows names and reasons on the terminal only, and puts each set into a temporary Contacts group "Glovebox: duplicates 1" to n. The operator merges with "Merge Selected Cards" in Contacts, and the sidecar removes its emptied groups afterwards. No automated merge or link (the ticket records that the framework has no API for either), and no card is ever deleted.
- **Q6. A reconciliation plan, and nothing without confirmation.** Missing identities and renames are shown as counts, with names on a terminal only. Only the operator's confirmation permits a change to the gate. (Superseded for the unattended sync once [GLB-4.00](contacts-sync.md) ships; planned.)
- **Q7, Q9, Q10. The vCard workflow is removed**, and the operator deletes the current export after the cutover. Every `label suggest`, `label import` and `contacts duplicates` reads Contacts live, on demand only: no CardDAV, no service, no scheduled sync. (A scheduled sync is decided in [GLB-4.00](contacts-sync.md); planned.) Optionally, the time of the last read is shown in `classification stats` or the label commands. A label is the first and the last name as Contacts shows them, the company only if both are empty; a nickname is for `--find` only.
- **Q8. Implementation tickets follow this spec.** Every ticket that writes to Contacts (groups and their cleanup included) first proves its writes in a separate test container, never in the production iCloud account, and has an `Operator-run:` acceptance step for its first iCloud write. Automated proofs use synthetic fixtures only.

**What these supersede, once shipped.** Q1, Q3, Q6 and Q7 are meant to replace three rules that hold today: file-only (ADR 0001, addenda GLB-1.47 and GLB-1.54), no re-sync (GLB-1.47: "a live address-book source stays out"), and add-only (GLB-1.47: an import "removes no label"; GLB-1.54 and the [GLB-2.00 spec](label-suggestions-unmatched.md): "labels are only added"). With them goes `--yes`, which both addenda allow (interpretation 4). The amendment of ADR 0001 that records this is the addendum GLB-3.00 there, with the same list.

## What does not change

- **Text isolation (ADR 0001).** What reaches the gate is an operator label under an identity, 1 to 40 characters of the label rule (`formats.is_label`), validated at the write and at every release. The gate still matches a label by the identity and never by a name.
- **The gate reads no address book.** `server.py`, the source registry, the read path and every MCP tool, resource and prompt are untouched. Contacts is read and written only by the sidecar, when the operator starts one of its commands in their Terminal (`label import`, `label suggest`, `contacts duplicates`, and `contacts check`, which only counts). The gate's process under launchd has no Contacts permission and no code that asks for one.
- **No MCP surface.** No tool reads, sets or lists a label other than as served today.
- **The safeguards of GLB-2.04 and GLB-2.11.** A held name is shown on a terminal only, checked against the label rule first, offered by a key on that one contact's line (`!` and a letter for a contact-chosen name), never in a bulk answer. A mail sender on no card is labeled by a typed label only; once that label has made a card, the card's name is what the operator edits, like any card's. A provider's display name is received and discarded when the address field is parsed.
- **No message content.** The sidecar still reads who, which way and when.
- **The ranking of `label suggest`** (contact days, the two-way rule, `--top`, the sections "on a card, not proposed" and "not on a card").
- **Never by name, in the sidecar either.** No card is joined to a gate identity, to another card or to a messenger contact because two names are alike.
- **The tiers of ADR 0007.** The test tier's user has no login session and no address book, so it cannot show the permission prompt or hold a test container. Every step of this spec that touches Contacts is therefore the operator's own, in their login on the mini, and is marked `Operator-run:`. A test container (below) is a container of fictional cards in that login; it is not the test tier.

## Terms proposed

To be added to `CONTEXT.md` with the first ticket that ships the behaviour, not before.

- **Card**: one contact as Contacts shows it. Cards the operator linked are one card (the framework's unified contact).
- **Card identity**: a phone number or a mail address on a card, in the gate's canonical spelling. The only kinds of identity that are ever written to a card.
- **Messenger-only identity**: an identity no card can hold: a WhatsApp LID, a Signal service ID, a device ID, an iMessage handle that is neither an E.164 number nor an address. It lives in the gate only.
- **Tie**: the gate's record that a messenger-only identity and a card identity belonged to the same one-to-one chat, as a store recorded it when the operator confirmed the label. It is what lets a rename of the card reach the LID. The ticket's word is "alias"; `CONTEXT.md` keeps that word away from labels, so this spec says tie.
- **Adopted card**: a card that has at least one identity with a label in the gate. Reconciliation is about adopted cards; a card the operator never confirmed is not labeled because it exists.
- **Helper**: the decision's word for the part of the sidecar that talks to Apple's Contacts framework. Below it is the **adapter**, one module; the commands around it are the sidecar.
- **Marker**: the dated mark on a card that the sidecar created (below). It says where a card came from and gives it no trust.
- **Reconciliation plan**: what a run would change in the gate, and in Contacts, shown before anything is written.
- **Test container**: a Contacts container that holds only the fictional cast, in which a writing ticket proves its writes.

## The helper

### Existing options

The research recorded on the ticket (2026-12-21) found no open-source duplicate merger for Contacts. Contactor, contacts-cli, node-mac-contacts and apple-contacts-mcp wrap the framework without duplicate handling; khard with vdirsyncer adds CardDAV sync with iCloud, with reported duplicate problems, and CardDAV is excluded by Q9. None of them offers what the sidecar needs together: a write confined to one named container, a fetch limited to named keys, and groups. Handing a third-party tool the whole address book with write access is also a wider trust than a hundred lines of our own. AppleScript against Contacts.app was considered too: it needs the Automation permission, starts the app and has no container control. So the helper is ours, and small.

### Language and packaging: PyObjC, adopted

| | Swift command-line binary | PyObjC module (adopted) |
|---|---|---|
| Toolchain | A second language; `swift build` on the mini (Xcode command line tools); a binary to install and keep in step with the checkout | The project's Python; three pinned wheels (`pyobjc-core`, `pyobjc-framework-Cocoa`, `pyobjc-framework-Contacts`) as an optional extra, macOS only |
| Checked on the factory nodes and in CI (Linux) | Nothing: it cannot be compiled or run there | Lint and type check of the adapter; everything above it runs against a fake |
| Process boundary | Hard: the Python package holds no Contacts code, and names cross a pipe | In-process: no second process, so no name is ever in a pipe, an argument or an environment |
| Permission prompt | Attributed to Terminal when started from it | The same |
| Restricted entitlements | Not available to an ad hoc binary | Not available either |

**Adopted: PyObjC** (open question 2, closed by the operator on 2026-12-22 after the probe), as `src/glovebox/contacts/`, with the framework imported in exactly one file (`contacts/framework.py`), lazily, behind a small interface (`Book`: read the cards, list the containers and groups, add cards, add a group, add members, delete a group). ADR 0005 asks for the smallest stack; the adapter cannot be tested on Linux in either language, so the rule is to keep it too thin to hold a decision: it turns framework objects into plain records and executes save requests it is handed, and every rule of this spec lives above it, where the fake `Book` proves it. The interface has **no way to change or delete a card**, and a test fails if `framework.py` names `updateContact` or `deleteContact`.

The probe (ticket 1) gave the operator no reason against it. What would still change it: a later ticket that finds a needed capability requiring a signed bundle. A Swift helper with a signature then becomes the option, and the interface above stays as the seam.

**Installation.** `.venv/bin/pip install -c constraints.txt -e ".[contacts]"` in the operator's checkout on the mini. Elsewhere the extra installs nothing, and a command that needs the book fails with one fixed line. The gate's modules never import `glovebox.contacts.framework`; a test over the import graph of `glovebox.server` proves it.

### Permission, and recovery

- **The prompt.** The first command that reads the book asks macOS for access. Started from Terminal.app, the request is attributed to Terminal, and macOS asks once whether Terminal may access the contacts. The grant is to Terminal, so every command started there can then read Contacts; the operator may switch it off again after a run (System Settings, Privacy & Security, Contacts).
- **Not over SSH.** A session with no window cannot show the prompt: the probe found access going from not determined to denied over SSH, with no dialog. The commands are run in Terminal.app on the mini (screen sharing counts).
- **Recovery.** Denied or switched off: enable Terminal under System Settings, Privacy & Security, Contacts. To be asked again: `tccutil reset AddressBook com.apple.Terminal`. The command names this in its fixed failure text.
- **Any status but full access fails closed.** Not determined after the request, denied, restricted, or a limited selection where the system offers one: the command prints one fixed line, reads no card, proposes nothing and exits 1. A part of the book is never reconciled.

The operator's report of the probe (ticket 1, macOS 27, 2026-12-22) adds: in Terminal the status started as not determined, the first dialog went unanswered for 60 seconds and timed out, and a second attempt after a reset was granted.

### What is read

Every card, live, at the start of each command; nothing is cached or written to disk. The fetch names its keys, and the framework refuses access to a key that was not fetched, so the bound is by construction: the given name, the family name, the organization name, the nickname, the phone numbers, the mail addresses, and the field that holds the marker. Never a photo, a postal address, a birthday, a URL, a social profile, an instant-message address, a related name, a phonetic name, a prefix, a middle name or a suffix.

The marker's field is the one place where more than a name or an address is fetched: the card's labeled dates, which hold whatever the operator, or the author of a shared card, entered there. The adapter looks for the label `added by Glovebox` and hands on its date or nothing; the other dates never leave that function and are never printed, logged, compared or kept. The note is never fetched.

### The marker, and what the probe found

The operator decided on 2026-12-21 that the marker is a fixed, dated note, `added by Glovebox 2026-12-21`. The probe (GLB-3.01, run by the operator on the mini in a test container, reported on 2026-12-22) found that the note cannot be written, and the operator adopted the fallback below (open question 1, closed). The marker is a date field of the card:

- the label is exactly `added by Glovebox`;
- the value is the date of the run, as a calendar date in UTC.

A card carries the marker when one of its labeled dates has that label and a real date as its value; its other dates, whatever their labels (the dates of a card it was merged with included), do not matter. On a card the sidecar creates, that date is its only labeled date. The sidecar never changes the dates of a card that exists.

**What the probe found.** The note write was refused with error code 134092, and the note read was not tried. A labeled date was written and read back with its label and its value intact, and it survived the operator's merge of two cards into one (the table in ticket 1).

**Verified against Apple's documentation (2026-12-21, `developer.apple.com/documentation/contacts`, pages "Accessing the contact store" and `CNContact.note`): reading or writing the note needs the entitlement `com.apple.developer.contacts.notes` on macOS 13 or later, and that entitlement requires Apple's permission.** An ad hoc command-line helper, in Swift or Python, cannot carry it. What a read of the note does without the entitlement was not tried, so the sidecar never fetches the note.

**The fallback, adopted by the operator on 2026-12-22 (open question 1, closed).** The note cannot be written, so the marker is a date field of the card with the custom label `added by Glovebox` and the date as its value: the same words and the same date, in a field the probe wrote and read back without that entitlement, visible in Contacts as a labeled date. The other ways were weighed and are not adopted: applying to Apple for the entitlement needs a paid developer membership, a signed bundle and Apple's approval; reading notes through AppleScript brings Contacts.app and the Automation permission into every run.

**The marker is no authority.** A third party can write the same words into a card they share. It is used for three things only: not to create a person twice after an interrupted run, to find a card whose label write failed, and to count what the sidecar added. A marked card that has no label is not adopted by its marker: it is listed in a section of its own and asked about one line at a time, never in a bulk answer ("The reconciliation plan").

### Containers, and the isolation of tests

- **One pinned container.** The sidecar's config names the container it may write to, by the identifier `glovebox contacts check` shows for it. There is no default: the framework's "default container" (`nil`) is never used, and a test proves that every save names a container. With no pin, or a pin that matches no container (the iCloud account signed out, the account removed), nothing is written and nothing is reconciled.
- **Config.** In the sidecar's own `0600` JSON, beside `gate_db` and `sources`:

  ```json
  "contacts": {"container": "IDENTIFIER", "test": false, "default_region": "DE"}
  ```

- **`glovebox contacts check`** prints the permission status and, per container, its name, type (local, CardDAV, Exchange), number of cards and groups and whether it is the system's default: counts and fixed words, no card. The identifiers are printed on a terminal only, with `--ids`, for the config.
- **A test container** is one the config marks `"test": true`. The sidecar then refuses to run if that container is the system's default or holds more than 50 cards, so that the iCloud container cannot be marked a test by mistake, and it confines **reads and writes** to it: the production cards are not even read. **The gate's database and the stores of a test run are synthetic too.** A test config names a scratch gate database made for the run and stores built from the fictional cast, and the sidecar refuses a `test` config whose `gate_db` holds an account of a live source kind: against the service's database every real label would be "on no card", and the plan would propose to remove it or to make a card of it. With both guards the output holds the fictional cast only and may go into a pull request. On the mini this is "On My Mac" (to be switched on in Contacts' settings if it is not shown) or a second account made for the purpose.
- **Production** is every container not marked so. Each writing ticket's first run against it is that ticket's `Operator-run:` step.
- **The group "Glovebox"** is the group of that name in the pinned container; it is created with the first card if it does not exist. Two groups of that name in the container are ambiguous: nothing is written.
- **Cards of other containers** are read like any other (Q3: all cards). A set of duplicates can be grouped only where its cards are in the pinned container (below).

### What the sidecar may write to Contacts

(Since GLB-4.03 there is one more, a change to a card that exists: the handover adds the marker's date, `docs/prd/contacts-sync.md`, "The narrow change to the no-update contract".) Exactly four things, each through one save request that names the pinned container: add a card (below), add a group it names itself (`Glovebox`, `Glovebox: duplicates N`), add a card to such a group, and delete a group named `Glovebox: duplicates N` (GLB-3.08: where Contacts refuses that deletion, as it did on the mini after cards of the group were merged by hand, error 134092, the cards are first taken out of that group in one more request, which changes no card, and the deletion is asked again). It never changes a card, never deletes a card, never merges or links, and never deletes the group `Glovebox` or a group the operator made. ([GLB-4.00](contacts-sync.md), planned, adds three narrow changes to a card that exists, "The narrow change to the no-update contract" there; none is built.)

## Label and identity mapping

### The label of a card

- The **given name** and the **family name**, each as the card holds it, joined by one space where both are there, the given name first. "As Contacts shows them" is read as "the fields as they are now", not as the display order: Contacts' setting for showing the family name first must not rename every contact (interpretation, see below).
- The **organization name**, only if both are empty.
- Never the nickname, a prefix, a middle name or a suffix. The **nickname** is matched by `--find`, like the name of a skipped card today: it finds the line and is never shown, offered or written.
- The label rule is applied to the result unchanged, in Unicode normal form C. A name that fails it (a bracket, a slash, an emoji, a space at an end, over 40 characters) is **never trimmed or rewritten**: the card's identities keep the labels they have, and the plan counts the card under "card name is no valid label". The fix is the operator's, in Contacts.
- Two cards with one name are two contacts with one label, as ADR 0001 says of any two contacts.

### Card to gate key

| On the card, or known to the gate | Gate key | Belongs to the card |
|---|---|---|
| A phone number in international form | E.164, by `label_import.number_identity` (the rules the vCard import uses) | directly |
| A phone number in national form | E.164 as the default region dials it (`suggest/numbers.py`), **for joining only** | a gate row under the rewritten number belongs to the card; a new label under it is written only by `label suggest`, and only where a source matched it, as today |
| A mail address | the canonical address, by `label_import.address_identity` | directly |
| A WhatsApp ID or device ID of a number (`15550101@s.whatsapp.net`, `15550101:12@s.whatsapp.net`) | the ID whole | by its number: a spelling of a number on the card. Written only where a store holds it |
| A LID, a Signal service ID | the ID whole, lower case | through a **tie** to a card identity of that card |
| An iMessage handle that is neither E.164 nor an address | the handle as `labels.contact_identity` spells it | never: it is messenger-only |

`default_region` moves into the config so that every command joins the same way; `--default-region` overrides it for a run, and the plan's first line names the region used. The plan counts the numbers in national form, since the durable fix is now to write them in international form in Contacts.

### Ties, and people who are only an ID

- **A tie is written with the label.** When the operator confirms a person in `label suggest`, the other IDs their chat records (the LID a map joins to the number, both keys of a Signal conversation, a sender ID) are labeled as today, and each messenger-only one is recorded with the card identity it was found beside. The tie is a fact a store recorded, never an inference.
- **A rename follows the ties.** At the next reconciliation, a messenger-only identity takes the label of the card that holds its tied identity.
- **A person with a hidden number and no address has nothing a card could hold.** No card is created for them: a card with a name alone could only ever be joined by its name, which is forbidden (interpretation, see below). Their label stays in the gate, set and changed by `label suggest` on its line or by `label add`, and reconciliation counts it under "in the gate only" and never proposes to remove it. When a store later ties the ID to a number, `label suggest` lists the join for confirmation, and from then on the card names it.
- **Private IDs go one way only.** A LID, a service ID or a device ID is never written to Contacts. A Contacts card identifier is never stored: not in the gate's database, the config or an output. It changes when cards are merged, and it differs between devices, so the join is computed again at every read from the identities alone.

### Joins that are not one-to-one

| Case | What the plan does |
|---|---|
| The operator merged or linked two cards | One card now holds the identities of both. Each identity takes the card's label: rename lines, confirmed like any other |
| An identity on two or more cards (a shared landline, or a duplicate) | It belongs to neither. It keeps the label it has, the plan lists it with the names of the cards, on a terminal, and points to `contacts duplicates`. `label suggest` asks about it one line at a time, as today |
| A messenger-only identity tied to identities on two cards (a contact who changed their number) | Ambiguous: it keeps its label, is listed, and the two cards are a set for `contacts duplicates` |
| A card identity that had a label from Contacts and is on no card any more | A removal line (below). The identities that belonged to the card through it go with it on the same line: the WhatsApp and device IDs of that number, and the messenger-only identities tied to it and to nothing else on a card |
| A tie whose card identity is on no card, where that removal was declined or the label's origin is the gate | The messenger-only identity keeps its label and is counted "in the gate only" |

## The reconciliation plan

`glovebox label import --config PATH` becomes the reconciliation: it reads Contacts and the gate's labels, and shows what would change. `label suggest` reads the same book, prints the same counts before its own plan and says to run `label import` where they are not zero; it changes no label that exists.

**Scope.** The adopted cards, and nothing else: a card becomes adopted through `label suggest` or `label add`, never because it is in the book (interpretation, see below).

**Lines.** One line is one card, or one identity where it has no card.

| Line | When | Asked |
|---|---|---|
| `new` | an identity of an adopted card has no label | in the bulk question |
| `rename (old → new)` | an identity's label is not its card's label | in the bulk question |
| `follows its card` | the label is already the card's, and its origin is the gate: with the confirmation the origin becomes Contacts. Counted, not listed | in the bulk question |
| `remove` | a card identity whose label's origin is Contacts is on no card, after a complete read | a question of its own |
| `new card` | a card identity whose label's origin is the gate is on no card | a question of its own |
| `added by Glovebox, no label` | a card carries the marker and none of its identities has a label (an interrupted run, labels the operator removed, or somebody else's card with those words) | one line at a time, never in bulk |
| kept as stored | shared between cards; tied to two cards; card name is no valid label; in the gate only | counted, nothing asked |

A proposed shape. The people are the fictional cast, and the second name of the rename, the LID and every count are invented:

```
contacts: iCloud (CardDAV, default container), 40 cards read, region DE
labels in the gate: 12 identities, last reconciled 2026-12-20T18:04Z with 40 cards

for people on a card (2 cards, 4 identities; 3 more follow their card):
 n1  new      Erin Stub           erin@example.test
 r1  rename   Bob Sample → Robert Sample
              +15550101, 15550101@s.whatsapp.net, 120…@lid (tie)
removals (1):
 x1  remove   Carol Placeholder   carol@example.test   on no card
new cards in "Glovebox" (1):
 c1  Dave Fixture   +15550103
added by Glovebox, no label (0)
kept as stored: 1 shared between cards, 0 tied to two cards, 2 card names that are no valid label, 3 in the gate only
numbers in national form: 4
```

- **Names on a terminal only.** Where standard input and output are not both a terminal, the plan is the counts (the first two lines, one count per section, the last two lines) and nothing is asked or written, in the gate or in Contacts. No name, identity or card leaves the terminal, and a failure is fixed text.
- **No `--yes`.** The flag is refused with a fixed line by every command that reads Contacts, from the first ticket that reads it. A run that nobody answers changes nothing, which also makes a scheduled sync impossible by construction (interpretation, see below).
- **Questions**, after the whole plan: `apply 1 new, 1 renamed, 3 that follow their card? [y/N/p]`, then `remove 1 label? [y/N/p]`, then `add 1 card to "Glovebox" in iCloud? [y/N/p]`, then each marked card without a label. `p` asks each line of that section. The questions of `label suggest` per person and per identity are its own, unchanged.
- **Decline.** Anything but a `y` leaves that section as it is, in the gate and in Contacts. Nothing is remembered: the same lines are in the next plan. That holds for a declined `new card` too: a label the operator wants to keep without a card is offered a card at every run, in a question that one `n` answers. The exit status is 1 when the operator was asked and confirmed nothing, as today.
- **A name from a card is shown as the label it would become.** A card whose name fails the rule is counted, and on a terminal its name is shown through `label_import.shown` (cut, and with unprintable characters escaped), as a skipped card's name is today.

**Synced names are not trusted because they are synced.** A card can be written by somebody else: a shared card the operator accepted, an account that syncs a directory, another device. The plan is the control: every `new` and every `rename` is a line the operator reads on the gate host before it is written, and a rename nobody made on purpose is visible as exactly that.

### A read that is not the whole book

A removal is the one change that a bad read could make wrongly, so it is proposed only after a **complete read**: full permission, the pinned container present, the enumeration finished without an error, and no fewer containers and not markedly fewer cards than the last confirmed reconciliation saw. The gate keeps, with the time of that reconciliation, the number of containers and of cards it read (two counts, nothing of a card). A read with fewer containers, or with more than a tenth fewer cards, proposes everything but removals and says so in one line; the operator who did delete that many cards runs `label import --fewer-cards` to be shown the removals. Otherwise:

| What happened | What the run does |
|---|---|
| Permission denied, restricted, limited or not determined | One fixed line, nothing read, nothing proposed, exit 1 |
| The pinned container is missing (iCloud signed out, the account removed) | The same: a missing account is never read as "every card was deleted" |
| No pin, or the pin names a container that `test` contradicts | The same |
| The enumeration stops with an error | The same; what was read is dropped |
| A container other than the pinned one is gone, or the account is still downloading after a new sign-in | Fewer containers or markedly fewer cards than last time: no removal is proposed (above) |
| The Mac has not yet synced a change made on the phone | Not detectable where the counts are close: the plan shows the Mac's copy. The sidecar starts no sync and claims none; the first line gives the number of cards read beside the number last time, and each removal is a line the operator reads |

### Stale plans and the writes

- **Stale plan.** After the last answer and before any write, the sidecar reads Contacts and the gate's labels again and computes the plan again. If it differs from the one that was shown, nothing is written anywhere: `the address book or the labels changed while the plan was open: run again`.
- **The gate's write is one transaction with preconditions.** Every line carries the label the identity had when the plan was made. The transaction checks each of them and applies all changes (labels added, changed and removed, origins, ties, the time and the two counts of the reconciliation) or none. Nothing is written to the gate outside such a confirmed transaction, a time included: a read the operator did not confirm leaves no trace.
- **Contacts first, then the gate.** The two stores share no transaction. New cards and their group membership go in one save request; the sidecar then reads the cards back by their identities and the marker, and only then writes the gate.
- **Recovery needs no journal.** Whatever is interrupted, the next run reads both stores and converges:

  | Interrupted | State | The next run |
  |---|---|---|
  | Before the save | nothing changed | the same plan |
  | The save failed, or saved only some cards | the gate unchanged; some cards exist, marked | lists the marked cards as `added by Glovebox, no label`, each to be confirmed, and proposes the others as new cards again where their label is in the gate |
  | After the save, before or during the gate's write | cards exist, the gate unchanged | the same. A messenger-only identity and its tie that were confirmed in the lost run are not on the card: they come back in the next `label suggest`, which the line says |
  | A card saved, its group membership not | the card is in the container, outside the group | says so in a count. The sidecar sets the membership at creation only and does not repair it, because a card outside the group may be one the operator took out; dragging it back is theirs |

- **No card twice.** A card is created only for a person none of whose card identities is on any card in the read made just before the save. A card an interrupted run created is found by that read.

### New cards

A card is created only for a person the operator confirmed in this run or labeled before (a `new card` line), and only with what was confirmed:

- **The name** is the confirmed label, split at its first space into given name and family name (a label with no space is the given name). Derived again, it is the same label, character for character; a test proves the round trip for every label the rule admits.
- **Phone numbers and mail addresses**: the E.164 numbers and canonical addresses of that candidate that a source recorded. Nothing derived that no source held.
- **The marker.**
- **Nothing else.** No LID, service ID or device ID, no message, no date of contact, no held name that was not the confirmed one, no display name of a provider.

The confirmed label of an unmatched identity may be a contact-chosen name the operator took by its `!` key. That is the "explicitly confirmed name" of the decision: it goes onto the card as the operator's choice, and from there to iCloud and the phone.

### Existing labels, and `label add`

Storage gets two additions (the shape is a proposal for the ticket, the facts are required): for each label its **origin**, `contacts` (written by a confirmed reconciliation from a card) or `gate` (everything else: `label add`, a label of before the cutover however it was made, a label for somebody who is only an ID), and the **ties**. The gate's read path reads neither.

- **Migration.** Every label that exists at the cutover has the origin `gate`. The first reconciliation shows each of them once: on a card with the card's label (`follows its card`, counted) or another (`rename`), and with the confirmation its origin becomes `contacts`; a card identity on no card (a `new card` line); messenger-only (kept). A messenger-only identity that was labeled before the cutover has no tie, so a rename does not reach it until `label suggest` next reads a store that ties it: that run lists the tie on the person's line and writes it with the operator's confirmation of that line, never by itself.
- **`label add`** stays a write to the gate alone and never opens Contacts. Its origin is `gate`. For an identity on a card, the next reconciliation proposes the card's name, since Contacts is authoritative: to rename somebody, edit the card. For a card whose name is no valid label, the label typed here is what stays. For a card identity on no card, the next plan proposes a card.
- **`label remove`** takes the label away. If other identities of the same card keep theirs, the next plan proposes it again as `new`; to stop naming somebody, remove the labels of all their identities, and the card is no longer adopted. A card the sidecar made is then listed as `added by Glovebox, no label` at every run, one line to skip, until the operator deletes the card or its marker in Contacts.
- **`label list`** shows the origin beside each label and the time of the last confirmed reconciliation (`never` before the first). This is what is offered for the optional last-read time of Q9: a read nobody confirmed writes nothing, so there is no time of one to show. It is not served to an agent.

## `glovebox contacts duplicates`

```sh
glovebox contacts duplicates --config ~/Documents/glovebox-sidecar/sidecar.json
```

- **Sets.** Two cards belong together when they share a normalised phone number or a canonical mail address (the mapping above, with the default region), or when the gate ties one messenger-only identity to identities on both (the reading of "messenger identity", see the interpretations). A set is everything connected that way, so three cards of which the first two share a number and the last two an address are one set, and each card is in one set only.
- **Shared identities are not duplicates.** A family's landline and a company's switchboard connect cards of different people. The sidecar cannot tell, and must not guess by name, so: a set of more than 5 cards is listed as a shared identity and gets no group, and for the others the operator decides, with `p`, set by set.
- **The plan.** On a terminal: each set under its number, with its cards' names and the reason for each connection (`same number`, `same address`, `same messenger identity`), and no number, address or ID; then how many groups of earlier runs are there. Elsewhere: the number of sets, of cards and of earlier groups, nothing else, and nothing is written or removed.
- **The groups.** After `remove 2 earlier groups and create 4 in iCloud? [y/N/p]`, each chosen set becomes a group `Glovebox: duplicates N`, N being the set's number in the plan (so a set that was skipped leaves a gap), in the pinned container, holding the set's cards of that container. A set with fewer than two cards there (the others are in another account) is listed and not grouped.
- **The plan-number rule (GLB-3.12).** N is the set's number **unless a kept group occupies that name**. A kept group is an earlier group that Contacts would not let the run remove (below). Such a group is never changed, and it must not keep the other sets from their groups: a set whose name a kept group holds is made under the **next free number**, the smallest number above its own that no kept group holds, no other set of this run keeps as its own and no group made in this run has taken. A set whose own name is free keeps it, so only the collision moves: with group 1 kept and sets 1 and 2 to make, set 2 is group 2 and set 1 is group 3. A number given to a group whose save fails is not used again in that run. The names stay reserved and unique (no two groups carry one name), the other limits are unchanged (the limit of 5 cards, the `y`/`p` confirmation, names on the terminal only, the lock, the pinned container, no card ever changed or deleted), and the run says what it did on a terminal: `set 1 made as Glovebox: duplicates 3` for each group made under another number than its set's. A set whose group was kept under `p` (the operator declined the removal of the earlier groups) is still not offered again, since its group is there.
- **A partial failure is counted as it is.** `removed R groups, created C groups`, then `K groups could not be removed (kept as it is)` and `U groups not made` only for the saves that failed, then the framework's error numbers. A set that is made under another number is **not** counted as not made. A rerun removes what it can (it asks for the kept group again, and may be refused again), makes the groups of the sets it finds now under the same rule, and ends in the same state: a group that stays stuck costs one line and one name, not a growing pile, and the number of earlier groups includes it until it is deleted by hand.
- **Reruns are safe, and every write is confirmed.** The names `Glovebox: duplicates N` are reserved, which the guide says: a group of that name is the sidecar's, whoever made it. A confirmed run removes every group of that name in the pinned container, then creates the groups of the sets it finds now. So the state after a confirmed run depends on the cards and the answers alone; a set the operator merged is gone and its group with it (the group that the merge left with one card is the "emptied" group of the decision); a set not yet merged gets its group again; a run that was interrupted is repaired by the next, except for a group that Contacts will not delete (below, "A group that Contacts will not delete"). `--cleanup` asks `remove 4 groups? [y/N]` and creates none. Without a `y` on a terminal, no group is removed.
- **Removing a group removes no card.** That is the property the test container proves first: the number of cards before and after is the same.
- **Never a merge.** The operator selects the cards of a group in Contacts and chooses "Merge Selected Cards". At the next `label import` the merged card's identities take its name.

### A group that Contacts will not delete: error 134092 (GLB-3.12)

**What was seen.** On the mini (the operator's run A6 of GLB-3.08 on release r1, commit `ee688ca`, reported in the operator's comment on that ticket on 2026-12-24; test container, scratch gate; this is the operator's report, not something the sidecar's tests or an agent observed): after one of two groups' pairs was merged by hand in Contacts, the removal of that pair's group (group 1) failed **even after the cards were taken out of it** (the emptying step of GLB-3.08), with error `134092`; the other group was removed; and the set that was left got no group, because its planned name was the kept group's (fixed by the plan-number rule above). The `--cleanup` of A7 was answered `n` by mistake and so **was not tested**. The same number was seen once before: on the probe's write of a note on a new card (GLB-3.01, 2026-12-22), which Apple's documentation puts behind the entitlement `com.apple.developer.contacts.notes` (above).

**The question.** Does a note on a manually merged card, and so the notes entitlement that an ad hoc helper cannot hold, explain the refusal? The hypothesis is only this: the merge keeps the notes of the cards it joins on the merged card (expected, and what case 2 relies on), a save that touches a member card (the group's deletion, or taking a card out of it) makes the framework look at the whole card, and without the entitlement it refuses. **The error code alone is not proof of it**: one number is the framework's answer to many failed saves, and it is seen for two unrelated operations. Another cause is as consistent with the one observation: the refusal is about what a merge leaves behind (a merged or linked card in a group) and has nothing to do with a note.

**What the sidecar does with notes.** Nothing. It never asks for the note key, never reads a note and never writes one, and none of its writes (a group, a card in a group, the removal of a group) names one. The investigation therefore changes no code path; it decides what the guide may say and what the operator does by hand.

**The controlled comparison (operator-run, `docs/environments.md`, "The note comparison").** One fictional pair per case, in the test container, a note typed by hand in Contacts where the case has one (fictional text of a word or two, never a real name or any real content), and nothing else varied. Each case is a group made by the command, the merge or not, the command again, and the `--cleanup` confirmed **while the merged card is still there**:

| Case | The pair | Merged by hand | A note on a card of the pair | Observed |
|---|---|---|---|---|
| 1 | two cards, no note | yes | no | not yet observed |
| 2 | two cards, one with a note | yes | yes | not yet observed |
| 3 | two cards, one with a note | no | yes | not yet observed |
| 4 | two cards, no note | no | no | in run A6 of 2026-12-24 the group of the pair that was not merged was removed (reported without a count of notes: whether any card there had one was not recorded) |

Case 4 is the control: a group of unmerged cards was removed by the command in the same container. Case 3 separates a note from a merge. What is reported for each: whether the rerun's group was removed (yes or no), whether the emptying step then made the removal pass (yes or no), the framework error numbers the run printed, the counts it printed, the card count before and after (only the merge may change it) and whether a group of the operator's own was untouched. **Never a note's content, a name, a number or an identifier.**

**How the result is read, and its limits.** Case 1 failing says the merge, not the note: the notes entitlement does not explain it. Case 1 passing and case 2 failing points at the note, which is still only a correlation in one container, one macOS version and one account type, and says nothing of a note on a card that is not merged unless case 3 fails too. Cases 1 and 2 both passing mean the refusal of A6 was not reproduced; that is a result, not a cure, and it is recorded as it is. Nothing here is proof of what the framework does internally, and nothing here tests iCloud (the first iCloud write is the operator's, after the merge, with the same reading).

**Safe recovery, whatever the cause.** A group that stays costs a name and a line in `earlier groups`; no card is at risk, because the command changes no card and a group's removal leaves its cards. (1) Do not rerun in a loop: a rerun asks for the removal again and makes the other sets' groups under free numbers, so it is safe, but it is not promised to clear the kept group. (2) Take the backup of `docs/environments.md` first (the gate's database; for Contacts itself, an archive from File, Export, Contacts Archive in Contacts.app, which is the operator's own step). (3) `--cleanup`, answered `y`, removes every group of the reserved names that Contacts allows and says in counts what stays. (4) Delete the group that stays **in Contacts by hand** (select it in the sidebar, Delete), then check that the card count is the same before and after. (5) Run the command again. Until then the stuck group can simply be left: it keeps its name, and the runs go on under other numbers.

## Reconciliation with the existing documents

- **ADR 0001.** The addendum GLB-3.00 records the decision, what it supersedes, why a label stays operator-authored and what is not claimed. It is marked planned, and a note at the GLB-1.47 paragraph points to it.
- **ADR 0003** forbids upstream mutation by the gate. Contacts is no source: nothing of it is served through the gate. The sidecar's four writes are the first writes of Glovebox outside its own database, and the addendum bounds them.
- **`docs/prd/gated-agent-data-layer.md`** says labels are "never taken from any source" and that operator configuration is local and never reachable through MCP. Both stay true: Contacts is the operator's own book, read by the operator's command, and every label is confirmed on the gate host.
- **`docs/prd/label-suggestions-unmatched.md`** (GLB-2.00) holds "labels are only added" and reads the people from a vCard. Both are superseded once shipped; its sections, safeguards and ranking stay.
- **ADR 0004.** No card and no name is stored outside the confirmed labels. The config gains a container identifier and no credential.
- **ADR 0007.** The test tier cannot hold an address book or show a prompt ("What does not change"). A test container is a part of the operator's own login, so every proof in one is the operator's run, and automated proofs use the fake.
- **`CONTEXT.md`** calls a sidecar "an offline command". With these tickets it also writes cards that the account then syncs; ticket 7 changes the definition to say so.

### Transition of the documents

Until a ticket ships the behaviour, each document keeps describing what is shipped and carries only a pointer to this spec. The ticket that changes the behaviour changes the text.

| Document | Now (this ticket) | Changed by | To |
|---|---|---|---|
| `docs/adr/0001-guarantee-and-non-claims.md` | addendum GLB-3.00, marked planned; a pointer at the GLB-1.47 paragraph | ticket 10 | the addendum's status becomes "shipped"; the GLB-1.47 and GLB-1.54 addenda are marked historical |
| `docs/contact-labels.md` | a note under the title | tickets 4 to 8, each for its command, as a section "Contacts (new)"; ticket 10 | ticket 10 removes "Importing labels from an address book", the `rm` line for the vCard and every `FILE.vcf`, and makes the new sections the guide |
| `docs/prd/gated-agent-data-layer.md` | a sentence at the operator-label bullet | ticket 10 | the bullet names Contacts as where a contact's label comes from |
| `docs/prd/label-suggestions-unmatched.md` | a status note | ticket 10 | the note says which parts are historical |
| `CONTEXT.md` | nothing | each ticket that first ships a term: 1 (test container), 2 (card, card identity), 3 (messenger-only identity, tie), 4 (adopted card, reconciliation plan), 7 (marker; "Sidecar" says that it writes cards); ticket 10 | in ticket 10, "Operator label", "Sidecar", "Unmatched identity" and "Below the cut" lose the vCard |
| `AGENTS.md` | nothing | each ticket, for the code it adds | |
| `docs/environments.md` | nothing | ticket 1 (the `contacts` extra, the test container); ticket 5 (the Terminal permission for the commands) | |
| `docs/architecture/*.json` | nothing (the map draws only what the code has) | ticket 5 or later, if a node is warranted | |

## Interpretations made while writing this spec

Each follows from the decisions but was not decided word for word, and each can be changed by a comment before its ticket starts.

1. **First name, then family name, whatever Contacts' display order is, and no middle name.** Otherwise a setting renames every contact.
2. **No card for a person who is only a hidden-number ID.** There is nothing to put on it but a name. This narrows "newly confirmed people on no card become new cards" to the people who have a number or an address.
3. **Reconciliation covers adopted cards only.** "Authoritative" is read as: for a person the operator named, the card decides the name and the identities. It is not read as: every one of 1,573 cards becomes a label. There is no way to label the whole book in one answer, which the vCard import had. (Amended by [GLB-4.00](contacts-sync.md), planned: it stands for labels, and after a one-time handover the adopted cards are also what Glovebox may add numbers and addresses to.)
4. **No `--yes`.** "Only operator confirmation permits gate changes", and a live source with `--yes` is a sync job. This takes away an option both commands have today. (Amended by [GLB-4.00](contacts-sync.md), planned: these commands still refuse `--yes`, and the sync job the operator now wants is a command of its own with a closed list of what it applies.)
5. **"Messenger identity" as a reason for a duplicate** is a messenger-only identity the gate ties to two cards. A WhatsApp ID that two cards' numbers spell is the same number and falls under the first reason.
6. **Removals are proposed, never automatic,** only for labels whose origin is Contacts, and not at all after a read with fewer containers or markedly fewer cards than the last (the tenth, and `--fewer-cards`, are proposals).
7. **A test container confines reads as well as writes, and needs a synthetic gate database,** so that its proofs hold the fictional cast only.
8. **The optional last-read time is the time of the last confirmed reconciliation,** in `label list` and the plan, not in `classification stats`, whose rows are accounts. A time for every read would be a write nobody confirmed.
9. **A marked card without a label is asked about, never adopted.** The marker is forgeable, so it buys a line, not a label. (Amended by [GLB-4.00](contacts-sync.md), planned: still never for its marker; a candidate card is labeled where the gate's own record says the sync offered it and the operator named it and moved it into `Glovebox`.)
10. **Small additions nobody asked for,** each to make a decision safe or usable: `contacts check` (to pin a container without guessing), `--cleanup` (the decision's "removes its emptied groups", without creating new ones), the limit of 5 cards for a duplicate set, and `default_region` in the config.

## Open questions for the operator

None is open. The operator closed both on 2026-12-22, on the report of the probe (ticket 1):

1. **Is the marker a date field labeled `added by Glovebox`?** Closed: yes. The note write was refused (error code 134092) and the read was not tried. A labeled date was written and read back with label and value intact, and it survived a manual merge of two cards into one ("The marker, and what the probe found").
2. **PyObjC and not a Swift binary?** Closed: PyObjC, for the reasons in "Language and packaging". The probe found no reason against it.

What the probe left untested: whether a save that fails part-way leaves nothing behind. Both failure cases it tried succeeded, so atomicity is untested, not proven.

## Tickets

In order. IDs are proposals. Every automated proof runs on the factory nodes with the commands of `AGENTS.md`, over a fake `Book` and the fictional cast, and never touches Contacts. A ticket marked **writes to Contacts** follows the rule of Q8: its writes are proved in a test container first, its config pins the container, and its first write to iCloud is an `Operator-run:` step of its own. An operator's report is counts and yes or no, never a name, a number or an identifier.

### 1. GLB-3.01 `Operator-run:` probe of the Contacts framework on the mini (writes to Contacts: a test container only)

- **Depends on:** nothing.
- **Builds:** `scripts/contacts_probe.py`, the `contacts` extra and the test-container guard (which ticket 5 reuses). The probe runs only against a container the operator names and that passes the guard, names that container in every save, and prints fixed words, yes or no, and counts.
- **Answers:** whether the prompt appears for a Python started from Terminal, and what happens over SSH; the statuses this macOS reports; the containers, their types, which is the default, whether a local one can be used beside iCloud; whether a note can be written and read back, and if not, how it fails; whether a labeled date can; whether one save request with cards and memberships is all or nothing when one part fails; whether deleting a group leaves its cards; how linked cards are read, and how a card is mapped to its container; and, after the operator merges two fictional cards by hand, whether the marker survives.
- **Proof:** unit tests of what the probe prints, over a fake; lint and type check.
- **Acceptance:** `Operator-run:` on the mini, in the test container, with the fictional cast; the answers are entered in this spec's ticket section as a table of yes, no and counts. Open questions 1 and 2 are then closed by the operator (closed on 2026-12-22, see "Open questions for the operator"). No write to iCloud in this ticket at all.

**Built (GLB-3.01).** `scripts/contacts_probe.py`, over `src/glovebox/contacts/probe_commands.py`, `probe.py` and `probe_model.py` (the commands, the steps and what is printed, tested over a fake), `probe_framework.py` (the PyObjC backend, the only file that imports the framework, lazily; it is not `contacts/framework.py`, which ticket 5 builds), the guard `src/glovebox/contacts/guard.py` and the `contacts` extra. The run is in `docs/environments.md`, "The Contacts probe". The probe's lines, and the answer each gives, as the operator reported the run on the mini on 2026-12-22 (numbers and words only, no identifier, name or raw output):

| Question | Probe line or lines | Answer |
|---|---|---|
| Does the prompt appear for a Python started from Terminal? | `status_before: not_determined`, `access_request_returned`, `status_after`, and the operator's sight of the dialog | Yes, on macOS 27. The status started as not determined. The first dialog went unanswered for 60 seconds and timed out; the second attempt, after a reset, was granted: full access (authorized) |
| What happens over SSH? | `session: ssh`, `access_request_returned`, `access_granted`, `status_after` | The framework was available, but access went from not determined to denied with no dialog (authorization denied, error 100) |
| Statuses this macOS reports | `status_before`, `status_after` | Not determined before the request, in both sessions. After it: authorized in Terminal (second attempt) and denied over SSH |
| Containers, types, the default, a local one beside iCloud | `containers`, `container_N_type`, `container_N_cards`, `container_N_groups`, `container_N_default`, `container_local_present`, `test_container_type`, `other_containers`, and that `run` passed the guard and saved in it (`guard`, `note_write` or `date_write`) | The guard passed and the probe saved in the test container. The cleanup of what the run made was exact: the container held 1 card and 0 groups before and after. The mini has two containers: one CardDAV, which is the default (1,575 cards and 1 group), and one local, which is not the default (1 card and 0 groups). The local one is usable alongside the CardDAV one |
| Can a note be written and read back; if not, how does it fail? | `note_write`, `note_write_failure`, `note_write_error_code`, `note_read`, `note_read_failure`, `note_card_found_without_note_key` | No. The write was refused with error code 134092; the read was not tried, so what a read does without the entitlement is not established |
| Can a labeled date? | `date_write`, `date_read`, `date_label_kept`, `date_value_kept` | Yes. It was written and read back with its label and its value intact |
| Which marker is usable (open question 1) | `marker_form`: `note`, `date_field` or `none` | `date_field` |
| Is one save with cards and memberships all or nothing when a part fails? | `atomic_unsaved_group_*`, `atomic_unsaved_card_*`: `save_failed`, `cards_left`, `groups_left`, `all_or_nothing` (`untested` if the part did not fail) | Untested, not proven. Both failure cases the probe tries succeeded, so no part failed and nothing is known about what a failed save leaves behind |
| Does one save with cards and memberships work, and how many members? | `membership_save`, `members_after_save` | Yes. The group held 2 members after the save |
| Does deleting a group leave its cards? | `group_delete`, `group_removed`, `cards_lost_by_group_delete`, `delete_group_keeps_cards` | Yes. Deleting the group lost 0 cards |
| How are linked cards read; how is a card mapped to its container? | `cards_raw`, `cards_unified`, `unified_equals_raw`, `container_of_card_found`, `container_of_card_is_the_test_container`, `container_of_unified_card_found`, `container_of_unified_card_is_the_test_container`, `reading_failure` | `cards_raw` and `cards_unified` count the whole test container, read after the probe's saves and before its group delete and cleanup: 8 raw and 8 unified, so the two counts were equal. The raw mapping lines cover only the two cards of the group save, and the unified ones cover the unified cards of the two fictional people the probe saved cards for. All of them mapped to the test container |
| After a merge by hand, how many records does the merged person have, and in how many containers? | `merge_result` (`one_record`, `linked`, `not_merged`), `merge_cards_raw`, `merge_cards_unified`, `merge_unified_container_count` | `merge_cards_raw` and `merge_cards_unified` count only the cards of the merged fictional person, not the container's totals. After the operator merged that person's two cards by hand there was 1 raw and 1 unified record (`one_record`), and the unified record was in 1 container |
| After a merge by hand, does the marker survive? | `merge_marker_survives_note`, `merge_marker_survives_date`, `merge_note_markers`, `merge_date_markers`, `merge_note_read` | On the merged person's one record, 1 date marker survived the operator's merge of two cards into one, and 0 note markers did |
| Is PyObjC enough (open question 2)? | the run itself: every line above came from PyObjC in a Python, started from Terminal (the SSH lines from an SSH session) | Yes. The operator adopted PyObjC |

### 2. GLB-3.02 The `Book` seam, the card record and the label of a card

- **Depends on:** nothing.
- **Builds:** the plain card record, the label derivation, the mapping of a card to gate keys (reusing `label_import` and `suggest/numbers.py`), the `Book` interface and its fake. `label import` and `label suggest` read their people through it, with the vCard reader as its one shipped provider: no behaviour changes.
- **Proof:** tests of the derivation (first and last, company only if both are empty, nickname never, nothing trimmed, the label rule, the hostile corpus in every field), of the mapping, and that the whole suite passes unchanged.
- **Acceptance:** the suite; the guide is untouched.

### 3. GLB-3.03 Origin, ties and a write with preconditions in the gate's database

- **Depends on:** nothing.
- **Builds:** the storage of origin and ties with a migration that gives every existing label the origin `gate`; one write that takes additions, changes, removals, origins and ties with the label each identity must still have, and the time and counts of the reconciliation, all or none; `label list` with the origin and that time.
- **Proof:** tests of the migration on a database of the present schema, of the all-or-none write against a concurrent `label add`, and that the gate serves exactly what it served (`tests/test_labels.py` and the hostile-corpus channels unchanged; the read path names neither addition).
- **Acceptance:** the suite. An existing production database opens and serves as before (the migration test is that proof).

### 4. GLB-3.04 The reconciliation plan, over the fake

- **Depends on:** 2, 3.
- **Builds:** the plan (every line and count of "The reconciliation plan"), the terminal rule, the questions, decline, the stale-plan check, the incomplete-read rules, `label add` and `label remove` as specified. Reached as `label import --contacts`, which refuses `--yes` and fails with a fixed line until ticket 5 provides a reader; `label import FILE.vcf` is unchanged.
- **Proof:** tests for each line kind; each row of the tables of joins and incomplete reads, and the rows of the recovery table that need no card save (those are ticket 7's); names never in a pipe (the hostile corpus in names, nicknames and organizations); a plan that goes stale writes nothing; running twice changes nothing the second time.
- **Acceptance:** the suite; the guide gains "Contacts (new)" marked as not yet usable.

### 5. GLB-3.05 The live reader, and `glovebox contacts check` (reads Contacts, writes nothing)

- **Depends on:** 1, 2, 4.
- **Builds:** `contacts/framework.py` reading with the named keys; the permission states and their fixed texts; the pin, with ticket 1's test-container guard and the refusal of a live gate database in a test config; `contacts check`.
- **Proof:** tests that the gate's import graph does not reach the adapter, that the adapter's interface has no card update or delete, of every permission status and container case over a fake framework; lint and type check of the adapter.
- **Acceptance:** `Operator-run:` on the mini: `contacts check` against the test container, then against the book (counts only); `label import --contacts` in the test container with the fictional cast and a scratch gate database, answered `n`; then against the book and the service's database, answered `n`, reporting the counts of the plan. Nothing is written in either.

### 6. GLB-3.06 `label suggest` on the live book, with ties

- **Depends on:** 4, 5.
- **Builds:** `label suggest --contacts` (which refuses `--yes`): the people come from the live book, the reconciliation's counts are printed first, ties are written with a confirmed person, an ID-only person stays in the gate, a tie that a store newly gives is listed on its person's line and written with that line's confirmation. A confirmed person on no card still gets a label in the gate only.
- **Proof:** the existing suggest tests run through the fake book as they do through a vCard; new tests for ties, for a rename reaching a LID, for an ID tied to two cards, and that the GLB-2.04 and GLB-2.11 safeguards hold (held names, `!` keys, typed-only mail senders, provider names discarded).
- **Acceptance:** the suite; `Operator-run:` one run in the test container with synthetic stores and a scratch gate database, then one on the book answered `n`.

**Built (GLB-3.06).** `label suggest --contacts --config PATH` (`suggest/command.py`, `suggest/ties.py`, `Access.write_contact_labels_with_ties`); the run is in `docs/environments.md`, "Suggesting from Contacts", and begins with a mode-0600 backup of the gate database (operator acceptance addendum, 2026-12-22). Readings the ticket did not spell out, each open to a comment:

1. **A label written by `label suggest` has the origin `gate`,** even for a person on a card: the next `label import --contacts` shows it as `follows its card` and confirming that makes it `contacts`. Only a confirmed reconciliation writes the origin `contacts`.
2. **No reconciliation is recorded.** The time and counts of the last reconciliation are the baseline of the removal rule, and a suggest run has read no whole reconciliation.
3. **A person on no card also gets ties,** to the number their IDs were found beside, which a card made later (ticket 7) will hold. An ID with no number has none.
4. **A tie a store newly gives is written with its person's line:** the bulk answer for a person within `--top`, else a line of its own asked `[y/N]` on a terminal only.
5. **The counts are printed on a pipe too,** as `label import --contacts` does (no name in them); the plan below them is `label suggest`'s own and prints as it always did, names included.

### 7. GLB-3.07 New cards for confirmed people (writes to Contacts)

- **Depends on:** 1, 4, 5, 6.
- **Builds:** the `new card` lines, also for the people `label suggest` confirms on no card; the marker in the form ticket 1 found usable; the `added by Glovebox, no label` lines; the group "Glovebox"; Contacts first and then the gate; the read-back; the recovery table; no card twice.
- **Proof:** over the fake: the round trip of the name; exactly the permitted fields on a card; no LID or service ID in any save; every row of the recovery table by failing the fake at each point; a second run creates nothing.
- **Acceptance:** `Operator-run:` in the test container, with a scratch gate database: confirm two fictional people, see two cards in "Glovebox" with the marker, interrupt a third and see the next run converge; `contacts check` with the production config gives the same card count for the production container before and after. Then **`Operator-run:` the first iCloud write**: one person, one card, seen on the iPhone, and the label served.

**Built (GLB-3.07).** `contacts/writer_api.py`, `writer.py` (PyObjC, the only file of the writes that imports the framework), `newcards.py` (the decisions), `suggest/cards.py` and the two commands' use of them; the run is in `docs/environments.md`, "Adding cards to Contacts", and begins with a mode-0600 backup of the gate database (operator acceptance addendum, 2026-12-22). The operator's addendum of 2026-12-22 says that GLB-3.01 did not test whether a failing Contacts save is all-or-nothing, and to prove it or design for partial saves. **This ticket designs for partial saves and proves that over the fake**; the probe's `atomic_*` lines (ticket 1) remain the operator's to run and change nothing here. Readings the ticket did not spell out, each open to a comment:

1. **One save for each card, not one request for all of them** (the spec's "New cards and their group membership go in one save request" gives way to the addendum): a card and its place in the group go in one save, the group in a save of its own, and the first failure stops the run, so that a failure leaves at most one card in an unknown state. Nothing is trusted to be atomic: the book is read **before** (a person on a card now gets none, so no card twice) and **after** (each card is looked for by its identities, its mark and its label: what is there decides, never what a save answered).
2. **If the cards are not all there, nothing at all is written to the gate** (the recovery table's "the gate unchanged"), also not the renames or removals confirmed in the same run: they come back in the next plan. A gate write that fails after the cards says that the cards stay, and the next run converges on them (the labels are there and the cards follow, or the cards carry the mark and no label and are listed line by line).
3. **A card is made for one number or address, not for a person.** In `label import --contacts` a `new card` line is one identity, so a person labeled under a number and an address gets two lines and two cards unless one is declined: they are not joined by the name. In `label suggest --contacts` a candidate has its identities, and its card holds the E.164 numbers and canonical addresses among them, plus the number the sources tie its IDs to (a LID joined by the map: held by a source, not derived).
4. **The card question of `label suggest --contacts` is one question, after the last label and tie question,** asked only for the people confirmed at a line of "not on a card" with a number or an address (`y`, `n`, or `p` for each); `q` and the end of the input before it stop it. A person who is only an ID gets none.
5. **The number or address a new card holds is labeled with the person too** (origin `gate`, as every label of `label suggest`), where the label was not confirmed under it (Bob's LID was; his number, which the map gave, was not): otherwise the next run would propose the person again, on his new card, to be labeled under it. In `label import --contacts` the labels the gate wrote for that number or address, and the IDs tied to it alone, take the origin `contacts` once the card is read back, so a second run proposes nothing.
6. **The group is made by its own save, found by listing again,** and two groups of that name, or none after the save, stop the run before any card. A card outside the group is counted, never put in again (the spec's row 4). The field labels of a new card's numbers and addresses are the framework's neutral `CNLabelOther`; the framework's call shapes are those of the probe and Apple's documentation, and the real writer's first run is the operator's.
7. **`marker_line` moved from `probe_model.py` to `marker.py`,** since the writer and the probe share it and the probe's modules are not to be loaded by the commands.

### 8. GLB-3.08 `glovebox contacts duplicates` (writes to Contacts: groups and their cleanup)

- **Depends on:** 1, 3, 5.
- **Builds:** the sets, the plan, the groups, the rerun rule, `--cleanup`. The reason `same messenger identity` needs ties, which exist on real data only once ticket 6 has run; the command does not wait for it.
- **Proof:** over the fake: sets from each reason and from a chain; a set over the limit gets no group; cards of another container; rerun after no merge, after a merge and after an interruption; nothing removed or created without a `y` on a terminal; no call that changes or deletes a card; names never in a pipe.
- **Acceptance:** `Operator-run:` in the test container, with a scratch gate database: two fictional pairs, groups created, one pair merged by hand in Contacts, the rerun leaves one group, `--cleanup` leaves none, and the number of cards changed only by the merge. Then **`Operator-run:` the first iCloud write**: the groups for the real book, one set merged, a rerun, and the card count reported before and after.

### 9. GLB-3.09 `Operator-run:` the cutover

- **Depends on:** 4 to 8.
- **Steps:** a copy of the gate's database is kept; `label import --contacts` on the book; the migration lines are read and confirmed (renames, new cards for the labels on no card); `label list` shows origins and the time; an agent finds a renamed contact by the new name; the counts go into the guide. Then the operator deletes the vCard export.
- **Proof:** none automated: it is the operator's run on real data, and its evidence is the counts.
- **Acceptance:** the counts of the plan before and after (a second run proposes nothing), and the operator's yes that the export is deleted.

### 10. GLB-3.10 Remove the vCard workflow

- **Depends on:** 9.
- **Builds:** `--contacts` becomes the only way and the flag goes; a `FILE` argument is refused with a fixed line, as `--yes` already is; `src/glovebox/vcard.py` and its tests go; the suggest tests' address books become fake books; the documents change as "Transition of the documents" says.
- **Proof:** the suite; a test that no module reads a `.vcf`; a search of the documents for `vcf` and `vCard` finds only what is marked historical.
- **Acceptance:** the suite, and the guide read end to end by the operator.

### 11. GLB-3.12 A stuck duplicates group must not block the other sets, and the merged-card group deletion (134092)

- **Depends on:** 8.
- **Builds:** the plan-number rule (a set whose name a kept group holds is made under the next free number, the run says so, and the failure counts are those of the saves that failed), and the controlled comparison of error 134092 with and without a note on a manually merged card ("A group that Contacts will not delete", above), its limits and the safe recovery.
- **Proof:** over the fake: a kept group holding the planned name, several kept groups, a stuck group met again by every rerun, a failed save beside a kept group, `--cleanup` confirmed with a group stuck, a declined run and piped output with a group stuck; the suite, lint and type check. No automated test touches Contacts.
- **Acceptance:** `Operator-run:` part A of `docs/environments.md` repeated in the pinned test container after a backup, then "The note comparison": a pair merged by hand, the rerun creates the other set under a free number even if group 1 stays, `--cleanup` confirmed before any manual recovery, the note cases compared, counts, error numbers and yes or no reported, cards unchanged except by the merge, unrelated groups untouched. No production write by an agent.

Tickets 2 and 3 can run beside ticket 1. Nothing that writes to Contacts starts before ticket 1 is answered.
