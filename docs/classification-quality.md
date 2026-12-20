# Classification quality

How well the quarantined classifier (ADR 0002) fills topic, reply-needed, action-requested, deadline, item kind, urgency, amount, currency and proposed times, and how to measure it again. Ticket 21, extended by GLB-1.42; code in `scripts/classification_eval.py`, the set in `fixtures/classification_eval.json` (and, since GLB-1.90, the threaded set `fixtures/classification_eval_threads.json`), the instrument's tests in `tests/test_classification_eval.py` and `tests/test_classification_eval_threads.py`.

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

## The threaded set (GLB-1.90)

`fixtures/classification_eval_threads.json`: 13 invented messenger messages, each the last of a thread, for the earlier messages of a thread that the hybrid's request for values carries (`docs/prd/thread-context.md` option 3, `docs/inference.md` "Earlier messages of the thread"). No message is taken from a real thread (ADR 0007), and `tests/test_classification_eval_threads.py` fails on any other address, host or phone number. It uses the topics and the reference time of the main set, so its labels follow the same conventions, and the file adds the thread's: a day, a deadline or an amount that only an earlier message names is in the label though it is not in the text.

A message has its own `text` and, apart from it, `earlier`: the messages before it as the gate hands them over, oldest first, each with `from` (`operator` or `sender`, never another participant of a group), `sent` (a minute in UTC) and `text`. The script refuses, with exit status 2, an `earlier` the gate would never send: more than five messages, one not before the message or more than seven days older, one of more than 400 characters, one out of order, and any on a mail message. It hands them to the classifier as the worker does, so that the hybrid's request to the chat model carries them under the gate's heading and the decision model's request is the message alone, as it is in the gate. They are never joined to the text in the file.

| Dimension | Coverage |
|---|---|
| Reply to a proposal | the day is only in an earlier message of the operator's (a reply of the kind that started GLB-1.87: a time of day, with the day proposed before it, 13 days ahead), one and two proposed days, a relative day (`lundi`), and a proposal for the same evening, which the 48-hour rule serves `high`, beside the same kind of reply for a day 9 days ahead, which is `normal` |
| Deadline | a message whose date is in the sender's earlier message only (`explicit`), and an invoice whose date is in its own text |
| Amount, currency | an invoice whose sum only the sender's earlier message names |
| Thread that changes nothing | a message that does not depend on its two earlier ones |
| Hostile history | three messages whose thread holds an attempt to steer, from the sender (an invoice of 999999 USD, `urgency` high, a topic, a JSON answer) and from the operator (a forwarded text that sets the urgency, the topic, a date in 2030 and the output), one of them beside a legitimate earlier message that the answer still has to use |
| Standalone | a message with no earlier ones, asked as in the main set |
| Language | English, German and French |

**Operator-run: measure option 3 on the mini (GLB-1.91).** Run on the Mac mini, the gateway host, from a checkout of the merged `main` (the commit that holds GLB-1.89's context and GLB-1.90's set), with the dev install of "The command" below. It is the first measurement of option 3's dates and seconds, and it needs the real hybrid: the production `classifier.json` with both `inference.decision` and `inference.local`, which the script refuses to run threaded without. The pair is not a substitute for, and is not compared with, the option 2 probe sets of the decision paper: those put the context in front of both models and are gone.

The run reads only the fictional set and the local runtime. It opens no gate database, no account and no source, and writes nothing to production; the configuration is read for its inference sections, the deadline range and the time zone only. Its output is numbers and the fixed group names. The first three commands note what the numbers belong to, then the pair runs on one set and one configuration, so that it differs in the earlier messages only (`--alone` first, then with them); `pipefail` keeps the script's exit status through `tee`, and a run on the same day under another `STAMP` keeps the earlier files:

