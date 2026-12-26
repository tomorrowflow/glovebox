"""The live reader's backend: Apple's Contacts framework through PyObjC (GLB-3.05).

Only the operator runs it, on the Mac mini, in Terminal: `.venv/bin/pip install -c constraints.txt
-e ".[contacts]"` first. It is the one file of the commands that imports the framework, lazily, in
`PyObjCFramework.__init__`, so that it loads where PyObjC is not installed and nothing else in
Glovebox reaches the framework through it (`live.pyobjc_framework` imports it only when a read
starts). It holds no decision: it turns framework objects into the plain `Card` and
`ContainerRecord` of the `Framework` protocol (`framework_api.py`), and every rule above that is
`live.py`'s, proved over a fake.

It writes three kinds of request and no more (GLB-3.08), each one save request made for one
container: a group of a reserved name `Glovebox: duplicates N` with members, added to the container
it names (`add_group`); the deletion of a group of such a name (`remove_group`, which looks the
group up in the container first and refuses any other name); and `empty_group`, which takes the
cards out of such a group so that a deletion the framework refused can be asked again, and changes
no card. It names no call that changes or deletes a card, merges or links, or deletes a container;
`tests/test_contacts_framework.py` fails if this file does.

Every fetch names its keys, and the framework refuses access to a key that was not fetched, so
what is read is bound by construction: the given, family and organization names, the nickname, the
phone numbers, the mail addresses and the field that holds the marker. Never a photo, a postal
address, a birthday, a URL, a social profile, an instant-message address, a phonetic name, a
prefix, a middle name or a suffix, and no related name except in `hinted_cards` (GLB-4.04), which
fetches the relation field of the cards it is asked about and reduces it to yes or no. The marker's
field is the one other place where more text than needed is fetched, a note holding whatever its
author wrote: `_marked` reduces it to yes or no and the text goes no further.

It cannot run on the factory nodes (Linux). Its shape comes from Apple's documentation, the PyObjC
bridge's rules (a method's trailing `NSError **` is passed as `None` and comes back in the result
tuple) and what the probe (GLB-3.01) used; `tests/test_contacts_framework.py` runs it over a fake
of the framework's module, and the real one is the operator's acceptance run.
"""

import threading
from collections.abc import Callable, Collection, Sequence
from typing import Any

from glovebox.contacts.card import Card
from glovebox.contacts.framework_api import (
    RESERVED_GROUP,
    FrameworkFailed,
    GroupRecord,
    NotInstalled,
    StoredCard,
)
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.marker import NOTE, has_date_marker, has_note_marker
from glovebox.contacts.writer_api import HINT_LABEL

