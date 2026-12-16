# Addendum: answered items and commitments

An addendum to `docs/prd/gated-agent-data-layer.md`. Vocabulary follows `CONTEXT.md`. The guarantee of ADR 0001 is unchanged: every new field is a closed enum, a bounded value, a minute timestamp or a handle. Decided in a grilling session with the operator on 2026-12-11.

## Problem Statement

The operator asked an agent "check my WhatsApp, is there something urgent?". The agent answered that nothing was flagged urgent, but that 56 items had unknown urgency, and that it could not tell what was unread or whether an item was already handled. Text isolation held: the agent said what it could not know instead of guessing. But the answer was not useful, for three reasons:

- **Unknown values with no known cause.** An item's urgency is `unknown` when it is pending, unavailable or invalid, or when the chat model, which may answer `unknown`, replaced the decision model's value. The decision model itself is never offered `unknown`. Nobody has measured which cause dominates, per source.
- **No notion of handled.** The gate drops the operator's own messages at ingest. Messengers keep only incoming messages, and mail reads the inbox only. So "did I reply" cannot be derived. WhatsApp and Signal have no read state either.
- **Relative dates fail.** The classifier is given no reference time, so "by Friday" or "tomorrow" cannot resolve to a deadline (`docs/classification-quality.md`, known gap).

## Solution

The agent can reliably answer three questions without any text crossing the gate:

- **What needs me?** Items that ask for a reply or an action and that the operator has not answered.
- **Is it handled?** For each incoming item, whether the operator wrote in the same thread afterwards.
- **What is due?** Open commitments in both directions, asked of the operator and promised by the operator, with due dates.

The gate reads the operator's outgoing messages as metadata and uses them only to derive fields. It never serves them as items. The classifier gets a reference time. A new read tool lists open commitments.

## User Stories

1. As the operator, I can ask an agent "what needs me today?" and get the items with `reply_needed=yes` or `action_requested=yes` and `answered=no`, sorted by urgency.
2. As the operator, I can ask whether I already answered a message, and the agent can tell from `answered`, not from guessing.
3. As the operator, I can ask "what is due this week?" and get both what others asked of me and what I promised, each with a due date and whether it is overdue.
4. As the operator, I can run one command on the gate host and see, in counts only, where `unknown` values come from, per source and cause.
5. As the operator, I can see measured classification quality for the hybrid in production configuration, recorded in `docs/classification-quality.md`.
6. As an agent, a relative date in a message ("tomorrow", "by Friday") resolves to a deadline relative to the item's received time in the operator's time zone.

## Implementation Decisions

### Measurement first

- **`glovebox classification stats`** is an operator command on the gate host. It prints counts only: per account and source, the items by classification status (`classified`, `partial`, `invalid`, `unavailable`, `pending`), and for each semantic field how many are `unknown` and from which cause (not yet classified, failed, chat model answered `unknown`, value failed validation). It prints no handle, label, text or item time; the one time is each account's last successful sync, to the minute, which the counts are as of (GLB-1.84).
- **A quality run** with `scripts/classification_eval.py` on the model host fills the results tables of `docs/classification-quality.md` for the hybrid as production runs it. This is an operator check (the node cannot reach the model).
- Which fix the `unknown` values need is decided after the stats are in, as a short follow-up. It is not part of this addendum.

### Reference time

- The chat model's request carries the item's received time and the operator's time zone, a gate setting with default `Europe/Berlin`. Relative dates in deadline and proposed times resolve against it.
- The served values do not change shape: a minute timestamp in UTC or `unknown`.

### Outgoing messages as metadata

- Each message source also reads the operator's outgoing messages:
  - iMessage, WhatsApp and Signal stop dropping the operator's own messages (`is_from_me`, `from_me`, Signal sync messages).
  - IMAP reads the Sent folder, found the way `glovebox label suggest` finds it (GLB-1.61).
  - Office 365 reads SentItems.
