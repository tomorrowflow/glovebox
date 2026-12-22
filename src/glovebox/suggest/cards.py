"""The cards of the people `label suggest --contacts` confirms on no card (GLB-3.07,
`docs/prd/contacts-source-of-truth.md`, "New cards").

A person the operator labeled at a line of "not on a card" is a candidate: the identities a source
recorded for one chat or one mail sender, with the number the sources tie them to. When such a
person has a number or an address a card can hold, the operator is asked, once and after every
label question, whether to add a card for them (or for each, with `p`) to the group "Glovebox" of
the pinned container. The card holds the confirmed label and the person's E.164 number and
canonical address, nothing else: a LID, a Signal service ID or any other ID stays in the gate, and
a person who is only an ID gets no card (a name alone could only ever be joined by the name).

Contacts first, then the gate (`contacts/newcards.py`): the cards are made and read back before
the labels and ties are written, and if they are not all made the gate is not written at all.
Once a card is there, the number or address it holds is labeled with the person's label too, so
that the person is not proposed again to be labeled under what the card now holds: the operator
confirmed that card, with that name, for that number.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TextIO

from glovebox.contacts.newcards import INTERRUPTED, Added, CardMaker, CardsNotAdded, Wish
from glovebox.contacts.plan import join_key
from glovebox.label_import import E164, shown
from glovebox.suggest.unmatched import Candidate


@dataclass(frozen=True)
class Offer:
    """A person confirmed on no card: the identities their label was confirmed under, and the
    card that would be made for them."""

    identities: tuple[str, ...]
    wish: Wish

    def also_labeled(self) -> list[tuple[str, tuple[str, ...]]]:
        """The identities of the card that the label was not confirmed under (a number the
        sources tie a LID to), each labeled with it once the card is there."""
        return [
            (self.wish.label, (identity,))
            for identity in sorted(self.wish.identities - set(self.identities))
        ]


@dataclass(frozen=True)
class CardPlan:
    """What a `--contacts` run needs to make cards: the maker, the candidates of the plan by their
    identities (a line's identities are what its label is written under), the container in fixed
    words for the question, the run's date (UTC) and the region's country code."""

    maker: CardMaker
    candidates: Mapping[tuple[str, ...], Candidate]
    where: str
    day: date
    code: str | None

    def offers(self, confirmed: Sequence[tuple[str, tuple[str, ...]]]) -> list[Offer]:
        """The people confirmed at a line of "not on a card" who have a number or an address a
        card can hold, with the label confirmed for them."""
        offers = []
        for label, identities in confirmed:
            candidate = self.candidates.get(identities)
            wish = None if candidate is None else wish_of(label, candidate)
            if wish is not None:
                offers.append(Offer(identities, wish))
        return offers


def wish_of(label: str, candidate: Candidate) -> Wish | None:
    """The card of a candidate: its E.164 numbers and canonical addresses, those a source
    recorded for it and the number the sources tie its IDs to; none of its other IDs. None where
    it has nothing a card can hold."""
    held = [*candidate.identities, *([candidate.number] if candidate.number else [])]
    keys = list(dict.fromkeys(key for key in held if join_key(key) == key))
    numbers = tuple(key for key in keys if E164.fullmatch(key))
    emails = tuple(key for key in keys if not E164.fullmatch(key))
    if not numbers and not emails:
        return None
    return Wish(label, numbers, emails)


def ask_cards(plan: CardPlan, offers: Sequence[Offer], out: TextIO, stdin: TextIO) -> list[Offer]:
    """The offers the operator confirms: all for `y`, those answered one by one for `p`, none for
    anything else, the end of the input included."""
    count = len(offers)
    question = (
        f"add {count} card{'s' if count != 1 else ''} for the people confirmed on no card"
        f' to "Glovebox" in {plan.where}? [y/N/p]'
    )
    out.write(f"{question} ")
    out.flush()
    answer = stdin.readline().strip().lower()
    if answer == "y":
        return list(offers)
    if answer != "p":
        return []
    chosen = []
    for offer in offers:
        who = ", ".join(shown(identity) for identity in sorted(offer.wish.identities))
        out.write(f"{shown(offer.wish.label)}  {who}? [y/N] ")
        out.flush()
        if stdin.readline().strip().lower() == "y":
            chosen.append(offer)
    return chosen


def make_cards(plan: CardPlan, offers: Sequence[Offer], out: TextIO) -> Added | None:
    """Make the cards of `offers` and say what was done; None, with the reason printed, where they
    are not all there, which leaves the gate unwritten."""
    try:
        added = plan.maker.add(
            [offer.wish for offer in offers], day=plan.day, country_code=plan.code
        )
    except CardsNotAdded as failed:
        for line in failed.lines():
            print(line, file=out)
        return None
    except KeyboardInterrupt:
        print(f"\n{INTERRUPTED}", file=out)
        return None
    print(added.line(), file=out)
    return added
