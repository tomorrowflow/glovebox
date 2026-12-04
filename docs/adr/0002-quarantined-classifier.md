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

## Considered Options

- **Deterministic parsing only.** Rejected: too limited for the semantic tasks in scope.
- **Arbitrary "does this match X?" queries from the agent.** Rejected for the MVP: each query is another bit an attacker can steer and another side channel.
- **Let the agent's own model read the text behind a warning.** Rejected: that is exactly the path the gate exists to close.

## Consequences

- Local inference has resource costs on the gateway host; the spec acknowledges them without prescribing hardware.
- Classification takes as long as the model takes per item, however many items there are (about two hours for the first pass over production's 30-day windows at 9 seconds an item). An agent reads `pending` and `classification_status` as what they are: the classification is not there yet, and a filter on a semantic field does not match an item until it is.
- Classification quality is a separate concern from text isolation and is tested separately (ADR 0006).
