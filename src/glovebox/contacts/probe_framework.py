"""The probe's backend: Apple's Contacts framework through PyObjC (GLB-3.01).

Only the operator runs it, on the Mac mini, in Terminal: `.venv/bin/pip install -c constraints.txt
-e ".[contacts]"` first. It holds no decision. It turns framework objects into the plain records
of `probe_model.py`, runs the save requests it is handed, and names a failure by a fixed word. The
framework is imported inside `FrameworkBackend.__init__`, so that this module loads where PyObjC
is not installed, and nothing else in Glovebox imports it.

It cannot be run on the factory nodes (Linux), so it is kept to calls whose shape comes from
Apple's documentation and the PyObjC bridge's rules: a method's trailing `NSError **` is passed
as `None` and comes back in the result tuple. Its behaviour on the mini is what the probe finds
out; `docs/prd/contacts-source-of-truth.md`, ticket 1.
"""

import threading
from collections.abc import Sequence
from typing import Any

from glovebox.contacts.guard import ContainerRecord
from glovebox.contacts.probe_model import (
    AccessAnswer,
    AddCard,
    AddGroup,
    AddMember,
    BackendFailure,
    CardKeys,
    CardRecord,
    DateField,
    DeleteCard,
    DeleteGroup,
    Failure,
    FrameworkUnavailable,
    GroupRecord,
    SaveOutcome,
    SaveRequest,
)

