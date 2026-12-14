"""The decision request of an item that fits is the one the gate always sent (ticket GLB-1.60).

The evaluation (`scripts/classification_eval.py`, `docs/classification-quality.md`) scores the
model's answers to these requests, so a request that has not changed gives the same numbers.
The refit of GLB-1.60 only acts after Ollama refuses a request; the first send is still fitted
by the estimate in `decision.py`. This pins that: for every message of the fictional evaluation
set, at the context of the `tev1-8k` tag (8192 tokens), the SHA-256 of the request body as
the gate sends it is the one recorded in `decision_request_digests.json`, and each message is
asked about once. Every message is short and goes whole, so the pin guards the questions and
the fit's room for them, not the cutting of a long item (that is `tests/test_decision.py`).

The digests were captured on the commit before GLB-1.60 (`511c9ac`, the merge-base with
`origin/main`) with `request_digests()` below, run against that commit's `src/`. To refresh
them after a change to the fit or the questions that is meant to change requests, write the
result of `request_digests()` on the new code to the file, and say in the commit that the
evaluation has to be run again on the model host.

GLB-1.80 refreshed them once: the `action_requested` question has new wording (`ACTION_INSTRUCTIONS`, `ACTION_OPTIONS`),
so all 71 requests changed, and each matches its old digest again when the old question is put
back in its place. The evaluation has to be run again on the model host.
"""

import hashlib
import json
from pathlib import Path

from glovebox.classifier_config import Endpoint
from glovebox.decision import DecisionClassifier
from tests.decision_standin import deciding
from tests.test_classification_eval import SET

DIGESTS = Path(__file__).with_name("decision_request_digests.json")
CONTEXTS = (8192,)
ANSWERS = {
    "topic": "other",
    "reply_needed": "no",
    "action_requested": "no",
    "item_kind": "other",
    "urgency": "low",
}


def request_digests() -> dict[str, dict[str, str]]:
    """The SHA-256 of each evaluation message's decision request body, by context and message
    ID, as the gate in the importing environment sends it. Fails if a message is asked about
    more than once, which only a refusal by the stand-in would make it."""
    digests: dict[str, dict[str, str]] = {}
    for context in CONTEXTS:
        with deciding(ANSWERS, context=context) as server:
            backend = DecisionClassifier(Endpoint(server.url, "tev1-8k"))
            for item in SET.items:
                before = len(server.raw_bodies)
                backend.decide(item.text, SET.topics)
                assert len(server.raw_bodies) == before + 1, f"{item.id} was asked about twice"
        digests[str(context)] = {
            item.id: hashlib.sha256(body).hexdigest()
            for item, body in zip(SET.items, server.raw_bodies, strict=True)
        }
    return digests


def test_the_request_of_every_evaluation_message_that_fits_is_unchanged() -> None:
    pinned = json.loads(DIGESTS.read_text())

    current = request_digests()

    assert current.keys() == pinned.keys()
    for context, by_item in current.items():
        assert by_item.keys() == pinned[context].keys(), context
        changed = [item for item, digest in by_item.items() if digest != pinned[context][item]]
        assert changed == [], f"requests changed at context {context}"


def test_the_pinned_requests_are_those_of_the_whole_evaluation_set() -> None:
    pinned = json.loads(DIGESTS.read_text())

    assert {item.id for item in SET.items} == set(pinned[str(CONTEXTS[-1])])
