# 02: GLB-4.02 Contacts to the gate: `glovebox contacts sync`, the hold, the record and the notice

**Spec:** [`docs/prd/contacts-sync.md`](../../prd/contacts-sync.md) (GLB-4.00), "The sync run", "Contacts to the gate" and "Notices, and what the operator can see".

**What to build:** A change the operator makes in Contacts reaches the gate's labels without a question: one run of `glovebox contacts sync` applies the renames, the new identities and the bounded removals of the adopted cards, holds what is over a threshold or follows an incomplete read, and records its state. The operator sees that state with `glovebox contacts status`, and an agent reads it as counts through the tool `get_contacts_sync`. Nothing is written to Contacts in this ticket, and until ticket 05 the operator starts the command by hand, in Terminal.

**Depends on:** 01, and the answer to open question 1 of the spec (closed 2026-12-26: the tool).

**Status:** ready-for-agent

**Builds:** `contacts sync` with steps 1 to 3, 6 and 7 of "The sync run" (no write to Contacts: `write_contacts` does not exist yet), with `--scheduled`; the lock for the whole run, its file beside the gate's database, and `label import --contacts` and the card writers taking it; the two reads before anything counts as gone, with their memory; the removal threshold over 24 hours, the rename limit and the hold; the baseline that only rises; the record of a run and its migration (a release that migrates the database: the backup of `docs/environments.md` first); `contacts status` and its `--unscheduled`; the last complete run in `label list --origins`; the notice as open question 1 was answered: the tool `get_contacts_sync`, with a token operation of its own. Until ticket 05 the operator starts the command by hand, in Terminal.

**Proof:** over the fake book: each row of the table of "Contacts to the gate"; a number missed by one read keeps its label and loses it at the second, and one that is back in between loses nothing; a batch of 6 removals held whole and 5 applied; 5 applied and 1 more inside 24 hours held, and applied by the run after the 24 hours; every incomplete read holding all removals; a baseline that a shrinking book cannot lower; 11 renames held; a hold answered `n` stays and one answered `y` ends; the first state of the order where two hold; no `stopped` after runs by hand only; a run against a held lock writes nothing; a `label add` that lands during a run fails the transaction whole; two runs in a row change nothing the second time; the output and the record hold no name, number or address with the hostile corpus in every card field; `--yes` still refused by the terminal commands; the gate's import graph still reaches nothing of `glovebox.contacts`. For the tool: `OK_CALLS`, `hostile_calls`, `observe_gate` and `closed_schema_problems` extended as `AGENTS.md` requires, a token without the operation refused, and `stopped` derived from a moved clock. Every automated proof runs on the factory nodes with the commands of `AGENTS.md`, over fakes and the fictional cast, and never touches Contacts.

**Acceptance:**

- [ ] The suite, lint and type check pass.
- [ ] `Operator-run:` in the test container with a scratch gate, after a mode-`0600` backup of the gate's database: rename a fictional card, remove a number (two runs, 10 minutes apart, before its label goes), delete 6 cards, and report the counts of each run and of `contacts status`.
- [ ] `Operator-run:` on the book and the service's database, after the backup: one run, its counts, and that a second run reports no change.
- [ ] The operator's reports are counts and yes or no, never a name, a number or an identifier.
