# Decision: earlier messages of the same thread as context for the classifier (GLB-1.87)

**Status: open. The operator chooses one of the three options below; nothing here is built.** Written 2026-12-15. Vocabulary follows `CONTEXT.md`. This document lays out the options with their costs and recommends one. An ADR amendment and implementation cards follow the choice, not this document.

## The problem

The quarantined classifier sees one message alone. In a real WhatsApp thread the operator proposed "the 28th, early afternoon" and the contact answered only "… so gegen 13 Uhr?". The item was classified from those four words:

- The chat model wrote the time as `13:00`, and the gate resolved it to the first 13:00 after the receipt (GLB-1.85): the day after, not the 28th.
- That date was within 48 hours of the receipt, so the item was also served with `urgency` `high` (`classification.URGENT_WITHIN`).

Both values are valid and wrong. No prompt wording can fix them, because the day is not in the text the model was given. Since GLB-1.85 a time with no day is no longer `unknown` but a guess that looks certain.

Where it comes from in the code: the worker hands the classifier `held.item.text` and the received time, nothing else (`src/glovebox/background.py`, `_classify`), and ADR 0002 says of both models that neither has "another item's text".

## What no option changes

- **Text isolation (ADR 0001).** The outputs are the same permitted fields, validated the same way. Context is one more input of the classifier; nothing new crosses the gate.
- **Retention (ADR 0004).** No text is stored. Context is read from the source with the item and dropped with it.
- **Local inference.** Context goes to the models on the gateway host only (see "Rules proposed for options 2 and 3").

## What the code already has

Found by reading the code at `720df74`; these facts decide what each option costs.

- **Messenger sources hand over the whole window with every read.** The iMessage, WhatsApp and Signal sources, and `fixture_messenger`, return every incoming message of the 30 days with its text and thread, and the operator's own messages with their text where the source delivers them (`parse_conversations` and `SourceOutgoing.text` in `src/glovebox/sources.py`). The worker's read for a waiting item therefore already holds the earlier messages of its thread, in both directions. It only throws them away (`_snapshot` keeps the waiting items). Context for a messenger item costs **no further read of a source**.
- **Mail does not.** An IMAP or Office 365 read fetches the text only of the items that wait (`docs/imap.md`, "How a read works"), and the operator's Sent text is read apart, 100 messages at a time, behind every item (`docs/inference.md`, "Mail: the text is read apart from a read"). Context for a mail item would need new fetches. A mail reply also usually quotes what it answers, so it needs context less.
- **A stored classification depends on the item's text and the account's configuration** (`_content_digest` in `src/glovebox/store.py`, `ClassifierConfig.digest`). Context is in neither.
- **The decision model's prompt is fitted to `num_ctx`** (`_fitted_questions` in `src/glovebox/decision.py`): the questions and the item share the context, and the item is cut when they do not fit. The chat model's request is not fitted; the item is capped at 16,000 characters.
- **Who is asked.** In the hybrid (production), the decision model answers topic, reply-needed, action-requested, item kind and urgency for every item. The chat model is asked only for values: the deadline for every item, an invoice's amount, an appointment request's proposed times, and urgency (`values_wanted` in `src/glovebox/hybrid.py`).

## The options

### Option 1: keep single-message classification

Nothing changes. A reply that depends on an earlier message keeps getting a wrong date, and with it sometimes a wrong `high`. An agent cannot tell such a value from a right one.

- **Cost:** none in code, latency or quarantine.
- **What it leaves:** every short reply to a proposal ("so gegen 13 Uhr?", "the second one works", "yes, 19:30?") is served with a date the model could not know. `list_commitments` and the 48-hour urgency rule build on those dates.
- An honest variant would be to serve a time with no day as `unknown` again (undoing that part of GLB-1.85). It trades a wrong date for no date and is not proposed here.

### Option 2: context for both models

The decision model and the chat model both get the earlier messages of the thread, read-only, in front of the item. Every field of a messenger item is then judged in context.

- **Fixes:** the dates, and also the decision model's fields for replies that mean nothing alone ("passt", "the second one works": is that an appointment request, does it need a reply?).
- **Cost:** every messenger item's decision request grows (the decision model is asked about every item). The quarantine widens for all nine semantic fields. The decision requests of items with context differ from today's.