# CNAuthorizationStatus and CNContainerType (Contacts/CNContactStore.h, CNContainer.h).
_STATUSES = {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized", 4: "limited"}
_KINDS = {0: "unassigned", 1: "local", 2: "exchange", 3: "carddav"}

# CNErrorCode (Contacts/CNError.h). A code that is not here is reported as `other`, with its number.
_ERRORS = {
    1: "communication",
    2: "data_access",
    100: "authorization_denied",
    101: "no_writable_container",
    102: "unauthorized_keys",
    103: "feature_disabled",
    200: "record_does_not_exist",
    201: "record_already_exists",
    202: "containment_cycle",
    203: "containment_scope",
    204: "parent_record_does_not_exist",
    205: "record_identifier_invalid",
    300: "validation_multiple",
    301: "validation_type_mismatch",
    302: "validation_configuration",
    400: "predicate_invalid",
    500: "policy_violation",
}


def _failure(error: Any) -> Failure:
    """A fixed word for an `NSError`, and its code. The message is never read."""
    try:
        code = int(error.code())
    except Exception:
        return Failure("error")
    return Failure(_ERRORS.get(code, "other"), code)


def _raised(error: Any) -> BackendFailure:
    return BackendFailure(_failure(error) if error is not None else Failure("unknown"))


class FrameworkBackend:
    def __init__(self) -> None:
        try:
            import Contacts
            import Foundation
        except ImportError as error:
            raise FrameworkUnavailable from error
        self._c = Contacts
        self._ns = Foundation
        self._store = Contacts.CNContactStore.alloc().init()

    # -- permission

    def authorization_status(self) -> str:
        status = self._c.CNContactStore.authorizationStatusForEntityType_(
            self._c.CNEntityTypeContacts
        )
        return _STATUSES.get(int(status), "unknown")

    def request_access(self, timeout: float) -> AccessAnswer:
        done = threading.Event()
        answer: dict[str, Any] = {"granted": False, "error": None}

        def handler(granted: bool, error: Any) -> None:
            answer["granted"], answer["error"] = bool(granted), error
            done.set()

        self._store.requestAccessForEntityType_completionHandler_(
            self._c.CNEntityTypeContacts, handler
        )
        returned = done.wait(timeout)
        error = answer["error"]
        return AccessAnswer(
            returned, answer["granted"], _failure(error) if error is not None else None
        )

    # -- reading

    def containers(self) -> Sequence[ContainerRecord]:
        """Every container with its counts. A card is counted by its identifier alone: no field
        of a card is fetched here. An unknown default container fails closed, since the guard
        refuses the default."""
        default = self._store.defaultContainerIdentifier()
        if not default:
            raise BackendFailure(Failure("default_container_unknown"))
        default = str(default)
        found, error = self._store.containersMatchingPredicate_error_(None, None)
        if found is None:
            raise _raised(error)
        records = []
        for container in found:
            identifier = str(container.identifier())
            groups = self._groups(identifier)
            records.append(
                ContainerRecord(
                    identifier=identifier,
                    kind=_KINDS.get(int(container.type()), "unassigned"),
                    cards=len(self._fetch(self._in_container(identifier), [], unified=False)),
                    groups=len(groups),
                    is_default=identifier == default,
                )
            )
        return records

    def cards(self, container: str, *, unified: bool, keys: CardKeys) -> Sequence[CardRecord]:
        fetched = [
            self._c.CNContactGivenNameKey,
            self._c.CNContactFamilyNameKey,
            self._c.CNContactOrganizationNameKey,
        ]
        if keys.note:
            fetched.append(self._c.CNContactNoteKey)
        if keys.dates:
            fetched.append(self._c.CNContactDatesKey)
        contacts = self._fetch(self._in_container(container), fetched, unified=unified)
        return [self._record(contact, keys) for contact in contacts]

    def groups(self, container: str) -> Sequence[GroupRecord]:
        return [
            GroupRecord(
                identifier=str(group.identifier()),
                name=str(group.name()),
                member_ids=tuple(
                    str(member.identifier())
                    for member in self._fetch(
                        self._in_group(str(group.identifier())), [], unified=False
                    )
                ),
            )
            for group in self._groups(container)
        ]

    def containers_of_card(self, identifier: str) -> Sequence[str]:
        predicate = self._c.CNContainer.predicateForContainerOfContactWithIdentifier_(identifier)
        found, error = self._store.containersMatchingPredicate_error_(predicate, None)
        if found is None:
            raise _raised(error)
        return [str(container.identifier()) for container in found]

    # -- writing

    def save(self, request: SaveRequest) -> SaveOutcome:
        if not request.container:
            # An empty or missing container identifier would mean the default container.
            raise BackendFailure(Failure("no_container_named"))
        framework_request = self._c.CNSaveRequest.alloc().init()
        cards: list[Any] = []
        groups: list[Any] = []
        for operation in request.operations:
            if isinstance(operation, AddCard):
                contact = self._new_contact(operation)
                cards.append(contact)
                framework_request.addContact_toContainerWithIdentifier_(contact, request.container)
            elif isinstance(operation, AddGroup):
                group = self._c.CNMutableGroup.alloc().init()
                group.setName_(operation.name)
                groups.append(group)
                framework_request.addGroup_toContainerWithIdentifier_(group, request.container)
            elif isinstance(operation, AddMember):
                # A part the request never adds is an object that exists only here.
                contact = (
                    cards[operation.card]
                    if operation.card is not None
                    else self._c.CNMutableContact.alloc().init()
                )
                group = (
                    groups[operation.group]
                    if operation.group is not None
                    else self._c.CNMutableGroup.alloc().init()
                )
                framework_request.addMember_toGroup_(contact, group)
            elif isinstance(operation, DeleteGroup):
                existing = self._existing_group(request.container, operation.identifier)
                framework_request.deleteGroup_(existing.mutableCopy())
            elif isinstance(operation, DeleteCard):
                held = self._fetch(self._in_container(request.container), [], unified=False)
                existing = [c for c in held if str(c.identifier()) == operation.identifier]
                if not existing:
                    raise BackendFailure(Failure("record_does_not_exist"))
                framework_request.deleteContact_(existing[0].mutableCopy())
        ok, error = self._store.executeSaveRequest_error_(framework_request, None)
        return SaveOutcome(bool(ok), None if ok else _failure(error))

    # -- helpers

    def _new_contact(self, card: AddCard) -> Any:
        contact = self._c.CNMutableContact.alloc().init()
        contact.setGivenName_(card.given)
        contact.setFamilyName_(card.family)
        if card.organization is not None:
            contact.setOrganizationName_(card.organization)
        if card.note is not None:
            contact.setNote_(card.note)
        if card.dates:
            contact.setDates_([self._date(field) for field in card.dates])
        if card.phone is not None:
            number = self._c.CNPhoneNumber.phoneNumberWithStringValue_(card.phone)
            contact.setPhoneNumbers_(
                [self._c.CNLabeledValue.labeledValueWithLabel_value_(self._c.CNLabelHome, number)]
            )
        if card.email is not None:
            contact.setEmailAddresses_(
                [
                    self._c.CNLabeledValue.labeledValueWithLabel_value_(
                        self._c.CNLabelHome, card.email
                    )
                ]
            )
        return contact

    def _date(self, field: DateField) -> Any:
        components = self._ns.NSDateComponents.alloc().init()
        components.setYear_(field.year)
        components.setMonth_(field.month)
        components.setDay_(field.day)
        return self._c.CNLabeledValue.labeledValueWithLabel_value_(field.label, components)

    def _record(self, contact: Any, keys: CardKeys) -> CardRecord:
        note = None
        if keys.note and contact.isKeyAvailable_(self._c.CNContactNoteKey):
            note = str(contact.note() or "")
        dates: tuple[DateField, ...] = ()
        if keys.dates and contact.isKeyAvailable_(self._c.CNContactDatesKey):
            dates = tuple(
                DateField(
                    str(found.label() or ""),
                    int(found.value().year()),
                    int(found.value().month()),
                    int(found.value().day()),
                )
                for found in contact.dates()
            )
        return CardRecord(
            identifier=str(contact.identifier()),
            given=str(contact.givenName()),
            family=str(contact.familyName()),
            note=note,
            dates=dates,
            organization=str(contact.organizationName() or ""),
        )

    def _in_container(self, identifier: str) -> Any:
        return self._c.CNContact.predicateForContactsInContainerWithIdentifier_(identifier)

    def _in_group(self, identifier: str) -> Any:
        return self._c.CNContact.predicateForContactsInGroupWithIdentifier_(identifier)

    def _groups(self, container: str) -> list[Any]:
        predicate = self._c.CNGroup.predicateForGroupsInContainerWithIdentifier_(container)
        found, error = self._store.groupsMatchingPredicate_error_(predicate, None)
        if found is None:
            raise _raised(error)
        return list(found)

    def _existing_group(self, container: str, identifier: str) -> Any:
        for group in self._groups(container):
            if str(group.identifier()) == identifier:
                return group
        raise BackendFailure(Failure("record_does_not_exist"))

    def _fetch(self, predicate: Any, keys: Sequence[Any], *, unified: bool) -> list[Any]:
        """Contacts matching a predicate, with the identifier and the given keys, one record per
        stored card (`unified=False`) or one per person (`unified=True`)."""
        wanted = [self._c.CNContactIdentifierKey, *keys]
        if unified:
            result, error = self._store.unifiedContactsMatchingPredicate_keysToFetch_error_(
                predicate, wanted, None
            )
            if result is None:
                raise _raised(error)
            return list(result)
        request = self._c.CNContactFetchRequest.alloc().initWithKeysToFetch_(wanted)
        request.setPredicate_(predicate)
        request.setUnifyResults_(False)
        found: list[Any] = []

        def collect(contact: Any, stop: Any) -> None:
            found.append(contact)

        ok, error = self._store.enumerateContactsWithFetchRequest_error_usingBlock_(
            request, None, collect
        )
        if not ok:
            raise _raised(error)
        return found
