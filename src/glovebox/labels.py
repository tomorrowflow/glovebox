"""Operator labels: what the operator calls a contact or an account (ADR 0001, addendum).

A label is written by the operator on the gate host and by nobody else. No source, sender,
organizer or agent can set one, and nothing a source says is ever turned into one: a contact
is labeled only when its identity (an address, a number or a messenger ID) is the one the
operator entered. The identity is compared in one canonical spelling on both sides. A stored
item keeps only a keyed digest of its sender's identity, never the sender's own key (ADR
0004); the operator's own list of labeled contacts keeps the identities they typed, as
configuration, so that it can be listed. A contact's label applies in every account, and a
phone number matches only in the form given (the same digits with the same `+`).
"""

import hashlib
import hmac
import re
import unicodedata

from glovebox.sources import sender_key_of

MAX_IDENTITY_LENGTH = 254
# A phone number as people write it: digits, with spaces, dots, dashes and brackets between.
PHONE_NUMBER = re.compile(r"\+?[0-9 ().-]+")

# What `items.contact_digest` holds for a sender whose identity cannot be spelled: no label's
# digest is empty, so it matches none.
NO_DIGEST = ""


def normalized_label(text: str) -> str:
    """`text` in Unicode normal form C, so that one name is one label however it was typed."""
    return unicodedata.normalize("NFC", text)


def contact_identity(text: str) -> str | None:
    """The canonical spelling of an address, a phone number or a messenger ID, or None if
    there is none.

    The same function reads what the operator types and what a source gave as the sender, so
    that `Ella <ELLA@x.test>`, `ella@x.test` and `ELLA@X.TEST` are one contact, and so are
    `+49 170 1234567` and `+491701234567`.
    """
    spelled = text.strip()
    if PHONE_NUMBER.fullmatch(spelled):
        # Before the address parser, which takes `(555)` for a comment and drops it.
        digits = re.sub(r"[^0-9]", "", spelled)
        return f"+{digits}" if spelled.startswith("+") and digits else digits or None
    key = sender_key_of(text)
    if key is None or len(key) > MAX_IDENTITY_LENGTH or not key.isprintable():
        return None
    return key


def contact_digest(key: bytes, text: str) -> str:
    """The keyed digest of a contact's identity: enough to match a sender to a label, not to
    recover or guess the sender. `NO_DIGEST` if the identity has no canonical spelling."""
    identity = contact_identity(text)
    if identity is None:
        return NO_DIGEST
    material = b"\0".join((b"contact", identity.encode("utf-8", "surrogatepass")))
    return hmac.new(key, material, hashlib.sha256).hexdigest()
