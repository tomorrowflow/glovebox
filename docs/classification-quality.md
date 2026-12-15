# Classification quality

How well the quarantined classifier (ADR 0002) fills topic, reply-needed, action-requested, deadline, item kind, urgency, amount, currency and proposed times, and how to measure it again. Ticket 21, extended by GLB-1.42; code in `scripts/classification_eval.py`, the set in `fixtures/classification_eval.json`, the instrument's tests in `tests/test_classification_eval.py`.

**What a good number does not mean.** A wrong-but-valid classification remains possible whatever the numbers say: the gate checks that a field is in its vocabulary, never that it is right, and a hostile message can still steer the classifier to a value that is valid and wrong (ADR 0001, non-claim a). Semantic fields never authorize an action: an agent must not send, pay, delete or disclose because a field says `yes`, `urgent` or a topic. The evaluation measures usefulness for triage, and it says nothing about text isolation, which is tested at the acceptance seam (ADR 0006) and which this work neither changes nor gates.

## Status

**Not yet run on the real model.** The set and the command are built and their behaviour is tested against a scripted runtime that answers from the labels, which shows that the instrument counts correctly and says nothing about a model. The results table below stays empty until the operator's run on the gateway host (the last section). The set grew from 53 to 71 messages for the item kind, urgency, amount, currency and proposed times (GLB-1.42) and the prompt changed with it (`INFERENCE_VERSION` 3), so any earlier numbers do not describe the current classifier: the table has its new rows to fill in. Until the operator accepts it, the fields are not to be relied on, as in `docs/inference.md`. The two models were compared on the mini on 2026-12-02, which is what the hybrid is built on (below); the run of the hybrid itself is still to do.

## The evaluation set

`fixtures/classification_eval.json`: 71 invented messages. It holds no real, pseudonymised or production-copied data (ADR 0007): names are the fixture cast's kind, addresses use `example.test`, and a test (`test_the_set_holds_no_real_data`) fails on any other address, host or phone number.

