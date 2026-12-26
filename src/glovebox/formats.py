"""The shapes of the values that cross the gate, shared by the store that mints them and
the output validator that checks them."""

import unicodedata
from datetime import UTC, datetime

HANDLE_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"  # a-z and 2-7
HANDLE_LENGTH = 24
HANDLE_PATTERN = rf"^[a-z2-7]{{{HANDLE_LENGTH}}}$"

MINUTE_FORMAT = "%Y-%m-%dT%H:%MZ"
# [0-9], not \d: the validator's regex engine takes \d to match digits of any script.
MINUTE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z$"
MINUTE_LENGTH = 17


def minute(moment: datetime) -> str:
    return moment.strftime(MINUTE_FORMAT)


def from_minute(text: str) -> datetime:
    """The UTC time that a stored `minute` names."""
    return datetime.strptime(text, MINUTE_FORMAT).replace(tzinfo=UTC)


# An operator-chosen topic ID. `other` and `unknown` fit it too: they are reserved, so no
# configured topic can take them, but an item can carry them.
TOPIC_ID_PATTERN = r"^[a-z][a-z0-9_]{0,23}$"
TOPIC_ID_MAX_LENGTH = 24
TOPIC_OTHER = "other"
TOPIC_UNKNOWN = "unknown"
RESERVED_TOPICS = (TOPIC_OTHER, TOPIC_UNKNOWN)
MAX_TOPICS = 32

# An operator-written label for a contact or an account (ADR 0001, addendum): 1 to 40
# characters, each a letter of any script (with the combining marks its script puts after a
# letter), a decimal digit, a space or one of `-_.'`, never starting or ending with a space, in
# Unicode normal form C. `is_label` is the rule. The published schema carries `LABEL_PATTERN`
# beside it, a superset every client's regex dialect reads alike (Unicode classes such as
# `\p{L}` are not portable, and a client that cannot read a pattern fails the call; the length
# is bounded by the schema's own limits, which count characters, not by the pattern); the
# output validator and the input check apply `is_label` as well.
LABEL_MAX_LENGTH = 40
LABEL_PATTERN = r"^\S(.*\S)?$"
LABEL_PUNCTUATION = " '._-"
LABEL_RULE = (
    "a label is 1 to 40 letters, digits, spaces, '.', '_', '-' or \"'\", "
    "and does not start or end with a space"
)


def is_label(text: str) -> bool:
    if not 0 < len(text) <= LABEL_MAX_LENGTH or not unicodedata.is_normalized("NFC", text):
        return False
    on_a_letter = False  # whether a combining mark here would sit on a letter
    for character in text:
        if unicodedata.category(character).startswith("M"):
            if not on_a_letter:
                return False
        elif character.isalpha():
            on_a_letter = True
        elif character.isdecimal() or character in LABEL_PUNCTUATION:
            on_a_letter = False
        else:
            return False
    return text[-1] != " " and text[0] != " "


# An invoice amount: 0.00 to 1000000.00, two places, no sign and no leading zeros.
AMOUNT_MAX = 1_000_000
AMOUNT_PATTERN = r"^(0|[1-9][0-9]{0,5})\.[0-9]{2}$|^1000000\.00$"
AMOUNT_MAX_LENGTH = len(f"{AMOUNT_MAX}.00")
MAX_PROPOSED_TIMES = 3

# Limits that bound side channels (ADR 0001).
WINDOW_DAYS = 30  # mail is neither ingested nor served beyond this
COMMITMENT_OPEN_DAYS = 7  # a commitment is open until its due minute and this many days after
LOOK_AHEAD_DAYS = 90  # calendar events are neither ingested nor served beyond this
MAX_EVENTS = 2000  # events kept for one calendar account; later ones count as skipped
MAX_ITEMS = 50  # items, events, windows or groups in one response
MAX_ACCOUNTS = 50  # accounts one token covers, so one response lists them all
COUNT_CAP = 1000  # a count above this is reported as COUNT_CAPPED

COUNT_CAPPED = f"{COUNT_CAP}+"
# No leading zeros: a count has one spelling.
COUNT_PATTERN = rf"^(0|[1-9][0-9]{{0,2}}|{COUNT_CAP}|{COUNT_CAP}\+)$"
COUNT_MAX_LENGTH = len(COUNT_CAPPED)

# Items the source delivered that could not be understood. The cap is small on purpose:
# the number is the one thing a sender of malformed mail can steer.
SKIPPED_CAP = 10
SKIPPED_CAPPED = f"{SKIPPED_CAP}+"
SKIPPED_PATTERN = rf"^([0-9]|{SKIPPED_CAP}|{SKIPPED_CAP}\+)$"
SKIPPED_MAX_LENGTH = len(SKIPPED_CAPPED)

# A page cursor: 4 bytes of offset and 16 of MAC, base64url without padding.
CURSOR_LENGTH = 27
CURSOR_PATTERN = rf"^[A-Za-z0-9_-]{{{CURSOR_LENGTH}}}$"
