"""The gate keys of a card: its mail addresses and phone numbers, in the spelling the labels use.

Both sides of a match spell an identity the same way (`labels.contact_identity`, the rules of
`label_import`), so a card's identity is the key a label or a message source holds. A number
in national form is rewritten the way the default region dials it, for joining only
(`suggest/numbers.py`).
"""

from dataclasses import dataclass

from glovebox.contacts.card import Card
from glovebox.label_import import address_identity
from glovebox.suggest.numbers import card_number_identity


@dataclass(frozen=True)
class CardIdentity:
    value: str
    rewritten: bool  # a guess from national form, kept only where something matched it


def card_identities(card: Card, country_code: str | None) -> tuple[CardIdentity, ...]:
    """The distinct identities of `card`, addresses first and each group in the order of the
    card. A value that is no usable address or number is dropped; a number that the card also
    holds in international form is not a guess."""
    found: dict[str, CardIdentity] = {}
    for email in card.emails:
        identity, _ = address_identity(email)
        if identity is not None:
            found.setdefault(identity, CardIdentity(identity, False))
    for number in card.numbers:
        identity, rewritten = card_number_identity(number, country_code)
        if identity is not None and (identity not in found or found[identity].rewritten):
            found[identity] = CardIdentity(identity, rewritten)
    return tuple(found.values())
