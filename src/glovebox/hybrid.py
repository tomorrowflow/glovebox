"""The hybrid classifier: a decision model for every item, a chat model only for values.

One owner per field (ADR 0002). The decision model (`decision.py`) answers topic, reply_needed,
action_requested and item_kind for every item, and urgency where the chat model does not run.
The chat model (`inference.py`) is asked only where a value has to be written out: a deadline
when the sender expects an answer or asks for something, an amount and a currency for an
invoice, proposed times for an appointment request. Where it runs it owns urgency too. For
every other item it is not called.

Neither model has a tool. The decision model returns a listed option; the chat model's reply
is read here only for the keys it was asked for, and every value it holds goes through the
validation of `classification.py` like any other proposal, so this module returns a proposal
in the same text form (JSON) as a chat model alone would.

A field nobody could fill is left out of the proposal, which validation reads as not valid:
it is `unknown` and the status `partial`. That is what a chat model that is down, or whose
reply is not what was asked for, costs: the decision model's fields stand. A decision model
that is down leaves nothing to decide from, so the item is `unavailable` and the chat model is
not asked. With no chat model configured the values only it could give are `unknown`.
"""

import json
from collections.abc import Sequence

from glovebox.classification import UNKNOWN, ClassifierUnavailable, Topic
from glovebox.classifier_config import ClassifierConfig
from glovebox.decision import DecisionClassifier
from glovebox.inference import InferenceClassifier

# A value a valid proposal can hold is far shorter than this (a deadline is 35 characters, three
# proposed times about 110). A longer one is dropped here, so that it cannot push the whole
# proposal over the size validation allows and take the decision model's fields with it.
MAX_VALUE_CHARS = 256


class HybridClassifier:
    def __init__(self, decision: DecisionClassifier, extractor: InferenceClassifier | None) -> None:
        self._decision = decision
        self._extractor = extractor

    def classify(self, text: str, topics: Sequence[Topic]) -> str:
        proposal: dict[str, object] = dict(self._decision.decide(text, topics))
        wanted = values_wanted(proposal)
        if "deadline" not in wanted:
            proposal["deadline"] = UNKNOWN  # nobody was asked for one: none is stated
        if self._extractor is None:
            # Nobody here can write these out, so they are not stated either.
            proposal.update(dict.fromkeys(wanted, UNKNOWN))
        elif wanted:
            proposal.pop("urgency", None)
            proposal.update(extract(self._extractor, text, ("urgency", *wanted)))
        return json.dumps(proposal)


def extract(extractor: InferenceClassifier, text: str, fields: Sequence[str]) -> dict[str, object]:
    """The values of `fields` the chat model gave, and none if it failed or did not answer
    with an object."""
    try:
        reply = json.loads(extractor.extract(text, fields))
    except (ClassifierUnavailable, ValueError, RecursionError):
        return {}
    if not isinstance(reply, dict):
        return {}
    return {
        field: reply[field]
        for field in fields
        if field in reply and len(json.dumps(reply[field])) <= MAX_VALUE_CHARS
    }


def values_wanted(decided: dict[str, object]) -> tuple[str, ...]:
    """The values only a chat model can give, for what the decision model answered."""
    wanted: list[str] = []
    if "yes" in (decided.get("reply_needed"), decided.get("action_requested")):
        wanted.append("deadline")
    kind = decided.get("item_kind")
    if kind == "invoice":
        wanted += ["amount", "currency"]
    elif kind == "appointment_request":
        wanted.append("proposed_times")
    return tuple(wanted)


def local_classifier(config: ClassifierConfig) -> HybridClassifier | InferenceClassifier:
    """The classifier of the `local` route: the decision model and the chat model the
    configuration names, either alone, or both together."""
    chat = InferenceClassifier(config.local, "local") if config.local is not None else None
    if config.decision is None:
        if chat is None:
            raise ValueError("the local route needs a chat model or a decision model")
        return chat
    return HybridClassifier(DecisionClassifier(config.decision), chat)
