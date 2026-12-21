# Spec: Contacts.app as the source of truth for contact labels (GLB-3.00)

**Status: decided by the operator on 2026-12-21 (answers Q1 to Q10, through the admin); specified here; nothing is built.** Every command, option, table and file this document names is planned unless it is said to be shipped. What the code does today is in "What is shipped today" and in the [contact-labels guide](../contact-labels.md), which stays the description of shipped behaviour until the tickets at the end change it. Vocabulary follows `CONTEXT.md`. The code was read at `2e3dea2`. No session of this ticket read the operator's Contacts, and none of its tickets' automated proofs may.

## The problem

The guide tells the operator to export a selection of the address book as a vCard file, import or rank it, and delete the file. In practice the operator exports the whole book to disk for every run and deletes it by hand, a file with every contact's addresses and numbers. And the result does not flow back:

- A label the operator confirms for somebody on no card (a WhatsApp, Signal or iMessage contact, a mail sender) lives in the gate's database only. The phone never learns the name, and the next export does not hold it.
- A name the operator corrects in Contacts reaches the gate only through another export, and `label suggest` never changes a label that exists (it only adds).
- The last extraction showed duplicate cards, and nothing helps to clean them up. An identity that two cards share is dropped from both.

These are the operator's reports; nothing in the repository can check them.

## What is shipped today

Read at `2e3dea2`, so that the planned behaviour below is never mistaken for it.

| Area | Shipped |
|---|---|
| Address book | A vCard file (3.0 or 4.0) the operator exported, read by `src/glovebox/vcard.py`: `FN` (else `N`), `EMAIL`, `TEL`. `glovebox label import FILE.vcf` and `glovebox label suggest FILE.vcf --config PATH` |
| Label of a card | `FN` as the card spells it, never trimmed; one that breaks the label rule is skipped |
| Writes | `label import` adds and relabels after one confirmation (`--yes` skips it) and never removes. `label suggest` writes through `label_import.write_label_identities(..., insert_only=True)`: it only adds |
| Storage | `contact_labels (identity, digest, label)`; no record of where a label came from, when it was written, or which identities are one person |
| Contacts | No part of Glovebox reads or writes Contacts. ADR 0001 (addendum GLB-1.47) says a live address-book source stays out |
| Duplicates | A shared identity is listed by `label suggest` and named one line at a time; nothing touches the cards |

## What is decided (operator, 2026-12-21)

The numbers are the operator's questions; the wording is the ticket's.

