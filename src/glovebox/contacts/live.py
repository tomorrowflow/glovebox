"""The live book: Contacts as the commands read it. Ticket 5 of the spec (GLB-3.05) provides the
reader; until then the commands that need it fail with one fixed line."""

from glovebox.contacts.book import BookRefused, LiveBook, Refusal


def open_live_book() -> LiveBook:
    """The reader of Contacts, or a refusal while none ships."""
    raise BookRefused(Refusal.NO_READER)
