"""The PyObjC adapter of the live reader (GLB-3.05) and the walls around it.

The adapter cannot run on the factory nodes, so two kinds of test stand for it. Structural ones
read what the code can do: the interface has no call that saves, changes or deletes a card, the
adapter's source names no such call and no key beyond the ones the spec allows, the framework is
imported by the three backends only (the reader's, the probe's and the writer's of GLB-3.07), and
no module the gate loads reaches it. And a fake of the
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
    r"update|delete|remove|save|write|merge|link|(?<![a-z])add|(?<![a-z])set[A-Z_]|mutable",
    re.IGNORECASE,
)
# The call names of the framework that change something, as Apple names them.
WRITING_CALLS = (
    "updateContact",
    "deleteContact",
    "deleteGroup",
    "addContact",
    "addGroup",
    "addMember",
    "removeMember",
    "executeSaveRequest",
    "CNSaveRequest",
    "CNMutable",
)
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
}


def public_methods(cls: type) -> set[str]:
    return {name for name, _ in inspect.getmembers(cls, inspect.isfunction) if name[0] != "_"}


def test_the_interface_is_five_reads_and_has_no_card_update_or_delete() -> None:
    methods = public_methods(Framework)

    assert methods == {
        "authorization_status",
        "request_access",
        "containers",
        "all_cards",
        "container_cards",
    }
    assert not [name for name in methods if WRITING.search(name)]


def test_the_adapter_offers_the_interface_and_nothing_more() -> None:
    assert public_methods(PyObjCFramework) == public_methods(Framework)


def test_the_adapter_names_no_call_that_changes_or_deletes_anything() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    # The docstring says what it does not do; the code is what is read here.
    code = source.split('"""', 2)[2]

    assert [call for call in WRITING_CALLS if call in code] == []
    assert "updateContact" not in source and "deleteContact" not in source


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
        "ContactRelations",
        "PhoneticGivenName",
        "NamePrefix",
        "MiddleName",
        "NameSuffix",
    ):
        assert never not in named


def test_the_framework_is_imported_by_the_three_backends_only() -> None:
    importers = {
        path.name
        for path in SRC.rglob("*.py")
        if re.search(r"^\s*(import|from) (Contacts|objc|Foundation)\b", path.read_text(), re.M)
    }

    # The reader, the probe's and the writer of new cards (GLB-3.07): three files, each its own.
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

    def __init__(self, container: str, **fields: Any) -> None:
        self.container = container
        self.fields = fields
        self.fetched: set[str] = set()
        self.broken = fields.pop("broken", False)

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


class Container:
    def __init__(self, identifier: str, kind: int, groups: int = 0) -> None:
        self._identifier, self._kind, self.groups = identifier, kind, groups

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
    asked: list[int] = []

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
    ) -> tuple[list[None] | None, Any]:
        if "groups" in Store.fails:
            return None, ERROR_TEXT
        wanted = predicate[1]
        return [None] * next(c.groups for c in Store.containers if c.identifier() == wanted), None

    def enumerateContactsWithFetchRequest_error_usingBlock_(  # noqa: N802
        self, request: Request, error: Any, block: Callable[[Contact, Any], None]
    ) -> tuple[bool, Any]:
        Store.requests.append(request)
        matching = [
            contact
            for contact in Store.contacts
            if request.predicate is None or request.predicate[1] == contact.container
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
        predicateForContactsInContainerWithIdentifier_=lambda identifier: ("container", identifier)
    )
    module.CNGroup = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForGroupsInContainerWithIdentifier_=lambda identifier: ("groups", identifier)
    )
    return module


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> type[Store]:
    monkeypatch.setitem(sys.modules, "Contacts", fake_contacts())
    Store.status, Store.answers, Store.default = 3, True, "cloud"
    Store.containers = [Container("cloud", 3, groups=2), Container("mine", 1)]
    Store.contacts = []
    Store.fails, Store.requests, Store.asked = set(), [], []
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
    assert names_of(request) == ALLOWED_KEYS - {"Note"}


def test_the_note_is_fetched_only_when_the_config_says_the_marker_is_in_it(
    store: type[Store],
) -> None:
    store.contacts = [bob()]

    PyObjCFramework("note").all_cards()

    assert names_of(store.requests[0]) == ALLOWED_KEYS - {"Dates"}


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


def adapter_as_framework(adapter: PyObjCFramework) -> Framework:
    """Never called: the type check is the proof that the adapter satisfies the protocol."""
    return adapter
