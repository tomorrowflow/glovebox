---
status: accepted
---

# Semantic fields come from a quarantined classifier inside the gate

Mail triage needs judgments that deterministic parsing cannot make: topic, reply-needed, action-requested, deadline, item kind, urgency and, for two kinds of item, an amount and proposed times. A quarantined classifier inside the gate reads the attacker-controlled text, has no tools and no upstream credentials, and proposes only those semantic fields. Server code validates every result against the closed vocabulary or bounds; anything invalid becomes `unknown`, never raw text.

- Topic is an operator-configured topic ID (or `other` / `unknown`), never a name and never an agent- or classifier-created category.
- Reply-needed and action-requested are `yes` / `no` / `unknown`.
- Deadline is a valid timestamp within the configured date range, or `unknown`.
- Item kind is `invoice`, `appointment_request`, `newsletter`, `notification`, `personal`, `other` or `unknown`. Urgency is `high`, `normal`, `low` or `unknown`.
- Amount and currency exist only for an `invoice`: the amount is a decimal from 0 to 1,000,000 with two places, the currency one of `EUR`, `CHF`, `USD` and `GBP`, and the two are served together or, if either is invalid or unknown, both as `unknown`. For any other item they are absent.
- Proposed times exist only for an `appointment_request`: up to three minute-precision timestamps within the calendar look-ahead, soonest first. An empty list is a valid answer (no time is proposed). A proposal with more than three, or with any time that is not valid, is `unknown` as a whole, never kept in part, and the schema tells it from the empty list. The look-ahead is that of the clock at the time of serving, not of the classification: a stored time that has since passed (or lies beyond the look-ahead of a clock set back) is left out of what is served, so a proposal never outlives its bound, whether the item was classified again or not. For any other item they are absent (null).
- A value the classifier proposes for a field that does not belong to the item's kind (an amount for a newsletter) is not read.
- Nothing free-text is extracted: no payee, subject, location or other name crosses the gate, and an amount is rebuilt by the gate from digits it parsed.
- No summaries, quotations, generated topic names or explanations cross the gate.
- Semantic fields are untrusted judgments and never authorize an action. Injection can steer the classifier within the allowed vocabulary (ADR 0001, non-claim a).
- Classifications are cached until the item's content or the operator configuration changes.
- A read never waits for the classifier. An item with no classification for its text under the current configuration (new, changed, or stale after a change of the topic list or of inference settings) is served at once with the semantic fields `unknown` and the classification status `pending`, a closed value of its own: `pending` says nobody has asked yet, `unavailable` that the classifier was asked and could not answer, or is off. A background worker in the gate process classifies what is pending, newest first across all accounts and one item at a time, and stores each result as it is made, so a restart loses at most one item. It re-fetches the text from the source (ADR 0004) and nothing new crosses the gate: the inputs, the outputs and the validation are the same (`docs/inference.md`).

Inference is local by default. External inference requires explicit per-account operator configuration, especially for work mail, and there is no automatic cloud fallback. Classifier inputs and raw classifier outputs are excluded from logs.

## Addendum: a decision model beside the chat model (GLB-1.46)

The classifier can be two quarantined models with one owner per field, chosen by the operator in `inference.decision` and `inference.local` (either, or both):