- Stored per outgoing message: account, thread handle and sent time to the minute, plus the commitment fields below. No text is stored. Raw text exists only while the message is classified, as for incoming items.
- Outgoing messages are **never items**. They do not appear in `list_items` or `count_items`, and no tool returns them directly. They are deleted on the same 30-day window as items.
- Mail threading must be reliable for the mail sources. The mail tickets prove that an incoming message and the operator's reply share one thread handle.

### `answered`

- A new item field `answered`: `yes` when the operator wrote in the item's thread after the item was received, `no` when the operator has not, `unknown` when the source cannot tell (for example, a source whose outgoing read is not delivered yet).
- Per item, not per thread: a reply answers only the items received before it.
- In a group conversation, any message of the operator counts as an answer. This is coarse on purpose.
- `list_items` and `count_items` filter on `answered` as they filter on read status.
- WhatsApp and Signal read status stays `unknown`. `answered` covers the need there.

### Commitments

- **`of_me`**: an incoming item with `reply_needed=yes` or `action_requested=yes` and a known `deadline`. It is the existing deadline, made reliable by the reference time.
- **`by_me`**: the classifier reads the operator's outgoing text and answers `commitment` (`yes`, `no`, `unknown`) and a due minute or `unknown`. The text is the operator's, not an outsider's, and the output is a closed value and a timestamp, so ADR 0001 is untouched.
- Outgoing messages are classified behind incoming items. Incoming items always come first. The first pass over the 30-day window of outgoing messages runs once in the background and takes hours. Reads are not slowed.
- **`list_commitments`**, a new read tool, returns one row per open commitment: account handle, account label (or null), thread handle, the other side's sender handle and sender label (or null), direction (`of_me`, `by_me`), due minute and `overdue` (`yes`, `no`). It has the same limits as `list_items`: at most 50 rows per response, opaque cursors and fixed sort orders (due soonest first, the default, or due latest first).
- A commitment is **open** until its due minute plus 7 days. An `of_me` commitment also closes when the item is `answered=yes`. There is no "done" tracking: the gate cannot know whether the operator kept a promise, and nothing is marked upstream.

## Testing Decisions

- Every new field and the new tool are tested at the MCP seam (ADR 0006), like the existing ones. The hostile corpus extends to outgoing fixtures: corpus strings in the operator's outgoing text and metadata never cross the gate, and malformed classifier output for an outgoing message yields `unknown`.
- `answered` is tested with fixture threads: reply after, reply before, no reply, group conversation, and a source without outgoing data (`unknown`).
- Outgoing messages never appear in `list_items`, `count_items` or any other tool output. A test asserts this for every source.
- The reference time is tested with a stand-in that echoes the request: the received time and the time zone are in the chat model's request, and a relative date in a fixture resolves to the expected minute.
- Each ticket's acceptance names only proof a factory node can run. Checks that need the model host, a real account or the Keychain are marked `Operator-run:` and are not part of a ticket's proof (lesson from GLB-1.60):
  - `Operator-run:` the stats command on production, and the quality run.
  - `Operator-run:` per source, after its outgoing ticket merges, live replies on the real account turn `answered` to `yes`.

## Out of Scope

- Any text crossing the gate, including summaries of commitments or "what I promised" in words.
- Reading message text on request (a separate option, not chosen here).
- Marking items read, done or answered upstream, and any other mutation.
- Read state for WhatsApp and Signal (their bridges keep none).
- Calendar commitments, and writing due dates to a calendar.
- Tracking whether a promise was kept.

## Further Notes

### Order of work

1. `glovebox classification stats`
2. Quality run on the model host (operator)
3. Reference time for the chat model
4. `answered` for iMessage, WhatsApp and Signal
5. `answered` for IMAP and Office 365 mail
6. `by_me` commitments from outgoing messages
7. `list_commitments`

Steps 1 and 3 do not depend on each other. Step 7 needs steps 4 to 6.

### Open risks

- `answered` is only as good as thread handles. A reply in a different thread, or on another channel, leaves an item `answered=no`.
- `by_me` doubles the classifier's work for messengers. Throughput is measured in the first pass and recorded.
- An attacker can still steer `of_me` deadlines within the vocabulary. A wrong but valid deadline remains possible (non-claim a).
