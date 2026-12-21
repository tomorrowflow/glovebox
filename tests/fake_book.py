"""A fake `Book` (GLB-3.02): the cards a test gives it, read as often as it is asked.

It stands in for every provider, so that what sits above the seam (the label of a card, the
plan, the ranking) is proved without a vCard file and without Contacts. Every name, address and
number a test gives it is fictional.
"""

from glovebox.contacts.card import Card


class FakeBook:
    def __init__(self, *cards: Card) -> None:
        self._cards = list(cards)
        self.reads = 0

    def cards(self) -> list[Card]:
        self.reads += 1
        return list(self._cards)
