"""The identity rules that turn what a card holds into the keys the gate labels (GLB-1.47, ADR 0001
addendum), shared by `label import`, `label suggest` and `contacts duplicates`.

A number is taken only in international form: no default country is assumed here (a region is
an explicit choice of `suggest/numbers.py`). An address or a number that is not usable is
reported as such, never rewritten.
"""

import re

from glovebox.labels import (
    PHONE_NUMBER,
    contact_identity,
    is_mailbox,
    sender_identity,
)

# E.164: a plus sign, a country code that does not start with 0, at most 15 digits in all.
E164 = re.compile(r"\+[1-9][0-9]{6,14}")
SHOWN_NAME_LENGTH = 60

NOT_AN_ADDRESS = "not a usable email address"
NOT_A_NUMBER = "not a usable phone number"
NO_COUNTRY_CODE = "the number does not start with + and a country code, and none is guessed"


def address_identity(text: str) -> tuple[str | None, str]:
    """The canonical mailbox key `label add` would use for this address, or None and why not."""
    address = _without_scheme(text, "mailto:")
    if address != text.strip():
        address = address.split("?", 1)[0]  # a mailto URI may add header fields: `?subject=...`
    identity = contact_identity(address)
    if identity is None or not is_mailbox(identity):
        return None, NOT_AN_ADDRESS
    return identity, ""


def number_text(text: str) -> str:
    """The number as written, without a `tel:` URI wrapper and its parameters (`;ext=`), and
    without the "(0)" that some write after the country code: it is not dialed from abroad and
    is no part of the key."""
    return _without_scheme(text, "tel:").split(";", 1)[0].replace("(0)", "")


def number_identity(text: str) -> tuple[str | None, str]:
    """The E.164 key the messenger sources use for this number, or None and why not."""
    number = number_text(text)
    if not PHONE_NUMBER.fullmatch(number):
        return None, NOT_A_NUMBER
    if not number.startswith("+"):
        return None, NO_COUNTRY_CODE
    identity = sender_identity(number)
    if identity is None or not E164.fullmatch(identity):
        return None, NOT_A_NUMBER
    return identity, ""


def _without_scheme(text: str, scheme: str) -> str:
    stripped = text.strip()
    return stripped[len(scheme) :] if stripped.lower().startswith(scheme) else stripped


def shown(text: str) -> str:
    """`text` for the operator's terminal: cut short, and with every character that is not
    printable (a control or an escape code from a hostile card) written as an escape."""
    cut = text if len(text) <= SHOWN_NAME_LENGTH else text[:SHOWN_NAME_LENGTH] + "..."
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in cut)
