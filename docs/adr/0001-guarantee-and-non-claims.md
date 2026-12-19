---
status: accepted
---

# The guarantee is text isolation, with stated non-claims

The tagline "prompt injection out by construction" is the goal, never a proven blanket claim. Research (`docs/research/01-mcp-structured-output.md`, `docs/research/02-prior-art.md`) showed that MCP does not enforce an injection-proof boundary and that published isolation designs support a narrower claim than the tagline. We therefore fix one contract, and neither weaken it silently nor claim more than it.

**The guarantee.** No free-form string authored by a message sender, event organizer or chat participant crosses the gate into the agent's context. Outputs contain only closed-vocabulary enums, bounded parsed numbers and timestamps, booleans, and gateway-generated opaque handles.

**Non-claims.**

(a) An attacker may influence classifications and values: a hostile message can yield a valid but wrong `urgent: true`. The guarantee is text isolation, not classification correctness.

(b) Enum, count, ordering and timing side channels are bounded, not zero.

(c) The guarantee covers every gate-controlled output channel (structured content, content blocks, errors, metadata, tool descriptions) but not the agent's other tools or data sources.

(d) The client/model adapter must be verified to preserve the boundary.

## Addendum: operator labels (GLB-1.41)

The guarantee forbids strings authored by a message sender, event organizer or chat participant. A string the operator wrote is not that, so one kind of it is a permitted field: the **operator label**, 1 to 40 letters (of any script), digits, spaces and `-_.'`, that the operator gives a contact (`glovebox label add --contact ... --label ...`, served as `sender_label` next to `sender_handle`) or an account (`glovebox account label NAME LABEL`, served as `account_label`).