- **Q1, Q2. Contacts is authoritative.** The operator edits, merges and links cards in Contacts, and the gate's contact labels are derived from the cards at the next read, subject to Q6. A newly confirmed person who is on no card becomes a new card in a group "Glovebox" of the operator's iCloud account, so that it syncs to the iPhone. The Mac mini has one account, about 1,573 cards and two groups (operator's report).
- **Q3, Q4. A small helper on the Mac mini uses Apple's Contacts framework** and reads all cards live. It recognises its own creations by a fixed, dated note. A new card holds the confirmed name, phone numbers, mail addresses and that marker, and nothing else: LIDs and Signal service IDs stay in the gate, and no message and nothing a sender wrote goes onto a card except a name the operator explicitly confirmed (ADR 0001).
- **Q5. `glovebox contacts duplicates`** groups cards that share a normalised phone number, a canonical mail address or a messenger identity, shows names and reasons on the terminal only, and puts each set into a temporary Contacts group "Glovebox: duplicates 1" to n. The operator merges with "Merge Selected Cards" in Contacts, and the sidecar removes its emptied groups afterwards. No automated merge or link (the admin found no framework API for either), and no card is ever deleted.
- **Q6. A reconciliation plan, and nothing without confirmation.** Missing identities and renames are shown as counts, with names on a terminal only. Only the operator's confirmation permits a change to the gate.
- **Q7, Q9, Q10. The vCard workflow is removed**, and the operator deletes the current export after the cutover. Every `label suggest`, `label import` and `contacts duplicates` reads Contacts live, on demand only: no CardDAV, no service, no scheduled sync. A label is the first and the last name as Contacts shows them, the company only if both are empty; a nickname is for `--find` only.
- **Q8. Implementation tickets follow this spec.** Every ticket that writes to Contacts (groups and their cleanup included) first proves its writes in a separate test container, never in the production iCloud account, and has an `Operator-run:` acceptance step for its first iCloud write. Automated proofs use synthetic fixtures only.

**What these supersede, once shipped.** Q1, Q3, Q6 and Q7 are meant to replace three rules that hold today: file-only (ADR 0001, addendum GLB-1.47: "a live address-book source stays out"), no re-sync (the same addendum), and add-only (`label suggest`, the [GLB-2.00 spec](label-suggestions-unmatched.md): "labels are only added"). The amendment of ADR 0001 that records this is the addendum GLB-3.00 there.

## What does not change

- **Text isolation (ADR 0001).** What reaches the gate is an operator label under an identity, 1 to 40 characters of the label rule (`formats.is_label`), validated at the write and at every release. The gate still matches a label by the identity and never by a name.
- **The gate reads no address book.** `server.py`, the source registry, the read path and every MCP tool, resource and prompt are untouched. Contacts is read and written only by the sidecar, when the operator starts one of the three commands in their Terminal. The gate's process under launchd has no Contacts permission and no code that asks for one.
- **No MCP surface.** No tool reads, sets or lists a label other than as served today.
- **The safeguards of GLB-2.04 and GLB-2.11.** A held name is shown on a terminal only, checked against the label rule first, offered by a key on that one contact's line (`!` and a letter for a contact-chosen name), never in a bulk answer. A mail sender on no card is labeled by a typed label only. A provider's display name is received and discarded when the address field is parsed.
- **No message content.** The sidecar still reads who, which way and when.
- **The ranking of `label suggest`** (contact days, the two-way rule, `--top`, the sections "on a card, not proposed" and "not on a card").
- **Never by name.** No card is joined to a gate identity, to another card or to a messenger contact because two names are alike.

## Terms proposed

To be added to `CONTEXT.md` with the first ticket that ships the behaviour, not before.

- **Card**: one contact as Contacts shows it. Cards the operator linked are one card (the framework's unified contact).
- **Card identity**: a phone number or a mail address on a card, in the gate's canonical spelling. The only kinds of identity that are ever written to a card.
- **Messenger-only identity**: an identity no card can hold: a WhatsApp LID, a Signal service ID, a device ID, an iMessage handle that is neither an E.164 number nor an address. It lives in the gate only.
- **Tie**: the gate's record that a messenger-only identity and a card identity belonged to the same one-to-one chat, as a store recorded it when the operator confirmed the label. It is what lets a rename of the card reach the LID.
- **Adopted card**: a card that has at least one identity with a label in the gate, or that carries the marker. Reconciliation is about adopted cards; a card the operator never confirmed is not labeled because it exists.
- **Marker**: the dated mark on a card that the sidecar created (below). It says where a card came from and gives it no trust.
- **Reconciliation plan**: what a run would change in the gate, and in Contacts, shown before anything is written.
- **Test container**: a Contacts container that holds only the fictional cast, in which a writing ticket proves its writes.

## The helper

### Existing options

The admin's research of 2026-12-21 found no open-source duplicate merger for Contacts. Contactor, contacts-cli, node-mac-contacts and apple-contacts-mcp wrap the framework without duplicate handling; khard with vdirsyncer adds CardDAV sync with iCloud, with reported duplicate problems, and CardDAV is excluded by Q9. None of them offers what the sidecar needs together: a write confined to one named container, a fetch limited to named keys, and groups. Handing a third-party tool the whole address book with write access is also a wider trust than a hundred lines of our own. AppleScript against Contacts.app was considered too: it needs the Automation permission, starts the app and has no container control. So the helper is ours, and small.

### Language and packaging: PyObjC, recommended

| | Swift command-line binary | PyObjC module (recommended) |
|---|---|---|
| Toolchain | A second language; `swift build` on the mini (Xcode command line tools); a binary to install and keep in step with the checkout | The project's Python; three pinned wheels (`pyobjc-core`, `pyobjc-framework-Cocoa`, `pyobjc-framework-Contacts`) as an optional extra, macOS only |
| Checked on the factory nodes and in CI (Linux) | Nothing: it cannot be compiled or run there | Lint and type check of the adapter; everything above it runs against a fake |
| Process boundary | Hard: the Python package holds no Contacts code, and names cross a pipe | In-process: no second process, so no name is ever in a pipe, an argument or an environment |
| Permission prompt | Attributed to Terminal when started from it | The same |
| Restricted entitlements | Not available to an ad hoc binary | Not available either |

**Recommended: PyObjC**, as `src/glovebox/contacts/`, with the framework imported in exactly one file (`contacts/framework.py`), lazily, behind a small interface (`Book`: read the cards, list the containers and groups, add cards, add a group, add members, delete a group). ADR 0005 asks for the smallest stack; the adapter cannot be tested on Linux in either language, so the rule is to keep it too thin to hold a decision: it turns framework objects into plain records and executes save requests it is handed, and every rule of this spec lives above it, where the fake `Book` proves it. The interface has **no way to change or delete a card**, and a test fails if `framework.py` names `updateContact` or `deleteContact`.

What would change the recommendation: if the probe (ticket 1) finds that a Python started from Terminal cannot get the permission, or that a needed capability requires a signed bundle, a Swift helper with a signature becomes the option, and the interface above stays as the seam.

**Installation.** `.venv/bin/pip install -c constraints.txt -e ".[contacts]"` in the operator's checkout on the mini. Elsewhere the extra installs nothing, and a command that needs the book fails with one fixed line. The gate's modules never import `glovebox.contacts.framework`; a test over the import graph of `glovebox.server` proves it.

### Permission, and recovery

- **The prompt.** The first command that reads the book asks macOS for access. Started from Terminal.app, the request is attributed to Terminal, and macOS asks once whether Terminal may access the contacts. The grant is to Terminal, so every command started there can then read Contacts; the operator may switch it off again after a run (System Settings, Privacy & Security, Contacts).
- **Not over SSH.** A session with no window cannot show the prompt. The commands are run in Terminal.app on the mini (screen sharing counts).
- **Recovery.** Denied or switched off: enable Terminal under System Settings, Privacy & Security, Contacts. To be asked again: `tccutil reset AddressBook com.apple.Terminal`. The command names this in its fixed failure text.
- **Any status but full access fails closed.** Not determined after the request, denied, restricted, or a limited selection where the system offers one: the command prints one fixed line, reads no card, proposes nothing and exits 1. A part of the book is never reconciled.

That a Python started from Terminal is attributed to Terminal, and which statuses this macOS reports, are from knowledge of macOS and are checked by ticket 1 before anything depends on them.

### What is read

Every card, live, at the start of each command; nothing is cached or written to disk. The fetch names its keys, and the framework refuses access to a key that was not fetched, so the bound is by construction: the given name, the family name, the organization name, the nickname, the phone numbers, the mail addresses, and the field that holds the marker. Never a photo, a postal address, a birthday, a URL, a social profile, an instant-message address, a related name, a phonetic name, a prefix, a middle name or a suffix.

The marker's field is the one place where more text than needed is fetched: a note holds whatever the operator, or the author of a shared card, wrote there. The adapter looks for the marker line and hands on a date or nothing; the rest of the note never leaves that function and is never printed, logged, compared or kept.

### The marker, and a documented obstacle

The decision is a fixed, dated note. Its exact form:

```
added by Glovebox 2026-12-21
```

One line of ASCII: the words `added by Glovebox`, one space, and the date of the run as a calendar date in UTC (`YYYY-MM-DD`). A card carries the marker when a line of its note is exactly that form with a real date; text above or below it (the operator's own notes, the notes of a card it was merged with) does not matter. On a card the sidecar creates, the note is that line and nothing else. The sidecar never changes the note of a card that exists.

**Verified against Apple's documentation (2026-12-21, `developer.apple.com/documentation/contacts`, pages "Accessing the contact store" and `CNContact.note`): reading or writing the note needs the entitlement `com.apple.developer.contacts.notes` on macOS 13 or later, and that entitlement requires Apple's permission.** An ad hoc command-line helper, in Swift or Python, cannot carry it. What macOS does to a process without it (refuse the fetch, hand back an empty note, or allow it) was not established here, since no session touched a Mac. So the marker as decided may not be buildable, and ticket 1 settles it on the mini, in a test container, before any other ticket depends on it.

**Fallback, proposed for the operator's yes (open question 1).** If the note cannot be read and written, the marker becomes a date field of the card with the custom label `added by Glovebox` and the date as its value: the same words and the same date, a field the framework reads without that entitlement, visible in Contacts as a labeled date. The other ways were weighed and are not recommended: applying to Apple for the entitlement needs a paid developer membership, a signed bundle and Apple's approval; reading notes through AppleScript brings Contacts.app and the Automation permission into every run.

**The marker is no authority.** A third party can write the same words into a card they share. It is used for three things only: not to create a person twice after an interrupted run, to adopt a card whose label write failed, and to count what the sidecar added. A marked card's name is confirmed like any other.

### Containers, and the isolation of tests

- **One pinned container.** The sidecar's config names the container it may write to, by the identifier `glovebox contacts check` shows for it. There is no default: the framework's "default container" (`nil`) is never used, and a test proves that every save names a container. With no pin, or a pin that matches no container (the iCloud account signed out, the account removed), nothing is written and nothing is reconciled.
- **Config.** In the sidecar's own `0600` JSON, beside `gate_db` and `sources`:

  ```json
  "contacts": {"container": "IDENTIFIER", "test": false, "default_region": "DE"}
  ```

- **`glovebox contacts check`** prints the permission status and, per container, its name, type (local, CardDAV, Exchange), number of cards and groups and whether it is the system's default: counts and fixed words, no card. The identifiers are printed on a terminal only, with `--ids`, for the config.
- **A test container** is one the config marks `"test": true`. The sidecar then refuses to run if that container is the system's default or holds more than 50 cards, so that the iCloud container cannot be marked a test by mistake, and it confines **reads and writes** to it: the production cards are not even read, and the output holds the fictional cast only and may go into a pull request. On the mini this is "On My Mac" (to be switched on in Contacts' settings if it is not shown) or a second account made for the purpose.
- **Production** is every container not marked so. Each writing ticket's first run against it is that ticket's `Operator-run:` step.
- **The group "Glovebox"** is the group of that name in the pinned container; it is created with the first card if it does not exist. Two groups of that name in the container are ambiguous: nothing is written.
- **Cards of other containers** are read like any other (Q3: all cards). A set of duplicates can be grouped only where its cards are in the pinned container (below).

### What the sidecar may write to Contacts

Exactly four things, each through one save request that names the pinned container: add a card (below), add a group it names itself (`Glovebox`, `Glovebox: duplicates N`), add a card to such a group, and delete a group named `Glovebox: duplicates N`. It never changes a card, never deletes a card, never merges or links, and never deletes the group `Glovebox` or a group the operator made.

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

`default_region` moves into the config so that all three commands join the same way; `--default-region` overrides it for a run, and the plan's first line names the region used. The plan counts the numbers in national form, since the durable fix is now to write them in international form in Contacts.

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
| A tie whose card identity is on no card any more | The messenger-only identity keeps its label and is counted "in the gate only" |
| A card identity that had a label from Contacts and is on no card any more | A removal line (below) |

## The reconciliation plan

`glovebox label import --config PATH` becomes the reconciliation: it reads Contacts and the gate's labels, and shows what would change. `label suggest` runs the same reconciliation for the cards it touches before it ranks.

**Scope.** The adopted cards. `label import --all` plans every card of the book instead, which is what importing a whole export does today, with the non-claim ADR 0001 already states for it (interpretation, see below).

**Lines.**

| Line | When | Default answer |
|---|---|---|
| `new` | an identity of an adopted card has no label | in the bulk question |
| `rename (old → new)` | an identity's label is not its card's label | in the bulk question |
| `remove` | a card identity whose label came from Contacts is on no card, and the read was complete | a question of its own |
| `new card` | a card identity with a typed label is on no card | a question of its own |
| kept as stored | shared between cards; tied to two cards; card name is no valid label; in the gate only | counted, nothing asked |

A proposed shape, with the fictional cast:

```
contacts: iCloud (CardDAV, default container), 1,573 cards read, region DE
labels in the gate: 212 identities, last reconciled 2026-12-20T18:04Z

for people on a card (3):
 n1  new      Erin Stub           erin@example.test
 r1  rename   Bob Sample → Robert Sample
              +15550101, 15550101@s.whatsapp.net, 98765432101234@lid (tie)
removals (1):
 x1  remove   Carol Placeholder   carol@example.test   on no card
new cards in "Glovebox" (1):
 c1  Dave Fixture   +15550103
kept as stored: 1 shared between cards, 0 tied to two cards, 2 card names that are no valid label, 9 in the gate only
numbers in national form: 14
```

- **Names on a terminal only.** Where standard input and output are not both a terminal, the plan is the counts (the first two lines, one count per section, the last two lines) and nothing is asked or written. No name, identity or card leaves the terminal, and a failure is fixed text.
- **No `--yes`.** The flag is refused on `label import` and `label suggest` with a fixed line. A run that nobody answers changes nothing, which also makes a scheduled sync impossible by construction (interpretation, see below).
- **Questions**, after the whole plan: `apply 1 new and 1 renamed? [y/N/p]`, then `remove 1 label? [y/N/p]`, then `add 1 card to "Glovebox" in iCloud? [y/N/p]`. `p` asks each line of that section. The questions of `label suggest` per person and per identity follow, unchanged.
- **Decline.** Anything but a `y` leaves that section as it is, in the gate and in Contacts. Nothing is remembered: the same lines are in the next plan. The exit status is 1 when the operator was asked and confirmed nothing, as today.
- **A name from a card is shown as the label it would become.** A card whose name fails the rule is counted, and on a terminal its name is shown through `label_import.shown` (cut, and with unprintable characters escaped), as a skipped card's name is today.

**Synced names are not trusted because they are synced.** A card can be written by somebody else: a shared card the operator accepted, an account that syncs a directory, another device. The plan is the control: every `new` and every `rename` is a line the operator reads on the gate host before it is written, and a rename nobody made on purpose is visible as exactly that.

### A read that is not the whole book

A removal is the one change that a bad read could make wrongly, so it is proposed only after a **complete read**: full permission, the pinned container present, and the enumeration finished without an error. Otherwise:

| What happened | What the run does |
|---|---|
| Permission denied, restricted, limited or not determined | One fixed line, nothing read, nothing proposed, exit 1 |
| The pinned container is missing (iCloud signed out, the account removed) | The same: a missing account is never read as "every card was deleted" |
| No pin, or the pin names a container that `test` contradicts | The same |
| The enumeration stops with an error | The same; what was read is dropped |
| The Mac has not yet synced a change made on the phone | Not detectable: the plan shows the Mac's copy. The sidecar starts no sync and claims none; the first line gives the number of cards read, and the operator runs it again later |

### Stale plans and the writes

- **Stale plan.** After the last answer and before any write, the sidecar reads Contacts and the gate's labels again and computes the plan again. If it differs from the one that was shown, nothing is written anywhere: `the address book or the labels changed while the plan was open: run again`.
- **The gate's write is one transaction with preconditions.** Every line carries the label the identity had when the plan was made. The transaction checks each of them and applies all changes (labels added, changed and removed, ties, the time of the reconciliation) or none.
- **Contacts first, then the gate.** The two stores share no transaction. New cards and their group membership go in one save request; the sidecar then reads the cards back by their identities and the marker, and only then writes the gate.
- **Recovery needs no journal.** Whatever is interrupted, the next run reads both stores and converges:

  | Interrupted | State | The next run |
  |---|---|---|
  | Before the save | nothing changed | the same plan |
  | The save failed, or saved only some cards | the gate unchanged; some cards exist, marked | adopts the marked cards (`new`), and proposes the others as new cards again |
  | After the save, before or during the gate's write | cards exist, the gate unchanged | adopts them: their labels are `new` lines |
  | A card saved, its group membership not | the card is in the container, outside the group | says so in a count; the membership is set at creation only and is the operator's to repair by dragging |

- **No card twice.** A card is created only for a person none of whose card identities is on any card in the read made just before the save. A card an interrupted run created is found by that read.

### New cards

A card is created only for a person the operator confirmed in this run or labeled before (a `new card` line), and only with what was confirmed:

- **The name** is the confirmed label, split at its first space into given name and family name (a label with no space is the given name). Derived again, it is the same label, character for character; a test proves the round trip for every label the rule admits.
- **Phone numbers and mail addresses**: the E.164 numbers and canonical addresses of that candidate that a source recorded. Nothing derived that no source held.
- **The marker.**
- **Nothing else.** No LID, service ID or device ID, no message, no date of contact, no held name that was not the confirmed one, no display name of a provider.

The confirmed label of an unmatched identity may be a contact-chosen name the operator took by its `!` key. That is the "explicitly confirmed name" of the decision: it goes onto the card as the operator's choice, and from there to iCloud and the phone.

### Existing labels, and `label add`

Storage gets two additions (the shape is a proposal for the ticket, the facts are required): for each label its **origin**, `contacts` (written by a confirmed reconciliation from a card) or `typed` (everything else), and the **ties**. The gate's read path reads neither.

- **Migration.** Every label that exists at the cutover is `typed`. The first reconciliation shows each of them once: on a card (its label is the same, or a `rename` line, and with the confirmation it becomes `contacts`); a card identity on no card (a `new card` line); messenger-only (kept; tied when `label suggest` next sees a store tie it).
- **`label add`** stays a write to the gate alone and never opens Contacts. Its label is `typed`. For an identity on a card, the next reconciliation proposes the card's name, since Contacts is authoritative: to rename somebody, edit the card. For a card whose name is no valid label, the typed label is what stays. For a card identity on no card, the next plan proposes a card.
- **`label remove`** takes the label away. If other identities of the same card keep theirs, the next plan proposes it again as `new`; to stop naming somebody, remove the labels of all their identities, and the card is no longer adopted.
- **`label list`** shows the origin beside each label and the time of the last reconciliation (`never` before the first): the optional last-read time of Q9, in the label commands. It is written with a confirmed plan, or by a complete read whose plan was empty, and is not served to an agent.

## `glovebox contacts duplicates`

```sh
glovebox contacts duplicates --config ~/Documents/glovebox-sidecar/sidecar.json
```

- **Sets.** Two cards belong together when they share a normalised phone number or a canonical mail address (the mapping above, with the default region), or when the gate ties one messenger-only identity to identities on both (the reading of "messenger identity", see the interpretations). A set is everything connected that way, so three cards of which the first two share a number and the last two an address are one set, and each card is in one set only.
- **Shared identities are not duplicates.** A family's landline and a company's switchboard connect cards of different people. The sidecar cannot tell, and must not guess by name, so: a set of more than 5 cards (`--max-set N`) is listed as a shared identity and gets no group, and for the others the operator decides, with `p`, set by set.
- **The plan.** On a terminal: each set with its cards' names and the reason for each connection (`same number`, `same address`, `same messenger identity`), never the number or address of a card in another set. Elsewhere: the number of sets and of cards, nothing else, and nothing is written.
- **The groups.** After `create 4 groups in iCloud? [y/N/p]`, each chosen set becomes a group `Glovebox: duplicates 1` to n in the pinned container, holding the set's cards of that container. A set with fewer than two cards there (the others are in another account) is listed and not grouped.
- **Reruns are safe.** The names `Glovebox: duplicates N` are reserved: the guide says so. Every run first removes every group of that name in the pinned container, then creates the groups of the sets it finds now, numbered from 1. So the state after a run depends on the cards alone; a set the operator merged is gone and its group with it; a set not yet merged gets its group again; a run that was interrupted is repaired by the next. `--cleanup` removes those groups and creates none.
- **Removing a group removes no card.** That is the property the test container proves first: the number of cards before and after is the same.
- **Never a merge.** The operator selects the cards of a group in Contacts and chooses "Merge Selected Cards". At the next `label import` the merged card's identities take its name.

## Reconciliation with the existing documents

- **ADR 0001.** The addendum GLB-3.00 records the decision, what it supersedes, why a label stays operator-authored and what is not claimed. It is marked planned, and a note at the GLB-1.47 paragraph points to it.
- **ADR 0003** forbids upstream mutation by the gate. Contacts is no source: nothing of it is served through the gate. The sidecar's four writes are the first writes of Glovebox outside its own database, and the addendum bounds them.
- **`docs/prd/gated-agent-data-layer.md`** says labels are "never taken from any source" and that operator configuration is local and never reachable through MCP. Both stay true: Contacts is the operator's own book, read by the operator's command, and every label is confirmed on the gate host.
- **`docs/prd/label-suggestions-unmatched.md`** (GLB-2.00) holds "labels are only added" and reads the people from a vCard. Both are superseded once shipped; its sections, safeguards and ranking stay.
- **ADR 0004.** No card and no name is stored outside the confirmed labels. The config gains a container identifier and no credential.

### Transition of the documents

Until a ticket ships the behaviour, each document keeps describing what is shipped and carries only a pointer to this spec. The ticket that changes the behaviour changes the text.

| Document | Now (this ticket) | Changed by | To |
|---|---|---|---|
| `docs/adr/0001-guarantee-and-non-claims.md` | addendum GLB-3.00, marked planned; a pointer at the GLB-1.47 paragraph | ticket 10 | the addendum's status becomes "shipped"; the GLB-1.47 and GLB-1.54 addenda are marked historical |
| `docs/contact-labels.md` | a note under the title | tickets 4 to 8, each for its command, as a section "Contacts (new)"; ticket 10 | ticket 10 removes "Importing labels from an address book", the `rm` line for the vCard and every `FILE.vcf`, and makes the new sections the guide |
| `docs/prd/gated-agent-data-layer.md` | a sentence at the operator-label bullet | ticket 10 | the bullet names Contacts as where a contact's label comes from |
| `docs/prd/label-suggestions-unmatched.md` | a status note | ticket 10 | the note says which parts are historical |
| `CONTEXT.md` | nothing | tickets 2, 3, 7, 8 (the terms above); ticket 10 ("Operator label", "Sidecar", "Unmatched identity", "Below the cut" lose the vCard) | |
| `AGENTS.md` | nothing | each ticket, for the code it adds | |
| `docs/environments.md` | nothing | ticket 5 | the `contacts` extra and the Terminal permission on the mini |
| `docs/architecture/*.json` | nothing (the map draws only what the code has) | ticket 5 or later, if a node is warranted | |

## Interpretations made while writing this spec

Each follows from the decisions but was not decided word for word, and each can be changed by a comment before its ticket starts.

1. **First name, then family name, whatever Contacts' display order is.** Otherwise a setting renames every contact.
2. **No card for a person who is only a hidden-number ID.** There is nothing to put on it but a name.
3. **Reconciliation covers adopted cards; `--all` covers the book.** "Authoritative" is read as: for a person the operator named, the card decides the name and the identities. It is not read as: every one of 1,573 cards becomes a label.
4. **No `--yes`.** "Only operator confirmation permits gate changes", and a live source with `--yes` is a sync job.
5. **"Messenger identity" as a reason for a duplicate** is a messenger-only identity the gate ties to two cards. A WhatsApp ID that two cards' numbers spell is the same number and falls under the first reason.
6. **Removals are proposed, never automatic,** and only for labels whose origin is Contacts.
7. **A test container confines reads as well as writes,** so that its proofs hold the fictional cast only.
8. **The last-read time** is in `label list` and the plan, not in `classification stats`, whose rows are accounts.

## Open questions for the operator

1. **If the probe finds that the note cannot be read or written without Apple's entitlement, is the marker a date field labeled `added by Glovebox`?** Recommended: yes. It keeps the words and the date, needs nothing from Apple, and the note is used if the probe says it works.
2. **PyObjC and not a Swift binary?** Recommended: yes, for the reasons in "Language and packaging", unless the probe finds a reason against.

Neither blocks tickets 1 to 3. Ticket 1 answers what both depend on.

## Tickets

In order. IDs are proposals. Every automated proof runs on the factory nodes with the commands of `AGENTS.md`, over a fake `Book` and the fictional cast, and never touches Contacts. A ticket marked **writes to Contacts** follows the rule of Q8: its writes are proved in a test container first, its config pins the container, and its first write to iCloud is an `Operator-run:` step of its own. An operator's report is counts and yes or no, never a name, a number or an identifier.

### 1. GLB-3.01 `Operator-run:` probe of the Contacts framework on the mini (writes to Contacts: a test container only)

- **Depends on:** nothing.
- **Builds:** `scripts/contacts_probe.py` and the `contacts` extra. It runs only against a container the operator names and that passes the test-container guard, and prints fixed words, yes or no, and counts.
- **Answers:** whether the prompt appears for a Python started from Terminal, and what happens over SSH; the statuses this macOS reports; the containers, their types, which is the default, whether a local one can be used beside iCloud; whether a note can be written and read back, and if not, how it fails; whether a labeled date can; whether a save without a named container can be made impossible at the adapter; whether one save request with cards and memberships is all or nothing when one part fails; whether deleting a group leaves its cards; how linked cards are read, and how a card is mapped to its container; and, after the operator merges two fictional cards by hand, whether the marker survives.
- **Proof:** unit tests of what the probe prints, over a fake; lint and type check.
- **Acceptance:** `Operator-run:` on the mini, in the test container, with the fictional cast; the answers are entered in this spec's ticket section as a table of yes, no and counts. Open questions 1 and 2 are then closed by the operator. No write to iCloud in this ticket at all.

### 2. GLB-3.02 The `Book` seam, the card record and the label of a card

- **Depends on:** nothing.
- **Builds:** the plain card record, the label derivation, the mapping of a card to gate keys (reusing `label_import` and `suggest/numbers.py`), the `Book` interface and its fake. `label import` and `label suggest` read their people through it, with the vCard reader as its one shipped provider: no behaviour changes.
- **Proof:** tests of the derivation (first and last, company only if both are empty, nickname never, nothing trimmed, the label rule, the hostile corpus in every field), of the mapping, and that the whole suite passes unchanged.
- **Acceptance:** the suite; the guide is untouched.

### 3. GLB-3.03 Origin, ties and a write with preconditions in the gate's database

- **Depends on:** nothing.
- **Builds:** the storage of origin and ties with a migration that marks every existing label `typed`; one write that takes additions, changes, removals and ties with the label each identity must still have, all or none; `label list` with the origin and the time of the last reconciliation.
- **Proof:** tests of the migration on a database of the present schema, of the all-or-none write against a concurrent `label add`, and that the gate serves exactly what it served (`tests/test_labels.py` and the hostile-corpus channels unchanged; the read path names neither addition).
- **Acceptance:** the suite. An existing production database opens and serves as before (the migration test is that proof).

### 4. GLB-3.04 The reconciliation plan, over the fake

- **Depends on:** 2, 3.
- **Builds:** the plan (every line and count of "The reconciliation plan"), the terminal rule, the questions, decline, the stale-plan check, the incomplete-read rules, `label add` and `label remove` as specified. Reached as `label import --contacts`, which fails with a fixed line until ticket 5 provides a reader; `label import FILE.vcf` is unchanged.
- **Proof:** tests for each line kind; each row of the tables of joins, incomplete reads and recovery; names never in a pipe (the hostile corpus in names, nicknames and organizations); a plan that goes stale writes nothing; running twice changes nothing the second time.
- **Acceptance:** the suite; the guide gains "Contacts (new)" marked as not yet usable.

### 5. GLB-3.05 The live reader, and `glovebox contacts check` (reads Contacts, writes nothing)

- **Depends on:** 1, 2.
- **Builds:** `contacts/framework.py` reading with the named keys; the permission states and their fixed texts; the pin and the test-container guard; `contacts check`.
- **Proof:** tests that the gate's import graph does not reach the adapter, that the adapter's interface has no card update or delete, of every permission status and container case over a fake framework; lint and type check of the adapter.
- **Acceptance:** `Operator-run:` on the mini: `contacts check` against the test container, then against the book (counts only); `label import --contacts` in the test container with the fictional cast, answered `n`; then against the book, answered `n`, reporting the counts of the plan. Nothing is written in either.

### 6. GLB-3.06 `label suggest` on the live book, with ties

- **Depends on:** 4, 5.
- **Builds:** `label suggest --contacts`: the people come from the live book, the reconciliation of the cards it touches runs first, ties are written with a confirmed person, an ID-only person stays in the gate, a join that a store newly gives is listed for confirmation. A confirmed person on no card still gets a typed label only.
- **Proof:** the existing suggest tests run through the fake book as they do through a vCard; new tests for ties, for a rename reaching a LID, for an ID tied to two cards, and that the GLB-2.04 and GLB-2.11 safeguards hold (held names, `!` keys, typed-only mail senders, provider names discarded).
- **Acceptance:** the suite; `Operator-run:` one run in the test container with synthetic stores, then one on the book answered `n`.

### 7. GLB-3.07 New cards for confirmed people (writes to Contacts)

- **Depends on:** 1, 4, 5, 6.
- **Builds:** the `new card` lines, the marker in the form ticket 1 found usable, the group "Glovebox", Contacts first and then the gate, the read-back, the recovery table, no card twice.
- **Proof:** over the fake: the round trip of the name; exactly the permitted fields on a card; no LID or service ID in any save; every row of the recovery table by failing the fake at each point; a second run creates nothing.
- **Acceptance:** `Operator-run:` in the test container: confirm two fictional people, see two cards in "Glovebox" with the marker, interrupt a third and see the next run converge; the card count of the production container is unchanged. Then **`Operator-run:` the first iCloud write**: one person, one card, seen on the iPhone, and the label served.

### 8. GLB-3.08 `glovebox contacts duplicates` (writes to Contacts: groups and their cleanup)

- **Depends on:** 1, 3, 5.
- **Builds:** the sets, the plan, the groups, the rerun rule, `--cleanup`, `--max-set`.
- **Proof:** over the fake: sets from each reason and from a chain; a set over the limit gets no group; cards of another container; rerun after no merge, after a merge and after an interruption; no call that changes or deletes a card; names never in a pipe.
- **Acceptance:** `Operator-run:` in the test container: two fictional pairs, groups created, one pair merged by hand in Contacts, the rerun leaves one group, `--cleanup` leaves none, and the number of cards changed only by the merge. Then **`Operator-run:` the first iCloud write**: the groups for the real book, one set merged, a rerun, and the card count reported before and after.

### 9. GLB-3.09 `Operator-run:` the cutover

- **Depends on:** 4 to 8.
- **Steps:** a copy of the gate's database is kept; `label import --contacts` on the book; the migration lines are read and confirmed (renames, new cards for typed labels); `label list` shows origins and the time; an agent finds a renamed contact by the new name; the counts go into the guide. Then the operator deletes the vCard export.
- **Acceptance:** the counts of the plan before and after (a second run proposes nothing), and the operator's yes that the export is deleted.

### 10. GLB-3.10 Remove the vCard workflow

- **Depends on:** 9.
- **Builds:** `--contacts` becomes the only way and the flag goes; a `FILE` argument and `--yes` are refused with fixed lines; `src/glovebox/vcard.py` and its tests go; the suggest tests' address books become fake books; the documents change as "Transition of the documents" says.
- **Proof:** the suite; a test that no module reads a `.vcf`; a search of the documents for `vcf` and `vCard` finds only what is marked historical.
- **Acceptance:** the suite, and the guide read end to end by the operator.

Tickets 2 and 3 can run beside ticket 1. Nothing that writes to Contacts starts before ticket 1 is answered.
