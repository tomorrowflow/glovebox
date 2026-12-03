"""Operator labels: what the operator calls a contact or an account (ADR 0001, addendum).

A label is written by the operator on the gate host and by nobody else. No source, sender,
organizer or agent can set one, and nothing a source says is ever turned into one: a contact
is labeled only when its identity (an address, a number or a messenger ID) is the one the
operator entered. The identity is compared in one canonical spelling on both sides, and a
messenger ID is kept whole: it is never read as an address, so two IDs that an address parser
would cut to the same text stay two contacts. A stored item keeps only a keyed digest of its
sender's identity, never the sender's own key (ADR 0004); the operator's own list of labeled
contacts keeps the identities they typed, as configuration, so that it can be listed. A
contact's label applies in every account. A phone number matches only in the form given (the
same digits with the same `+`), and a messenger contact is typed as the ID the source uses
(a WhatsApp ID is `4915…@s.whatsapp.net`, not the number).
"""

import hashlib
import hmac
import re
import unicodedata

MAX_IDENTITY_LENGTH = 254
# What a mail client shows for a sender, `Name <address>`: the operator may type it so.
NAME_AND_ADDRESS = re.compile(r"[^<>]*<([^<>]+)>")
# A phone number as people write it: digits, with spaces, dots, dashes and brackets between.
PHONE_NUMBER = re.compile(r"\+?[0-9 ().-]+")

# What `items.contact_digest` holds for a sender whose identity cannot be spelled: no label's
# digest is empty, so it matches none.
NO_DIGEST = ""


def normalized_label(text: str) -> str:
    """`text` in Unicode normal form C, so that one name is one label however it was typed."""
    return unicodedata.normalize("NFC", text)


def sender_identity(sender_key: str) -> str | None:
    """The canonical spelling of a sender's address, phone number or messenger ID, or None if
    there is none.

    The key is kept whole, in lower case: a messenger ID is opaque (`4915…:12@s.whatsapp.net`
    is a device of `4915…@s.whatsapp.net`, not of `12@s.whatsapp.net`), and a sender key that
    holds an address as text is no address. Mail keys are already the address of the From
    header, found by the mail source. A phone number is its digits and a leading `+`, so
    `+49 170 1234567` and `+491701234567` are one.
    """
    spelled = unicodedata.normalize("NFC", sender_key.strip().lower())
    if PHONE_NUMBER.fullmatch(spelled):
        digits = re.sub(r"[^0-9]", "", spelled)
        return f"+{digits}" if spelled.startswith("+") and digits else digits or None
    if not spelled or len(spelled) > MAX_IDENTITY_LENGTH or not spelled.isprintable():
        return None
    return spelled


def contact_identity(text: str) -> str | None:
    """The identity the operator means by `text`: as `sender_identity` spells it, except that
    a mail address may be typed as the From header shows it, `Ella <ELLA@x.test>`."""
    typed = NAME_AND_ADDRESS.fullmatch(text.strip())
    return sender_identity(typed.group(1) if typed else text)


def contact_digest(key: bytes, identity: str | None) -> str:
    """The keyed digest of a canonical identity: enough to match a sender to a label, not to
    recover or guess the sender. `NO_DIGEST` for none."""
    if identity is None:
        return NO_DIGEST
    material = b"\0".join((b"contact", identity.encode("utf-8", "surrogatepass")))
    return hmac.new(key, material, hashlib.sha256).hexdigest()
