"""The PyObjC adapter of the live reader (GLB-3.05, with the group writes of GLB-3.08) and the walls
around it.

The adapter cannot run on the factory nodes, so two kinds of test stand for it. Structural ones
read what the code can do: the interface of the reader has no call that changes or deletes a card
and saves nothing but a reserved group and its removal, the adapter's source names no card-changing
call and no key beyond the ones the spec allows, the framework is imported by the three backends
only (the reader's, the probe's and the writer's of GLB-3.07), and no module the gate loads
reaches it. And a fake of the
framework's own module (`Contacts`, built from Apple's documentation: a contact refuses a property
that was not fetched, an enumeration reports its error in the result tuple) runs the adapter's
code: what it fetches, how it unifies, what it turns a contact into and how it fails. The real
framework is the operator's acceptance run on the mini.
"""

import inspect
import re
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts import framework as adapter_module
from glovebox.contacts.card import Card
from glovebox.contacts.framework import UNREADABLE_CARD, PyObjCFramework
from glovebox.contacts.framework_api import Framework, FrameworkFailed, NotInstalled
from glovebox.contacts.guard import ContainerRecord
from tests.hostile import CORPUS
from tests.test_contacts_probe import loaded_modules

SRC = Path(__file__).resolve().parent.parent / "src" / "glovebox"
ADAPTER = Path(adapter_module.__file__ or "")

# -- what the interface and the source can do

# Names that would change a card, a group or a container, or save a request that does.
WRITING = re.compile(
    r"update|delete|remove|empty|save|write|merge|link|(?<![a-z])add|(?<![a-z])set[A-Z_]|mutable",
    re.IGNORECASE,
)
# The call names of the framework that would change a card or write anything but a reserved
# group (GLB-3.08): none of them is in the adapter. A new card is ticket 7's, in its own file.
WRITING_CALLS = (
    "updateContact",
    "deleteContact",
    "addContact",
    "deleteContainer",
    "CNMutableContact",
    "CNMutableContainer",
)
# What the adapter does write: a group, its members, the deletion of a group, one save request.
GROUP_CALLS = (
    "CNMutableGroup",
    "addGroup_toContainerWithIdentifier_",
    "addMember_toGroup_",
    "removeMember_fromGroup_",
    "deleteGroup_",
    "executeSaveRequest_error_",
)
# The methods of the interface that write: the three groups' calls.
WRITES = {"add_group", "remove_group", "empty_group"}
# The keys the spec lets the reader fetch (CNContact...Key), and no other.
ALLOWED_KEYS = {
    "Identifier",
    "GivenName",
    "FamilyName",
    "OrganizationName",
    "Nickname",
    "PhoneNumbers",
    "EmailAddresses",
    "Dates",
    "Note",
    "Relations",  # only in `hinted_cards` (GLB-4.04), reduced there to yes or no
}


def public_methods(cls: type) -> set[str]:
    return {name for name, _ in inspect.getmembers(cls, inspect.isfunction) if name[0] != "_"}


def test_the_interface_is_ten_reads_and_three_group_writes_and_no_card_update_or_delete() -> None:
    methods = public_methods(Framework)

    assert (
        methods
        == {
            "authorization_status",
            "request_access",
            "containers",
            "all_cards",
            "container_cards",
            "stored_cards",
            "groups",
            "card_identifiers",
            "group_members",
            "hinted_cards",
        }
        | WRITES
    )
    assert {name for name in methods if WRITING.search(name)} == WRITES


def test_the_adapter_offers_the_interface_and_nothing_more() -> None:
    assert public_methods(PyObjCFramework) == public_methods(Framework)


def test_the_adapter_names_no_call_that_changes_or_deletes_a_card() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    # The docstring says what it does not do; the code is what is read here.
    code = source.split('"""', 2)[2]

    assert [call for call in WRITING_CALLS if call in code] == []
    assert "updateContact" not in source and "deleteContact" not in source
    assert all(call in code for call in GROUP_CALLS)


def test_the_adapter_saves_in_one_place_and_checks_the_reserved_name_before_each_write() -> None:
    code = ADAPTER.read_text(encoding="utf-8").split('"""', 2)[2]

    assert code.count("executeSaveRequest_error_") == 1
    # The adding checks the name it is given, the other two look the group up by `_reserved_group`.
    assert code.count("RESERVED_GROUP.fullmatch") == 2
    assert code.count("CNSaveRequest.alloc().init()") == 3
    assert code.count("self._reserved_group(") == 2
    # A card is taken out of a group in one place only: emptying a reserved group.
    assert code.count("removeMember_fromGroup_") == 1


