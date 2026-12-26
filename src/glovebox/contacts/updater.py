"""The updater's backend: Apple's Contacts framework through PyObjC (GLB-4.03).

Only the operator runs it, on the Mac mini, in Terminal, after the live reader has been granted
access (`framework.py`): `.venv/bin/pip install -c constraints.txt -e ".[contacts]"` first. It is
the only file that builds a save request that changes a card that exists, and it is imported
lazily, in `PyObjCUpdater.__init__`, so that it loads where PyObjC is not installed, and nothing
the gate loads reaches it (`live.pyobjc_updater` imports it only when a card is to be marked).

It holds no decision. It executes the one operation of `updater_api.py`, add the marker, and no
other: it looks the card up in the container it is given (an empty identifier, which would mean the
default container, is refused first), fetches the container's cards as stored, with the identifier
and the labeled dates and no other key (never the note, and never a unified card), refuses a card
that already has the mark, and saves a mutable copy whose dates are the
ones the card had and one more. A property that was not fetched cannot be changed (Apple's
documentation of `CNMutableContact`), so the name, the numbers, the addresses, the photo, the note,
the postal addresses and every other field of the card are not in the object that is saved. It
names no setter of a name, no call that deletes a card or a group and none that merges or links.
What the framework did with the request is not taken from its answer: the caller reads the book
back (`contacts/marking.py`).

It cannot run on the factory nodes (Linux). Its shape comes from Apple's documentation
(`CNSaveRequest.update`), the PyObjC bridge's
rules (a method's trailing `NSError **` is passed as `None` and comes back in the result tuple) and
what the probe (GLB-3.01) used; `tests/test_contacts_updater.py` runs it over a fake of the
framework's modules that refuses a property that was not fetched, and the real one is the operator's
acceptance run.
"""

from collections.abc import Sequence
from datetime import date
from typing import Any

from glovebox.contacts.framework import PyObjCFramework
from glovebox.contacts.framework_api import FrameworkFailed, NotInstalled
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.marker import DATE_FIELD, MARKER_WORDS, has_date_marker
from glovebox.contacts.updater_api import Saved, UpdaterFailed


class PyObjCUpdater:
    def __init__(self) -> None:
        try:
            import Contacts
            import Foundation
        except ImportError as error:
            raise NotInstalled from error
        self._c = Contacts
        self._ns = Foundation
        self._store = Contacts.CNContactStore.alloc().init()
        self._reader = PyObjCFramework(DATE_FIELD)

    def containers(self) -> Sequence[ContainerRecord]:
        try:
            return self._reader.containers()
        except FrameworkFailed:
            raise UpdaterFailed from None

    def add_marker(self, container: str, card: str, day: date) -> Saved:
        try:
            return self._add_marker(container, card, day)
        except UpdaterFailed:
            raise
        except Exception:
            # Only that it failed: the framework's message can quote what it was asked about, and
            # the caller reads the card back to see what, if anything, was done.
            raise UpdaterFailed from None

    def _add_marker(self, container: str, card: str, day: date) -> Saved:
        # An empty container identifier would mean the default container.
        if not container or not card:
            raise UpdaterFailed
        # The card is fetched where the probe of GLB-4.01 fetched the card it updated, which
        # worked on a card with a note, a photo and a postal address: in the one container, as
        # stored, with the dates key and the identifier, and picked by its identifier. A fetch of
        # the card by its identifier alone is not made (the operator's run of GLB-4.03 had every
        # save of a card with a note refused, error 134092).
        in_container = self._c.CNContact.predicateForContactsInContainerWithIdentifier_(container)
        found = [
            contact
            for contact in self._fetch(in_container, [self._c.CNContactDatesKey])
            if str(contact.identifier()) == card
        ]
        if len(found) != 1:
            raise UpdaterFailed
        contact = found[0]
        dates = list(contact.dates())
        if any(
            has_date_marker(
                str(field.label() or ""),
                int(field.value().year()),
                int(field.value().month()),
                int(field.value().day()),
            )
            for field in dates
        ):
            raise UpdaterFailed
        mutable = contact.mutableCopy()
        mutable.setDates_([*dates, self._marker(day)])
        request = self._c.CNSaveRequest.alloc().init()
        request.updateContact_(mutable)
        ok, _ = self._store.executeSaveRequest_error_(request, None)
        return Saved(bool(ok))

    # -- helpers

    def _marker(self, day: date) -> Any:
        """The labeled date `added by Glovebox`: the words and the date of the run."""
        components = self._ns.NSDateComponents.alloc().init()
        components.setYear_(day.year)
        components.setMonth_(day.month)
        components.setDay_(day.day)
        return self._c.CNLabeledValue.labeledValueWithLabel_value_(MARKER_WORDS, components)

    def _fetch(self, predicate: Any, keys: Sequence[Any]) -> list[Any]:
        """The stored cards (never unified with another container's) that match `predicate`,
        fetched with the identifier and `keys`. An enumeration that stops with an error is a
        failure and what it had read is dropped."""
        request = self._c.CNContactFetchRequest.alloc().initWithKeysToFetch_(
            [self._c.CNContactIdentifierKey, *keys]
        )
        request.setPredicate_(predicate)
        request.setUnifyResults_(False)
        found: list[Any] = []

        def collect(contact: Any, stop: Any) -> None:
            found.append(contact)

        ok, _ = self._store.enumerateContactsWithFetchRequest_error_usingBlock_(
            request, None, collect
        )
        if not ok:
            raise UpdaterFailed
        return found