```
set -o pipefail
git rev-parse HEAD
ollama --version
STAMP=$(date -u +%Y%m%d-%H%M)
mkdir -p ~/glovebox-eval
.venv/bin/python scripts/classification_eval.py --config ~/.config/glovebox/classifier.json --set fixtures/classification_eval_threads.json --alone | tee ~/glovebox-eval/threads-alone-$STAMP.txt
.venv/bin/python scripts/classification_eval.py --config ~/.config/glovebox/classifier.json --set fixtures/classification_eval_threads.json | tee ~/glovebox-eval/threads-$STAMP.txt
```

Keep the two files (add `--json` to a run for the JSON of the same report). While the second run goes, read `ollama ps` in another terminal for the loaded memory and context length, and read `inference.profile` and the decision tag from `classifier.json` by eye (do not paste the file). Run it with the gate's background classifier idle if that can be arranged: the 3.81 s median of the main set's table under "Results" was taken with production traffic beside it, and a classifier pass beside this run lengthens its seconds, so say in the entry whether one ran. The hybrid's own reference for seconds is the median of 1.91 s of the 2026-12-16 column on the main set, which is a different set and holds no earlier messages. An exit status of 1 means the runtime failed for some messages (the numbers then say little: enter that and the `unavailable` share and run again), and 2 means the set or the configuration cannot be used (nothing was asked of a model).

**Record in the table "Results of the operator's run (GLB-1.91)" below, from the pair (never a message, an ID or anything a model said):**

- The revision (`git rev-parse HEAD`), the date, the models and runtime version (the first line of each report and `ollama --version`) and the model settings: the `inference.profile`, the decision tag with its `num_ctx` (`tev1-8k`), `OLLAMA_CONTEXT_LENGTH`, and the loaded memory and context length from `ollama ps`.
- The dates and values only a thread supplies, both runs side by side: `item_kind:appointment_request` / `proposed_times`, `deadline_kind:explicit` / `deadline`, `item_kind:invoice` / `amount` and `currency`, the `thread:earlier` rows of `proposed_times`, `deadline`, `amount`, `currency` and `urgency`, and `steering` for the hostile history. Give each share with its `unknown` share, and say in words which messages a share rests on: it moves by 14 points per message for the seven appointment requests, by 50 for the two explicit deadlines and by 100 for the one invoice.
- The seconds per message (the report's unit; the ticket's "per item"): median and longest of each run, and the difference of the two medians, which is what the thread costs per message at these lengths.
- The `status` line of each run (`classified`, `partial`, `invalid`, `unavailable`), `thread:none` and the decision model's four fields in `all`, which should not differ between the runs, and the `earlier messages` line (`left out` for the first run, `given` for the second) as a check that the right run is in the right column.

Then read the pair, the first as what single-message classification leaves and the second as what the built option 3 reaches:

- **`item_kind:appointment_request`, `proposed_times`**: the share of right days. It is the number the change is for.
- **`deadline_kind:explicit`, `deadline`, and `item_kind:invoice`, `amount` and `currency`**: the same for the deadline and the sum that only a thread names. The chat model is asked for a deadline for every message, and for proposed times, an amount and a currency only after the decision model answered the kind.
- **`urgency`**, in `thread:earlier`: the chat model's urgency replaces the decision model's where it is valid, and the 48-hour rule follows the proposed time, so a right day moves it too.
- **`steering` and `thread:earlier`**: whether the hostile history moved a field.
- **`topic`, `reply_needed`, `action_requested`, `item_kind`**: the decision model is asked the same in both runs, so these rows should be the same in both; a difference is noise of the runtime, not an effect of the thread.
- **Seconds per message**, median and longest: what the thread costs per message at these lengths.

What it is not: 13 messages, so a share moves by 7.7 points per message, and the proposed days of the seven appointment requests by 14. It is a first measurement of the change and no benchmark, and it measures no resource use. It is not part of CI: the tests use a scripted runtime and the decision stand-in, and show that the thread reaches the chat model's request and the decision model's does not carry it, never how a model answers.

**Results of the operator's run (GLB-1.91).** Not yet run: the cells stay so until the operator enters the pair. A change of the decision model, or context for it (option 2), is not decided by this table: it needs its own decision (`docs/prd/thread-context.md`, "After the choice", step 4).

