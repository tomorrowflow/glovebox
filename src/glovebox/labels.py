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
import ipaddress
import re
import unicodedata
from functools import lru_cache

MAX_IDENTITY_LENGTH = 254
# What a mail client shows for a sender, `Name <address>`: the operator may type it so.
NAME_AND_ADDRESS = re.compile(r"[^<>]*<([^<>]+)>")
# A mailbox whose local part is a quoted string, and a local part that needs no quotes (a
# dot-atom: runs of atom characters between single dots; an atom character is an ASCII letter
# or digit, one of the specials below, or any character outside ASCII); the text is already
# in lower case.
QUOTED_LOCAL_PART = re.compile(r'"((?:[^"\\]|\\.)*)"@(.+)', re.DOTALL)
ATOM = r"[a-z0-9!#$%&'*+/=?^_`{|}~\x80-\U0010ffff-]+"
PLAIN_LOCAL_PART = re.compile(rf"{ATOM}(?:\.{ATOM})*")
# A mail domain name: parts of one or more characters between single dots, none of them a space,
# an `@` or a character that closes or separates an address. The other kind of domain is an
# address literal in brackets, `[192.0.2.1]` or `[IPv6:2001:db8::1]` (the text is in lower case).
DOMAIN_PART = r"[^\s@.,;:<>\"()\[\]\\]+"
DOMAIN_NAME = re.compile(rf"{DOMAIN_PART}(?:\.{DOMAIN_PART})*")
ADDRESS_LITERAL = re.compile(r"\[(ipv6:)?([^\[\]]+)\]")
# A phone number as people write it: digits, with spaces, dots, dashes and brackets between.
PHONE_NUMBER = re.compile(r"\+?[0-9 ().-]+")

# What `items.contact_digest` holds for a sender whose identity cannot be spelled: no label's
# digest is empty, so it matches none.
NO_DIGEST = ""


def normalized_label(text: str) -> str:
    """`text` in Unicode normal form C, so that one name is one label however it was typed."""
    return unicodedata.normalize("NFC", text)


# What cuts a label into words: the spaces and the punctuation (`-_.'`) the label rule allows.
# Everything else in a valid label is a letter, a combining mark or a digit, so a mark never
# starts a word of its own.
WORD_SEPARATORS = re.compile(r"[ '._-]+")


@lru_cache(maxsize=1024)  # bounded: an agent chooses the queries
def label_words(text: str) -> frozenset[str]:
    """The words of a label, or of the `sender_label` filter, for matching: in Unicode normal
    form C, case-folded, and normalized again because folding can leave that form. A text of
    separators alone has none."""
    return frozenset(
        normalized_label(word.casefold())
        for word in WORD_SEPARATORS.split(normalized_label(text))
        if word
    )


def label_has_words(label: str | None, query: str) -> bool:
    """Whether every word of `query` equals a whole word of the operator's `label` (a part of
    a word, or a word the label lacks, does not match). Only an operator's label is ever
    compared: never the text a sender wrote. A query with no word matches nothing."""
    words = label_words(query)
    return label is not None and bool(words) and words <= label_words(label)


def sender_identity(contact_key: str) -> str | None:
    """The canonical spelling of a contact key (`SourceItem.contact_key`: a messenger's sender
    ID, or the mailbox address of a mail sender), or None if there is none.

    The key is kept whole, in lower case: a messenger ID is opaque (`4915…:12@s.whatsapp.net`
    is a device of `4915…@s.whatsapp.net`, not of `12@s.whatsapp.net`), and a sender ID that
    holds an address as text is no address. A phone number is its digits and a leading `+`,
    so `+49 170 1234567` and `+491701234567` are one.
    """
    spelled = unicodedata.normalize("NFC", contact_key.strip().lower())
    if PHONE_NUMBER.fullmatch(spelled):
        digits = re.sub(r"[^0-9]", "", spelled)
        return f"+{digits}" if spelled.startswith("+") and digits else digits or None
    if not spelled or len(spelled) > MAX_IDENTITY_LENGTH or not spelled.isprintable():
        return None
    return _canonical_mailbox_spelling(spelled)


def _canonical_mailbox_spelling(identity: str) -> str:
    """The same mailbox in one spelling: the quotes of a local part that does not need them
    are dropped (`"a"@x.test` is `a@x.test`), and a quoted one is written with an escape only
    before a quote or a backslash (`"a\\ b"@x.test` is `"a b"@x.test`). An identity whose local
    part is not quoted is returned as it is, so a messenger ID is never changed."""
    quoted = QUOTED_LOCAL_PART.fullmatch(identity)
    if quoted is None:
        return identity
    local = re.sub(r"\\(.)", r"\1", quoted.group(1))
    if PLAIN_LOCAL_PART.fullmatch(local):
        return f"{local}@{quoted.group(2)}"
    escaped = re.sub(r'(["\\])', r"\\\1", local)
    return f'"{escaped}"@{quoted.group(2)}'


def is_mailbox(identity: str) -> bool:
    """Whether a canonical identity (`sender_identity`, so in lower case) is a mailbox: a local
    part (a dot-atom or a quoted string, neither empty) and a domain name of non-empty parts, or
    a bracketed address literal that holds a real IP address. `sender_identity` spells an
    identity one way and does not check it, so an opaque ID or a half address passes it; the
    operator's own `label add` takes it as typed, and a bulk import uses this check to leave out
    what is plainly no address."""
    quoted = QUOTED_LOCAL_PART.fullmatch(identity)
    if quoted is not None:
        local_part, domain = quoted.groups()
        return bool(local_part) and _is_domain(domain)
    local_part, _, domain = identity.rpartition("@")
    return PLAIN_LOCAL_PART.fullmatch(local_part) is not None and _is_domain(domain)


def _is_domain(domain: str) -> bool:
    """A domain name, or an address literal that holds a real IPv4 address, or an IPv6 address
    after `IPv6:`."""
    literal = ADDRESS_LITERAL.fullmatch(domain)
    if literal is None:
        return DOMAIN_NAME.fullmatch(domain) is not None
    tag, text = literal.groups()
    parse = ipaddress.IPv6Address if tag else ipaddress.IPv4Address
    try:
        parse(text)
    except ValueError:
        return False
    return "%" not in text  # a zone ID names an interface on one host, not a mail domain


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