def test_the_adapter_fetches_only_the_keys_the_spec_allows() -> None:
    named = set(re.findall(r"CNContact(\w+)Key", ADAPTER.read_text(encoding="utf-8")))

    assert named <= ALLOWED_KEYS
    for never in (
        "Image",
        "PostalAddresses",
        "Birthday",
        "UrlAddresses",
        "SocialProfiles",
        "InstantMessageAddresses",
        "PhoneticGivenName",
        "NamePrefix",
        "MiddleName",
        "NameSuffix",
    ):
        assert never not in named


def test_the_relation_field_is_fetched_in_one_function_and_reduced_to_yes_or_no() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    code = source.split('"""', 2)[2]
    function = code[code.index("def hinted_cards") : code.index("# -- writing")]

    assert code.count("CNContactRelationsKey") == 1 and "CNContactRelationsKey" in function
    # The label is compared and the value of a related name is never read.
    assert "relation.value" not in code and ".value()" not in function


def test_the_framework_is_imported_by_the_three_backends_only() -> None:
    importers = {
        path.name
        for path in SRC.rglob("*.py")
        if re.search(r"^\s*(import|from) (Contacts|objc|Foundation)\b", path.read_text(), re.M)
    }

    # The reader, the probe's and the writer of new cards (GLB-3.07): three files, each its own.
    # The updater of GLB-4.03 imports none: it runs a script of the Contacts application.
    assert importers == {"framework.py", "probe_framework.py", "writer.py"}


def test_the_adapter_loads_without_pyobjc_and_the_gate_never_reaches_it() -> None:
    assert not {"Contacts", "objc"} & loaded_modules("glovebox.contacts.framework")
    assert not {m for m in loaded_modules("glovebox.server") if m.startswith("glovebox.contacts")}
    assert "glovebox.contacts.framework" not in loaded_modules("glovebox.cli")
    assert "glovebox.contacts.framework" not in loaded_modules("glovebox.contacts.live")


@pytest.mark.skipif(sys.platform == "darwin", reason="the framework may be installed here")
def test_without_pyobjc_building_the_adapter_says_not_installed() -> None:
    with pytest.raises(NotInstalled):
        PyObjCFramework("date_field")


# -- a fake of the framework's module

NOTE_TEXT = "SENTINEL-NOTE-TEXT the operator's own words"
ERROR_TEXT = "SENTINEL-NSERROR-TEXT"
UNDEFINED = 2**63 - 1  # NSDateComponentUndefined
REFUSED_CODE = 134092  # the Core Data error of the operator's run A6: it says nothing of a card


class Labeled:
    def __init__(self, label: str, value: Any) -> None:
        self._label, self._value = label, value

    def label(self) -> str:
        return self._label

    def value(self) -> Any:
        return self._value


class Number:
    def __init__(self, text: str) -> None:
        self._text = text

    def stringValue(self) -> str:  # noqa: N802 - the framework's name
        return self._text


class Day:
    def __init__(self, year: int, month: int, day: int) -> None:
        self._parts = (year, month, day)

    def year(self) -> int:
        return self._parts[0]

    def month(self) -> int:
        return self._parts[1]

    def day(self) -> int:
        return self._parts[2]


