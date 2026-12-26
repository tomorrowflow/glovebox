# Spec: Contacts leads: automatic sync and complete Glovebox cards (GLB-4.00)

**Status: decided by the operator on 2026-12-25 (the grilling answers recorded on the ticket); specified here; nothing is built. Open questions 1 to 4 were closed by the operator on 2026-12-26, each as proposed.** Every command, option, table, file and tool this document names is planned unless it is said to be shipped. What the code does today is in "What is shipped today", in the [contact-labels guide](../contact-labels.md) and in the [GLB-3.00 spec](contacts-source-of-truth.md), which this spec amends ("What this spec supersedes"). Vocabulary follows `CONTEXT.md`. The code was read at `08d5c04`. No session of this ticket read the operator's Contacts, a message store or the production host, and none of its tickets' automated proofs may. The numbers about the operator's book (112, 33, 11, 6, 1608) are the operator's reports.

## The problem

Contacts is authoritative since the cutover (GLB-3.09), and two things still stand between the operator and "my address book leads":

- **A change in Contacts reaches the gate only when somebody runs a command.** A renamed card, a number moved to another card, a deleted card: the gate keeps the old label until the operator opens Terminal on the mini, runs `glovebox label import --contacts`, reads the plan and answers it. The operator's words (2026-12-25): "Automatic sync, so my address book leads. I do not want a separate store to manage contacts."
- **The cards Glovebox made are incomplete.** `label import --contacts` makes a card for one number or address, not for a person (GLB-3.07, reading 3), and the writer has no way to change a card. A person the operator confirmed under a number, an address and a WhatsApp LID is one card with one number, and the other identities are labels in the gate alone. Nothing completes the card later.

## What is shipped today

Read at `08d5c04`, so that the planned behaviour below is never mistaken for it.

| Area | Shipped |
|---|---|
| Contacts to the gate | `glovebox label import --contacts --config PATH`: a reconciliation plan over the adopted cards, each section confirmed on a terminal, `--yes` refused, counts and nothing written off a terminal (`contacts/plan.py`, `contacts/reconcile.py`) |
| The gate to Contacts | A confirmed `new card` line, and the card question of `label suggest --contacts`: a new card in the group `Glovebox` of the pinned container, with the confirmed name, the numbers and addresses and the marker (`contacts/newcards.py`, `contacts/writer.py`). `glovebox contacts duplicates`: the groups `Glovebox: duplicates N` and their removal |
| Changing a card | Nothing can. `CardWriter` (`contacts/writer_api.py`) and `Framework` (`contacts/framework_api.py`) have no call that updates, deletes, merges or links a card, and `tests/test_contacts_framework.py` and `tests/test_contacts_writer.py` fail if an adapter names `updateContact` |
| When Contacts is read | When the operator starts a command in Terminal.app on the mini, and at no other time. The grant is to Terminal. Over SSH access is denied with no dialog (probe of GLB-3.01) |
| Storage | `contact_labels` with an origin (`contacts` or `gate`), `contact_ties`, and one `reconciliation` row (the time and two counts of the last confirmed reconciliation). Nothing records a run nobody confirmed |
| Notices | None. A read that fails is a line on the terminal of whoever ran the command |

## What is decided (operator, 2026-12-25)

The wording is the ticket's; the letters are the options the operator chose.

- **D1. Marked cards only.** Identities are added only to cards that carry the marker `added by Glovebox`. The operator's own cards are written only after the one-time handover of D9.
- **D2. The marker always counts.** A marked card stays writable after the operator edits or merges it. Every write to an existing card is add-only, numbers and addresses, and never changes or removes a field of the operator's.
- **D3. Unattended scope (C).** Without a confirmation the sync adds only numbers and mail addresses of a known person that a hard identifier link joins (a store tie such as a WhatsApp LID to a number on the card, an iMessage thread joining a number and an address), never by name. New people are never labeled unattended: they become candidates, and only where there is a real exchange (the operator answered, or a two-way thread).
- **D4. Confirmation in Contacts (C), with a hint.** The sync makes a candidate a card in a group `Glovebox: to confirm`, holding the number or address and the marker. The operator types the name in Contacts and moves the card to `Glovebox`; a named card there is confirmed and labeled. The name the sender chose for themselves is shown on the candidate card as a hint, in a clearly labeled field that is neither the name nor the note; the label always comes from the name the operator types, never from the hint.
- **D5. Runtime (A).** A LaunchAgent in the GUI session of `frogger` on the mini, every 15 minutes. Automatic login is already set up. First an `Operator-run:` probe must prove that the agent gets the Contacts permission and keeps it across a reboot and a virtualenv update; if it fails, a signed helper app (a login item with a change notification) is the fallback, decided then.
- **D6. Contacts to the gate.** Renames follow their card unattended. Removals (C) apply unattended only after a complete read (the incomplete-read guard of GLB-3.04) and only up to a threshold (proposal: 5 per run); a larger batch, or an incomplete read, is held for the operator's confirmation.
- **D7. Notices.** Through OpenClaw on the operator's usual channel, counts only, no names: held removals, an incomplete read, a lost permission, a stopped sync.
- **D8. Conflicts (A).** Glovebox never decides. A number on two cards keeps its last label, or none, and stays counted as shared. A hard link that points to another card than its label puts the cards involved into a group `Glovebox: duplicates N` (the GLB-3.08 mechanism) for the operator to merge or leave.
- **D9. Initial sync (B).** A one-time command (a) marks every adopted card of the operator (about 112 people) with the marker, once, so that the sync completes them add-only from then on; (b) puts the 11 people who have both a Glovebox card and a card of their own into duplicates groups; (c) leaves the 6 numbers and addresses that are in the gate only as they are. Its first iCloud write is an `Operator-run:` step with a gate backup first.
- **D10. One spec, five tickets, in order:** the permission probe; Contacts to the gate; the initial command; the gate to Contacts; the LaunchAgent. Each later ticket builds only on a proven one. If the probe fails, stop and grill the runtime again.

## What this spec supersedes, once shipped

Each line is a rule that holds today and stops holding when the named ticket ships, on purpose. Until then the documents that state it describe what the code does, and carry a pointer here.