**Why it is permitted.** No attacker authors it. A label is typed on the gate host through the operator's command line, validated there against a closed rule (letters with the combining marks that follow them, decimal digits, space and `-_.'` only, in Unicode normal form C, so no control, format, symbol or look-alike space character), stored in the gate's database and read from it at every call. It is never taken from a source: a contact is matched to a sender only by the identity the operator entered (an address, a phone number or a messenger ID, compared in one canonical spelling, a messenger ID being kept whole and never read as an address), never by a display name or anything else a sender wrote (mail is matched by the mailbox address the parser reads in its From, quoted local parts included, where `"a"@x.test` and `a@x.test` are one contact, and a From that holds only a name has none), so a sender who calls themselves by a label stays unlabeled. No MCP tool, resource or prompt can set, change or read back a label other than as served; the output validator checks it against the same rule as every other field (the published schema carries a portable superset pattern, because Unicode character classes are not read alike by every client), the label filter is matched whole against the operator's labels. The keys of a grouping are checked against the field that was grouped by, so a value that is valid for another field is never released as a label, and a label is never released as the key of another grouping.

**Non-claim.** A label tells the agent whom the operator decided to name, and that those senders and accounts matter to them. The gate does not hide this: an unlabeled sender is `null`, so the labeled ones are told apart. Nor does a label vouch for a message: it says who the sender's address is, not that the text is true or safe, and a sender's account can be taken over. The operator chooses what to name; a label is not a secret from any agent whose token covers the account. A contact's label applies in every account, and two contacts the operator gives one label are one name to the agent (grouping by `sender_label` merges them).

### Addendum: importing labels from a vCard file (GLB-1.47)

`glovebox label import FILE.vcf` fills contact labels from an address book the operator exported ([contact-labels guide](../contact-labels.md)). Imported labels are operator-authored, for the same reason typed ones are: the operator selects what is exported, runs the import on the gate host, reads the plan (each contact key with its label, and what is skipped) and confirms it before anything is written (`--yes` is the operator's own choice to skip the question). Each name still passes the label rule unchanged, a name that breaks it is skipped and never rewritten, and a contact is matched to a sender by the address or number only, as before. The write goes through `set_contact_label`'s path, in one transaction, and removes no label.

A **live address-book source stays out**: no CardDAV or iCloud account is read by the gate, and there is no re-sync. A synced book holds entries that others author (created from received mail, shared cards, synced company directories), so a third party could put a chosen name into the agent's context; a file the operator chose and confirmed does not carry that, and it is read once.

**Non-claim.** The operator's review of the plan is what makes the labels theirs, so a name the operator does not read before confirming is a name they vouched for. The plan shows every name that will be written; a long address book exported whole is the operator's risk, which the guide advises against (export a group or chosen contacts).

### Addendum: suggesting labels from message metadata (GLB-1.54)

`glovebox label suggest` ([contact-labels guide](../contact-labels.md)) is an offline command of the operator's command line, in its own module (`src/glovebox/suggest/`), with no part in the gate: `server.py`, the source registry and the gate's read path do not change. It reads the **metadata** (who, which direction, when; never text) of the sources named in the operator's own `0600` config file, directly, as an explicit exception to "no new adapters" that holds for this command only and never for the gate. It **proposes** a ranked plan on the operator's terminal and the operator **confirms** (interactively, or with `--yes` after reading it); labels are written through the same path as `label import`, only ever added. Events stay in memory; nothing is logged, cached or written apart from the confirmed labels.

### Addendum: identities on no card, people not proposed, and the LID map (GLB-2.00, GLB-2.01, GLB-2.02)

`glovebox label suggest` also lists the identities of one-to-one messenger chats that are on no card, the people of the vCard it did not propose (ranked below `--top`, or not eligible) and the identities that two cards share, each with its contact days and the reason, and asks the operator about them one line at a time on a terminal ([contact-labels guide](../contact-labels.md), [spec](../prd/label-suggestions-unmatched.md)). Never in the bulk question and never under `--yes`. The name a messenger holds for a contact is a later ticket of that spec and is not built: nothing a messenger says is displayed or offered as a label here. The label of an identity on no card is typed by the operator; a person who was not proposed is named by a key that takes their card's name, or by typing; an identity that two cards share is named by the letter of one card's name, or by typing. A card's name is the operator's own exported address book, offered only on the line of its card and chosen by the operator for that one line. The operator reads each label on the gate host and enters or confirms it there, and it goes through the write path of `label import`, which only adds, for the reason a typed or imported label is operator-authored (GLB-1.41, GLB-1.47). A label is matched by the identity and never by a name, so nothing a contact calls themselves changes it. The command also labels, with a person it proposes, the other IDs that person's one-to-one chat records (the sender IDs of a WhatsApp chat, both keys of a Signal conversation, the LID of a chat joined to their number), also under `--yes`; each is an ID the store itself records for that one chat, and one that two chats record is left out.

**An exception to "no part of Glovebox opens `session.db`", for this command only.** To say which number a WhatsApp `@lid` chat is, the sidecar reads the LID map of whatsmeow's `session.db` (operator's answer of 2026-12-18 to open question 5 of the spec). The file holds the session keys, so the read is bounded: it happens only when `wacli.db` has a LID chat; the file is opened as a SQLite URI with `mode=ro&immutable=1` (no creation, no lock, no journal, WAL or shared-memory file written) on a `query_only` connection whose authorizer allows a read of the two columns `lid` and `pn` of the map and nothing else; no whatsmeow or wacli client is started or attached; what is read lives in memory for the run. A map that is unavailable, not in the expected form or ambiguous fails closed: the LID chat stays a candidate of its own. The gate (`server.py`, the source registry, the read path) still never opens `session.db` ([whatsapp guide](../whatsapp.md)).

**Non-claim.** The map says which number whatsmeow tied to a LID; the sidecar does not know that the tie is right, and the operator's typed label is what they vouch for. The table and column names match the schema of the live file (the operator's report of 2026-12-18, schema only; `docs/whatsapp.md`), and what a value holds is checked at every read.

## Considered Options

- **Claim blanket prompt-injection immunity.** Rejected: no reviewed source establishes it, and schema typing alone cannot prove it.
- **Allow sanitized or length-limited strings (subjects, sender names).** Rejected: a string is data, not a security compartment; any attacker-authored string that reaches the model can carry instructions.

## Consequences

- Sender names, addresses, subjects, filenames, upstream IDs and upstream error text never cross the gate, which limits what an agent can tell the operator about an item. The agent refers to items by handle, and by the operator's label where the operator gave one (addendum above); showing the text is someone else's job.
- Output limits bound the side channels: at most 50 items per response with opaque pagination, fixed sorting choices with no classifier-generated ranking, counts capped at `1000+`, timestamps at minute precision, no arbitrary semantic queries.
- Every response is validated as a whole before release; a response that fails validation is replaced by a fixed error enum, never released in part.