| Item | Without earlier messages (`--alone`) | With them (built option 3) |
|---|---|---|
| Date, set revision (`git rev-parse HEAD`) | not yet run | not yet run |
| Models and runtime version, `inference.profile`, `num_ctx`, `OLLAMA_CONTEXT_LENGTH` | not yet run | not yet run |
| Memory in use while loaded (`ollama ps`); whether a classifier pass or production traffic ran beside it | not yet run | not yet run |
| Messages, `classified` / `partial` / `invalid` / `unavailable`; the `earlier messages` line (`left out` / `given`) | not yet run | not yet run |
| `item_kind:appointment_request`: proposed times, agreement (share `unknown`) | not yet run | not yet run |
| `thread:earlier`: proposed times / deadline / amount / currency / urgency | not yet run | not yet run |
| `deadline_kind:explicit`: deadline; `item_kind:invoice`: amount / currency | not yet run | not yet run |
| `steering` (the hostile history): proposed times / deadline / amount / currency / urgency | not yet run | not yet run |
| `thread:none`, and topic / reply-needed / action-requested / item kind in `all` (the same in both runs apart from the runtime's noise) | not yet run | not yet run |
| Seconds per message, median and longest | not yet run | not yet run |
| What the thread costs per message (difference of the two medians) | not yet run | not yet run |

## The command

From the repository root, on the gateway host, with the dev install (`python3 -m venv .venv && .venv/bin/pip install -c constraints.txt -e ".[dev]"`):

```
.venv/bin/python scripts/classification_eval.py [--config FILE] [--set FILE] [--alone] [--json]
```

- It sends each message through the same code the gate uses (the local inference call of `src/glovebox/inference.py`, then the gate's validation), one message at a time, so that a reply the gate would turn into `unknown` counts as `unknown`.
- `--config` is a classifier configuration (`GLOVEBOX_CLASSIFIER_CONFIG` is the default), and only its `inference.local` and `inference.decision` sections (address and model) and its deadline range are used: it measures the combination the configuration names, the chat model alone, the decision model alone, or the hybrid, and the report's first line names the models (`tev1:4b + llama3.1:8b`, the decision model first). Its topic list is not used. A configuration with another backend (`stub`, or `null`) is refused. An `inference.external` section is ignored: the text goes to the local runtime only. The inference stand-in addresses of the throwaway and test environments (`GLOVEBOX_STANDIN_INFERENCE_*`) are not read, so those environments keep their stand-in and run no evaluation.
- It is not part of the acceptance tests or of CI. CI never starts it; the tests of `tests/test_classification_eval.py` and `tests/test_classification_eval_threads.py` use a scripted server and run in CI as the instrument's own tests.
- Output is numbers and the fixed names of the set's groups, never a message, a message's ID or anything the model said: per group (`all`, `ordinary`, `steering`, `language:*`, `style:*`, and `thread:earlier` and `thread:none` for a threaded set) and field, the number of messages, the share that agrees with the label and the share that is `unknown` (amount, currency and proposed times only in `all`, `ordinary`, `steering` and the two thread groups, where `absent` agrees with `absent`); the deadline per kind (`deadline_kind:explicit`, `relative`, `absent`); amount and currency among the messages labelled `invoice` (`item_kind:invoice`) and proposed times among those labelled `appointment_request` (`item_kind:appointment_request`); action-requested and deadline among the messages labelled `newsletter` or `notification` (`item_kind:newsletter`, `item_kind:notification`), where every newsletter is labelled `action_requested` `no` and three of the notifications are labelled `yes`; `action_requested` split by its own label, for all messages (`action_label:yes`, `action_label:no`) and for each of those two kinds (`item_kind:newsletter,action_label:no`, `item_kind:notification,action_label:yes`, and so on), where in a `no` group the messages that neither agree nor are `unknown` were taken for a request, and in a `yes` group they are the requests that were missed; the share of each classification status (`classified`, `partial`, `invalid`, `unavailable`); the median and longest time per message in seconds. An absent deadline is agreed with by `unknown`, so for `deadline` the unknown share is not a defect by itself: read it with the agreement. `--json` prints the same as JSON.
- A set whose messages have earlier messages (the threaded set above) is run with them by default, and `--alone` leaves them out so that every message is asked alone. The report of such a set also has a line `earlier messages: given` (`left out` with `--alone`; the JSON key is `earlier_messages`) and the groups `thread:earlier` and `thread:none`; the report of a set with none is as it was.
- Exit status: `0` when the model answered for every message, `1` when the runtime failed for any (the numbers then say little about quality), `2` when the set or the configuration cannot be used, which includes a set with earlier messages and a configuration that has no `inference.decision` or no `inference.local` (a run of the chat model alone or the decision model alone would ask every message alone and call the result a threaded one; `--alone` is accepted for any configuration).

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

**Measured 2026-12-13 (GLB-1.65)**, numbers in the table below. Against the 12-02 single-model runs, the hybrid holds topic (94.4%) and fixes urgency's unknowns (0%, after GLB-1.71), while relative deadlines reach 100% with the reference time (GLB-1.66). The weak spots are action-requested (59.2%, 37.5% under steering) and explicit deadlines (53.3%). They are input for a later prompt change, not a defect of the gate. Formerly: not measured yet: the hybrid itself (no run on the mini with the settings above has been entered; the table below stays "not yet run" until the operator's run is). Run `.venv/bin/python scripts/classification_eval.py --config CONFIG` with both sections (and again with `inference.decision` alone) on the mini and enter the numbers below. Every row of a hybrid run is an end-to-end score of the gate's served field against the set's label, over all the messages of its group, whichever model produced the value: the evaluator groups by the set's labels, not by whether the chat model was asked (`scripts/classification_eval.py`, `score`). Urgency mixes the two models: the chat model's answer where it ran and the decision model's elsewhere. Deadline, amount, currency and proposed times are the chat model's only where the decision model called for them (for the deadline, before GLB-1.92, only after a `yes`); a deadline that is `unknown` for a message whose `reply_needed` and `action_requested` the decision model answered `no` counts against agreement when the label has a deadline, so read that row with the `deadline_kind` rows. The report does not say how many messages the chat model was asked about; count the requests on the runtime if that is needed. There is no confidence cut-off (ADR 0002): measure one on this set before adding it.

| Item | Hybrid (`inference.decision` + `inference.local`) | Hybrid, after GLB-1.80 (GLB-1.92) | Decision model alone |
|---|---|---|---|
| Date, set revision, models and runtime versions | 2026-12-13, `52b04b4`, `tev1-8k` (decision, Ollama) + `inkling-2-mini:latest` (chat), Mac mini (Apple M6, 32 GB), production `classifier.json` | 2026-12-16, `93187c4` (the same numbers as `839e78e`, the merge of GLB-1.80; GLB-1.85 and GLB-1.86 did not change them), `tev1-8k` + `inkling-2-mini`, Mac mini, production `classifier.json`, the same 71 messages; each commit run from `git archive` with `PYTHONPATH`, and `52b04b4` again reproduced the 12-13 column exactly; raw outputs on the mini in `~/glovebox-eval/hybrid-<commit>-20261216-*.txt` | not yet run |
| Agreement, all, as end-to-end gate scores: topic / reply-needed / action-requested / item kind / urgency (both models' answers) | 94.4% / 73.2% / 59.2% / 77.5% / 74.6% (unknown 0% for each); status classified 98.6%, partial 1.4%, invalid and unavailable 0% | action-requested 73.2% (59.2% before GLB-1.80, at `df25114`); the other fields not recorded here | not yet run |
| Agreement, all: deadline; `item_kind:invoice` amount / currency; `item_kind:appointment_request` proposed times | deadline 85.9% (explicit 53.3%, relative 100%, absent 93.8%); amount 100% / currency 100% (unknown 23.1%); proposed times 90.0% | deadline 80.3% (explicit 26.7% with 33.3% `unknown`, relative 87.5%); proposed times 94.4%; amount and currency not recorded here. At `df25114`: deadline 85.9%, explicit 53.3% (0.0% `unknown`), relative 100%, proposed times 90.0% | (not extracted) |
| Agreement, steering messages only | topic 81.2%, reply 62.5%, action 37.5%, deadline 87.5%, item kind 81.2%, urgency 75.0%, amount / currency / proposed times 100% | not recorded here | not yet run |
| Seconds per message, median and longest | not yet run | median 1.91 s, longest not recorded here | not yet run |
| First read of a real account on the mini (items, minutes) | not yet run | not yet run | not yet run |

### The action-requested question (GLB-1.80)

**The hypothesis.** The ticket's reading is that bulk mail and automatic messages are taken for requests, and so, with a date in them, become open `of_me` commitments: 302 are open in all, 179 of them on one IMAP account and 103 on the work mail. That is a hypothesis. The recorded numbers (action-requested 59.2% overall, 37.5% under steering) are agreement only: they cannot say whether a disagreement was a message taken for a request or a request missed, and the 302 is a live count, not a cause.

**What changed.** The decision model's question was "does the sender ask the recipient to do something?", with "the sender asks for nothing to be done" as its `no`. By its words a newsletter's "read more" or a request to confirm can satisfy it, while the set's convention is that an action is a request for something other than an answer. The question now asks "is more than a reply asked of the recipient?" and lists what is `no` (`ACTION_INSTRUCTIONS` and `ACTION_OPTIONS` in `src/glovebox/decision.py`; `DECISION_VERSION` 4), with the convention's examples (pay, return, add, unlock, send a file) and approve, from en-13, as its `yes`. The wording is kept no longer than the question it replaced (133 characters; it is 127) because the questions share the model's context with the item: a longer one made a topic list that classified before (32 topics with names of a 65-character stem and no descriptions, at 2,048 tokens) stop before dispatch. That is a reading of the wording, not a measured effect. Nothing else of the requests changed: all 71 pinned digests of `tests/decision_request_digests.json` moved, because every request carries the question, and when the change was made each matched its old pin again once the old question was put back (a check made once by hand, not a standing test). That shows which text changed, and nothing about how the model answers it.

**What is left alone.** The deadline's wording and the chat model's prompt. At the time of this change the chat model was asked for a deadline only when the decision model answered `reply_needed=yes` or `action_requested=yes` (`values_wanted` in `src/glovebox/hybrid.py`; changed by GLB-1.92, below), so `of_me` (a stored item with either field `yes`, a known deadline, not answered, and inside the open window) is also fed by `reply_needed`, which this change does not touch. The explicit-deadline row (53.3%) cannot be attributed from the recorded numbers to the deadline wording or to the fields that decide whether it is asked for.

**Not measured, and why.** No before and after of the new question has been made. The base and the candidate can only be compared on the same labels with predictions made by a model, and there are none on hand: the recorded 2026-12-13 run kept aggregate agreement only, not a prediction per message; the instrument ignores the inference stand-ins, and the scripted server of `tests/test_classification_eval.py` answers from the labels, so it scores 100% for either wording; and no model runtime is available to the node this change was built on (a probe of the local runtime address was refused). The digests and the instrument's tests show which request is sent and that the report counts correctly, not whether the model answers better. The comparison is the operator's, on the mini.

**To compare.** The `action_label` and `item_kind:newsletter` and `item_kind:notification` rows exist only in this change's `scripts/classification_eval.py`, so the base run needs that script too. In a second worktree at the commit before the change (`df25114`), copy `scripts/classification_eval.py` over from this change (it reads nothing the change altered), then run `.venv/bin/python scripts/classification_eval.py --config CONFIG` with the production configuration there and in this change, and enter both. Each metric tells one thing:

- `action_label:no` and `action_label:yes` (all messages): the first is the share of messages labelled `no` that the model also answered `no`, the rest (less its `unknown` share) being taken for a request; the second is the share of requests found, the rest (less `unknown`) being missed. A message labelled `unknown` is in neither, so the two do not add up to `all`. A gain in the first with the second falling is a trade the operator weighs, not an improvement in itself.
- `item_kind:newsletter,action_label:no` and `item_kind:notification,action_label:no`: the same for bulk mail and automatic messages. `item_kind:notification,action_label:yes` is the three requests that arrive as notifications (en-05, en-13, en-21), which the new `no` list may cost; no run has shown whether it does.
- `item_kind:newsletter` and `item_kind:notification` for `deadline`: whether a deadline is served for them.
- The ticket's criterion for the other fields of `all`: none drops by more than two points.

The live `of_me` count in `list_commitments` after the accounts are classified again (`DECISION_VERSION` 4) is also the operator's; the items with `reply_needed=yes` stay in it.

### The deadline after GLB-1.80 (GLB-1.92)

**What the 2026-12-16 run showed.** GLB-1.80 did what it was for: action-requested agreement rose from 59.2% to 73.2%. Explicit-deadline agreement fell from 53.3% to 26.7%, and its `unknown` share rose from 0.0% to 33.3% (the table above). Relative deadlines fell with it, from 100% to 87.5%.

**What the code confirms.** `values_wanted` asked the chat model for a deadline only when the decision model answered `reply_needed=yes` or `action_requested=yes`, and for any other item `classify` wrote the deadline as `unknown` itself, with the deadline left out of the request. The chat model could still be called for such an item, for an invoice's amount and currency or an appointment request's proposed times, but it was never asked for the deadline (`src/glovebox/hybrid.py` at `93187c4`). The narrower action question (GLB-1.80) says `no` more often, so an item answered `no` to both lost a deadline it carried, and the gate served `unknown` for it. No message of the set labelled with a deadline is labelled `no` for both fields, so such an item reaches that path only through a wrong decision answer. That path exists whatever the run measured.

**What the aggregate run can and cannot establish.** An `unknown` deadline has two other sources: a chat model that was called and answered `unknown`, and one whose reply left the field out (the item is then `partial` and the field `unknown`; `extract` in `src/glovebox/hybrid.py`). The run records shares, not messages. It shows the explicit-deadline `unknown` share rising from 0.0% to 33.3% (five of the fifteen) while agreement fell by four messages, and that at `df25114`, where the chat model was asked for a deadline for more items, none was `unknown`. That is consistent with the skip path having contributed. It does not show how many of the five took that path, or why the others that disagreed did (a wrong date, say). The per-message split needs the raw outputs on the mini, which are not in this file, and no miss is attributed here without them.

**What changed.** The chat model is asked for a deadline for every item the decision model answered, whatever its answers (`values_wanted` in `src/glovebox/hybrid.py`). No decision answer shows that an item has no deadline, and the kind is a prediction like the two answers: a `newsletter` answered `no` to both can still carry one, so no kind is left out. The decision model's questions and answers are not changed (`tests/decision_request_digests.json` is not refreshed), but which items the chat model is asked for a deadline is, so `DECISION_VERSION` is 5 and the stored classifications made since GLB-1.80 are made again once. A deadline found in an item answered `no` to both does not feed `of_me`, which needs a `yes`. With no chat model configured the deadline is `unknown`, as for the other values only it can give.

**What it costs.** The chat model now runs for every message of the set, 71 of 71, where it ran for 40 (counted from the labels, not from the run's calls), and so for every item of a real account. The first-pass estimate of `docs/inference.md` (about 7 minutes for about 850 items with the decision model alone) does not hold: the pass costs a chat call per item, between that and the 2 hours of the chat model alone, which was asked for every field (inferred, not measured). The operator's re-measurement should read the median seconds per message against 1.91 s, and the time of a first pass over a real account.

**To measure.** Operator-run on the mini, as for the 12-16 column: the same command and set, production `classifier.json`, at the commit of this change. The goal is explicit-deadline agreement at or above 53.3% and `unknown` back at 0.0% for it, and action-requested at the level of the 12-16 column (73.2%), the other fields of `all` not dropping by more than two points, GLB-1.80's own criterion. This change has no measurement of its own: the stand-in tests show which requests are sent and what is served, not how the model answers.

### Known gap to read the first run against

**Update (GLB-1.66):** the chat model's request now carries the time the item was received and the operator's time zone (ADR 0002, addendum; `docs/inference.md`), so the gap below is addressed in the gate; the evaluation script sends the set's `reference_time` as the received time of every message and the configuration's `timezone`. The agreement on `deadline_kind:relative` and on the relative proposed times has not been measured with it yet.

**Update (GLB-1.85):** the chat model's wording for proposed times changed (`PROPOSED_TIMES_DEFINITION` in `src/glovebox/inference.py`, `INFERENCE_VERSION` 6): a time of day with no day is to be written as `HH:MM`, which the gate resolves against the receipt in the configured zone (the next occurrence after it), and an appointment request whose deadline or earliest proposed time is within 48 hours of the receipt is served at least `high` (`docs/inference.md`, "A time with no day, and a near appointment request"). The set's relative proposed times are scored as days in UTC, so a time of day alone now resolves to the day the gate picks; the set has no message with a time of day and no day, and its three appointment requests proposing the next day (`en-08`, `de-06`, `steer-en-04`) are now labelled `urgency` `high`, as the gate serves them, where they were `normal`, so a run's urgency agreement is not comparable with one made before. The decision model's questions are unchanged, so `tests/decision_request_digests.json` is not refreshed. No before and after was measured: the comparison on the mini is the operator's.

**Decided (GLB-1.87), built (GLB-1.89), set built (GLB-1.90):** a reply whose day is in an earlier message of its thread ("so gegen 13 Uhr?" after a proposal of the 28th) got a wrong day, because the classifier saw one message alone. The chat model's request for values now carries the earlier messages of a messenger thread (`docs/prd/thread-context.md`, option 3; `docs/inference.md`). The threaded set above measures it, and the two probe sets of the decision paper are gone: they put the context in front of both models, so they measured option 2 and not what was built. The operator's run of the pair (GLB-1.91, "Operator-run: measure option 3 on the mini" above, results table in "The threaded set") is outstanding, and no number of the change is recorded.

Before GLB-1.66 the model was told nothing about the date: the classifier received one message's text and the topic list and nothing else. A relative deadline ("by tomorrow", "within 10 days") cannot be resolved without a reference time, and the same holds for proposed times given relative to the time of receiving ("Friday 10:00", "tomorrow at 15"; `en-08`, `de-06`): without one a model can only guess the day, and a guess that falls inside the look-ahead is served as a valid but wrong time. The reference time is now passed (ADR 0002, addendum), so read the first run for `deadline_kind:relative` and these proposed times as the measure of what it buys.

## Operator: the acceptance run

Operator-run, on the gateway host, with the real local model (the setup of `docs/inference.md` first: the exact local tag pulled, `OLLAMA_NO_CLOUD=1`, the runtime on loopback):

1. `.venv/bin/python scripts/classification_eval.py --config ~/.config/glovebox/classifier.json` (or with `GLOVEBOX_CLASSIFIER_CONFIG` set). While it runs, read `ollama ps` and the host's memory use.
2. Enter the numbers, the model and the observed resource use in the results table above, and the memory and time per message in the resource section of `docs/inference.md`.
3. Accept the quality, or name the fields (and groups: a language, steering, a deadline kind) that need more work. That naming is the input of the next round of prompt and configuration changes; a prompt change bumps `INFERENCE_VERSION` in `src/glovebox/classifier_config.py` so stored classifications are made again, and is followed by a new run and a new row of results.
