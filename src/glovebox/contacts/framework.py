"""The live reader's backend: Apple's Contacts framework through PyObjC (GLB-3.05).

Only the operator runs it, on the Mac mini, in Terminal: `.venv/bin/pip install -c constraints.txt
-e ".[contacts]"` first. It is the one file of the commands that imports the framework, lazily, in
`PyObjCFramework.__init__`, so that it loads where PyObjC is not installed and nothing else in
Glovebox reaches the framework through it (`live.pyobjc_framework` imports it only when a read
starts). It holds no decision: it turns framework objects into the plain `Card` and
`ContainerRecord` of the `Framework` protocol (`framework_api.py`), and every rule above that is
`live.py`'s, proved over a fake.

It only reads. It builds no save request and names no call that changes or deletes a card, a
group or a container; `tests/test_contacts_framework.py` fails if this file does.

Every fetch names its keys, and the framework refuses access to a key that was not fetched, so
what is read is bound by construction: the given, family and organization names, the nickname, the
phone numbers, the mail addresses and the field that holds the marker. Never a photo, a postal
address, a birthday, a URL, a social profile, an instant-message address, a related name, a
phonetic name, a prefix, a middle name or a suffix. The marker's field is the one place where more
text than needed is fetched, a note holding whatever its author wrote: `_marked` reduces it to yes
or no and the text goes no further.

It cannot run on the factory nodes (Linux). Its shape comes from Apple's documentation, the PyObjC
bridge's rules (a method's trailing `NSError **` is passed as `None` and comes back in the result
tuple) and what the probe (GLB-3.01) used; `tests/test_contacts_framework.py` runs it over a fake
of the framework's module, and the real one is the operator's acceptance run.
"""

import threading
from collections.abc import Callable, Sequence
from typing import Any

from glovebox.contacts.card import Card
from glovebox.contacts.framework_api import FrameworkFailed, NotInstalled
from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.marker import NOTE, has_date_marker, has_note_marker

# CNAuthorizationStatus and CNContainerType (Contacts/CNContactStore.h, CNContainer.h).
STATUS_WORDS = {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized", 4: "limited"}
CONTAINER_KINDS = {0: "unassigned", 1: "local", 2: "exchange", 3: "carddav"}

UNREADABLE_CARD = "a field of the card could not be read"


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

    # -- helpers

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

    def _group_count(self, container: str) -> int:
        predicate = self._c.CNGroup.predicateForGroupsInContainerWithIdentifier_(container)
        found, _ = self._store.groupsMatchingPredicate_error_(predicate, None)
        if found is None:
            raise FrameworkFailed
        return len(found)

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
