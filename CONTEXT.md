# Glovebox

A gated data layer for self-hosted AI agents. It serves mail, calendar and messenger data to agents as permitted fields only, so text an attacker wrote never reaches the agent's model.

Architecture map: docs/architecture/*.json (SeeCode specs, evidence-linked; rules in docs/architecture/README.md).

## Language

### Boundary

**Gate**:
The Glovebox service that sits between upstream sources and the agents' MCP clients; everything an agent learns about a source crosses it.
_Avoid_: Proxy, filter, firewall, sanitizer

**Text isolation**:
The property that no free-form string authored by a message sender, event organizer or chat participant reaches an agent's context. It says nothing about whether a classification is correct.
_Avoid_: Injection-proof, sanitization, immunity

**Permitted field**:
A value allowed to cross the gate: a closed-vocabulary enum, a bounded parsed number or timestamp (minute precision), a boolean, or a handle.
_Avoid_: Safe field, typed field, metadata

**Handle**:
A gate-generated opaque reference to an upstream entity (item, thread, conversation, sender, event, account). Stable per account, generated independently of content, and never dereferenced into an agent's context.
_Avoid_: ID, reference, pointer, upstream ID

**Operator label**:
A short name the operator gives a contact or an account on the gate host (`glovebox label add`, `glovebox label import` from the cards of Contacts, in a plan the operator confirms, `glovebox label suggest` from a plan the operator confirms, a card's name the operator takes, a **held name** they take by its key, or a label they type, for one line of the plan (a person it did not propose, an identity that two cards share, an **unmatched identity**), `glovebox account label`), served as `sender_label` and `account_label`. Operator-authored, so a permitted field; never taken from a source and null where the operator named nothing (ADR 0001, addendum). The `sender_label` filter finds a contact by the whole words of its label, ignoring case (addendum GLB-2.08), and searches nothing a sender wrote.
_Avoid_: Display name, nickname, alias (a sender's own name for themselves never crosses the gate)

**Messenger-only identity**:
An identity no Contacts card can hold: a WhatsApp LID, a Signal service ID, a device ID, an iMessage handle that is neither an E.164 number nor a mail address. It has a label in the gate's database only (GLB-3.03 stores what ties it to a card).
_Avoid_: Alias, private ID

**Tie**:
The gate's record (`contact_ties`: the tied identity and a card identity) that a messenger-only identity and a card identity belonged to the same one-to-one chat, as a store recorded it when the operator confirmed the label. Written with a confirmation: a reconciliation's (`Access.apply_reconciliation`), or the line of a person that `glovebox label suggest` confirms (`Access.write_contact_labels_with_ties`, GLB-3.06, which records no reconciliation); and, since GLB-4.04, by the Contacts sync with nobody asked, only a tie that a store's own record gives for an identity of an **adopted card** (a **hard link**, never an inference); dropped with the label of the tied identity, never read by the gate's read path. Each label also has an **origin**, `contacts` (written by a confirmed reconciliation from a card) or `gate` (everything else: `label add`, an import, every label from before origins), and the gate keeps the time and the counts of the last confirmed reconciliation; `glovebox label list --origins` shows them.
_Avoid_: Alias, link, mapping

**Answered**:
A permitted field of an item, `yes`, `no` or `unknown`: whether the operator wrote in the item's thread in a later minute than the item was received (in a group, any message of theirs counts). It is derived, not judged: the gate reads the operator's own messages as where and when (the thread handle and the sent minute; their text goes to the classifier alone, see **Commitment**, and is never kept), keeps them for the 30-day window, derives `answered` at every read and never serves them as items. `unknown` where the source does not deliver the operator's own messages, and where it says that some of them after the item may be missing (a bridge that was not listening, a message it could not read or fit): a message that is there is proof of `yes` anywhere, but `no` is claimed only where the source can vouch that there is none. A reply in another thread or on another channel leaves the item `no`. For mail the operator's own messages are those of the Sent folder (IMAP, found by its `\Sent` flag) or Sent Items (Office 365), read for the thread and the minute only; a reply and the message it answers share a thread by their `References` and `In-Reply-To` IDs (IMAP) or their conversation (Office 365), and a server whose Sent folder cannot be found or read leaves every item `unknown`.
_Avoid_: Replied, handled, done (the gate cannot know that the operator dealt with it another way)

**Commitment** (`by_me`):
What the quarantined classifier makes of one message of the operator's own: `commitment` (`yes`, `no` or `unknown`, whether the message promises something) and, for a `yes`, a due minute or `unknown`. The text is the operator's, and the output is a closed value and a timestamp, so nothing crosses the gate that an outsider wrote. Stored per message (the thread handle, the sent minute, the two values and a keyed digest that tells the message from another; never its text) for the 30-day window, and never an item. Read behind every incoming item, once, in the background. Whether the promise was kept is not tracked. The counterpart `of_me` is an incoming item with a reply or action wanted and a known deadline. `list_commitments` serves both directions while they are open (until 7 days after the due minute; an `of_me` one also closes when the item is **answered**), as handles, labels, `direction`, a due minute and `overdue`, never text.
_Avoid_: Promise, task, todo (the gate does not know the operator did it)

**Test container** (`docs/prd/contacts-source-of-truth.md`):
A Contacts container that holds only the fictional cast, in which a ticket that writes to Contacts proves its writes before any write to the operator's iCloud account. It is one the operator names, that is not the system's default container and holds at most 50 cards (`glovebox.contacts.guard`); the operator-run probe `scripts/contacts_probe.py` writes nowhere else. It is a part of the operator's own login on the Mac mini, not the test tier, whose user has no address book (ADR 0007).
_Avoid_: Test account (a container may be "On My Mac" and no account), sandbox

**Card**:
One contact of the operator's address book as the live book hands it over (`src/glovebox/contacts/card.py`): a plain record of its given, family and organization names, its nickname, its mail addresses and its phone numbers, and whether it carries Glovebox's mark (`marked`, no authority), as Contacts holds them (GLB-3.02, `docs/prd/contacts-source-of-truth.md`). Its label is the given and the family name joined by one space, the organization only if both are empty, never the nickname, in Unicode normal form C and never trimmed; a name that fails the label rule skips the card, it is not rewritten. The nickname is for `--find` only.
_Avoid_: Contact (an identity the gate holds a label for)

**Card identity**:
A phone number or a mail address on a card, in the gate's canonical spelling (`labels.contact_identity`; a number as E.164, in national form only as the default region dials it, for joining, and then marked as a guess). The only kinds of identity a card can hold; it is the key a label or a message source is joined by, never the name.
_Avoid_: Alias, handle (a **handle** is what the gate serves)

**Adopted card**:
A card with at least one identity that has a label in the gate. A reconciliation is about adopted cards only: a card the operator never confirmed is not labeled because it is in the book, and nothing is joined to a card by a name (GLB-3.04, `src/glovebox/contacts/plan.py`). A card that carries Glovebox's mark and has no labeled identity is not adopted by the mark: it is asked about, line by line.
_Avoid_: Linked card (the operator's merge in Contacts), imported card

**Marker**:
The dated mark `added by Glovebox YYYY-MM-DD` that the sidecar puts on a card it made (GLB-3.07, `src/glovebox/contacts/marker.py`): a note line, or a date field labeled `added by Glovebox` and holding the date of the run in UTC, as the config's `marker` says (the note needs an entitlement that a command started from Terminal cannot carry, so the date field is the default). It says where a card came from and gives it no trust, since anyone who shares a card can write the same words: it is used to find a card an interrupted run made, to read back that a card is there, and to count what the sidecar added. A marked card with no labeled identity is asked about, line by line, and never labeled for its marker; the one exception is a **candidate card** the sync made, which is labeled when the gate's **written record** says the sync offered it and the operator named it and moved it into `Glovebox`. Since the **handover** (GLB-4.03) the date field is also added to the operator's own adopted cards, as the one change the sidecar makes to a card that exists, and then says "Glovebox may add numbers and addresses to this card" rather than "Glovebox made it" (`contacts/updater.py`, through the Contacts application: the framework cannot save a card that carries a note).
_Avoid_: Tag, signature, provenance

**Handover** (`docs/prd/contacts-sync.md`, D9):
The operator's confirmed marking of their own **adopted cards**, by `glovebox contacts handover` (GLB-4.03): the mark `added by Glovebox` is added to the adopted cards of the pinned container that carry none, and a duplicates group is offered for each set of cards that share a number or an address when one of them carries the mark. On the terminal and by the operator's answer only, never by the sync, and it changes nothing of a card but that one date. From it on the mark says "Glovebox may add numbers and addresses to this card" (a **writable card**) and not only "Glovebox made it"; it is still no authority for a label. Taking a card back is deleting that date in Contacts. It can be run again and always asks.
_Avoid_: Initial sync, import, migration

**Writable card**:
A card of the pinned container that carries the **marker** and is adopted: the only cards a later release's sync may add a number or an address to. A card becomes one by the **handover**, or by being made by Glovebox, and stops being one when the operator deletes its date.

**Reconciliation plan**:
What `glovebox label import` would change in the gate, shown before anything is written: `new`, `rename`, `follows its card` (counted), `remove`, `new card` and `added by Glovebox, no label` lines, and the counts of what is kept as stored. Names are shown on a terminal only; elsewhere it is counts and nothing is asked or written. Each section is confirmed apart (anything but `y` declines and nothing is remembered), there is no `--yes`, and a plan that differs when it is computed again after the last answer writes nothing (GLB-3.04, `src/glovebox/contacts/reconcile.py`). A confirmed `new card` line makes its card in Contacts, and reads it back, before the gate is written (GLB-3.07).
_Avoid_: Sync

**Contacts sync** (`docs/prd/contacts-sync.md`):
The run of `glovebox contacts sync` (GLB-4.02): one read of the address book, then the renames, new identities, `follows its card` lines and bounded removals of **adopted cards** applied to the gate's labels with nobody asked, what is not safe to apply **held**, and the state recorded for `glovebox contacts status` and the tool `get_contacts_sync`. Since GLB-4.04 it also answers the **candidates** the operator named and, only where the config says `"sync": {"write_contacts": true}`, writes to Contacts: numbers a **hard link** ties to a person added to that person's **writable card**, **candidate cards** in `Glovebox: to confirm` and the duplicates groups of a conflict. The one thing the word "sync" is for: the sidecar's confirmed commands and the **reconciliation plan** are not it. Since GLB-4.05 launchd starts it every 15 minutes and at login (`--scheduled`; only such a run counts for the state `stopped`), a run is limited to 5 minutes by the process that starts it, which kills the worker that does the run and records `blocked` when it outlasts them, a run that finds the lock of the container held writes nothing, and the operator is told through an OpenClaw automation of their own, in counts, when the state is `held`, `incomplete_read`, `permission_lost`, `blocked` or `stopped`. A hold is answered on the terminal with `glovebox label import`.
_Avoid_: Import (that is the confirmed `label import`), reconciliation

**Hard link**:
A fact a store recorded that two identities are one account or one chat: a tie the gate holds, a WhatsApp LID the session's map joins to a number, the sender IDs of one one-to-one chat, a number an ID spells (GLB-4.04, `src/glovebox/contacts/hardlinks.py`). The only ground on which the sync joins anything, never a name; a closed list. The iMessage thread that joins a number and an address is not on it: no store is known to record one, so the sync adds numbers and never a mail address.
_Avoid_: Match, guess

**Candidate**:
A number or an address on no card and with no label, with which the operator had a two-way exchange inside 90 days, that the sync offers as a **candidate card** in the group `Glovebox: to confirm` (GLB-4.04, `src/glovebox/contacts/candidates.py`): at most 3 new cards in a run, at most 20 waiting. The operator confirms it in Contacts by typing the name and moving the card into `Glovebox`; the gate's **written record** is the authority, never the marker. A candidate the operator deletes is **declined** after two complete reads and never offered again.
_Avoid_: Suggestion, lead

**Candidate card**:
A card the sync makes for a **candidate**: no name at all (so that no placeholder can become a label), the number or address, the **marker** and the **hint**, nothing else.

**Hint**:
The **contact-chosen name** of a candidate (WhatsApp's `push_name`, else `business_name`) that passed the label rule unchanged, written to one related name labeled `name chosen by sender (Glovebox hint)` on a **candidate card** and nowhere else: not the gate, not an output, a log or a record. It is never a label (`card_label` reads the given name, the family name and the organization), and the sync removes it once the candidate is confirmed, declined or closed.
_Avoid_: Suggested name

**Written record**:
The gate's record of what the sync wrote to Contacts (`contacts_written`, GLB-4.04, `src/glovebox/written_record.py`): a keyed digest of the number or address, `candidate` or `addition`, and a state (`intended` before the save, `waiting`, `added`, `confirmed`, `closed`, `declined`). It tells "the operator took it out again" from "never offered", settles a run that died between its two stores, and proves a nameless card is the sync's after a restart. Digests only: no name, no card, no number.

**Held**:
A change the Contacts sync found and did not apply, because it is over a threshold (more than 5 removal lines in 24 hours, more than 10 renames in a run) or the read was not the whole book. It waits for the operator's answer on the terminal (`glovebox label import`), or, where only the day's threshold holds it, for the day to pass. Not the same as **held name**.
_Avoid_: Pending, queued

**Duplicate set**:
Cards of the address book that `glovebox contacts duplicates` takes to be one person: everything connected by a shared phone number (E.164, or national form read in the config's `default_region`), a shared mail address, or a messenger-only identity the gate ties to both (GLB-3.08, `src/glovebox/contacts/duplicates.py`). Never joined by a name. A set of more than 5 cards is a **shared identity** (a family's landline) and gets no group; a set with fewer than two cards in the pinned container is listed and not grouped. The command makes each other set a **reserved group**, and the operator merges its cards in Contacts.
_Avoid_: Duplicate contact, merge candidate (the command never merges)

**Reserved group**:
A group named `Glovebox: duplicates N` (a number) in the pinned container. The name belongs to `glovebox contacts duplicates` whoever made the group: a confirmed run removes every one and makes those of the sets it finds now, and `--cleanup` removes them and makes none. A **kept group** is one that Contacts would not let the run remove: it is never changed, and a set whose number it holds is made under the next free number. The only groups the sidecar ever removes, and removing one removes no card.
_Avoid_: Temporary group, duplicates folder

**Sidecar**:
An offline command of the operator's command line that stays out of the gate and runs only when the operator starts it, with one exception: since GLB-4.05 the **Contacts sync** is started by launchd, as a LaunchAgent of the operator's login (`deploy/launchd/glovebox.prod.contacts-sync.plist`, every 15 minutes and at login, `--scheduled`), which is the only thing a sidecar does on a schedule; it is a process of its own beside the gate's agent, and the gate gets no Contacts permission. Since GLB-3.07 it may also write: a confirmed person on no card is given a new card in the operator's Contacts (in the group "Glovebox" of the one container the config pins), which the account then syncs to the phone; since GLB-4.03 and GLB-4.04 it may also add the mark, numbers and addresses to a card that exists and take a hint off one, and nothing else, and no card is ever deleted, merged or linked. `glovebox label suggest` is one: it reads the metadata of the operator's own message sources (who, which direction, when; never text; and, for a WhatsApp chat under a LID, the LID map of whatsmeow's `session.db`, for those two columns only; and, on a terminal, the **held names** of those chats), ranks the people of Contacts by **contact days** (distinct channel and calendar day on which the operator wrote to the person, each scored `0.5 ** (age_days / 365)`), lists the people it did not propose and the **unmatched identities** that are on no card, and proposes operator labels that the operator confirms, or, one line at a time, takes from a card or a **held name** or types, on a terminal; after the write it counts, from the gate's database opened read-only, how many stored items each label it wrote matches, and the others as one total.
_Avoid_: Agent, worker, sync

**Unmatched identity**:
An identity (an address, a number or a messenger ID) that a messenger source recorded for a one-to-one chat in the window, or an address that mail was received from and that the operator wrote to (a **mail sender**, GLB-2.11: an address that looks like a newsletter or no-reply sender is hidden unless `--include-bulk`, and its label is only ever typed), and that belongs to no person of Contacts (a person is a card that could be read and whose name is a valid label; an identity that two cards share is on a card) and has no operator label. `glovebox label suggest` lists them, with the identities of one number as one candidate (a WhatsApp LID joined to its number through the LID map, a Signal conversation's number and `serviceId`), and the operator types the label, or, on a terminal, takes a **held name** the line offers. The identities of one chat are labeled together.
_Avoid_: Unknown contact, orphan

**Held name**:
A name a messenger store holds for a contact: from `wacli.db`'s `contacts` (`full_name`, `first_name`, `push_name`, `business_name`) and Signal Desktop's `conversations` (`name`, `profileName`, `profileFamilyName`, `profileFullName`). A hint on the operator's terminal and never an **operator label** by itself: checked against the label rule when read, and only a name that passes is shown, beside its source and its author (`your phone's contacts` or `chosen by the contact`); one that fails is hidden and the line says only that a name is held. Without a terminal (a pipe, a file, `--yes`) the stores are asked whether a name is held, never what it is. It becomes a label only by a key the operator presses on that one contact's line (a letter, or `!` and a letter for a **contact-chosen name**), or by a label they type, never in the bulk answer or under `--yes`; what is stored is then the operator's configuration (ADR 0001, addendum GLB-2.04). Offered on the lines of **unmatched identities** only.
_Avoid_: Display name, nickname, profile (the words of the messengers)

**Contact-chosen name**:
A **held name** the contact set for themselves (a WhatsApp push or business name, a Signal profile name). Attacker-writable text: the label rule does not make it safe, so the plan shows its author and gives it a key of its own, `!` and a letter, on that line only. The Contacts sync (GLB-4.04) reads one, for the single **candidate** it is about to make a card for, and writes it as the **hint** and nowhere else. The operator's own names (the phone's contacts, which a messenger copies) take a plain letter.
_Avoid_: Verified name, trusted name

**Below the cut**:
A person on a card of Contacts whom `glovebox label suggest` saw in a source (at least one **contact day**) and did not propose. The plan never uses the words without the reason: *eligible, ranked below `--top`*, or *not eligible* (fewer than 3 contact days, nothing received). An identity that two cards share is listed with them, under the name of each card, since the plan drops it from both. The operator names each line one at a time on a terminal; the bulk answer never writes one.
_Avoid_: Rejected, skipped (a skipped card is one that could not be read or has no valid name)

**Gateway-enforced read-only**:
Read-only access that holds because the gate exposes no write operation, even though the upstream credential could write. The opposite is provider-enforced read-only, where the credential itself cannot write.
_Avoid_: Read-only mode, safe mode

### Classification

**Quarantined classifier**:
The language model inside the gate that reads attacker-controlled text, holds no tools and no upstream credentials, and proposes only semantic fields that the gate validates.
_Avoid_: Summarizer, extractor, inner agent

**Semantic field**:
A permitted field whose value is a judgment of the quarantined classifier: topic, reply-needed, action-requested, deadline, item kind, urgency and, for an invoice, amount and currency, for an appointment request, proposed times. Always untrusted, never an authorization for an action.
_Avoid_: Label, tag, insight

**Pending**:
The classification status of an item the background classifier has not reached yet: its semantic fields are `unknown`, and a read never waits for it to change. Not `unavailable`, which says the classifier was asked and could not answer.
_Avoid_: Queued, processing, loading

**Topic**:
One entry of the operator-configured topic list, crossing the gate as its topic ID, or `other` / `unknown`.
_Avoid_: Category, label, folder

**Evaluation set**:
The labelled, fictional messages of `fixtures/classification_eval.json` with which the operator measures how well the classifier fills the semantic fields (`docs/classification-quality.md`). The threaded set `fixtures/classification_eval_threads.json` is the same kind of set whose messages carry the earlier messages of their thread. A _label_ here is the expected value of one field of one message; it is the evaluation's own term and never a semantic field or a topic.
_Avoid_: Test set, corpus (the hostile corpus is another thing: strings that test text isolation)

**Unknown**:
The value a field takes when the gate cannot produce a valid one, including when the quarantined classifier's output fails validation.
_Avoid_: Null, empty, error

### Parties

**Source**:
One kind of upstream data served through the gate: mail, calendar or a messenger at a specific provider.
_Avoid_: Integration, connector, backend

**Account**:
One of the operator's identities at a source, set up by the operator and referred to by an account handle.
_Avoid_: Mailbox, profile, tenant

**Operator**:
The person who runs the gate, configures accounts and topics, issues agent tokens and owns the upstream credentials.
_Avoid_: Admin, user, owner

**Agent**:
An AI agent that reads through the gate as an MCP client and is treated as exposed to prompt injection from everywhere else.
_Avoid_: Client, bot, assistant

**Agent token**:
A revocable credential the operator issues to one agent, scoped to specific accounts and read operations. It is not an upstream credential.
_Avoid_: API key, password, session