- **The decision model** (Ollama's decision API, `POST /v1/systemone`, a model such as `tev1:4b`) answers topic, reply-needed, action-requested and item kind for every item, and urgency where the chat model does not run. It is given the item's text as its `state` and the gate's own questions, each with the options the gate lists and what they mean (the topics come from the operator's configuration). It returns one of the listed options and never text, so there is nothing for an injected instruction to write into. The gate accepts an answer only if it is one of the options it listed for that question; any other answer leaves the field `unknown` and the status `partial`. Its `confidence` and probabilities are not read and not kept (the PRD keeps no confidence), and no cut-off is applied: revisit one only after measuring it on the evaluation set (`docs/classification-quality.md`).
- **The chat model** is asked only for the values that have to be written out: the deadline for every item, whatever the decision model answered (GLB-1.92), the amount and currency for an `invoice`, the proposed times for an `appointment_request`, and urgency. It is asked for those keys alone, and nothing else of its reply is read.
- Neither model has a tool, a credential or another item's text (apart from the earlier messages of a messenger thread the chat model's request for values carries, see the last addendum), and both are on this host (the decision address follows the rules of `inference.local`: loopback only, no proxy, no redirect, one deadline, nothing logged but the backend and a status, and for a `400` that cannot be mended one of a few category names of the gate's own and never a word, number or fragment of the body, since a body can quote the input; a cloud model name is refused). Both replies pass through the same validation as before: the decision model's by the option check, the chat model's by the checks of this ADR.
- Failure: a decision model that is down, or none of whose answers is a listed option (an empty reply included), makes the item `unavailable` and the chat model is not asked; one that answers some questions with a listed option leaves the rest `unknown` and the status `partial`; a chat model that is down leaves the values only it could give `unknown` (the decision model's urgency stands) and the status `partial`. With the decision model alone, those values are `unknown` for every item. There is no fallback from one model to the other, and no external backend for the decision model.

## Addendum: a reference time for the chat model (GLB-1.66)

A relative date in a message ("tomorrow", "by Friday") has no meaning without the moment it is counted from. The chat model's request therefore carries one more input beside the item's text and the topic list: the time the item was received and the operator's time zone, `timezone` in the classifier configuration (an IANA name, default `Europe/Berlin`).

- The gate makes both. The received time is the stored item's, to the minute and shown in the zone with its offset; the zone is the operator's setting. Neither is text of the item, and both go in the instructions, never in the text. Nothing else about the item is added, and the decision model's request is unchanged.
- The served values do not change shape: a deadline and proposed times are still minute timestamps in UTC within the same ranges, or `unknown`. A model that cannot resolve a relative date still answers `unknown`, which stays valid. The reference time makes a model's answer better; it does not make it trusted, and a wrong but valid deadline is still possible (ADR 0001, non-claim a).
- The zone is part of what a stored classification depends on for an account with a chat model, so changing it makes those classifications stale; the decision model alone is not affected.

## Addendum: the operator's own messages (GLB-1.69)

The classifier also reads the operator's own outgoing messages, to say whether one promises something (`commitment`: `yes`, `no`, `unknown`) and, for a promise, a due minute or `unknown`. The text is the operator's, not an outsider's, but it is still run as untrusted: the same quarantine, the same routing of an account to its backend and the same validation of what comes back.

- The inputs are the message's text and a reference time, the moment it was sent in the operator's zone (`SentReference`, which adds nothing but that word to `Reference`). No other message, handle or tool.
- The outputs are a closed value and a minute timestamp. The decision model, where there is one, answers the yes/no question as a listed option; the chat model writes out the due time only after a `yes`. A proposal that is not an object, or whose `commitment` is not one of the three values, is `invalid` and everything in it `unknown`; a due time that does not hold leaves a `yes` with an `unknown` due and the status `partial` (`classification.validate_commitment`).
- The text is not kept (ADR 0004): the gate stores a keyed digest of the message with the thread handle, the sent minute and the two values, for the 30-day window. A message of the operator is never an item and no tool serves it in this change.
- Messages of the operator wait behind items: the background worker reads them only when no item waits anywhere, and every message once (`docs/inference.md`, "`by_me` commitments"). An attacker who can steer the text the operator replies to cannot reach the output beyond what the vocabulary allows, as for an item (ADR 0001, non-claim a).

## Addendum: earlier messages of the thread as context (GLB-1.87, built in GLB-1.89)

A reply can depend on the message it answers ("so gegen 13 Uhr?" after a proposal of a day). For an item of a messenger account, the chat model's request for values therefore carries up to five earlier messages of the same thread, none more than seven days older than the item: the operator's own and the item's sender's, each cut to 400 characters, with the minute and the direction the gate writes beside them. The decision model's request is unchanged, and so is every other request. The earlier messages are untrusted text like the item's: the request has no tool and no credential, its answer passes the same validation, and nothing of the context is stored, logged or served. A message can thereby steer the values of later items of its thread (deadline, proposed times, amount, currency and urgency), within the vocabulary (ADR 0001, non-claim a); another participant of a group cannot, because their messages are not context. Five messages and seven days limit what one item reads, not how many later items one message reaches: a contact's message reaches at most five later items of that contact, a message of the operator up to five of each participant of the thread. A stored classification does not depend on the context: an item is classified once, with the earlier messages its thread held then. GLB-2.09: in that request the deadline counts only if the message to judge states or refers to it, so that a date in an unrelated earlier message is not served as the deadline of a message with none; GLB-2.12 words the same rule so that the message's own explicit deadline decides, an earlier message's counts only for a message about that deadline itself, and a guess is left empty, and adds to the proposed times that a reply takes its day from the proposal it answers; both are wordings of the request, not rules the gate checks.

The operator chose this option in GLB-1.87 (`docs/prd/thread-context.md`); `docs/inference.md` ("Earlier messages of the thread") has the rules.

## Considered Options

- **Deterministic parsing only.** Rejected: too limited for the semantic tasks in scope.
- **Arbitrary "does this match X?" queries from the agent.** Rejected for the MVP: each query is another bit an attacker can steer and another side channel.
- **Let the agent's own model read the text behind a warning.** Rejected: that is exactly the path the gate exists to close.

## Consequences

- Local inference has resource costs on the gateway host; the spec acknowledges them without prescribing hardware.
- Classification takes as long as the model takes per item, however many items there are (about two hours for the first pass over production's 30-day windows at 9 seconds an item). An agent reads `pending` and `classification_status` as what they are: the classification is not there yet, and a filter on a semantic field does not match an item until it is.
- Classification quality is a separate concern from text isolation and is tested separately (ADR 0006).
