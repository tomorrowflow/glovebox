"""The writer's backend: Apple's Contacts framework through PyObjC (GLB-3.07).

Only the operator runs it, on the Mac mini, in Terminal, after the live reader has been granted
access (`framework.py`): `.venv/bin/pip install -c constraints.txt -e ".[contacts]"` first. It is
a file of the writes and the only one that builds a save request for the sidecar (the probe's own
backend, `probe_framework.py`, is the probe's); it is imported lazily, in
`PyObjCWriter.__init__`, so that it loads where PyObjC is not installed, and nothing the gate
loads reaches it (`live.pyobjc_writer` imports it only when a card is to be made).

It holds no decision. It executes the save request it is handed (`writer_api.py`): add a group,
add a card, and put that card in a group the request names, always in the container the request
names. It has **no call that updates or deletes a card, a group or a container, no merge and no
link**, and a request with no container is refused before anything is built, so the framework's
default container is never meant. What the framework did with a request is not taken from its
answer: the callers read the book back (`contacts/newcards.py`).

A card holds what `NewCard` says and no other field: the given and family name (both empty on a
candidate card, GLB-4.04), the phone numbers, the mail addresses, the mark, as a note or as a date
labeled with the mark's words, and on a candidate card the hint, one related name labeled
`HINT_LABEL`.

It cannot run on the factory nodes (Linux). Its shape comes from Apple's documentation, the PyObjC
bridge's rules (a method's trailing `NSError **` is passed as `None` and comes back in the result
tuple) and what the probe (GLB-3.01) used; `tests/test_contacts_writer.py` runs it over a fake of
the framework's module, and the real one is the operator's acceptance run.
"""

from collections.abc import Sequence
from typing import Any

from glovebox.contacts.framework import PyObjCFramework
from glovebox.contacts.framework_api import FrameworkFailed, NotInstalled
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.marker import DATE_FIELD, MARKER_WORDS
from glovebox.contacts.writer_api import (
    HINT_LABEL,
    AddCard,
    AddGroup,
    GroupRecord,
    NewCard,
    Saved,
    SaveRequest,
    WriterFailed,
)


class PyObjCWriter:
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

    # -- reading, to know what to write and what is there

    def containers(self) -> Sequence[ContainerRecord]:
        try:
            return self._reader.containers()
        except FrameworkFailed:
            raise WriterFailed from None

    def groups(self, container: str) -> Sequence[GroupRecord]:
        return [
            GroupRecord(str(group.identifier()), str(group.name()))
            for group in self._groups(container)
        ]

    def members(self, group: str) -> frozenset[str]:
        """The identifiers of the cards in a group: only the identifier of a card is fetched."""
        request = self._c.CNContactFetchRequest.alloc().initWithKeysToFetch_(
            [self._c.CNContactIdentifierKey]
        )
        request.setPredicate_(self._c.CNContact.predicateForContactsInGroupWithIdentifier_(group))
        request.setUnifyResults_(False)
        found: list[str] = []

        def collect(contact: Any, stop: Any) -> None:
            found.append(str(contact.identifier()))

        ok, _ = self._store.enumerateContactsWithFetchRequest_error_usingBlock_(
            request, None, collect
        )
        if not ok:
            raise WriterFailed
        return frozenset(found)

    # -- writing

    def save(self, request: SaveRequest) -> Saved:
        if not request.container:
            # An empty or missing container identifier would mean the default container.
            raise WriterFailed
        framework_request = self._c.CNSaveRequest.alloc().init()
        for operation in request.operations:
            if isinstance(operation, AddGroup):
                group = self._c.CNMutableGroup.alloc().init()
                group.setName_(operation.name)
                framework_request.addGroup_toContainerWithIdentifier_(group, request.container)
            elif isinstance(operation, AddCard):
                contact = self._contact(operation.card)
                framework_request.addContact_toContainerWithIdentifier_(contact, request.container)
                if operation.group is not None:
                    framework_request.addMember_toGroup_(
                        contact, self._group(request.container, operation.group)
                    )
        ok, _ = self._store.executeSaveRequest_error_(framework_request, None)
        return Saved(bool(ok))

    # -- helpers

    def _contact(self, card: NewCard) -> Any:
        """The mutable card of a `NewCard`: its fields and no other."""
        c = self._c
        contact = c.CNMutableContact.alloc().init()
        contact.setGivenName_(card.given)
        contact.setFamilyName_(card.family)
        contact.setPhoneNumbers_(
            [
                c.CNLabeledValue.labeledValueWithLabel_value_(
                    c.CNLabelOther, c.CNPhoneNumber.phoneNumberWithStringValue_(number)
                )
                for number in card.numbers
            ]
        )
        contact.setEmailAddresses_(
            [
                c.CNLabeledValue.labeledValueWithLabel_value_(c.CNLabelOther, address)
                for address in card.emails
            ]
        )
        if card.hint is not None:
            contact.setContactRelations_(
                [
                    c.CNLabeledValue.labeledValueWithLabel_value_(
                        HINT_LABEL, c.CNContactRelation.contactRelationWithName_(card.hint)
                    )
                ]
            )
        if card.marker.note is not None:
            contact.setNote_(card.marker.note)
        if card.marker.day is not None:
            day = self._ns.NSDateComponents.alloc().init()
            day.setYear_(card.marker.day.year)
            day.setMonth_(card.marker.day.month)
            day.setDay_(card.marker.day.day)
            contact.setDates_([c.CNLabeledValue.labeledValueWithLabel_value_(MARKER_WORDS, day)])
        return contact

    def _groups(self, container: str) -> list[Any]:
        predicate = self._c.CNGroup.predicateForGroupsInContainerWithIdentifier_(container)
        found, _ = self._store.groupsMatchingPredicate_error_(predicate, None)
        if found is None:
            raise WriterFailed
        return list(found)

    def _group(self, container: str, identifier: str) -> Any:
        for group in self._groups(container):
            if str(group.identifier()) == identifier:
                return group
        raise WriterFailed
