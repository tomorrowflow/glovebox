"""The vCard file the operator exported, as a `Book`: the one provider that ships."""

from pathlib import Path

from glovebox.contacts.book import BookEmpty, BookUnreadable
from glovebox.contacts.card import Card
from glovebox.vcard import parse_cards


class VCardBook:
    def __init__(self, path: Path) -> None:
        self.path = path

    def cards(self) -> list[Card]:
        try:
            cards = parse_cards(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError) as error:
            raise BookUnreadable(str(error)) from None
        if not cards:
            raise BookEmpty
        return cards