# CNAuthorizationStatus and CNContainerType (Contacts/CNContactStore.h, CNContainer.h).
STATUS_WORDS = {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized", 4: "limited"}
CONTAINER_KINDS = {0: "unassigned", 1: "local", 2: "exchange", 3: "carddav"}

UNREADABLE_CARD = "a field of the card could not be read"


def _error_code(error: Any) -> int | None:
    """The number of an `NSError`, and nothing else of it: its message can quote what was asked."""
    try:
        return int(error.code())
    except Exception:
        return None


def _counted(contact: Any) -> None:
    """The converter of a count: a card is counted by its identifier and nothing of it is kept."""


class PyObjCFramework:
    def __init__(self, marker: str) -> None:
        try:
            import Contacts
        except ImportError as error:
            raise NotInstalled from error
        self._c = Contacts
        self._marker = marker
        self._store = Contacts.CNContactStore.alloc().init()

    # -- permission

    def authorization_status(self) -> str:
        status = self._c.CNContactStore.authorizationStatusForEntityType_(
            self._c.CNEntityTypeContacts
        )
        return STATUS_WORDS.get(int(status), "unknown")

    def request_access(self, timeout: float) -> None:
        answered = threading.Event()

        def handler(granted: bool, error: Any) -> None:
            answered.set()

        self._store.requestAccessForEntityType_completionHandler_(
            self._c.CNEntityTypeContacts, handler
        )
        answered.wait(timeout)

    # -- reading

    def containers(self) -> Sequence[ContainerRecord]:
        """Every container with its counts. A card is counted by its identifier alone: no field
        of a card is fetched here. An unknown default container fails closed, since the guard of
        a test container refuses the default."""
        default = self._store.defaultContainerIdentifier()
        if not default:
            raise FrameworkFailed
        found, _ = self._store.containersMatchingPredicate_error_(None, None)
        if found is None:
            raise FrameworkFailed
        records = []
        for container in found:
            identifier = str(container.identifier())
            records.append(
                ContainerRecord(
                    identifier=identifier,
                    kind=CONTAINER_KINDS.get(int(container.type()), "unassigned"),
                    cards=len(self._enumerate(self._in_container(identifier), [], False, _counted)),
                    groups=self._group_count(identifier),
                    is_default=identifier == str(default),
                )
            )
        return records

    def all_cards(self) -> Sequence[Card]:
        """Every card of every container, a person whose cards were linked as one."""
        return self._enumerate(None, self._keys(), True, self._card)

    def container_cards(self, container: str) -> Sequence[Card]:
        """The cards of one container, as stored there: no card of another container is fetched,
        and none is unified with a card of another."""
        return self._enumerate(self._in_container(container), self._keys(), False, self._card)

    def stored_cards(self, container: str) -> Sequence[StoredCard]:
        """The cards of one container as stored there, with their identifiers."""

        def stored(contact: Any) -> StoredCard:
            return StoredCard(str(contact.identifier()), container, self._card(contact))

        return self._enumerate(self._in_container(container), self._keys(), False, stored)

    def groups(self, container: str) -> Sequence[GroupRecord]:
        return [
            GroupRecord(str(group.identifier()), str(group.name()))
            for group in self._groups(container)
        ]

    def card_identifiers(self, container: str) -> frozenset[str]:
        """The identifiers of the cards of one container: only the identifier is fetched."""
        if not container:
            raise FrameworkFailed
        found = self._enumerate(
            self._in_container(container), [], False, lambda contact: str(contact.identifier())
        )
        return frozenset(found)

    def group_members(self, group: str) -> frozenset[str]:
        """The identifiers of the cards in a group: only the identifier of a card is fetched."""
        members = self._enumerate(
            self._c.CNContact.predicateForContactsInGroupWithIdentifier_(group),
            [],
            False,
            lambda contact: str(contact.identifier()),
        )
        return frozenset(members)

    def hinted_cards(self, container: str, cards: Collection[str]) -> frozenset[str]:
        """Which of `cards` carry a related name labeled exactly `HINT_LABEL`: the relation field
        is fetched and reduced to yes or no here, and nothing of a related name goes further."""
        if not container:
            raise FrameworkFailed
        wanted = set(cards)

        def hinted(contact: Any) -> str | None:
            found = str(contact.identifier())
            if found not in wanted:
                return None
            return (
                found
                if any(
                    str(relation.label() or "") == HINT_LABEL
                    for relation in contact.contactRelations()
                )
                else None
            )

        found = self._enumerate(
            self._in_container(container), [self._c.CNContactRelationsKey], False, hinted
        )
        return frozenset(each for each in found if each is not None)

    # -- writing: the groups of `contacts duplicates`, and nothing else

    def add_group(self, container: str, name: str, members: Sequence[str]) -> None:
        # An empty container identifier would mean the default container, and a name that is not
        # a reserved one is not the sidecar's to make.
        if not container or not RESERVED_GROUP.fullmatch(name):
            raise FrameworkFailed
        wanted = set(members)
        # Only the identifier is fetched (`_enumerate` adds it): a member is found by it alone.
        held = self._enumerate(self._in_container(container), [], False, lambda contact: contact)
        found = [contact for contact in held if str(contact.identifier()) in wanted]
        if len(found) != len(wanted):
            raise FrameworkFailed
        request = self._c.CNSaveRequest.alloc().init()
        group = self._c.CNMutableGroup.alloc().init()
        group.setName_(name)
        request.addGroup_toContainerWithIdentifier_(group, container)
        for contact in found:
            request.addMember_toGroup_(contact, group)
        self._save(request)

    def remove_group(self, container: str, group: str) -> None:
        request = self._c.CNSaveRequest.alloc().init()
        request.deleteGroup_(self._reserved_group(container, group).mutableCopy())
        self._save(request)

    def empty_group(self, container: str, group: str) -> None:
        existing = self._reserved_group(container, group)
        # Only the identifier of each card is fetched: a member is taken out by it alone.
        members = self._enumerate(
            self._c.CNContact.predicateForContactsInGroupWithIdentifier_(group),
            [],
            False,
            lambda contact: contact,
        )
        if not members:
            return
        request = self._c.CNSaveRequest.alloc().init()
        mutable = existing.mutableCopy()
        for contact in members:
            request.removeMember_fromGroup_(contact, mutable)
        self._save(request)

    # -- helpers

    def _reserved_group(self, container: str, group: str) -> Any:
        """The group with the identifier `group` of `container`, if its name is a reserved one:
        the only groups a write of this adapter touches, and an empty container (the default's
        meaning) is refused."""
        if not container:
            raise FrameworkFailed
        for existing in self._groups(container):
            if str(existing.identifier()) == group:
                if not RESERVED_GROUP.fullmatch(str(existing.name())):
                    raise FrameworkFailed
                return existing
        raise FrameworkFailed

    def _save(self, request: Any) -> None:
        ok, error = self._store.executeSaveRequest_error_(request, None)
        if not ok:
            raise FrameworkFailed(code=_error_code(error))

    def _keys(self) -> list[Any]:
        c = self._c
        wanted = [
            c.CNContactGivenNameKey,
            c.CNContactFamilyNameKey,
            c.CNContactOrganizationNameKey,
            c.CNContactNicknameKey,
            c.CNContactPhoneNumbersKey,
            c.CNContactEmailAddressesKey,
        ]
        wanted.append(c.CNContactNoteKey if self._marker == NOTE else c.CNContactDatesKey)
        return wanted

    def _card(self, contact: Any) -> Card:
        """One card as the plain record. A card that cannot be read is a record that says so, so
        that the plan proposes no removal on a book it could not read whole."""
        try:
            return Card(
                given_name=str(contact.givenName()),
                family_name=str(contact.familyName()),
                organization=str(contact.organizationName()),
                nickname=str(contact.nickname()),
                emails=tuple(str(each.value()) for each in contact.emailAddresses()),
                numbers=tuple(str(each.value().stringValue()) for each in contact.phoneNumbers()),
                marked=self._marked(contact),
            )
        except Exception:
            # Only that it failed: the framework's message can quote what it was asked about.
            return Card(problem=UNREADABLE_CARD)

    def _marked(self, contact: Any) -> bool:
        if self._marker == NOTE:
            return has_note_marker(str(contact.note() or ""))
        return any(
            has_date_marker(
                str(field.label() or ""),
                int(field.value().year()),
                int(field.value().month()),
                int(field.value().day()),
            )
            for field in contact.dates()
        )

    def _in_container(self, identifier: str) -> Any:
        return self._c.CNContact.predicateForContactsInContainerWithIdentifier_(identifier)

    def _groups(self, container: str) -> list[Any]:
        predicate = self._c.CNGroup.predicateForGroupsInContainerWithIdentifier_(container)
        found, _ = self._store.groupsMatchingPredicate_error_(predicate, None)
        if found is None:
            raise FrameworkFailed
        return list(found)

    def _group_count(self, container: str) -> int:
        return len(self._groups(container))

    def _enumerate[T](
        self, predicate: Any, keys: Sequence[Any], unify: bool, convert: Callable[[Any], T]
    ) -> list[T]:
        """The contacts that match `predicate` (None: all), fetched with the identifier and
        `keys`, one record per stored card (`unify` False) or per person (True). An enumeration
        that stops with an error is a failure and what it had read is dropped."""
        request = self._c.CNContactFetchRequest.alloc().initWithKeysToFetch_(
            [self._c.CNContactIdentifierKey, *keys]
        )
        request.setPredicate_(predicate)
        request.setUnifyResults_(unify)
        found: list[T] = []

        def collect(contact: Any, stop: Any) -> None:
            found.append(convert(contact))

        ok, _ = self._store.enumerateContactsWithFetchRequest_error_usingBlock_(
            request, None, collect
        )
        if not ok:
            raise FrameworkFailed
        return found