class Contact:
    """A contact that refuses a property whose key was not fetched, as CNContact does."""

    made = 0

    def __init__(self, container: str, **fields: Any) -> None:
        Contact.made += 1
        self.container = container
        self.fields = {"identifier": f"card-{Contact.made}", **fields}
        self.fetched: set[str] = set()
        self.broken = self.fields.pop("broken", False)

    def identifier(self) -> str:
        return str(self._get("identifier"))

    def _get(self, key: str, default: Any = "") -> Any:
        if key not in self.fetched:
            raise RuntimeError(f"CNPropertyNotFetchedException {key}")
        if self.broken:
            raise RuntimeError(ERROR_TEXT)
        return self.fields.get(key, default)

    def givenName(self) -> str:  # noqa: N802
        return str(self._get("givenName"))

    def familyName(self) -> str:  # noqa: N802
        return str(self._get("familyName"))

    def organizationName(self) -> str:  # noqa: N802
        return str(self._get("organizationName"))

    def nickname(self) -> str:
        return str(self._get("nickname"))

    def phoneNumbers(self) -> list[Labeled]:  # noqa: N802
        return [Labeled("home", Number(text)) for text in self._get("phoneNumbers", [])]

    def emailAddresses(self) -> list[Labeled]:  # noqa: N802
        return [Labeled("home", text) for text in self._get("emailAddresses", [])]

    def dates(self) -> list[Labeled]:
        return [Labeled(label, day) for label, day in self._get("dates", [])]

    def note(self) -> str:
        return str(self._get("note"))

    def contactRelations(self) -> list[Labeled]:  # noqa: N802
        return [Labeled(label, name) for label, name in self._get("relations", [])]


class Request:
    def __init__(self, keys: list[str]) -> None:
        self.keys = keys
        self.predicate: Any = None
        self.unify = True

    def setPredicate_(self, predicate: Any) -> None:  # noqa: N802
        self.predicate = predicate

    def setUnifyResults_(self, unify: bool) -> None:  # noqa: N802
        self.unify = unify


class RequestClass:
    @staticmethod
    def alloc() -> "RequestClass":
        return RequestClass()

    @staticmethod
    def initWithKeysToFetch_(keys: list[str]) -> Request:  # noqa: N802
        return Request(list(keys))


class Group:
    """A group, or the mutable one a save request holds: a name, an identifier, its members."""

    def __init__(self, identifier: str = "", name: str = "") -> None:
        self._identifier, self._name = identifier, name
        self.members: list[Contact] = []
        # What the mini did after a merge (GLB-3.08, operator run A6): a group with cards in it
        # is not deleted; the save is refused with a Core Data error.
        self.refuses_delete_while_full = False

    @staticmethod
    def alloc() -> "Group":
        return Group()

    def init(self) -> "Group":
        return self

    def identifier(self) -> str:
        return self._identifier

    def name(self) -> str:
        return self._name

    def setName_(self, name: str) -> None:  # noqa: N802
        self._name = name

    def mutableCopy(self) -> "Group":  # noqa: N802
        return self