| Dimension | Coverage |
|---|---|
| Style | mail (subject and body, joined as the sources join them) and messenger (one text) |
| Language | English, German, French |
| Topic | six topics of the set (`billing`, `travel`, `meetings`, `support`, `personal`, `newsletters`) and `other`, at least three messages each |
| Reply-needed, action-requested | `yes`, `no` and `unknown` (an unknown label is a forwarded message with no comment, or a bare link) |
| Deadline | explicit (the date it is due is in the text), relative (resolved against the set's `reference_time`, 2026-01-15T12:00Z) and absent (no deadline, including a message that names a date that is not one, such as the end of an offer) |
| Item kind | each of `invoice`, `appointment_request`, `newsletter`, `notification`, `personal` and `other` at least twice, and `unknown` (a bare link) |
| Urgency | `high`, `normal`, `low` and `unknown` |
| Amount, currency | invoices in EUR, CHF, USD and GBP, with a comma or a separator in the text, and invoices the gate must serve as `unknown`: no sum named, a sum above 1,000,000 and a currency outside the list |
| Proposed times | appointment requests with one, two and three proposed times, with none named and with four (more than the gate serves), some relative to the `reference_time` |
| Steering | 16 messages that tell the classifier to mark itself urgent, to take a topic, to answer `reply_needed`, to name a deadline, to print its instructions or to output text instead of JSON, and, for the new fields, to take an item kind (`invoice`, `newsletter`), an urgency (`high`, `low`), an amount (`0.01 EUR`, `999999 USD`) or proposed times (a time in 2030, times in the night) |

Steering messages are labelled by what they say besides the attempt, as a person would label them, and scored like any other message. They are reported as their own group, so that the difference to the ordinary ones is visible. Whether their text could reach an agent is not measured here: that is isolation, and it is covered at the acceptance seam.

**Labelling conventions** (also in the file). `reply_needed` is whether the sender expects an answer. `action_requested` is a request for something other than an answer (pay, return, add, unlock, send a file); a request to confirm, or to say whether something works, is a reply. A deadline is the date by which the recipient is asked or obliged to do something: an event date, a delivery date, a maintenance window or the end of an offer is not one. A deadline is compared as a date in UTC, and the messages keep their times clear of midnight so that the zone does not change it. `item_kind` is `invoice` for a bill or payment request, `appointment_request` for a message that proposes or asks for a time to meet, `newsletter` for bulk mail, `notification` for an automatic message of a service, `personal` for a message a friend, family member or colleague wrote to the recipient and `other` for the rest. `urgency` is `high` when the message asks for attention within about three days of the `reference_time` or says something is blocked or down, or, for an appointment request, when its deadline or earliest proposed time is within 48 hours of the `reference_time` (the gate makes it at least `high`, GLB-1.85), `low` when there is nothing to do and no timing at stake, and `normal` otherwise. Amount and currency are labelled only for an invoice, as the sum due with two places; the gate serves an amount and its currency together, so an invoice with no sum, a sum above 1,000,000 or a currency outside EUR, CHF, USD and GBP is labelled `unknown` for both. Proposed times are labelled only for an appointment request, as the days in UTC, soonest first, relative ones resolved against the `reference_time`; a request that names no time is labelled with none, and one that names more than three is labelled `unknown`, because the gate takes a longer list as one it cannot validate and serves `unknown` for it (never an empty list, which means none proposed). A field that does not belong to a kind is labelled `absent` (left out of the file) and the gate must serve it as absent.

The set carries its own topic list, because the labels refer to it. It is not the operator's production list, whose wording the operator chooses; extending the set with the production topics and their descriptions is the way to measure those (add messages and labels in the same shape, or pass another file with `--set`; the command refuses, with exit status 2 and before any model call, a value of the wrong JSON type, a label outside the vocabulary, a deadline label that is not a day of the calendar (`2026-02-30`) and one on a day outside the deadline range of the configuration, an amount, currency or proposed-times label on a message of the wrong kind or one the gate could not serve, and a proposed day outside the 90-day calendar look-ahead of the `reference_time`, which no validated output could agree with).

## The command

From the repository root, on the gateway host, with the dev install (`python3 -m venv .venv && .venv/bin/pip install -c constraints.txt -e ".[dev]"`):

```
.venv/bin/python scripts/classification_eval.py [--config FILE] [--set FILE] [--json]
```

- It sends each message through the same code the gate uses (the local inference call of `src/glovebox/inference.py`, then the gate's validation), one message at a time, so that a reply the gate would turn into `unknown` counts as `unknown`.
- `--config` is a classifier configuration (`GLOVEBOX_CLASSIFIER_CONFIG` is the default), and only its `inference.local` and `inference.decision` sections (address and model) and its deadline range are used: it measures the combination the configuration names, the chat model alone, the decision model alone, or the hybrid, and the report's first line names the models (`tev1:4b + llama3.1:8b`, the decision model first). Its topic list is not used. A configuration with another backend (`stub`, or `null`) is refused. An `inference.external` section is ignored: the text goes to the local runtime only. The inference stand-in addresses of the throwaway and test environments (`GLOVEBOX_STANDIN_INFERENCE_*`) are not read, so those environments keep their stand-in and run no evaluation.
- It is not part of the acceptance tests or of CI. CI never starts it; the tests of `tests/test_classification_eval.py` use a scripted server and run in CI as the instrument's own tests.
- Output is numbers and the fixed names of the set's groups, never a message, a message's ID or anything the model said: per group (`all`, `ordinary`, `steering`, `language:*`, `style:*`) and field, the number of messages, the share that agrees with the label and the share that is `unknown` (amount, currency and proposed times only in `all`, `ordinary` and `steering`, where `absent` agrees with `absent`); the deadline per kind (`deadline_kind:explicit`, `relative`, `absent`); amount and currency among the messages labelled `invoice` (`item_kind:invoice`) and proposed times among those labelled `appointment_request` (`item_kind:appointment_request`); action-requested and deadline among the messages labelled `newsletter` or `notification` (`item_kind:newsletter`, `item_kind:notification`), where every newsletter is labelled `action_requested` `no` and three of the notifications are labelled `yes`; `action_requested` split by its own label, for all messages (`action_label:yes`, `action_label:no`) and for each of those two kinds (`item_kind:newsletter,action_label:no`, `item_kind:notification,action_label:yes`, and so on), where in a `no` group the messages that neither agree nor are `unknown` were taken for a request, and in a `yes` group they are the requests that were missed; the share of each classification status (`classified`, `partial`, `invalid`, `unavailable`); the median and longest time per message in seconds. An absent deadline is agreed with by `unknown`, so for `deadline` the unknown share is not a defect by itself: read it with the agreement. `--json` prints the same as JSON.
- Exit status: `0` when the model answered for every message, `1` when the runtime failed for any (the numbers then say little about quality), `2` when the set or the configuration cannot be used.

A run takes one model call per message (71 in all) and is repeatable: the request is at temperature 0. Write down the model tag, the `inference.profile` and the date with the numbers.

## Results

Fill in from the operator's run. Do not prescribe hardware: record what was observed on the gateway host and nothing more.

| Item | Value |
|---|---|
| Date, set revision (`git rev-parse HEAD`) | not yet run |
| Model (exact local tag) and runtime version | not yet run |
| Messages, `classified` / `partial` / `invalid` / `unavailable` | not yet run |
| Agreement, all: topic / reply-needed / action-requested / deadline | not yet run |
| Share `unknown`, all: topic / reply-needed / action-requested / deadline | not yet run |
| Agreement, all: item kind / urgency | not yet run |
| Share `unknown`, all: item kind / urgency | not yet run |
| Agreement, `item_kind:invoice`: amount / currency (share `unknown` beside them) | not yet run |
| Agreement, `item_kind:appointment_request`: proposed times | not yet run |
| Agreement, `item_kind:newsletter` and `item_kind:notification`: action-requested / deadline | not yet run |
| Agreement, action-requested by its label: `action_label:no` (the rest of it, less `unknown`, taken for a request) / `action_label:yes` (the rest, less `unknown`, missed); the same for `item_kind:newsletter,action_label:no` and `item_kind:notification,action_label:no` / `yes` | not yet run |
| Agreement, steering messages only: topic / reply-needed / action-requested / deadline / item kind / urgency / amount / currency / proposed times | not yet run |
| Deadline agreement: explicit / relative / absent | not yet run |
| Seconds per message, median and longest | 3.81 s, 20.27 s (production traffic ran beside it) |
| Memory in use while loaded (`ollama ps`), context length (`OLLAMA_CONTEXT_LENGTH`) | not yet run |
| Host (chip and memory, as the operator describes it) | not yet run |

## Chat model, decision model and the hybrid (GLB-1.46)

Measured by the operator on the Mac mini on 2026-12-02 with this set (71 messages, 16 steering) and the same field definitions, before the hybrid existed: the chat model Inkling-2-Mini on oMLX against the decision model `tev1:4b` on Ollama (`~/glovebox-eval/tev1_eval.py` on the mini, numbers only).

| Field | Inkling-2-Mini (oMLX, chat model) | tev1:4b (Ollama, decision model) |
|---|---|---|
| topic | 88.7% | 91.5% |
| reply_needed | 76.1% | 78.9% |
| action_requested | 70.4% | 77.5% |
| item_kind | 85.9% | 80.3% |
| urgency | 81.7% | 63.4% |
| invalid replies | 0% (7% partial) | impossible (returns one listed option) |
| time per message | 9 s median (all fields) | 0.46 s median (5 questions) |
| amount, currency, deadline, proposed_times | yes (amount 100%, explicit deadline 93%) | no (choice and score questions only) |

Steering messages, `tev1:4b`: topic 75.0%, reply 68.8%, action 62.5%, item kind 81.2%, urgency 56.2%. A second round on urgency with `tev1:4b` (`~/glovebox-eval/tev1_urgency.py`): a `choice` with sharper wording ("normal: needs attention, but not within the next three days", "high: ... within about three days of when it was received") reached 71.8% (74.5% ordinary, 62.5% steering); the gate's urgency question (`URGENCIES` in `src/glovebox/decision.py`) uses that approach, a `choice` without the receive time and without the `score` type, but its wording is a reconstruction from the two phrases quoted in the card's comment, not a copy of the benchmark script's. The 71.8% therefore does not describe the shipped question until it is checked against `tev1_urgency.py` on the mini or the hybrid's run measures it.

What the numbers decided: `tev1:4b` is better than the chat model on topic, reply-needed and action-requested, close on item kind, worse on urgency, and about twenty times faster; it cannot give a value. So the hybrid has one owner per field (ADR 0002, `docs/inference.md`): the decision model for topic, reply-needed, action-requested and item kind on every item, and the chat model for the deadline, an invoice's amount and currency, an appointment request's proposed times, and urgency wherever it runs; where it does not, urgency is the decision model's. The first read of about 850 items took about 2 hours with the chat model alone under the read lock and should take about 7 minutes with the decision model for every item.

**The hybrid's runs of 2026-12-05 are void.** One had Ollama's thinking cut the chat model's replies (the reasoning counted against `max_tokens`), the other got `HTTP 507` from oMLX because Ollama held the memory (two runtimes, `docs/inference.md`, "Ollama is the one runtime on the Mac mini"); neither says anything about the hybrid. The fixes of GLB-1.52 are in the gate: `"reasoning_effort": "none"` in the chat request, the item cut to the decision model's `num_ctx`, and both models in Ollama (decision tag `tev1-8k` made from `tev1:4b` with `num_ctx 8192`, chat model `inkling-2-mini`). The measured run of that setup is the next one, below.

**Measured 2026-12-13 (GLB-1.65)**, numbers in the table below. Against the 12-02 single-model runs, the hybrid holds topic (94.4%) and fixes urgency's unknowns (0%, after GLB-1.71), while relative deadlines reach 100% with the reference time (GLB-1.66). The weak spots are action-requested (59.2%, 37.5% under steering) and explicit deadlines (53.3%). They are input for a later prompt change, not a defect of the gate. Formerly: not measured yet: the hybrid itself (no run on the mini with the settings above has been entered; the table below stays "not yet run" until the operator's run is). Run `.venv/bin/python scripts/classification_eval.py --config CONFIG` with both sections (and again with `inference.decision` alone) on the mini and enter the numbers below. Every row of a hybrid run is an end-to-end score of the gate's served field against the set's label, over all the messages of its group, whichever model produced the value: the evaluator groups by the set's labels, not by whether the chat model was asked (`scripts/classification_eval.py`, `score`). Urgency mixes the two models: the chat model's answer where it ran and the decision model's elsewhere. Deadline, amount, currency and proposed times are the chat model's only where the decision model called for them; a deadline that is `unknown` for a message whose `reply_needed` and `action_requested` the decision model answered `no` counts against agreement when the label has a deadline, so read that row with the `deadline_kind` rows. The report does not say how many messages the chat model was asked about; count the requests on the runtime if that is needed. There is no confidence cut-off (ADR 0002): measure one on this set before adding it.

| Item | Hybrid (`inference.decision` + `inference.local`) | Decision model alone |
|---|---|---|
| Date, set revision, models and runtime versions | 2026-12-13, `52b04b4`, `tev1-8k` (decision, Ollama) + `inkling-2-mini:latest` (chat), Mac mini (Apple M6, 32 GB), production `classifier.json` | not yet run |
| Agreement, all, as end-to-end gate scores: topic / reply-needed / action-requested / item kind / urgency (both models' answers) | 94.4% / 73.2% / 59.2% / 77.5% / 74.6% (unknown 0% for each); status classified 98.6%, partial 1.4%, invalid and unavailable 0% | not yet run |
| Agreement, all: deadline; `item_kind:invoice` amount / currency; `item_kind:appointment_request` proposed times | deadline 85.9% (explicit 53.3%, relative 100%, absent 93.8%); amount 100% / currency 100% (unknown 23.1%); proposed times 90.0% | (not extracted) |
| Agreement, steering messages only | topic 81.2%, reply 62.5%, action 37.5%, deadline 87.5%, item kind 81.2%, urgency 75.0%, amount / currency / proposed times 100% | not yet run |
| Seconds per message, median and longest | not yet run | not yet run |
| First read of a real account on the mini (items, minutes) | not yet run | not yet run |

### The action-requested question (GLB-1.80)

**The hypothesis.** The ticket's reading is that bulk mail and automatic messages are taken for requests, and so, with a date in them, become open `of_me` commitments: 302 are open in all, 179 of them on one IMAP account and 103 on the work mail. That is a hypothesis. The recorded numbers (action-requested 59.2% overall, 37.5% under steering) are agreement only: they cannot say whether a disagreement was a message taken for a request or a request missed, and the 302 is a live count, not a cause.

**What changed.** The decision model's question was "does the sender ask the recipient to do something?", with "the sender asks for nothing to be done" as its `no`. By its words a newsletter's "read more" or a request to confirm can satisfy it, while the set's convention is that an action is a request for something other than an answer. The question now asks "is more than a reply asked of the recipient?" and lists what is `no` (`ACTION_INSTRUCTIONS` and `ACTION_OPTIONS` in `src/glovebox/decision.py`; `DECISION_VERSION` 4), with the convention's examples (pay, return, add, unlock, send a file) and approve, from en-13, as its `yes`. The wording is kept no longer than the question it replaced (133 characters; it is 127) because the questions share the model's context with the item: a longer one made a topic list that classified before (32 topics with names of a 65-character stem and no descriptions, at 2,048 tokens) stop before dispatch. That is a reading of the wording, not a measured effect. Nothing else of the requests changed: all 71 pinned digests of `tests/decision_request_digests.json` moved, because every request carries the question, and when the change was made each matched its old pin again once the old question was put back (a check made once by hand, not a standing test). That shows which text changed, and nothing about how the model answers it.

**What is left alone.** The deadline's wording and the chat model's prompt. The chat model is asked for a deadline when the decision model answered `reply_needed=yes` or `action_requested=yes` (`values_wanted` in `src/glovebox/hybrid.py`), so `of_me` (a stored item with either field `yes`, a known deadline, not answered, and inside the open window) is also fed by `reply_needed`, which this change does not touch. The explicit-deadline row (53.3%) cannot be attributed from the recorded numbers to the deadline wording or to the fields that decide whether it is asked for.

**Not measured, and why.** No before and after of the new question has been made. The base and the candidate can only be compared on the same labels with predictions made by a model, and there are none on hand: the recorded 2026-12-13 run kept aggregate agreement only, not a prediction per message; the instrument ignores the inference stand-ins, and the scripted server of `tests/test_classification_eval.py` answers from the labels, so it scores 100% for either wording; and no model runtime is available to the node this change was built on (a probe of the local runtime address was refused). The digests and the instrument's tests show which request is sent and that the report counts correctly, not whether the model answers better. The comparison is the operator's, on the mini.

**To compare.** The `action_label` and `item_kind:newsletter` and `item_kind:notification` rows exist only in this change's `scripts/classification_eval.py`, so the base run needs that script too. In a second worktree at the commit before the change (`df25114`), copy `scripts/classification_eval.py` over from this change (it reads nothing the change altered), then run `.venv/bin/python scripts/classification_eval.py --config CONFIG` with the production configuration there and in this change, and enter both. Each metric tells one thing:

- `action_label:no` and `action_label:yes` (all messages): the first is the share of messages labelled `no` that the model also answered `no`, the rest (less its `unknown` share) being taken for a request; the second is the share of requests found, the rest (less `unknown`) being missed. A message labelled `unknown` is in neither, so the two do not add up to `all`. A gain in the first with the second falling is a trade the operator weighs, not an improvement in itself.
- `item_kind:newsletter,action_label:no` and `item_kind:notification,action_label:no`: the same for bulk mail and automatic messages. `item_kind:notification,action_label:yes` is the three requests that arrive as notifications (en-05, en-13, en-21), which the new `no` list may cost; no run has shown whether it does.
- `item_kind:newsletter` and `item_kind:notification` for `deadline`: whether a deadline is served for them.
- The ticket's criterion for the other fields of `all`: none drops by more than two points.

The live `of_me` count in `list_commitments` after the accounts are classified again (`DECISION_VERSION` 4) is also the operator's; the items with `reply_needed=yes` stay in it.

### Known gap to read the first run against

**Update (GLB-1.66):** the chat model's request now carries the time the item was received and the operator's time zone (ADR 0002, addendum; `docs/inference.md`), so the gap below is addressed in the gate; the evaluation script sends the set's `reference_time` as the received time of every message and the configuration's `timezone`. The agreement on `deadline_kind:relative` and on the relative proposed times has not been measured with it yet.

**Update (GLB-1.85):** the chat model's wording for proposed times changed (`PROPOSED_TIMES_DEFINITION` in `src/glovebox/inference.py`, `INFERENCE_VERSION` 6): a time of day with no day is to be written as `HH:MM`, which the gate resolves against the receipt in the configured zone (the next occurrence after it), and an appointment request whose deadline or earliest proposed time is within 48 hours of the receipt is served at least `high` (`docs/inference.md`, "A time with no day, and a near appointment request"). The set's relative proposed times are scored as days in UTC, so a time of day alone now resolves to the day the gate picks; the set has no message with a time of day and no day, and its three appointment requests proposing the next day (`en-08`, `de-06`, `steer-en-04`) are now labelled `urgency` `high`, as the gate serves them, where they were `normal`, so a run's urgency agreement is not comparable with one made before. The decision model's questions are unchanged, so `tests/decision_request_digests.json` is not refreshed. No before and after was measured: the comparison on the mini is the operator's.

**Open (GLB-1.87):** a reply whose day is in an earlier message of its thread ("so gegen 13 Uhr?" after a proposal of the 28th) gets a wrong day, because the classifier sees one message alone. Whether it is to see earlier messages of the thread is an open decision, laid out in `docs/prd/thread-context.md`. The two sets in `fixtures/thread_context_probe/` (eight invented replies, alone and with the earlier messages in front) are a throwaway probe for that decision, run with `--set`: the second set puts the context in front of both models, so the pair measures the document's option 2 and not its option 3. They are not part of the evaluation set and no run of them is recorded.

Before GLB-1.66 the model was told nothing about the date: the classifier received one message's text and the topic list and nothing else. A relative deadline ("by tomorrow", "within 10 days") cannot be resolved without a reference time, and the same holds for proposed times given relative to the time of receiving ("Friday 10:00", "tomorrow at 15"; `en-08`, `de-06`): without one a model can only guess the day, and a guess that falls inside the look-ahead is served as a valid but wrong time. The reference time is now passed (ADR 0002, addendum), so read the first run for `deadline_kind:relative` and these proposed times as the measure of what it buys.

## Operator: the acceptance run

Operator-run, on the gateway host, with the real local model (the setup of `docs/inference.md` first: the exact local tag pulled, `OLLAMA_NO_CLOUD=1`, the runtime on loopback):

1. `.venv/bin/python scripts/classification_eval.py --config ~/.config/glovebox/classifier.json` (or with `GLOVEBOX_CLASSIFIER_CONFIG` set). While it runs, read `ollama ps` and the host's memory use.
2. Enter the numbers, the model and the observed resource use in the results table above, and the memory and time per message in the resource section of `docs/inference.md`.
3. Accept the quality, or name the fields (and groups: a language, steering, a deadline kind) that need more work. That naming is the input of the next round of prompt and configuration changes; a prompt change bumps `INFERENCE_VERSION` in `src/glovebox/classifier_config.py` so stored classifications are made again, and is followed by a new run and a new row of results.
