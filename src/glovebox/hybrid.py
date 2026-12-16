"""The hybrid classifier: a decision model for every item, a chat model only for values.

One owner per field (ADR 0002). The decision model (`decision.py`) answers topic, reply_needed,
action_requested, item_kind and urgency for every item. The chat model (`inference.py`) is
asked only where a value has to be written out: a deadline when the sender expects an answer
or asks for something, an amount and a currency for an invoice, proposed times for an
appointment request. Where it runs, its urgency replaces the decision model's, but only when
it is `high`, `normal` or `low`: `unknown` or no answer leaves the decision model's. For every
other item it is not called.

For an item of a messenger thread the chat model's request also carries the item's earlier
messages (`thread_context.py`, ADR 0002 addendum GLB-1.89); the decision model's never does.

Neither model has a tool. The decision model returns a listed option; the chat model's reply
is read here only for the keys it was asked for, and every value it holds goes through the
validation of `classification.py` like any other proposal, so this module returns a proposal
in the same text form (JSON) as a chat model alone would.

A field nobody could fill is left out of the proposal, which validation reads as not valid:
it is `unknown` and the status `partial`. That is what a chat model that is down, or whose
reply is not what was asked for, costs: the decision model's fields stand, urgency included. A
decision model that is down, or none of whose answers is a listed option (an empty reply
included), leaves nothing to decide from, so the item is `unavailable` and the chat model is
not asked; one that answers some questions with a listed option leaves the rest `unknown` and
the status `partial`. With no chat model configured the values only it could give are
`unknown`, which is not a failure and leaves the status `classified`.
"""

import json
from collections.abc import Sequence

from glovebox.classification import (
    UNKNOWN,
    URGENCIES,
    ClassifierUnavailable,
    Reference,
    Topic,
)
from glovebox.classifier_config import ClassifierConfig
from glovebox.decision import (
    ACTION_REQUESTED,
    COMMITMENT,
    ITEM_KIND,
    REPLY_NEEDED,
    URGENCY,
    DecisionClassifier,
)
from glovebox.inference import InferenceClassifier
from glovebox.thread_context import EarlierMessage

# A value a valid proposal can hold is far shorter than this (a deadline is 35 characters, three
# proposed times about 110). A longer one is dropped here, so that it cannot push the whole
# proposal over the size validation allows and take the decision model's fields with it.
MAX_VALUE_CHARS = 256


class HybridClassifier:
    """The `Classifier` that asks the decision model about every item and the chat model, if
    there is one, for the values the decision calls for."""

    def __init__(self, decision: DecisionClassifier, chat: InferenceClassifier | None) -> None:
        self._decision = decision
        self._chat = chat

    def classify(self, text: str, topics: Sequence[Topic], reference: Reference) -> str:
        return self.classify_in_thread(text, topics, reference, ())

    def classify_in_thread(
        self,
        text: str,
        topics: Sequence[Topic],
        reference: Reference,
        earlier: Sequence[EarlierMessage],
    ) -> str:
        """`classify`, the chat model's request for values also carrying the earlier messages of
        the item's thread. The decision model never does: it is asked about the item alone."""
        # Only the chat model is told the reference time: the decision model answers listed options.
        proposal: dict[str, object] = dict(self._decision.decide(text, topics))
        wanted = values_wanted(proposal)
        if "deadline" not in wanted:
            proposal["deadline"] = UNKNOWN  # nobody was asked for one: none is stated
        if self._chat is None:
            # Nobody here can write these out, so they are not stated either.
            proposal.update(dict.fromkeys(wanted, UNKNOWN))
        elif wanted:
            given = extract(self._chat, text, (URGENCY, *wanted), reference, earlier)
            if given.get(URGENCY) not in URGENCIES:
                given.pop(URGENCY, None)  # no urgency from the chat model: the decision's stands
            proposal.update(given)
        return json.dumps(proposal)

    def commitment(self, text: str, reference: Reference) -> str:
        """The proposal for a message the operator wrote: the decision model says whether it
        promises something, and only for a yes is the chat model asked when it is due. With no
        chat model a promise's due time is `unknown`; a chat model that fails leaves it out of
        the proposal, which validation reads as not valid."""
        proposal: dict[str, object] = dict(self._decision.decide_commitment(text))
        if proposal.get(COMMITMENT) == "yes":
            if self._chat is None:
                proposal["due"] = UNKNOWN
            else:
                proposal.update(extract(self._chat, text, ("due",), reference))
        return json.dumps(proposal)


def extract(
    chat: InferenceClassifier,
    text: str,
    fields: Sequence[str],
    reference: Reference,
    earlier: Sequence[EarlierMessage] = (),
) -> dict[str, object]:
    """The values of `fields` the chat model gave, and none if it failed or did not answer
    with an object."""
    try:
        reply = json.loads(chat.extract(text, fields, reference, earlier))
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
    if "yes" in (decided.get(REPLY_NEEDED), decided.get(ACTION_REQUESTED)):
        wanted.append("deadline")
    kind = decided.get(ITEM_KIND)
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