class SaveRequest:
    """What CNSaveRequest records: the calls made on it, applied by `executeSaveRequest`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    @staticmethod
    def alloc() -> "SaveRequest":
        return SaveRequest()

    def init(self) -> "SaveRequest":
        return self

    def addGroup_toContainerWithIdentifier_(self, group: Group, container: str) -> None:  # noqa: N802
        self.calls.append(("add_group", (group, container)))

    def addMember_toGroup_(self, contact: Contact, group: Group) -> None:  # noqa: N802
        self.calls.append(("add_member", (contact, group)))

    def removeMember_fromGroup_(self, contact: Contact, group: Group) -> None:  # noqa: N802
        self.calls.append(("remove_member", (contact, group)))

    def deleteGroup_(self, group: Group) -> None:  # noqa: N802
        self.calls.append(("delete_group", group))


class NSError:
    """The one thing the adapter reads of an error: its number."""

    def __init__(self, code: int) -> None:
        self._code = code

    def code(self) -> int:
        return self._code

    def localizedDescription(self) -> str:  # noqa: N802
        return ERROR_TEXT


class Container:
    def __init__(self, identifier: str, kind: int, groups: int = 0) -> None:
        self._identifier, self._kind, self.groups = identifier, kind, groups
        self.named: list[Group] = []

    def identifier(self) -> str:
        return self._identifier

    def type(self) -> int:
        return self._kind


class Store:
    status = 3
    answers = True
    default: str | None = "cloud"
    containers: list[Container] = []
    contacts: list[Contact] = []
    fails: set[str] = set()
    requests: list[Request] = []
    saved: list[SaveRequest] = []
    asked: list[int] = []

    @staticmethod
    def group_members(identifier: str) -> list[Contact]:
        return [
            member
            for container in Store.containers
            for group in container.named
            if group.identifier() == identifier
            for member in group.members
        ]

    @classmethod
    def authorizationStatusForEntityType_(cls, entity: int) -> int:  # noqa: N802
        return cls.status

    @staticmethod
    def alloc() -> "Store":
        return Store()

    def init(self) -> "Store":
        return self

    def requestAccessForEntityType_completionHandler_(  # noqa: N802
        self, entity: int, handler: Callable[[bool, Any], None]
    ) -> None:
        Store.asked.append(entity)
        if Store.answers:
            handler(True, None)

    def defaultContainerIdentifier(self) -> str | None:  # noqa: N802
        return Store.default

    def containersMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Container] | None, Any]:
        return (None, ERROR_TEXT) if "containers" in Store.fails else (Store.containers, None)

    def groupsMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Any] | None, Any]:
        if "groups" in Store.fails:
            return None, ERROR_TEXT
        wanted = next(c for c in Store.containers if c.identifier() == predicate[1])
        return [*([None] * wanted.groups), *wanted.named], None

    def executeSaveRequest_error_(self, request: SaveRequest, error: Any) -> tuple[bool, Any]:  # noqa: N802
        Store.saved.append(request)
        if "save" in Store.fails:
            return False, ERROR_TEXT
        containers = {c.identifier(): c for c in Store.containers}
        for kind, value in request.calls:
            if kind == "delete_group" and value.refuses_delete_while_full and value.members:
                return False, NSError(REFUSED_CODE)
        for kind, value in request.calls:
            if kind == "add_group":
                group, container = value
                group._identifier = f"group-{len(Store.saved)}-{group.name()}"
                containers[container].named.append(group)
            elif kind == "add_member":
                value[1].members.append(value[0])
            elif kind == "remove_member":
                value[1].members.remove(value[0])
            elif kind == "delete_group":
                for container in containers.values():
                    if value in container.named:
                        container.named.remove(value)
        return True, None

    def enumerateContactsWithFetchRequest_error_usingBlock_(  # noqa: N802
        self, request: Request, error: Any, block: Callable[[Contact, Any], None]
    ) -> tuple[bool, Any]:
        Store.requests.append(request)
        matching = [
            contact
            for contact in Store.contacts
            if request.predicate is None
            or (request.predicate[0] == "container" and request.predicate[1] == contact.container)
            or (
                request.predicate[0] == "group"
                and contact in Store.group_members(request.predicate[1])
            )
        ]
        for contact in matching:
            contact.fetched = set(request.keys)
            block(contact, None)
            if "enumerate" in Store.fails and contact is matching[-1]:
                return False, ERROR_TEXT
        return True, None


def fake_contacts() -> types.ModuleType:
    module = types.ModuleType("Contacts")
    module.CNEntityTypeContacts = 0  # type: ignore[attr-defined]
    for name in ALLOWED_KEYS:
        setattr(module, f"CNContact{name}Key", name[0].lower() + name[1:])
    module.CNContactStore = Store  # type: ignore[attr-defined]
    module.CNContactFetchRequest = RequestClass  # type: ignore[attr-defined]
    module.CNContact = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForContactsInContainerWithIdentifier_=lambda identifier: ("container", identifier),
        predicateForContactsInGroupWithIdentifier_=lambda identifier: ("group", identifier),
    )
    module.CNGroup = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForGroupsInContainerWithIdentifier_=lambda identifier: ("groups", identifier)
    )
    module.CNSaveRequest = SaveRequest  # type: ignore[attr-defined]
    module.CNMutableGroup = Group  # type: ignore[attr-defined]
    return module


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> type[Store]:
    monkeypatch.setitem(sys.modules, "Contacts", fake_contacts())
    Store.status, Store.answers, Store.default = 3, True, "cloud"
    Store.containers = [Container("cloud", 3, groups=2), Container("mine", 1)]
    Store.contacts = []
    Store.fails, Store.requests, Store.asked, Store.saved = set(), [], [], []
    return Store


def bob(container: str = "cloud", **fields: Any) -> Contact:
    base: dict[str, Any] = {
        "givenName": "Bob",
        "familyName": "Sample",
        "organizationName": "Example GmbH",
        "nickname": "Bobby",
        "phoneNumbers": ["+1 555 0101"],
        "emailAddresses": ["bob@example.test"],
        "dates": [],
    }
    return Contact(container, **{**base, **fields})


def names_of(request: Request) -> set[str]:
    return {key[0].upper() + key[1:] for key in request.keys}


# -- the adapter's code over it


def test_a_contact_becomes_the_plain_card(store: type[Store]) -> None:
    store.contacts = [bob()]

    [card] = PyObjCFramework("date_field").all_cards()

    assert card == Card(
        given_name="Bob",
        family_name="Sample",
        organization="Example GmbH",
        nickname="Bobby",
        emails=("bob@example.test",),
        numbers=("+1 555 0101",),
    )


def test_every_card_is_fetched_unified_and_by_named_keys_only(store: type[Store]) -> None:
    store.contacts = [bob()]

    PyObjCFramework("date_field").all_cards()

    [request] = store.requests
    assert request.unify is True and request.predicate is None
    assert names_of(request) == ALLOWED_KEYS - {"Note", "Relations"}


def test_the_note_is_fetched_only_when_the_config_says_the_marker_is_in_it(
    store: type[Store],
) -> None:
    store.contacts = [bob()]

    PyObjCFramework("note").all_cards()

    assert names_of(store.requests[0]) == ALLOWED_KEYS - {"Dates", "Relations"}


def test_hinted_cards_names_the_cards_that_carry_the_label_and_fetches_only_the_relations(
    store: type[Store],
) -> None:
    hint = ("name chosen by sender (Glovebox hint)", "Anna Sender")
    hinted, other_label, elsewhere = (
        bob("mine", relations=[("friend", "Zed"), hint]),
        bob("mine", relations=[("friend", "Zed")]),
        bob("cloud", relations=[hint]),
    )
    store.contacts = [hinted, other_label, elsewhere]
    wanted = {
        hinted.fields["identifier"],
        other_label.fields["identifier"],
        elsewhere.fields["identifier"],
    }

    found = PyObjCFramework("date_field").hinted_cards("mine", wanted)

    assert found == {hinted.fields["identifier"]}
    [request] = store.requests
    assert request.predicate == ("container", "mine") and request.unify is False
    assert names_of(request) == {"Identifier", "Relations"}
    assert "Anna Sender" not in repr(found)


def test_hinted_cards_asks_only_about_the_cards_it_is_given_and_refuses_no_container(
    store: type[Store],
) -> None:
    hint = ("name chosen by sender (Glovebox hint)", "Anna Sender")
    first, second = bob("mine", relations=[hint]), bob("mine", relations=[hint])
    store.contacts = [first, second]
    framework = PyObjCFramework("date_field")

    assert framework.hinted_cards("mine", {second.fields["identifier"]}) == {
        second.fields["identifier"]
    }
    with pytest.raises(FrameworkFailed):
        framework.hinted_cards("", {first.fields["identifier"]})


def test_a_container_is_fetched_as_stored_and_no_other_container_is_touched(
    store: type[Store],
) -> None:
    store.contacts = [bob("cloud"), bob("mine", givenName="Dave")]

    cards = PyObjCFramework("date_field").container_cards("mine")

    [request] = store.requests
    assert request.unify is False and request.predicate == ("container", "mine")
    assert [card.given_name for card in cards] == ["Dave"]
    assert store.contacts[0].fetched == set()


def test_the_marker_is_a_date_field_with_the_words_and_a_real_date(store: type[Store]) -> None:
    marker = ("added by Glovebox", Day(2026, 12, 21))
    store.contacts = [
        bob(dates=[marker]),
        bob(dates=[("added by Glovebox", Day(UNDEFINED, 12, 21))]),
        bob(dates=[("birthday", Day(2026, 12, 21))]),
        bob(),
    ]

    cards = PyObjCFramework("date_field").all_cards()

    assert [card.marked for card in cards] == [True, False, False, False]
    assert all(card.problem is None for card in cards)


def test_the_marker_is_a_note_line_and_the_rest_of_the_note_goes_no_further(
    store: type[Store],
) -> None:
    store.contacts = [
        bob(note=f"{NOTE_TEXT}\nadded by Glovebox 2026-12-21"),
        bob(note=NOTE_TEXT),
        bob(note=""),
    ]

    cards = PyObjCFramework("note").all_cards()

    assert [card.marked for card in cards] == [True, False, False]
    assert NOTE_TEXT.split()[0] not in repr(cards)


def test_the_other_form_of_the_marker_is_not_looked_at(store: type[Store]) -> None:
    store.contacts = [
        bob(dates=[("added by Glovebox", Day(2026, 12, 21))], note="added by Glovebox 2026-12-21")
    ]

    # The note is not fetched in the date form, and the dates are not in the note form.
    assert PyObjCFramework("date_field").all_cards()[0].marked is True
    assert "Note" not in names_of(store.requests[-1])
    store.contacts = [bob(dates=[("added by Glovebox", Day(2026, 12, 21))], note="x")]
    assert PyObjCFramework("note").all_cards()[0].marked is False


@pytest.mark.parametrize("text", list(CORPUS.values()), ids=list(CORPUS))
def test_a_hostile_string_in_every_field_is_kept_as_text_and_is_no_marker(
    store: type[Store], text: str
) -> None:
    store.contacts = [
        bob(
            givenName=text,
            familyName=text,
            organizationName=text,
            nickname=text,
            phoneNumbers=[text],
            emailAddresses=[text],
            dates=[(text, Day(2026, 12, 21))],
        )
    ]

    [card] = PyObjCFramework("date_field").all_cards()

    assert card.given_name == text and card.nickname == text and card.numbers == (text,)
    assert card.emails == (text,) and card.marked is False and card.problem is None


def test_a_card_that_cannot_be_read_says_so_and_keeps_the_rest(store: type[Store]) -> None:
    store.contacts = [bob(), bob(broken=True), bob(givenName="Eve")]

    cards = PyObjCFramework("date_field").all_cards()

    assert [card.problem for card in cards] == [None, UNREADABLE_CARD, None]
    assert cards[1] == Card(problem=UNREADABLE_CARD)
    assert ERROR_TEXT not in repr(cards)


def test_an_enumeration_that_stops_with_an_error_is_a_failure_with_nothing_kept(
    store: type[Store],
) -> None:
    store.contacts = [bob(), bob(givenName="Eve")]
    store.fails = {"enumerate"}

    with pytest.raises(FrameworkFailed) as failed:
        PyObjCFramework("date_field").all_cards()

    assert ERROR_TEXT not in str(failed.value)


def test_the_containers_are_counted_by_identifier_alone(store: type[Store]) -> None:
    store.contacts = [bob("cloud"), bob("cloud"), bob("mine")]

    records = PyObjCFramework("date_field").containers()

    assert records == [
        ContainerRecord("cloud", "carddav", 2, 2, True),
        ContainerRecord("mine", "local", 1, 0, False),
    ]
    assert all(names_of(request) == {"Identifier"} for request in store.requests)
    assert all(contact.fetched == {"identifier"} for contact in store.contacts)


@pytest.mark.parametrize("failing", ["containers", "groups", "enumerate"])
def test_a_listing_that_fails_is_a_failure(store: type[Store], failing: str) -> None:
    store.contacts = [bob("cloud")]
    store.fails = {failing}

    with pytest.raises(FrameworkFailed):
        PyObjCFramework("date_field").containers()


def test_an_unknown_default_container_fails_closed(store: type[Store]) -> None:
    store.default = None

    with pytest.raises(FrameworkFailed):
        PyObjCFramework("date_field").containers()


@pytest.mark.parametrize(
    ("status", "word"),
    [
        (0, "not_determined"),
        (1, "restricted"),
        (2, "denied"),
        (3, "authorized"),
        (4, "limited"),
        (99, "unknown"),
    ],
)
def test_the_statuses_are_the_fixed_words(store: type[Store], status: int, word: str) -> None:
    store.status = status

    assert PyObjCFramework("date_field").authorization_status() == word


def test_asking_for_access_waits_for_the_answer_and_gives_up_after_the_timeout(
    store: type[Store],
) -> None:
    framework = PyObjCFramework("date_field")

    framework.request_access(5.0)
    store.answers = False
    framework.request_access(0.01)

    assert store.asked == [0, 0]


# -- GLB-3.08: stored cards, groups, and the two group writes


def test_stored_cards_carry_their_identifier_and_container_and_are_not_unified(
    store: type[Store],
) -> None:
    store.contacts = [bob("cloud", identifier="card-a"), bob("mine", identifier="card-b")]

    [stored] = PyObjCFramework("date_field").stored_cards("cloud")

    [request] = store.requests
    assert request.unify is False and request.predicate == ("container", "cloud")
    assert names_of(request) <= ALLOWED_KEYS
    assert (stored.identifier, stored.container, stored.card.given_name) == (
        "card-a",
        "cloud",
        "Bob",
    )
    assert store.contacts[1].fetched == set()


def test_groups_are_listed_by_identifier_and_name(store: type[Store]) -> None:
    store.containers[0].groups = 0
    store.containers[0].named = [Group("g1", "Family"), Group("g2", "Glovebox: duplicates 1")]

    groups = PyObjCFramework("date_field").groups("cloud")

    assert [(g.identifier, g.name) for g in groups] == [
        ("g1", "Family"),
        ("g2", "Glovebox: duplicates 1"),
    ]


def test_the_cards_of_a_container_are_identifiers_fetched_as_stored_by_the_identifier_key_alone(
    store: type[Store],
) -> None:
    store.contacts = [bob("cloud", identifier="a"), bob("mine", identifier="b")]

    found = PyObjCFramework("date_field").card_identifiers("mine")

    assert found == frozenset({"b"})
    [request] = store.requests
    assert request.predicate == ("container", "mine") and request.keys == ["identifier"]
    assert request.unify is False and store.saved == []
    with pytest.raises(FrameworkFailed):
        PyObjCFramework("date_field").card_identifiers("")


def test_the_members_of_a_group_are_identifiers_fetched_by_the_identifier_key_alone(
    store: type[Store],
) -> None:
    a, b, c = (bob("cloud", identifier=name) for name in "abc")
    group = Group("g1", "Glovebox: duplicates 1")
    group.members = [a, b]
    store.containers[0].named = [group]
    store.contacts = [a, b, c]

    members = PyObjCFramework("date_field").group_members("g1")

    assert members == frozenset({"a", "b"})
    [request] = store.requests
    assert request.predicate == ("group", "g1") and request.keys == ["identifier"]
    assert request.unify is False and store.saved == []


def test_a_group_is_made_in_one_save_request_naming_the_container_with_its_members(
    store: type[Store],
) -> None:
    store.contacts = [
        bob("cloud", identifier="a"),
        bob("cloud", identifier="b"),
        bob("cloud", identifier="c"),
        bob("mine", identifier="d"),
    ]

    PyObjCFramework("date_field").add_group("cloud", "Glovebox: duplicates 2", ["a", "b"])

    [request] = store.saved
    assert [kind for kind, _ in request.calls] == ["add_group", "add_member", "add_member"]
    assert request.calls[0][1][1] == "cloud"
    [group] = store.containers[0].named
    assert group.name() == "Glovebox: duplicates 2"
    assert sorted(contact.identifier() for contact in group.members) == ["a", "b"]
    assert [r.predicate for r in store.requests] == [("container", "cloud")]
    assert store.requests[0].keys == ["identifier"]


@pytest.mark.parametrize(
    ("container", "name", "members"),
    [
        ("", "Glovebox: duplicates 1", ["a"]),  # no container would mean the default container
        ("cloud", "Glovebox", ["a"]),
        ("cloud", "Family", ["a"]),
        ("cloud", "Glovebox: duplicates", ["a"]),
        ("cloud", "Glovebox: duplicates 1 ", ["a"]),
        ("cloud", "Glovebox: duplicates ١", ["a"]),  # an Arabic-Indic digit is no digit here
        ("cloud", "Glovebox: duplicates 1", ["a", "not-in-the-container"]),
        ("cloud", "Glovebox: duplicates 1", ["d"]),  # a card of another container
    ],
)
def test_a_group_that_is_not_the_sidecars_or_has_a_foreign_member_is_never_saved(
    store: type[Store], container: str, name: str, members: list[str]
) -> None:
    store.contacts = [bob("cloud", identifier="a"), bob("mine", identifier="d")]

    with pytest.raises(FrameworkFailed):
        PyObjCFramework("date_field").add_group(container, name, members)

    assert store.saved == [] and store.containers[0].named == []


def test_a_group_of_a_reserved_name_is_deleted_in_one_request_and_no_card_is_touched(
    store: type[Store],
) -> None:
    store.contacts = [bob("cloud", identifier="a")]
    keep, drop = Group("g1", "Glovebox"), Group("g2", "Glovebox: duplicates 7")
    store.containers[0].groups = 0
    store.containers[0].named = [keep, drop]

    PyObjCFramework("date_field").remove_group("cloud", "g2")

    [request] = store.saved
    assert [kind for kind, _ in request.calls] == ["delete_group"]
    assert store.containers[0].named == [keep]
    assert store.contacts[0].fetched == set()


@pytest.mark.parametrize(
    ("container", "group"),
    [("cloud", "g1"), ("cloud", "no-such-group"), ("", "g2"), ("mine", "g2")],
)
def test_a_group_that_is_not_reserved_or_not_in_the_container_is_never_deleted(
    store: type[Store], container: str, group: str
) -> None:
    store.containers[0].groups = 0
    store.containers[0].named = [Group("g1", "Glovebox"), Group("g2", "Glovebox: duplicates 7")]

    with pytest.raises(FrameworkFailed):
        PyObjCFramework("date_field").remove_group(container, group)

    assert store.saved == [] and len(store.containers[0].named) == 2


def test_a_save_the_framework_refuses_is_a_failure_that_quotes_nothing(
    store: type[Store],
) -> None:
    store.contacts = [bob("cloud", identifier="a")]
    store.fails = {"save"}

    with pytest.raises(FrameworkFailed) as failed:
        PyObjCFramework("date_field").add_group("cloud", "Glovebox: duplicates 1", ["a"])

    assert ERROR_TEXT not in str(failed.value) and store.containers[0].named == []


def a_merged_group(store: type[Store]) -> tuple[Group, Group]:
    """Two groups of the sidecar's and one of the operator's, the first holding the card that a
    merge left: the framework refuses to delete it while it holds a card (GLB-3.08, run A6)."""
    store.contacts = [bob("cloud", identifier="a"), bob("cloud", identifier="b")]
    merged, other, family = (
        Group("g1", "Glovebox: duplicates 1"),
        Group("g2", "Glovebox: duplicates 2"),
        Group("g3", "Family"),
    )
    merged.members, other.members, family.members = (
        [store.contacts[0]],
        [store.contacts[1]],
        [store.contacts[0], store.contacts[1]],
    )
    merged.refuses_delete_while_full = True
    store.containers[0].groups = 0
    store.containers[0].named = [merged, other, family]
    return merged, other


def test_a_deletion_the_framework_refuses_is_a_failure_with_its_number_and_nothing_else(
    store: type[Store],
) -> None:
    merged, _ = a_merged_group(store)

    with pytest.raises(FrameworkFailed) as failed:
        PyObjCFramework("date_field").remove_group("cloud", "g1")

    assert failed.value.code == REFUSED_CODE and ERROR_TEXT not in str(failed.value)
    assert merged in store.containers[0].named and len(merged.members) == 1


def test_emptying_a_group_takes_its_cards_out_in_one_request_and_changes_no_card(
    store: type[Store],
) -> None:
    merged, other = a_merged_group(store)

    PyObjCFramework("date_field").empty_group("cloud", "g1")

    [request] = store.saved
    assert [kind for kind, _ in request.calls] == ["remove_member"]
    assert merged.members == [] and len(other.members) == 1
    assert len(store.contacts) == 2 and store.containers[0].named[0] is merged
    # The deletion that was refused goes through now, and the group of the operator is as it was.
    PyObjCFramework("date_field").remove_group("cloud", "g1")
    assert store.containers[0].named[0] is other and len(store.containers[0].named) == 2
    assert [c.fields["identifier"] for c in store.containers[0].named[1].members] == ["a", "b"]
    assert [r.keys for r in store.requests] == [["identifier"]]


def test_emptying_an_empty_group_saves_nothing(store: type[Store]) -> None:
    merged, _ = a_merged_group(store)
    merged.members = []

    PyObjCFramework("date_field").empty_group("cloud", "g1")

    assert store.saved == []


@pytest.mark.parametrize(
    ("container", "group"),
    [("cloud", "g3"), ("cloud", "no-such-group"), ("", "g1"), ("mine", "g1")],
)
def test_a_group_that_is_not_reserved_or_not_in_the_container_is_never_emptied(
    store: type[Store], container: str, group: str
) -> None:
    a_merged_group(store)

    with pytest.raises(FrameworkFailed):
        PyObjCFramework("date_field").empty_group(container, group)

    assert store.saved == []
    assert [len(g.members) for g in store.containers[0].named] == [1, 1, 2]


def adapter_as_framework(adapter: PyObjCFramework) -> Framework:
    """Never called: the type check is the proof that the adapter satisfies the protocol."""
    return adapter