| Rule today | Where it is stated | What replaces it | Ticket |
|---|---|---|---|
| "A reconciliation plan, and nothing without confirmation" | GLB-3.00 spec, Q6; ADR 0001 addendum GLB-3.00, "nothing a card says reaches the gate unattended" | For adopted cards, a rename, a `new`, a `follows its card` and a bounded removal are applied by the sync with nobody asked ("Contacts to the gate") | 2 |
| "On demand only: no CardDAV, no service, no scheduled sync" | GLB-3.00 spec, Q7, Q9, Q10; ADR 0001 addendum GLB-3.00, "no schedule; a read happens when the operator starts a command, and at no other time" | A LaunchAgent reads Contacts every 15 minutes. Still no CardDAV and no network read of an address book: the framework reads the Mac's copy | 5 |
| Interpretation 3: reconciliation covers adopted cards only | GLB-3.00 spec | Stands for labels: a card is still never labeled because it is in the book. What changes is who may be **written**: after the handover every adopted card of the pinned container carries the marker and is completed add-only, where D1 first said Glovebox-made cards only | 3 |
| Interpretation 4: no `--yes`, "a live source with `--yes` is a sync job" | GLB-3.00 spec; ADR 0001 addendum GLB-3.00 | `label import --contacts`, `label suggest --contacts` and `contacts duplicates` still refuse `--yes`. The sync job is a command of its own, `glovebox contacts sync`, with a closed list of what it may apply | 2 |
| Interpretation 9: a marked card without a label is asked about, never adopted | GLB-3.00 spec; ADR 0001 addendum GLB-3.00, "never labeled for its marker" | Still never labeled for its marker. A candidate card is labeled when the gate's own record says the sync offered it and the operator named it and moved it ("Confirming a candidate"); every other marked card without a label is asked about on the terminal as today | 4 |
| "The sidecar never changes a card"; "It never changes, merges, links or deletes a card"; "The sidecar never changes the dates of a card that exists" | GLB-3.00 spec, "What the sidecar may write to Contacts", "The marker"; ADR 0001 addendum GLB-3.00; `writer_api.py` | Three narrow changes to a card that exists, and no other ("The narrow change to the no-update contract"). Still no merge, no link, no deletion of a card | 3, 4 |
| "Every write is confirmed"; "Reruns are safe, and every write is confirmed" | GLB-3.00 spec, duplicates; guide, "New cards in Contacts" | The sync's own writes to Contacts are not confirmed one by one: an identity a hard link joins, a candidate card, a duplicates group for a conflict. The writes of the terminal commands stay confirmed | 4 |
| "Nothing is written to the gate outside such a confirmed transaction, a time included: a read the operator did not confirm leaves no trace" | GLB-3.00 spec, "Stale plans and the writes" | Every run of the sync records its time, its state and its counts, because a stopped sync can only be seen in a time that stopped moving | 2 |
| "No MCP surface" | GLB-3.00 spec, "What does not change" | Stands for labels. One read-only tool serves the state of the sync, as the way a notice reaches OpenClaw (open question 1, closed 2026-12-26) | 2 |
| "Nothing a sender wrote goes onto a card, with one exception: the name the operator confirmed" | ADR 0001 addendum GLB-3.00, "What goes onto a card" | A second exception: the hint on a candidate card (ADR 0001 addendum GLB-4.00) | 4 |
| Held names "on a terminal only"; in every other run "the store is asked for a flag in place of each name column" | ADR 0001 addendum GLB-2.04 | The sync reads a contact-chosen name for a candidate it is about to make a card for, and writes it to the hint field and nowhere else | 4 |
| A tie is "written only with a confirmation" | `CONTEXT.md`, "Tie"; GLB-3.00 spec, "Ties, and people who are only an ID" | The sync records a tie that a store gives for an ID of an adopted card, with nobody asked. Still a fact a store recorded, never an inference | 4 |
| "No card and no name is stored outside the confirmed labels" | GLB-3.00 spec, on ADR 0004 | The gate's database keeps keyed digests of numbers and addresses the sync wrote to Contacts or saw missing, of people the operator has not confirmed. Still no name and no card | 2, 4 |
| "A sidecar … runs only when the operator starts it" | `CONTEXT.md`, "Sidecar" | The sync is started by launchd | 5 |

## What does not change

- **Text isolation (ADR 0001).** What reaches the gate is an operator label under an identity, validated by the label rule at the write and at every release. A label is matched by the identity and never by a name. The hint never reaches the gate: it is not a label, is not stored in the gate's database, and no tool serves it.
- **Never by name.** No card is joined to an identity, to another card or to a messenger contact because two names are alike, attended or not. Two marked cards with one name stay two cards until the operator merges them.
- **The gate reads no address book.** `server.py`, the source registry and the read path import nothing of `glovebox.contacts`. The sync is a sidecar process of its own, started by launchd, and the gate's launchd service gets no Contacts permission and no code that asks for one (ADR 0003, ADR 0001).
- **The terminal commands.** `label import --contacts`, `label suggest --contacts`, `contacts duplicates`, `contacts check`, `label add`, `label remove` and `label list` behave as shipped, with the same questions, and refuse `--yes` where they do today; the one change is the lock they share with the sync ("The sync run"). They are also how the operator answers what the sync holds.
- **One pinned container, and the test container.** Every write of the sync is in the container the config pins; a `test` config confines reads and writes to the test container and refuses a gate database with a live account (`live.refuse_live_gate`). There is still no default container.
- **What a card may hold.** Numbers in E.164, canonical addresses, the marker, and on a candidate the hint. Never a LID, a Signal service ID or a device ID, never a message, a provider's display name or a date of contact.
- **No message content.** The sync reads who, which way and when, as `label suggest` does, through the same readers.
- **Private IDs go one way only**, and no Contacts card identifier is stored anywhere: the join is computed again at every read from the identities alone.
- **The tiers of ADR 0007 and the rule of Q8.** Every step that touches Contacts is the operator's, in their login on the mini. Every ticket that writes to Contacts proves its writes in a test container first, with a scratch gate database, and its first iCloud write is an `Operator-run:` step that begins with a mode-`0600` backup of the gate's database.

## Terms proposed

To be added to `CONTEXT.md` with the first ticket that ships the behaviour, not before.

- **Contacts sync**: the unattended run, `glovebox contacts sync`, started by launchd every 15 minutes. `CONTEXT.md` keeps the word "sync" away from the sidecar's confirmed commands and from the reconciliation plan; that stays right for them, and this is the one thing the word is for.
- **Hard link**: a fact a store recorded that two identities are one account or one chat ("Hard links"). The only ground on which the sync joins anything. Never a name.
- **Writable card**: a card of the pinned container that carries the marker and is adopted. The only cards the sync adds a number or an address to.
- **Handover**: the operator's one-time, confirmed marking of their own adopted cards, after which they are writable cards (D9).
- **Candidate**: a number or an address on no card and with no label, with which the operator had a two-way exchange, for which the sync makes a **candidate card** in the group `Glovebox: to confirm`.
- **Hint**: the name a sender chose for themselves (a **contact-chosen name**), on a candidate card, in a field of its own. Never a label.
- **Held**: a change the sync found and did not apply, because it is over a threshold or the read was not complete. It waits for the operator's answer on the terminal, or, where only the day's threshold holds it, for the day to pass.
- **Written record**: the gate's record of what the sync wrote to Contacts (a keyed digest and a state per identity). It is what lets "the operator took it out again" be told from "never offered".

## The sync run

```sh
glovebox contacts sync --config ~/Documents/glovebox-sidecar/sidecar.json
```

One run does everything below in this order and ends. It asks nothing, takes no `--yes` (there is nothing to skip), and prints **counts and fixed words only**, on a terminal too: no name, number, address or identifier is in its output or its log, and a failure is one fixed line. The proposed shape, with invented counts:

```
contacts sync: the default CardDAV container, 1608 cards read, complete
to the gate: 1 renamed, 0 new, 2 follow their card, 1 removed
held for you: 0 removals, 0 renames
candidates: 1 confirmed, 0 declined, 3 waiting, 0 named with no valid label
to Contacts: 1 number or address added, 1 candidate card, 0 duplicates groups
state: ok
```

