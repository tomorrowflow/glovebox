"""The message stores the Contacts sync reads (GLB-4.04, `docs/prd/contacts-sync.md`, "Sources").

Only the local messenger stores of the sidecar's config, through the readers `label suggest` uses:
`imessage` and `whatsapp` (with the LID map of `session.db`, under the bounds of the GLB-2.00
addendum). No mail source (a mail read is a network login every 15 minutes, and mail has neither a
hard link nor a hint) and not Signal Desktop (it needs the Keychain and is a one-off run by its own
guide). A source that fails is counted and the others carry on; with none that could be read, the
caller does nothing with them.

Who, which way and when, and never a message's content, as in `label suggest`. **No name column is
selected here**: the reader is asked for no name (`with_names=False`), and a contact-chosen name is
read only by `chosen_name`, for the one candidate a card is being made for, from the two columns of
the contact's own (`whatsapp.CHOSEN_COLUMNS`), and goes to the card's hint and nowhere else.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from glovebox.contacts.hint import hint_of
from glovebox.suggest import imessage, whatsapp
from glovebox.suggest.config import DEFAULT_WINDOW_YEARS, SourceConfig, read_document
from glovebox.suggest.events import Event, Links, SuggestError, merged

KINDS = ("imessage", whatsapp.CHANNEL)
EVENT_WINDOW_DAYS = 90  # a real exchange is two-way inside this many days


@dataclass(frozen=True)
class Stores:
    """What one read of the stores gave: the events, what they record of which identities are one
    chat or one number (`Links`), the IDs the WhatsApp store holds, and how many sources were
    read and failed. `whatsapp_sources` are where a hint is looked for."""

    events: tuple[Event, ...]
    links: Links
    known_ids: frozenset[str]
    read: int
    failed: int
    window: timedelta
    whatsapp_sources: tuple[SourceConfig, ...]

    @property
    def usable(self) -> bool:
        """At least one source was read: otherwise there is nothing to join or to offer."""
        return self.read > 0


def sync_sources(path: Path) -> tuple[tuple[SourceConfig, ...], timedelta]:
    """The `imessage` and `whatsapp` sources of the config file `path` and its window. A config
    with no `sources` has none (the sync then reads nothing here); the kinds the sync does not read
    are left out, never read. A source entry that is wrong is the operator's to fix."""
    document = read_document(path)
    if not isinstance(document, dict):
        raise SuggestError("the config file is a JSON object")
    years = document.get("window_years", DEFAULT_WINDOW_YEARS)
    if not isinstance(years, int | float) or isinstance(years, bool) or not 0 < years <= 20:
        raise SuggestError("`window_years` is a number from above 0 to 20")
    listed = document.get("sources", [])
    if not isinstance(listed, list):
        raise SuggestError("`sources` is a list")
    sources = []
    for entry in listed:
        kind = entry.get("kind") if isinstance(entry, dict) else None
        if not isinstance(kind, str):
            raise SuggestError("every source needs a `kind`")
        if kind in KINDS:
            source = SourceConfig(kind, entry)
            source.path()
            sources.append(source)
    return tuple(sources), timedelta(days=365 * years)


def read_stores(sources: tuple[SourceConfig, ...], window: timedelta, now: datetime) -> Stores:
    """Read each source over `window`, no name column of any: a source that cannot be read is
    counted in `failed`, whatever the reason, and its text is never kept."""
    reads = []
    failed = 0
    for source in sources:
        try:
            if source.kind == "imessage":
                reads.append(imessage.read_events(source, now - window))
            else:
                reads.append(whatsapp.read_events(source, now - window, with_names=False))
        except SuggestError:
            failed += 1
    return Stores(
        events=tuple(event for read in reads for event in read.events),
        links=merged(read.links for read in reads),
        known_ids=frozenset(known for read in reads for known in read.known_ids),
        read=len(reads),
        failed=failed,
        window=window,
        whatsapp_sources=tuple(source for source in sources if source.kind == whatsapp.CHANNEL),
    )


def chosen_name(stores: Stores, jids: Collection[str]) -> str | None:
    """The one hint for a candidate whose WhatsApp IDs are `jids`: the name that contact chose for
    themselves, if it passes the label rule unchanged (`hint.hint_of`), else None. Read here and
    nowhere else, for one candidate at a time, and never kept: the caller hands it to the card."""
    for source in stores.whatsapp_sources:
        for push, business in whatsapp.contact_chosen_names(source, jids).values():
            if (hint := hint_of(push, business)) is not None:
                return hint
    return None