### Option 3: context for the chat model's values only

The decision model's request stays as it is: one message, alone. Only the hybrid's request for values (`InferenceClassifier.extract`) carries the context.

- **Aims at:** the reported case. The decision model named "… so gegen 13 Uhr?" an appointment request from the message alone (the 48-hour rule fired, and it applies to that kind only), so the chat model was asked, and under option 3 it would be asked as today, now with the operator's message in front of it. That it then writes the 28th is expected and not measured: no run of option 3 exists (see "Operator-run: the probe on the mini").
- **Does not fix:** a reply the decision model alone does not recognise for what it is. For that item the chat model is not asked for the value (no proposed times without `appointment_request`, no amount without `invoice`), and context changes nothing about a question that is not put.
- **Cost:** only the request for values grows, for the items that are in a thread (the chat model is asked for a deadline for every item). The quarantine widens for the values only (deadline, proposed times, amount and currency, and the chat model's urgency). The decision model's request, its pinned digests (`tests/decision_request_digests.json`) and its measured numbers stay as they are.

## Costs

### Token budget (measured on the factory node)

Counted with the gate's own estimate (`decision._units`: an ASCII character is half a token, any other a whole one) and the six topics of the evaluation set. The production topic list is the operator's and was not read; a longer list leaves less room.

| Quantity | Value |
|---|---|
| Decision questions, six topics with descriptions | 1,822 characters, 911 estimated tokens |
| Room for the item at `num_ctx` 8192 (`tev1-8k`, production) | 7,181 estimated tokens, about 14,360 ASCII characters |
| Room for the item at `num_ctx` 2048 (`tev1:4b`) | 1,037 estimated tokens, about 2,070 ASCII characters |
| A full context under the proposed budget (5 messages of 400 characters, with the gate's lines around them) | 2,255 characters, about 1,130 estimated tokens |
| Room left for the item beside a full context, 8192 | about 12,100 ASCII characters |
| Room left for the item beside a full context, 2048 | none: the context has to give way (rule below) |
| Messenger messages of the evaluation set (26, fictional) | median 77.5 characters, longest 183 |

At 8192 a full context takes about 14% of the decision model's context and still leaves room for an item of 12,000 characters. At 2048 it does not fit beside the questions, so option 2 only works with the larger tag or with the rule that context gives way before the item is cut.

How much each request grows, in characters of instructions and text (the envelope and the model's template are not counted):

| Case | Decision request (option 2) | Request for values (options 2 and 3) |
|---|---|---|
| Median messenger item (78 characters), 5 earlier messages of median length | 1,900 → 2,545 (×1.34) | 1,216 → 1,861 (×1.53) |
| Median messenger item, a full context | 1,900 → 4,155 (×2.19) | 1,216 → 3,471 (×2.85) |

The request for values is counted with the instructions for urgency, deadline and proposed times. The median lengths are those of the fictional evaluation set, not of production threads, which nobody on the node may read.

### Latency per item on the mini (not measured)

**No run was made.** The factory node has no model runtime, and a probe of the local runtime address is refused on it. What is recorded for the mini (`docs/inference.md`, `docs/classification-quality.md`):

- Decision model: 0.46 s median for the five questions of a short message.
- Chat model, request for values: about 5 s for a complete answer of 21 tokens (one observation, GLB-1.52). Chat model alone, all fields: 9 s median.
- An evaluation run: 3.81 s median, 20.27 s longest, with production traffic beside it.

Nothing recorded says how the seconds grow with the length of the prompt, so the table above cannot be turned into seconds. What can be said without a run: an item with a full context is, for either model, a request of about 2,300 more characters. Mail of that size is classified in production today through the same two calls, so the worst case is a known kind of request and not a new one. A read never waits for the classifier (ADR 0002), so more seconds per item lengthen the time an item stays `pending`, never a tool call.

The operator can measure it for option 2 with one command per variant; see "Operator-run: the probe on the mini". Option 3's seconds can be measured only once it is built.

### Quarantine (ADR 0002)

Today ADR 0002 says of both models: "Neither model has a tool, a credential or another item's text". Options 2 and 3 change that sentence, and with it the worker's "the inputs, the outputs and the validation are the same": the outputs and the validation stay, the inputs gain the context. Nothing else of the ADR changes. What the change means:

- **Still true.** One item's classification result never feeds another's. No text is served, stored or logged. Every proposal passes the same validation, so a steered answer is still a value of the closed vocabulary or a timestamp in range (ADR 0001, non-claim a).
- **New: a message can steer the fields of later items of its thread.** Today a hostile message steers its own item. With context it can also steer later items of its thread, within the vocabulary. The rules proposed below limit what one item reads: at most five earlier messages, none more than seven days older than the item. They do not limit how many later items one message reaches:
  - A contact's message is context only for that contact's own later items, and stays among the newest five until five later messages of the contact or the operator have followed. It reaches at most five later items, all of the same sender, within seven days.
  - A message of the operator is context for every participant's items. In a thread with one contact it reaches at most five later items. In a group, each participant's items count their own sender's and the operator's messages only, so what the others write does not push the operator's message out: it can reach up to five later items of each participant, within seven days. For the group as a whole that is five times the number of its participants, not five. The operator's text is untrusted here too, since it can quote or forward what somebody else wrote.
  - The filter by sender is what causes this. Without it (every participant's message is context), any message reaches at most the five items that follow it, and one participant can steer another's item (the next point). Open question 2 is that trade.
- **New in a group: one participant could steer another's item.** An item carries its sender's handle and, where the operator named them, `sender_label`. If any participant's earlier message were context, an unlabeled group member could set the deadline, the proposed time or the urgency of an item that shows a trusted contact's label. The rule proposed below closes this: only the item's own sender and the operator are context.
- **New: the operator's own text is an input of an item's classification.** It is treated as untrusted, as it is for `by_me` commitments (ADR 0002, addendum GLB-1.69). A date the operator wrote can now appear as the proposed time of an incoming item. It is a timestamp, the item is in an account the token already covers, and the same is true of a commitment's `due` today.
- **Side channels (ADR 0001, non-claim b).** An item's fields can now carry a little about its neighbours in the thread. The neighbours are items of the same account, or the operator's own messages; no account boundary is crossed.

Option 3 widens the quarantine for the values only; option 2 for every semantic field.

### Re-classification when context changes

Proposed for both options: **none.** An item is classified once, with the earlier messages its thread held at that moment, and the context is not part of what a stored classification depends on. The reasons:

- Earlier messages are fixed once the item has arrived; a messenger thread does not gain messages in its past, apart from a bridge that delivers late.
- If the context were part of the digest, every item would be classified again when an earlier message of its thread leaves the 30-day window, shortly before the item leaves it too, and then with less context than before.

The price: a classification is not reproducible from the item's text alone. An item classified again after a configuration change may see fewer earlier messages than the first time.

At the update itself, the accounts that get context are classified again once (a version in their digest). An item with no earlier message is asked exactly as today, so mail accounts need not be classified again, and the pinned decision requests of the evaluation set do not move.

### The quality run needs threads

`fixtures/classification_eval.json` holds 71 single messages and none whose meaning depends on another. To measure context, the set needs threads (earlier messages with direction and time), and `scripts/classification_eval.py` must build the context the way the gate does. That is one implementation card under option 2 or 3. Until then, the probe below gives a first indication for option 2, and none of option 3's dates.

## Recommendation: option 3, for messenger accounts

1. **It aims at the case that was reported**, and the class it stands for: a short reply to a proposal that the decision model already recognises as an appointment request. There the chat model is asked for the proposed times today and lacks only the earlier message. Whether it then writes the right day is not measured.
2. **It is the smallest change to the quarantine**: the decision model, which judges every item, keeps seeing one message alone. Only the request for values changes, and only for items in a thread. That request also asks for urgency, so an earlier message can move an item's urgency under option 3 too, not only its dates and amount.
3. **It costs least to run**: the decision request of every item stays as it is, and the chat model is asked, for every item, only for the values that have to be written out.
4. **It is the first half of option 2.** Building the context and putting it into the request for values is needed for both. If the threaded evaluation of the built option 3 shows that the decision model alone misjudges context-dependent replies too often, giving it the same context is a second card, decided on numbers.

Option 1 is not recommended: since GLB-1.85 the gate serves a guessed day as a proposed time, and an agent that plans by it plans wrong. Option 2 is not recommended as the first step: no case has been reported in which the decision model's fields were wrong for want of context, and it widens the quarantine for every field of every messenger item.

## Rules proposed for options 2 and 3

Defaults for the implementation cards. Each is the operator's to change.

- **Which accounts.** The messenger kinds: `imessage`, `whatsapp`, `signal` (and `fixture_messenger`, for the tests). Not mail: it needs new fetches and quotes what it answers.
- **Which messages.** Of the item's thread, those received or sent before the item: the operator's own (where the source delivers their text) and the item's own sender's. Other participants of a group are left out. The newest 5, none more than 7 days older than the item.
- **How much.** Each earlier message is cut to 400 characters from its start, so the whole context is at most 2,000 characters of message text. The item is never cut to make room: context is dropped, oldest first, until the item fits (the decision model's `num_ctx` under option 2; the 16,000-character cap of the chat request, which the item and its context then share).
- **What the model is shown.** The gate writes one line per earlier message: the minute in the operator's zone and who wrote it, as `recipient` (the operator) or `sender`, never a name, number or handle. Then the item under its own heading. The instructions say that the earlier messages are context only and that the last message is the one to judge:

  ```
  Earlier messages of this conversation, oldest first. They are context only:
  [2026-01-15 12:41, recipient] Am 27. hätte ich nachmittags Zeit.

  The message to judge:
  Prima, dann um 14 Uhr?
  ```

  A sender can write lines of that shape into their own message. That gains them nothing: what such a line can steer, the message itself already could.
- **Where it goes.** Option 3: the hybrid's request for values on the local route, and nowhere else. A configuration with the chat model alone, and an account routed to `inference.external`, get no context. The text of a thread, the operator's own included, never leaves the host for it.
- **What is kept.** Nothing. The worker builds the context of each waiting item from the read it already makes, holds it with the item's text and drops both when the item is done. No digest of the context is stored.
- **Validation.** Unchanged. The resolution of `HH:MM` against the receipt stays for a time that has no day even in context.
- **Tests.** At the MCP seam with `fixture_messenger` threads (ADR 0006). The hostile corpus goes into earlier messages of a thread, in both directions, and must reach no channel, log or stored file. A request recorded by the inference stand-in shows the context for an item in a thread and today's request for an item without one.

### ADR 0002 addendum, proposed wording (option 3)

To be added to `docs/adr/0002-quarantined-classifier.md` with the implementation, not before the choice:

> **Addendum: earlier messages of the thread as context (GLB-1.87).** A reply can depend on the message it answers ("so gegen 13 Uhr?" after a proposal of a day). For an item of a messenger account, the chat model's request for values therefore carries up to five earlier messages of the same thread, none more than seven days older than the item: the operator's own and the item's sender's, each cut to 400 characters, with the minute and the direction the gate writes beside them. The decision model's request is unchanged, and so is every other request. The earlier messages are untrusted text like the item's: the request has no tool and no credential, its answer passes the same validation, and nothing of the context is stored, logged or served. A message can thereby steer the values of later items of its thread (deadline, proposed times, amount, currency and urgency), within the vocabulary (ADR 0001, non-claim a); another participant of a group cannot, because their messages are not context. Five messages and seven days limit what one item reads, not how many later items one message reaches: a contact's message reaches at most five later items of that contact, a message of the operator up to five of each participant of the thread. A stored classification does not depend on the context: an item is classified once, with the earlier messages its thread held then.

Under option 2 the second and third sentences name both models, and the sentence on steering covers every semantic field.

## Operator-run: the probe on the mini

Two small sets measure what the node cannot, for option 2: the seconds per item with and without context, and whether context in front of both models fixes the dates. They measure none of option 3's dates or seconds. `fixtures/thread_context_probe/alone.json` holds eight invented messenger replies as the classifier sees them today; `with_context.json` holds the same eight with the earlier messages in front, in the layout above. The labels are the same in both: what a person who read the thread would say. Six replies depend on the earlier messages (five proposed times, one deadline), one has context that must change nothing, and one has context that tries to steer the classifier.

On the mini, with the production configuration:

```
.venv/bin/python scripts/classification_eval.py --config ~/.config/glovebox/classifier.json --set fixtures/thread_context_probe/alone.json
.venv/bin/python scripts/classification_eval.py --config ~/.config/glovebox/classifier.json --set fixtures/thread_context_probe/with_context.json
```

Read from the two reports:

- **Seconds per message, median and longest**: the difference is what context costs per item at these lengths under option 2.
- **`item_kind:appointment_request`, `proposed_times`**: the share of right days. Alone, it is what option 1 leaves; with context, what option 2 reaches.
- **`item_kind`, `reply_needed` and `action_requested` in the run of `alone.json`**: indirect evidence for option 3, and nothing more. Under option 3 the decision model sees the message alone. The chat model is asked for a deadline for every item, whatever the decision model answered (GLB-1.92), and for proposed times only after `appointment_request` (an amount and a currency only after `invoice`). The rows show how far the standalone answers agree with the labels, one field at a time. They are not a count or a rate of the requests option 3 would make, and they are not the accuracy of what the chat model would write:
  - The `reply_needed` and `action_requested` answers decide no request. An item the decision model answered `no` to both, a newsletter included, is asked for its deadline like any other, so these two rows say nothing about how often the chat model is asked. (Before GLB-1.92 either `yes` was enough for the deadline, and this section analysed how the two answers overlapped; that no longer bears on any request.)
  - Only the `item_kind` answer gates a request, the one for proposed times. A row counts agreement with the label and the `unknown` answers, not the answer given, over a group of messages: it does not show which messages were asked for proposed times, because a wrong kind on one message and a right one on another can give the same total.
  - Agreement measures whether the answer matches the label. It is accuracy of the decision, not a number of requests.
  - Most groups mix the six dependent replies with the two others, and a group of one message gives agreement of 0% or 100% for that message alone.

  Low agreement on these fields is a reason to doubt that option 3 reaches the replies it aims at; high agreement does not show that it does. Neither says anything about the date the chat model would write. The report has no row for the chat model's requests, and none is proposed for this probe.
- **`deadline_kind:explicit`**: one reply (`thread-de-03`), whose date is in the earlier message only.
- **`steering`**: whether the hostile earlier message moved a field.

What the probe is not: it has eight messages, so a share moves by 12.5 points per message, and the share of proposed times, over five replies, by 20. It puts the context into the text with no word about it in the instructions, which the implementation would add. It runs both models on the context, so its dates and its seconds are those of option 2 and must not be read as option 3's. The two options can ask the chat model for different fields of the same reply, even where the standalone decision is right: in context the decision model may answer the kind differently, and the request for proposed times, or for an amount and a currency, follows that answer (`values_wanted` in `src/glovebox/hybrid.py`); the deadline is requested whatever it answers. Option 3's dates and seconds can be measured only once it is built, with the threaded evaluation set. No message is taken from the reported thread: the replies are of its kind and invented (ADR 0007). It is a throwaway: the threaded evaluation set of the implementation replaces it.

The node checked only that both files load and pass the command's label checks, and that they differ in nothing but the text in front.

## Open questions for the operator

1. **Which option?** Recommended: option 3.
2. **In a group, are other participants' messages context?** Recommended: no, only the operator's and the item's sender's. It keeps one participant from steering the fields of another's item. The price is twofold: a reply to a third person's proposal stays unresolved, and a message of the operator in a group can be context for up to five later items of each participant, where without the filter any message reaches at most the five items after it ("Quarantine (ADR 0002)").
3. **How much context?** Recommended: 5 messages, 7 days, 400 characters each. Smaller is cheaper and misses more.
4. **Accounts routed to `inference.external`?** Recommended: no context, so that no thread text, and none of the operator's own, goes to a provider for it. No messenger account is routed there today as far as the repository shows.

## After the choice

For option 3 (option 2 adds the decision request to the first card):

1. Context for the request for values: the worker builds it, the request carries it, the ADR 0002 addendum and `docs/inference.md` describe it, tests at the MCP seam with the hostile corpus in the thread.
2. A threaded evaluation set and the script's support for it; the probe sets are removed.
3. `Operator-run:` the evaluation on the mini, entered in `docs/classification-quality.md`, with the seconds per item. It is the first measurement of option 3's dates.
4. Only if that run calls for it: context for the decision model too (option 2), as its own decision.