1. **The lock.** The run takes the per-container lock of `contacts duplicates` (`GroupBook.exclusive`) for its whole length. If another command holds it, the run ends, writes nothing (no record either) and counts nothing; the next one is 15 minutes away, and a lock that is never free shows as `stopped`. A terminal command that confirms while a run holds the lock is refused as today (`Refusal.GROUPS_BUSY`), and `label import --contacts` and the card writers take the same lock from ticket 2 on. The lock's file is in `TMPDIR` today; it moves to the directory of the gate's database, because a job of launchd and a Terminal window need not share a temporary directory.
2. **The read.** The checks of the live reader, unchanged (`LiveReader.read`: the permission, the pin, the test guard, one whole read or a refusal), and with them what the sync needs beyond the unified cards: the cards of the pinned container as it stores them (`Framework.stored_cards`), its groups (`Framework.groups`) and the members of `Glovebox` and `Glovebox: to confirm`, which is a read the reader gains (identifiers, good within the run, none stored). Any status but full access is `permission_lost`; a missing pin, a missing container, an enumeration that fails or a framework that is not installed is `blocked`. In both cases nothing else happens in the run but the record of step 7.
3. **Contacts to the gate** ("Contacts to the gate", below).
4. **Candidates the operator answered** ("Confirming a candidate").
5. **The gate to Contacts**, only where the config says `"sync": {"write_contacts": true}` and the read was complete: hard links, additions to writable cards, conflicts, new candidate cards ("The gate to Contacts").
6. **The write to the gate** is one transaction with preconditions, `Access.apply_reconciliation` extended by the written records and the run's record: every line carries the label and the origin the identity had when the run read them, and a `label add` that landed in between makes the transaction fail whole. A failed transaction changes nothing in the gate and is tried again by the next run. For a label, Contacts is written first and read back, and only then the gate, as for new cards today. For the written record it is the other way round: the intent is recorded in the gate before the save ("The written record"), so that a run that dies between the two stores leaves a record that the next run can settle.
7. **The record of the run**: its time, its state and its counts ("Notices, and what the operator can see").

**A run that changes nothing writes nothing but that record.** Every part converges from what both stores hold, so a run that was killed at any point is repaired by the next, and two runs in a row leave the same state as one.

