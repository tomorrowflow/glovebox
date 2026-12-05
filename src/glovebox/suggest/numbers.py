"""Phone numbers in national form, for matching only.

A vCard often holds `0170 1234567`, where the messengers know `+491701234567`. With
`--default-region`, a number with no `+` is rewritten the way the region dials it from abroad:
`00` is `+`, and a single leading `0` is `+` and the region's country code. The table is small
and built in, and holds only regions whose trunk prefix is that `0`. A rewritten number is only
ever a guess for matching, so the plan marks every one.
"""

import re

from glovebox.label_import import number_identity, number_text
from glovebox.labels import PHONE_NUMBER
from glovebox.suggest.events import SuggestError

COUNTRY_CODES = {
    "DE": "49",
    "AT": "43",
    "CH": "41",
    "NL": "31",
    "BE": "32",
    "FR": "33",
    "GB": "44",
}


def country_code(region: str) -> str:
    """The country code of a region such as `DE`, or an error naming the known regions."""
    code = COUNTRY_CODES.get(region.strip().upper())
    if code is None:
        raise SuggestError(f"--default-region is one of: {', '.join(COUNTRY_CODES)}")
    return code


def card_number_identity(text: str, code: str | None) -> tuple[str | None, bool]:
    """The E.164 identity of a vCard number, and whether it was rewritten from national form
    (only if `code`, the default region's country code, is given); None if it has none."""
    number = number_text(text)
    rewritten = False
    if code is not None and PHONE_NUMBER.fullmatch(number) and not number.startswith("+"):
        digits = re.sub(r"[^0-9]", "", number)
        if digits.startswith("00"):
            number, rewritten = f"+{digits[2:]}", True
        elif digits.startswith("0"):
            number, rewritten = f"+{code}{digits[1:]}", True
    identity, _ = number_identity(number)
    return identity, rewritten and identity is not None
