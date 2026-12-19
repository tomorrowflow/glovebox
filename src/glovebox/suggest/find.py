"""`--find TEXT`: whether a line of the plan is the one the operator is looking for."""

import re
import unicodedata
from collections.abc import Iterable

from glovebox.labels import PHONE_NUMBER
from glovebox.suggest.numbers import card_number_identity


def matches(
    text: str, country_code: str | None, values: Iterable[str], identities: Iterable[str]
) -> bool:
    """Whether `text` is part of one of `values` (an ID, a number, the name of a card), with case
    and Unicode form ignored, or, where it spells a number, part of the digits of one of
    `identities`: `+49 155 5010` finds `+4915550101`, and a number in national form is rewritten
    as `--default-region` says."""
    needle = _folded(text)
    if not needle:
        return False
    if any(needle in _folded(value) for value in values):
        return True
    if not PHONE_NUMBER.fullmatch(text.strip()):
        return False
    rewritten, _ = card_number_identity(text, country_code)
    wanted = [d for d in (_digits(text), _digits(rewritten or "")) if d]
    return any(digits in _digits(identity) for digits in wanted for identity in identities)


def _folded(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold().strip()


def _digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", text)