**Nothing is taken for gone on one read.** A number or an address counts as off its card, or a card as deleted, only when two complete reads in a row, at least 10 minutes apart, both miss it. The first read records it as missing (a keyed digest and the minute, in the gate's database); the second acts; a read that finds it again forgets it. This holds for a removal of a label and for a decline in the written record alike (interpretation 2). It costs the operator one more interval, and it keeps a card that the Mac's copy of the book lacks for a few minutes from losing its labels.

**The config** gains one section, in the sidecar's `0600` file:

```json
"sync": {"write_contacts": false}
```

`write_contacts` is false by default, so that a release that ships ticket 4 writes nothing to Contacts until the operator has done its `Operator-run:` step and switches it on. An unknown key is refused, as in `contacts`. The thresholds below are fixed in the code, not settings. The plist of ticket 5 starts the command with `--scheduled`, and only such a run counts for the state `stopped`: a run the operator starts by hand, as in tickets 2 to 4, never makes the sync look stopped afterwards.

## Contacts to the gate

The plan is `plan_reconciliation` as shipped, computed from the read and the gate's labels, origins and ties. What the sync does with each kind of line:

| Line of the plan | The sync |
|---|---|
| `rename` (an identity's label is not its card's label) | applied, unless this run has more than 10 rename lines: then all of them are held |
| `new` (an identity of an adopted card has no label) | applied |
| `follows its card` (the label is the card's, origin `gate`) | applied: the origin becomes `contacts` |
| `remove` (a label of origin `contacts` on a number or address on no card, with what belongs to it) | applied only after a complete read and within the threshold below; otherwise held |
| `new card` (a label of origin `gate` on a number or address on no card) | never: it stays a question of `label import --contacts` on the terminal. These are the 6 of D9 (c). A hard link may later add such an identity to a writable card |
| `added by Glovebox, no label` | never, except a candidate the operator confirmed ("Confirming a candidate"). The others stay a line on the terminal |
| kept as stored (shared between cards, tied to two cards, a card name that is no valid label, in the gate only) | nothing, as today. A number on two cards keeps the label it has, or none (D8) |

- **A name that is no valid label is never trimmed or rewritten.** The card's identities keep the labels they have, as today.
- **`label add` on an identity of a card** is renamed to the card's name by the next run, within 15 minutes, since Contacts leads. For a card whose name is no valid label the typed label stays.

### Removals: complete read, threshold, hold

- **A complete read** is the shipped rule and nothing weaker: no card that could not be read, no number in national form without a region, no fewer containers and not more than a tenth fewer cards than the baseline (`plan._withheld_reason`). After any other read every removal is held and the state is `incomplete_read`.
- **The baseline only rises by itself.** A complete run records the number of containers and cards it read where they are not lower than the baseline. Only a reconciliation the operator confirms on the terminal lowers it. So a book that shrinks slowly cannot walk the "tenth" down run by run.
- **Seen twice.** A removal line is due only when the previous complete read, at least 10 minutes earlier, missed the same number or address too ("Nothing is taken for gone on one read").
- **The threshold is 5 removal lines in any 24 hours**, this run's included. The operator's proposal was 5 per run; at 96 runs a day a per-run limit bounds very little, so it is read as a daily one (interpretation 2). The gate keeps, for 24 hours, the minute and the number of the removals the sync applied. Where this run's due lines, added to those, are more than 5, **none** of this run's is applied: a batch is held whole, never its first five.
- **Held** means: nothing is written for those lines, the run's record carries their count and the minute the hold began, and the state is `held`. Every later run finds the same lines and holds them again.
- **How a hold ends.** A batch of more than 5 never fits the threshold and waits for the operator. A smaller one that is held only because of what was applied earlier in the day is applied by the first run in which it fits again: the threshold is a rate, not a lock. A hold also ends when the lines are gone, because the cards came back or the operator answered.
- **The operator answers a hold on the terminal**, with the command that exists: `glovebox label import --contacts --config PATH` shows the lines with their names and asks `remove N labels? [y/N/p]` (and `--fewer-cards` after a read with markedly fewer cards). No notice and no agent can release one. A `y` removes the labels. An `n` changes nothing and the hold stays, as a declined section stays in every plan today: to keep a label whose card is gone, type it again with `label add`, which makes it the gate's own (origin `gate`), so that it is no removal line any more but the terminal's `new card` question. A held rename has no such way out: Contacts leads, so it stays held until it is applied or the cards change.

### Who wrote the name

**This is the control that goes away.** Until now the operator read every `new` and every `rename` on the gate host before it was written, and that reading was what made a synced name theirs. A card can be written by somebody else: a shared card the operator accepted, an account that syncs a directory, another device. From ticket 2 on, a name somebody else wrote into the card of an adopted person is the agent's `sender_label` for that person within 15 minutes, with nobody asked. What bounds it:

- only adopted cards, and candidates the sync itself offered: a card is still never labeled because it is in the book;
- the label rule, unchanged (1 to 40 letters, digits, spaces and `-_.'`);
- the identity decides whom a label names, never the name;
- more than 10 renames in one run are held (a setting, a sync mishap or a directory that renames many cards at once is not applied silently);
- the run's record counts what was renamed, and `label list --origins` shows every label.

None of these tells the operator's edit from another author's. The ADR 0001 addendum GLB-4.00 says so as a non-claim.

## The gate to Contacts

Runs only with `write_contacts`, only after a complete read, and only in the pinned container.

### Sources

The sync takes its message metadata from the `sources` of the sidecar's config, through the readers `label suggest` uses, and **only the local messenger stores: `imessage` and `whatsapp`** (with the LID map of `session.db`, under the bounds of the GLB-2.00 addendum). It reads no mail source and not Signal Desktop (interpretation 5): a mail read is a network login every 15 minutes and mail has neither a hard link nor a hint, and Signal Desktop needs the Keychain and is a one-off run by its own guide. Mail senders and Signal contacts stay with `label suggest` on the terminal. A source that fails is counted and the others carry on; with no source that could be read, this part does nothing.

### Hard links

A closed list. Each kind is a fact a store records, read by a reader that has a test over a synthetic store, and nothing is added to the list without a ticket:

| Kind | Fact | Read today |
|---|---|---|
| A tie the gate holds | `contact_ties`: a messenger-only identity and the card identity it was found beside, written with a confirmation | yes |
| WhatsApp LID to number | a row of `whatsmeow_lid_map` (`lid`, `pn`) | yes (`suggest/lid_map.py`) |
| The IDs of one one-to-one chat | the sender IDs of a WhatsApp chat's received messages (`Links.same_chat`) | yes |
| A number an ID spells | `15550101@s.whatsapp.net` and its device IDs are spellings of `+15550101` | yes (`plan.join_key`) |
| An iMessage thread joining a number and an address | **not established.** No reader records one today. Ticket 4 adds this kind only if the Messages database records the join as a fact of its own, one that does not come from Contacts' own grouping of handles by card, documented in `docs/imessage.md` from the schema the operator reports. If it does not, the kind is left out and the guide says so |

A link is used only where it is unambiguous by the rules `Links` has today: an identity that two stores tie to different numbers (`conflicting`), or that a store records for more than one chat (`ambiguous`), joins nothing.

**What follows if the iMessage kind is left out:** every other kind ends in a number, so the sync then adds numbers to cards and never a mail address. D3 names that thread as an example of a hard link; this spec cannot say from the repository that the store records it, and will not invent it. The operator accepted a sync that adds numbers only for that case (open question 4, closed 2026-12-26).

### What a hard link does

Let `I` be a messenger-only identity, and `K` a number or address a store ties it to.

| Case | The sync |
|---|---|
| `K` is on exactly one adopted card, and `I` has no label | labels `I` with the card's label (origin `contacts`) and records the tie. A write to the gate alone, and the first tie that no confirmation writes (interpretation 1): today `label suggest` asks before it records one |
| `I` belongs to a writable card (by a tie to one of its identities), and a store ties `I` to another `K` that is on **no card** | adds `K` to that card, reads it back, then labels `K` with the card's label and records the tie. This is the completion of D3 |
| The same, and `K` already has a label of another text | nothing is written: Glovebox does not decide which name is right (D8). Counted as a conflict |
| The same, and the card is adopted but not marked, or is in another container | nothing is written to Contacts. Counted as `not writable`: the handover, or the operator's own edit, is what completes that card |
| `I` belongs to one card and a store ties it to a `K` on **another card** | no label changes. The second tie is recorded, as a fact the store gave, so that the plan counts `I` under "tied to two cards" and renames it for neither, as it does today. The two cards are a conflict set and get a duplicates group ("Conflicts") |
| `K` was added by the sync before and is on no card now | never added again ("The written record") |

**Add-only, on a writable card, one card at a time.** An addition is one save for one card: the new number or address is appended, with the framework's neutral label, as a new card's are. The book is read afresh before the save (the card is looked for by its identities and must be exactly one card of the pinned container, marked, with `K` on no card), and again after it, and **what is there decides, never what a save answered**. A run changes at most 10 existing cards; the rest wait for the next run.

### Candidates

A **candidate** is an unmatched identity as `suggest/unmatched.py` builds it (the identities of one number are one candidate), that:

- has a number or an address a card can hold (a person who is only an ID gets no card, as today);
- is on no card and has no label;
- had a **two-way exchange** inside the last 90 days: at least one contact day (the operator wrote to it) and at least one message received from it. This is the reading of "the operator answered, or a two-way thread" (interpretation 6);
- is not in the written record ("The written record").

For each, best score first by the ranking of `label suggest`, at most **3 new candidate cards in a run** and at most **20 waiting** at once, counted as the written records in the state `waiting` (interpretation 7): the sync must not fill the operator's phone with unnamed cards in one night.

**A candidate card** is a new card in the pinned container, saved with its place in the group `Glovebox: to confirm` (found, or made by a save of its own and listed again; two groups of that name stop this part, as for `Glovebox`). It holds:

- **no name**: the given name, the family name and the organization are empty, so that Contacts shows the card by its number or address and there is no placeholder that could ever become a label (interpretation 8; if the probe shows that a card without a name cannot be saved or is hidden on the phone, the fallback is the organization `Glovebox to confirm`, which the label derivation then refuses by that exact text);
- the candidate's E.164 numbers and canonical addresses, as a new card has them today;
- the marker, dated by the day of the run in UTC;
- the hint, where there is one;
- nothing else.

### The hint

- **What.** A **contact-chosen name** of that candidate, as GLB-2.04 defines it: WhatsApp's `push_name` or `business_name` from `wacli.db`'s `contacts`. (Signal's profile names are contact-chosen too, but Signal Desktop is not a source of the sync.) Never a name from the operator's phone contacts, never a provider's display name, never a name a message renders. iMessage holds none.
- **The field.** A related name of the card (`contactRelations`), which Contacts shows as a labeled line of its own. Not the name, not the nickname (the reader fetches that, for `--find`), not the note (its write is refused, error 134092).
- **The label of the field**, exactly: `name chosen by sender (Glovebox hint)`.
- **The length rule.** The name is taken in Unicode normal form C and must pass the label rule unchanged: 1 to 40 letters, digits, spaces and `-_.'`. A name that fails is **not written at all**, never trimmed, cut or escaped, and the card has no hint. At most one hint is on a card: where both columns hold a valid name, the `push_name`.
- **Where it goes, and where not.** Read in memory for the one candidate a card is being made for, written to that field, and to nothing else: not the gate's database, not the run's output or log, not a notice, not a file, an argument or an environment. In every run that makes no candidate card the store is asked for no name column, as today.
- **Never a label.** `card_label` reads the given name, the family name and the organization. No code path reads a related name as a name, and the reader of the book never fetches related names at all: only the updater does, for the one card it takes a hint off, and inside one function, so that the other related names of that card (which are the operator's) never leave it.
- **Removed once confirmed.** When the candidate is confirmed, declined or closed ("Confirming a candidate"), the sync removes the entries with exactly that label, in a save of its own, and changes nothing else of the card. It looks for them on the card that holds the candidate's number or address and on the members of `Glovebox: to confirm` that hold no number or address of a `waiting` record (a card the operator took the number off), and on no other card. If the probe shows that this removal cannot be made safely, the fallback is that the hint is left for the operator to delete and is ignored for ever; the ADR addendum states whichever is shipped.

This is sender-written text on a card, in the operator's iCloud account and on their phone, by the operator's decision of 2026-12-25. It is the subject of the ADR 0001 addendum GLB-4.00.

### Confirming a candidate

The operator's act is in Contacts, on the Mac or the phone: **type the name, then put the card into the group `Glovebox`**. The sync then labels it. A candidate card is confirmed when all of this holds in a complete read:

1. the gate's written record says the sync offered one of its identities and it is still `waiting` (this, and not the marker, is the authority: somebody else's card with the marker's words is not in the gate's record);
2. the card carries the marker and is in the pinned container;
3. it is a member of the group `Glovebox`;
4. its name is a valid label (`card_label` and the label rule, unchanged).

Then, in the run's one transaction: the card's numbers and addresses get the card's label with the origin `contacts`, the record becomes `confirmed`, and the IDs a hard link ties to those numbers follow by the rule above. After the gate's write the sync takes the card out of `Glovebox: to confirm` if it is still in it (a membership of a group of its own name; no card changes) and removes the hint.

| What the operator did | The sync |
|---|---|
| Typed a name, did not move the card | waits. Counted as `waiting` |
| Moved the card, typed no name, or a name that is no valid label | waits. Counted as `named with no valid label`, and never trimmed |
| Typed a name and moved the card | confirmed, as above |
| Merged the candidate card into the card of somebody they named (an adopted card) | the number or address is now on that card and is labeled as a `new` identity of it, by "Contacts to the gate"; the record becomes `confirmed` and the hint is removed. This is how the operator says "this is somebody I already have", without any name being compared |
| Merged it into a card that is not adopted | the merged card has a name, the marker and the candidate's number or address, so it is the first row: it waits until the operator moves it into `Glovebox`, and is then confirmed with every number and address it holds |
| Labeled the number or address on the terminal meanwhile (`label add`, `label suggest`) | the record becomes `closed`, the hint is removed, and the label is the terminal's: the card is adopted and follows the rules of every adopted card |
| Deleted the candidate card, or took the number or address off it | **declined**, once two complete reads have missed it: the record becomes `declined`, and the sync never offers that identity again |
| Nothing | the card waits, for as long as the operator likes. It counts toward the 20 |

A declined person can still be named on the terminal, with `label suggest --contacts` or `label add`.

### Conflicts

D8: Glovebox never decides. Where a hard link joins identities on two or more cards of the pinned container, the sync makes one group `Glovebox: duplicates N` holding those cards, under the next free number (the rule of GLB-3.12). It changes no label and no card.

- **No second group for a set that has one.** A set of which a reserved group already holds at least two cards gets no group. The handover uses the same rule.
- The set limits of `contacts duplicates` hold: more than 5 cards is a shared identity and gets no group, and fewer than two cards in the pinned container get none.
- **The sync never removes a group.** Removing reserved groups stays with `contacts duplicates` and its `--cleanup`, on the terminal, which also still makes the groups for every other kind of set (a shared number, a shared address).
- **The group is the record.** After a merge the conflict is gone and the group is the operator's to clean up with `--cleanup`. To leave two cards apart, leave their group where it is: a group that is deleted while the conflict stands is made again, by the next run of the sync, or by a confirmed `contacts duplicates`, which removes every reserved group and then makes this one again itself, since the tie to both cards is one of its sets. This is the one place where the sync repeats itself, and the guide says so (interpretation 9).

### The written record

The gate's database keeps, for every number and address the sync writes to Contacts, the keyed digest the gate already computes for an identity (`contact_labels.digest`; never the number or address itself, and never a name), what it is written as (`candidate` or `addition`) and a state. The sync compares it with the book by computing the same digest for each number and address of a card. The gate's read path reads none of it.

| State | Meaning | Next |
|---|---|---|
| `intended` | recorded in a transaction of its own **before** the save to Contacts | the next read settles it: on a card as the sync would have written it, `waiting` or `added`; on no card, the save is tried again. Never `declined` from here: nothing shows that the operator ever saw it |
| `waiting` | a candidate card is there, and no label | `confirmed`, `closed` or `declined` |
| `added` | an addition is on its card and labeled | `declined` if the operator takes it off |
| `confirmed` | the operator named the candidate and it is labeled | final |
| `closed` | the number or address got its label another way | final |
| `declined` | two complete reads in a row found it on no card | final: the sync never writes it again |

**The sync writes an identity to Contacts at most once.** A record that is `declined` is what keeps it from putting back, every 15 minutes, what the operator deletes. Because the intent is recorded first, a run that dies after the save and before the gate's write leaves an `intended` record and a card, which the next run joins; it never leaves a card that no record knows. An incomplete read declines nothing.

## The narrow change to the no-update contract

Today nothing can change a card. The sync and the handover need exactly three changes to a card that exists, and the interface gets these and no fourth:

| Operation | Fetches (and may therefore change) | Does | Used by |
|---|---|---|---|
| add identities | the card's phone numbers and mail addresses | appends numbers and addresses that are not on the card; removes and reorders none | the sync, on a writable card |
| add the marker | the card's labeled dates | appends one date labeled `added by Glovebox`; refuses a card that has one; changes and removes no other date | the handover |
| remove the hint | the card's related names | removes the entries labeled exactly `name chosen by sender (Glovebox hint)`; every other related name stays | the sync, on a card that holds a hint |

- **A module of its own.** `contacts/updater_api.py` is the protocol (`CardUpdater`) and `contacts/updater.py` its PyObjC implementation, the fourth file that imports the framework, loaded lazily and only when a card is to be changed. The walls stay where they are: `Framework`, the reader, gains one read (the members of a group) and still has no call that changes a card; `CardWriter`, the writer of new cards, gains what a candidate card needs (the group `Glovebox: to confirm`, a card without a name, the hint on a new card) and still cannot change a card that exists.
- **Unrelated fields are preserved by construction, and that is proved, not assumed.** Apple's documentation of `CNMutableContact` says that only the properties that were fetched may be modified (`developer.apple.com/documentation/contacts/cnmutablecontact`, read 2026-12-25). Each operation fetches the one or two keys of its row and nothing else, so a name, a photo, a postal address, a birthday, a note or a field the operator added is not in the object that is saved. Whether the framework then leaves them alone on the mini, and whether a card **that has a note** can be updated at all without the notes entitlement (error 134092 was the framework's answer to two other saves), is what ticket 1 probes in a test container.
- **No operation takes a name, removes a number, an address or a date, deletes a card, merges or links.** A test fails if the updater's source names `deleteContact`, a key outside the three rows, or a setter for a name.
- **The container.** An update names no container (the framework has none in that call), so the updater fetches the card from the pinned container, by its identifier within the run, and refuses a card that the pinned container does not hold; the test guard is checked on a fresh listing before each save, as for new cards.
- **One card, one save, read before and after.** Nothing is assumed to be all or nothing (GLB-3.07). A failed or partial save leaves a card that the next read describes, and the next run converges on it.
- **Group memberships** change no card and are not among the three: a card joins `Glovebox: to confirm` in the save that makes it (`CardWriter`); a confirmed card is taken out of that one group, by a call of `CardUpdater` that accepts no other group's name; and the duplicates groups are made as GLB-3.08 makes them. The sync never deletes a group and never touches a group the operator made, `Glovebox` included (the operator puts cards into it; the sync only reads its members).

## The handover: `glovebox contacts handover`

```sh
glovebox contacts handover --config ~/Documents/glovebox-sidecar/sidecar.json
```

The initial command of D9. On a terminal only, confirmed, never started by the sync, no `--yes`; off a terminal it prints its counts and writes nothing. It shows a plan, names on the terminal only. The proposed shape; the counts are an illustration built from the operator's reports (145 is their sum), and the last one is invented:

```
contacts: the default CardDAV container, 1608 cards read, region DE
adopted cards: 145 (33 carry the mark, 112 do not)
duplicates groups for marked cards that share a number or address with another card (11 sets, 0 have a group)
 to mark as writable by Glovebox (112)
 in another container, not marked (0)
kept as they are: 6 numbers or addresses in the gate only
same label on a marked card and another adopted card, not joined (2)
```

- **(a) The marks.** `mark 112 cards in the default CardDAV container as writable by Glovebox? [y/N/p]`. Each card is one save that adds the marker (the date of the run) and nothing else, read back afterwards; the first failure stops the run and says how many are marked. Only adopted cards of the pinned container: an adopted card of another container is counted and not marked, because every write is in the one pinned container (interpretation 12; D9 says "every adopted card").
- **What the mark now means.** Until now it said "Glovebox made this card". From the handover on it says "Glovebox may add numbers and addresses to this card". It is still no authority for a label. **Taking a card back is deleting that date field in Contacts**: the sync then adds nothing to it.
- **It can be run again, and always asks.** A later run offers the adopted cards that carry no mark now: the ones adopted since, and any whose mark the operator deleted, which is what `p` is for. Nothing is remembered, so an interrupted run is finished by the next. The sync never marks a card.
- **(b) The duplicates groups.** The sets of `contacts duplicates` (a shared number, a shared address, a tie to both) in which at least one card carries the mark when the run begins, asked first, as `create 11 groups in ...? [y/N/p]`, made under free numbers, never removing a group, and never for a set that has one ("Conflicts": a reserved group that holds at least two of its cards). On the first run those are the sets with a card Glovebox made; on a later run, when the adopted cards are marked, they are the duplicate sets among writable cards, and the ones that still have their group are not offered again. After the operator merges a pair, the merged card carries the mark (the probe of GLB-3.01: a date marker survived a merge) and is writable.
- **Whether the operator's 11 are such sets is not known here.** A new card is made only for a number or address that is on no card, so a Glovebox card and the person's own card share an identity only where the own card came, or came back, later (the operator reports cards restored on 2026-12-25). A pair that shares only its name is not a set, since nothing is joined by a name: it is in the last count, and merging it is the operator's. The plan's counts say how many of each there are before anything is asked.
- **(c) The 6** are counted and left: no card is made and no label changes.
- **Same label on a marked card and another adopted card** is a count for the operator's eye, with the names on a terminal. Nothing is joined by it: two cards for one person, one with the number and one with the address, share no identity and no hard link, and merging them in Contacts is the operator's. This is the limit of "complete": what no store ties together, Glovebox does not put together.
- **Before the first iCloud run:** the gate backup of `docs/environments.md`, and a Contacts archive (Contacts.app, File, Export, Contacts Archive), the operator's own step. The handover changes more cards in one answer than anything before it.

## Runtime and permission

- **A LaunchAgent of `frogger`**, in the GUI session, label `glovebox.prod.contacts-sync`, from a template `deploy/launchd/glovebox.prod.contacts-sync.plist`: `StartInterval` 900, `RunAtLoad`, no `KeepAlive`, running `@REPO@/.venv/bin/glovebox contacts sync --config @CONFIG@`, with its output in `~/Library/Logs/glovebox/contacts-sync.log` (counts and fixed words only). The operator installs it, as the gate's agent is installed; no ticket or agent administers production.
- **Not in the gate.** A second agent, a second process. The gate's agent and its plist do not change.
- **A run that outlasts 5 minutes** ends itself with the state `blocked`; launchd starts no second run of a job that is still running.
- **Which program holds the grant is not known.** Started from Terminal, the request is attributed to Terminal. Started by launchd, there is no Terminal: whether macOS shows a dialog for a Python interpreter in a virtualenv, what it attributes the grant to, and whether a program with no usage description of its own is refused outright, are the questions of ticket 1. The runbook already records that the Full Disk Access grant is tied to the real interpreter and is lost when Homebrew moves it; the same may hold here.
- **Reading the message stores** needs what the gate's process has today: Full Disk Access for the interpreter that opens `chat.db`.
- **If the probe fails** (no grant without Terminal, or a grant that does not survive a reboot or a virtualenv rebuild), tickets 2 to 5 do not start. The fallback the operator named is a signed helper app (a login item, started by a change notification of the Contacts store), which is a different runtime and a different trust; it is grilled then, not specified here.

## Notices, and what the operator can see

**The record of a run** is in the gate's database, written by every run that got the lock: the minute of the last run and of the last scheduled run, the minute of the last complete run, a state, the counts, and for 24 hours the removals applied. The states are a closed list; where more than one holds, the first in this order is the state:

| State | When |
|---|---|
| `stopped` | there has been a scheduled run, and the last one is more than 45 minutes old. Not written by the sync, which cannot report its own absence: whoever reads the record derives it from the time |
| `permission_lost` | any status but full access |
| `blocked` | the pin, the container, the framework, the gate's write or the run's time limit failed |
| `incomplete_read` | the read was not complete, so every removal is held |
| `held` | removals or renames wait for the operator |
| `ok` | the last run read the whole book and held nothing |
| `never` | no run yet |

A sync the operator takes out of launchd on purpose would read `stopped` for ever, so the runbook's way back ends with `glovebox contacts status --unscheduled`, which forgets the last scheduled run and nothing else.

**`glovebox contacts status`** prints the record, counts and fixed words, on the gate host. `label list --origins` shows the last complete run beside `last reconciled`.

**The notice.** D7 asks for a notice through OpenClaw on the operator's usual channel, counts only. The repository has one path to OpenClaw: the production gate, which the `main` agent reads over MCP. So the notice is a read-only tool, `get_contacts_sync`, a read operation a token can be limited to like every other (open question 1, closed by the operator on 2026-12-26):

- it serves the record as permitted fields only: the state (the closed list above, `stopped` derived by the gate from its clock), two minute timestamps, and the counts (held removals, held renames, waiting candidates), each capped like every count;
- it serves no name, no identity, no label and no card, and takes no argument;
- an OpenClaw automation calls it on a schedule and messages the operator when the state is not `ok`, or has been `held` since a new minute. That automation is the operator's to set up, as an `Operator-run:` step of ticket 5: how often, on which channel and in which words is outside this repository, and no ticket here builds it;
- because the automation pulls, a sync that died, a mini that is off and a lost permission all show up, which a notice sent by the sync itself could not do for the first two.

The four notices of D7 are the states `held`, `incomplete_read`, `permission_lost` and `stopped`. `blocked` is a fifth that the same path carries.

## Proof before the operator's account

- **Automated, on the factory nodes:** over the fakes (`FakeBook`, `FakeFramework`, `FakeWriter`, a new fake updater that refuses a property that was not fetched) and the synthetic stores of `tests/suggest_fixtures.py`, with the fictional cast and the hostile corpus in every name field and in the hint. No automated test touches Contacts.
- **`Operator-run:` in the test container**, with a scratch gate database and synthetic stores (`scripts/suggest_scratch.py`), after a mode-`0600` backup of the gate's database: each writing ticket's writes, a rerun that changes nothing, and `contacts check` with the production config showing the same card count for the production container before and after.
- **`Operator-run:` the first iCloud write** of each writing ticket, after the backup (for the sync's own writes, ticket 4, with `write_contacts` switched on for that step). Reports are counts and yes or no, never a name, a number or an identifier.

## Reconciliation with the existing documents

- **ADR 0001.** The addendum GLB-4.00 records the decision, what it supersedes, the hint, why a label is still the operator's and what is no longer claimed. It is marked planned. Pointers are at the GLB-3.00 addendum.
- **ADR 0003.** The gate still mutates nothing upstream and Contacts is still no source. The sidecar's writes to Contacts grow by the three changes of "The narrow change" and by the memberships of one more group of its own name, `Glovebox: to confirm`.
- **ADR 0004.** The gate's database gains keyed digests of numbers and addresses of people the operator has not confirmed (the written record, and what a read saw missing), and no name. That is new: until now it held identities only under a confirmed label.
- **ADR 0007.** No tier changes. The sync is production, installed by the operator; the test tier's user still has no address book.
- **`docs/prd/contacts-source-of-truth.md`.** A note at its top and pointers at Q6, Q7, "What the sidecar may write to Contacts" and interpretations 3, 4 and 9.
- **`docs/prd/gated-agent-data-layer.md`.** "Labels are never taken from any source" stays true: Contacts is the operator's own book. That every label is confirmed on the gate host stops being true with ticket 2, which changes that sentence.
- **`CONTEXT.md`.** Nothing now. The terms above with the ticket that ships each; ticket 5 changes "Sidecar" (it no longer runs only when the operator starts it) and ticket 4 changes "Marker", "Held name" and "Contact-chosen name".
- **`docs/contact-labels.md`, `docs/environments.md`, `AGENTS.md`.** A note under the guide's title now; each ticket changes the part it ships. `docs/architecture/*.json` draws only what the code has.

## Interpretations made while writing this spec

Each follows from the decisions but was not decided word for word, and each can be changed by a comment before its ticket starts.

1. **A `new` identity of an adopted card and `follows its card` are applied unattended, like a rename,** and so are the label and the tie of a messenger-only ID that a store ties to exactly one adopted card. D6 names renames; a number the operator adds to the card of somebody they named is the same act in Contacts, and a LID of that number is the same person by a store's own record. The tie is the first that no confirmation writes, which changes "written only with a confirmation" in `CONTEXT.md`, "Tie".
2. **The removal threshold is 5 in any 24 hours, not 5 per run,** and a batch over it is held whole. **Nothing is taken for gone on one read:** a removal and a decline need two complete reads in a row. Unattended runs never lower the baseline of the incomplete-read guard. All three are stricter than D6 says, not looser.
3. **More than 10 renames in one run are held.** Nobody decided a limit for renames; this one is against a mass rename nobody made on purpose.
4. **A hold is released with `label import --contacts` on the terminal,** not with a new command and not through a notice.
5. **The sync reads `imessage` and `whatsapp` only.** Mail and Signal Desktop stay on the terminal. This narrows "new people as candidates" to messenger contacts (open question 3, closed: accepted).
6. **A real exchange is two-way inside 90 days:** the operator wrote on at least one day and at least one message was received.
7. **At most 3 new candidate cards in a run and 20 waiting; at most 10 existing cards changed in a run.**
8. **A candidate card has no name,** not a placeholder.
9. **A conflict's group is its record,** and the sync never removes a group.
10. **Deleting a candidate card, or a number the sync added, is a "no" that is remembered** as a keyed digest in the gate's database. This is the one new store, and the operator does not manage it: it only keeps the sync from repeating itself.
11. **The hint is removed once confirmed,** not merely ignored; it is one name at most, WhatsApp's, under the label rule.
12. **The handover can be run again and always asks,** and marks the adopted cards of the pinned container only. "One-time" is read as "never by itself", and "every adopted card" as "every one Glovebox may write to".
13. **A `label add` for a number or address on no card gets no card unattended** (the 6 of D9): it stays the terminal's `new card` question.
14. **Ticket 1 probes the three new writes too,** in the test container, on a card with a note and on a card merged by hand, since tickets 3 and 4 are built on them and error 134092 was the framework's answer after a merge and to a note.
15. **`glovebox contacts status`, `--scheduled`, `"sync": {"write_contacts"}`, the 5-minute limit of a run and the lock's new place** are small additions nobody asked for, each to make a decision safe or visible.
16. **The iMessage thread of D3 is built only if the store records it** ("Hard links"); otherwise the sync adds numbers and no address (open question 4, closed: accepted).

**What the two reads do not cover.** A card that the Mac's copy of the book lacks for longer than one interval still loses its labels, within the threshold. When it is back, a card that carries the mark shows on the terminal as `added by Glovebox, no label`, one `y` to restore its numbers and addresses (after the handover that is every adopted card of the pinned container); a card that carries none, and every card between tickets 2 and 3, comes back only through `label suggest --contacts` or `label add`. The IDs tied to it come back with the next run that reads a store that ties them.

## Open questions for the operator

None is open. The operator closed all four on 2026-12-26, in a comment on the ticket, each with the answer this spec proposed. They stay here with their numbers, because the text above refers to them.

1. **How does a notice reach OpenClaw?** Closed: the read-only MCP tool `get_contacts_sync` ("Notices, and what the operator can see"), polled by an OpenClaw automation the operator sets up. It is the first tool that is not about a source, so it widens the MCP surface by a state and a few counts. The alternative, the sync calling OpenClaw itself (a webhook or a command on the mini), is not built: this repository knows nothing about it, and it cannot report a sync that stopped. Ticket 2 builds the tool.
2. **May a card that never carried the marker be labeled because the operator put it into `Glovebox`?** Closed: no. Only a candidate the sync offered is labeled that way; any other card is adopted on the terminal, as today. The group is not a way to adopt any card from the phone. Ticket 4 builds to this.
3. **Should mail senders become candidates too?** Closed: no, not in these five tickets. They are most of the unlabeled people (GLB-2.06), but they need a network login on a schedule, and nothing ties a mail address to a card but a name. They stay with `label suggest` on the terminal. Ticket 4 builds to this.
4. **If the Messages database records no join of a number and an address that is its own, is a sync that adds numbers only acceptable?** Closed: yes. Ticket 4 looks at the schema the operator reports; where it shows such a join, the kind is built, and where it does not, the sync adds numbers and never a mail address, with no further decision needed. What else may count as a hard link for an address would be a new decision, and none is taken here.

## Tickets

In order; IDs are proposals. Every automated proof runs on the factory nodes with the commands of `AGENTS.md`, over fakes and the fictional cast, and never touches Contacts. A ticket marked **writes to Contacts** follows the rule of Q8. An operator's report is counts and yes or no.

### 1. GLB-4.01 `Operator-run:` probe: the Contacts permission of a LaunchAgent, and the three new writes (writes to Contacts: a test container only)

- **Depends on:** nothing.
- **Builds:** two additions to the probe of GLB-3.01 (`scripts/contacts_probe.py`), printing fixed words, yes or no, and counts as it does today. (a) A template `deploy/launchd/glovebox.contacts-probe.plist` and a probe command that, started by launchd in `frogger`'s GUI session, requests access, counts the containers and their cards by identifier (no field of a card) and writes its lines to a mode-`0600` file. (b) Probe steps in the test container, on fictional cards the probe makes and can prove it made: append a number to an existing card; add the marker's date to an existing card; write and read back a related name with the hint's label, and remove it again; save a card with no name into a group; take one card out of a group; each of the three updates once on a card to which the operator added a note, a photo and a postal address by hand, and once on a card the operator merged from two by hand (a merged card is what D2 keeps writable, and error 134092 was seen after a merge).
- **Answers:** does macOS show a dialog for the agent, and for which program (the operator reports a fixed word: `python`, `terminal`, `other`, `none`); the status before and after; whether the next start, 15 minutes later, reads without a dialog; whether the grant holds after a logout and login, after a reboot with automatic login and nobody at the screen, with the screen locked, and after the virtualenv is rebuilt at another commit; whether the agent's card count equals Terminal's; for each update whether it saved, whether the read-back shows the change and only the change (counts of the fetched fields before and after), the framework's error number if it failed, and the operator's sight that the note, the photo and the postal address are as they were; whether a card without a name is saved and how Contacts and the phone show it.
- **Proof:** unit tests of what the probe prints and of the new steps over the fake backend; lint and type check.
- **Acceptance:** `Operator-run:` on the mini; the answers are entered in this section as a table. No write to iCloud. **If the permission part fails, tickets 2 to 5 do not start** and the runtime is grilled again. If an update of a card with a note, or of a merged card, fails, ticket 3 does not start and the handover is grilled again.

### 2. GLB-4.02 Contacts to the gate: `glovebox contacts sync`, the hold, the record and the notice

- **Depends on:** 1, and the answer to open question 1 (closed 2026-12-26: the tool).
- **Builds:** `contacts sync` with steps 1 to 3, 6 and 7 of "The sync run" (no write to Contacts: `write_contacts` does not exist yet), with `--scheduled`; the lock for the whole run, its file beside the gate's database, and `label import --contacts` and the card writers taking it; the two reads before anything counts as gone, with their memory; the removal threshold over 24 hours, the rename limit and the hold; the baseline that only rises; the record of a run and its migration (a release that migrates the database: the backup of `docs/environments.md` first); `contacts status` and its `--unscheduled`; the last complete run in `label list --origins`; the notice as open question 1 was answered: the tool `get_contacts_sync`, with a token operation of its own. Until ticket 5 the operator starts the command by hand, in Terminal.
- **Proof:** over the fake book: each row of the table of "Contacts to the gate"; a number missed by one read keeps its label and loses it at the second, and one that is back in between loses nothing; a batch of 6 removals held whole and 5 applied; 5 applied and 1 more inside 24 hours held, and applied by the run after the 24 hours; every incomplete read holding all removals; a baseline that a shrinking book cannot lower; 11 renames held; a hold answered `n` stays and one answered `y` ends; the first state of the order where two hold; no `stopped` after runs by hand only; a run against a held lock writes nothing; a `label add` that lands during a run fails the transaction whole; two runs in a row change nothing the second time; the output and the record hold no name, number or address with the hostile corpus in every card field; `--yes` still refused by the terminal commands; the gate's import graph still reaches nothing of `glovebox.contacts`. For the tool: `OK_CALLS`, `hostile_calls`, `observe_gate` and `closed_schema_problems` extended as `AGENTS.md` requires, a token without the operation refused, and `stopped` derived from a moved clock.
- **Acceptance:** the suite. `Operator-run:` in the test container with a scratch gate: rename a fictional card, remove a number (two runs, 10 minutes apart, before its label goes), delete 6 cards, and report the counts of each run and of `contacts status`; then on the book and the service's database after the backup: one run, its counts, and that a second run reports no change.

### 3. GLB-4.03 The handover: `glovebox contacts handover` (writes to Contacts)

- **Depends on:** 1, 2.
- **Builds:** `CardUpdater` with the one operation `add the marker`, its PyObjC implementation and its fake; the handover's plan, questions and writes; the duplicates groups made without removing any; the count of the same label on several marked cards.
- **Proof:** over the fakes: only adopted cards of the pinned container are marked; a marked card is not marked twice; a card of another container is counted; a save that fails, does part or answers yes and does nothing, at each point, and the run after it; the read-back decides; nothing off a terminal; names never in a pipe; the updater's source names the dates key and no other, no name setter and no delete; a fake framework module that refuses a property that was not fetched; a set that has its group is not offered one again; a second run after a whole first one offers nothing, and one after an interrupted first one offers what is left.
- **Acceptance:** `Operator-run:` in the test container: two adopted fictional cards marked, one pair grouped and merged by hand, the merged card still marked, the card count changed only by the merge, a hand-added note, photo and postal address unchanged by sight. Then **`Operator-run:` the first iCloud write**, after the gate backup and a Contacts archive: the plan's counts, `p` for the first five cards and a look at them in Contacts and on the phone, then the rest, and the counts of a second run.

### 4. GLB-4.04 The gate to Contacts: completing cards, candidates and the hint (writes to Contacts)

- **Depends on:** 1, 2, 3; the answers to open questions 2, 3 and 4 (all closed 2026-12-26: no adoption through the group, no mail senders, numbers only is acceptable); and the operator's report of the Messages database's schema, which says whether the iMessage link is built (open question 4 settles what happens either way, so the report is an input and no new decision).
- **Builds:** `"sync": {"write_contacts"}`; steps 4 and 5 of "The sync run"; the hard links and what each does; `add identities` and `remove the hint` in `CardUpdater`; the group `Glovebox: to confirm`, the candidate card and the hint in the card writer; the written record and its migration; confirming and declining; the conflict groups. The ADR 0001 addendum GLB-4.00 is marked shipped for the hint, with whichever of "removed" and "left and ignored" the probe allowed. The schema question of the iMessage link is answered in `docs/imessage.md` from the operator's report, and the kind is built or left out accordingly; left out, the sync adds numbers only, which open question 4 accepted.
- **Proof:** over the fakes and the synthetic stores: each row of "What a hard link does" and of "Confirming a candidate"; no addition to a card that is not marked, not adopted or not in the pinned container; an identity the operator removed is never written again, and only after two reads; a run killed between the record's intent and the save, and between the save and the gate's write, each settled by the next run with no second card and no card the record does not know; a second tie recorded for an ID on two cards and no label changed; the caps of a run; a candidate card holds exactly the permitted fields and no name; the hint is written only where it passes the label rule, with the hostile corpus in both name columns, and is in no output, log, record or database; no name column is selected in a run that makes no candidate card; `card_label` never returns a hint; a card named only in the hint is not confirmed; somebody else's marked card in `Glovebox` that the record does not know is not labeled; every failure point of a save and the run after it; with `write_contacts` false nothing is written to Contacts.
- **Acceptance:** `Operator-run:` in the test container, with synthetic stores and a scratch gate: a LID whose number changed adds the number to its marked card; a two-way fictional chat becomes a candidate card with its hint; the operator names it and moves it, and the next run labels it and removes the hint; a second candidate is deleted and does not come back; the card counts are as expected and the production container's is unchanged. Then **`Operator-run:` the first iCloud write**, after the backup, started by hand with `write_contacts` on: the counts of the run, one candidate seen on the phone, named there, and its label served by the gate.

### 5. GLB-4.05 The LaunchAgent: the switch to the 15-minute sync

- **Depends on:** 1 to 4.
- **Builds:** `deploy/launchd/glovebox.prod.contacts-sync.plist`, which passes `--scheduled`; the runbook section in `docs/environments.md` (install, the grant, what to check after a deployment and after a Homebrew upgrade, how to stop it, `contacts status --unscheduled` as the end of the way back, and what the OpenClaw automation must ask and say, which the operator sets up); the time limit of a run; the guide's part "Contacts" rewritten around the sync, with the terminal commands as the way to release a hold; `CONTEXT.md` ("Sidecar", "Contacts sync"); the ADR addendum marked shipped.
- **Proof:** a test that the template is well formed and names no secret, the interval and the command; a run that outlasts the limit ends as `blocked`; a second run against a held lock ends without a write.
- **Acceptance:** `Operator-run:` after the backup: the agent installed in `frogger`'s session, three runs in the log 15 minutes apart, a reboot and a run after it with nobody at the screen, `contacts status` `ok`, a card renamed on the phone and its label served by the gate within 30 minutes, the operator's OpenClaw automation set up and its notice seen once for a provoked `permission_lost` (the grant switched off and on again), and the agent's `bootout` with `contacts status --unscheduled` tried once as the way back.

Ticket 1 comes first and alone. Nothing that writes to Contacts starts before its update steps are answered, and nothing is scheduled before ticket 4 is accepted.
