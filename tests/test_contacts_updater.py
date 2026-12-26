"""The PyObjC updater that marks a card (GLB-4.03) and the walls around it.

The updater cannot run on the factory nodes, so two kinds of test stand for it, as for the reader
and the writer (`tests/test_contacts_framework.py`, `tests/test_contacts_writer.py`). Structural
ones read what the code can do: its interface has one operation, its source names the dates key and
no other, no setter of a name and no call that deletes, merges or links, the framework is loaded
lazily and nothing the gate or the command line loads reaches it. And a fake of the framework's own
modules, built from Apple's documentation, runs the adapter's code: it **refuses a property that was
not fetched**, as `CNContact` does, so that what the adapter reads and sets is bound by what it
asked for, and it keeps every other field of a stored card, so that what is not in the saved object
is shown to be unchanged. The real framework is the operator's acceptance run on the mini.
"""

import inspect
import re
import sys
import types
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts import updater as adapter_module
from glovebox.contacts.framework_api import NotInstalled
from glovebox.contacts.updater import PyObjCUpdater
from glovebox.contacts.updater_api import CardUpdater, UpdaterFailed
from tests.test_contacts_probe import loaded_modules

ADAPTER = Path(adapter_module.__file__ or "")
MARKER = "added by Glovebox"
ERROR_TEXT = "SENTINEL-NSERROR-TEXT"
# Names of the framework that delete, merge or link a card, or change a group or a container.
FORBIDDEN_CALLS = (
    "deleteContact",
    "deleteGroup",
    "deleteContainer",
    "addContact",
    "addGroup",
    "addMember",
    "removeMember",
    "updateGroup",
    "CNMutableGroup",
    "CNMutableContainer",
)


def public_methods(cls: type) -> set[str]:
    return {name for name, _ in inspect.getmembers(cls, inspect.isfunction) if name[0] != "_"}


def code_of(path: Path) -> str:
    """The module without its docstring, which says what the code does not do."""
    return path.read_text(encoding="utf-8").split('"""', 2)[2]


# -- what the interface and the source can do


def test_the_interface_is_a_listing_and_one_operation_that_adds_the_mark() -> None:
    assert public_methods(CardUpdater) == {"containers", "add_marker"}


def test_the_adapter_offers_the_interface_and_nothing_more() -> None:
    assert public_methods(PyObjCUpdater) == public_methods(CardUpdater)


def test_the_adapter_fetches_the_dates_key_and_the_identifier_and_no_other_key() -> None:
    assert set(re.findall(r"CNContact(\w+)Key", code_of(ADAPTER))) == {"Dates", "Identifier"}


def test_the_adapter_names_no_setter_of_a_name_a_number_an_address_or_a_note() -> None:
    code = code_of(ADAPTER)

    # The one property it sets on a card is its dates; the others are the fetch's and the date's.
    assert set(re.findall(r"\.(set\w+_)\(", code)) == {
        "setDates_",
        "setPredicate_",
        "setUnifyResults_",
        "setYear_",
        "setMonth_",
        "setDay_",
    }
    for never in ("Name", "Phone", "Email", "Note", "Image", "Postal", "Birthday", "Url", "Social"):
        assert f"set{never}" not in code


def test_the_adapter_names_no_call_that_deletes_merges_or_links() -> None:
    code = code_of(ADAPTER)

    assert [call for call in FORBIDDEN_CALLS if call in code] == []
    assert not re.search(r"merge|link", code, re.IGNORECASE)
    assert "deleteContact" not in ADAPTER.read_text(encoding="utf-8")


def test_the_adapter_saves_in_one_place_and_changes_a_card_by_one_call() -> None:
    code = code_of(ADAPTER)

    assert code.count("executeSaveRequest_error_") == 1
    assert code.count("CNSaveRequest.alloc().init()") == 1
    assert set(re.findall(r"\.((?:update|delete|add|remove)\w*_)\(", code)) == {"updateContact_"}


def test_the_adapter_loads_without_pyobjc_and_neither_the_gate_nor_the_cli_reaches_it() -> None:
    assert not {"Contacts", "objc"} & loaded_modules("glovebox.contacts.updater")
    assert not {m for m in loaded_modules("glovebox.server") if m.startswith("glovebox.contacts")}
    for module in ("glovebox.cli", "glovebox.contacts.live", "glovebox.contacts.marking"):
        assert "glovebox.contacts.updater" not in loaded_modules(module)


@pytest.mark.skipif(sys.platform == "darwin", reason="the framework may be installed here")
def test_without_pyobjc_building_the_updater_says_not_installed() -> None:
    with pytest.raises(NotInstalled):
        PyObjCUpdater()


# -- a fake of the framework's modules


class Day:
    def __init__(self, year: int = 0, month: int = 0, day: int = 0) -> None:
        self.parts = {"year": year, "month": month, "day": day}

    @staticmethod
    def alloc() -> "Day":
        return Day()

    def init(self) -> "Day":
        return self

    def setYear_(self, value: int) -> None:  # noqa: N802
        self.parts["year"] = value

    def setMonth_(self, value: int) -> None:  # noqa: N802
        self.parts["month"] = value

    def setDay_(self, value: int) -> None:  # noqa: N802
        self.parts["day"] = value

    def year(self) -> int:
        return self.parts["year"]

    def month(self) -> int:
        return self.parts["month"]

    def day(self) -> int:
        return self.parts["day"]


class Labeled:
    def __init__(self, label: str, value: Any) -> None:
        self._label, self._value = label, value

    def label(self) -> str:
        return self._label

    def value(self) -> Any:
        return self._value


class Stored:
    """One card as the store holds it, with every field it has."""

    def __init__(self, container: str, identifier: str, **fields: Any) -> None:
        self.container, self.identifier = container, identifier
        self.fields: dict[str, Any] = fields


class Contact:
    """What a fetch hands out. It refuses a property whose key was not fetched, as `CNContact`
    does, and a setter of such a property (`CNMutableContact`): only what was fetched may change."""

    def __init__(self, stored: Stored, keys: set[str]) -> None:
        self._stored, self._keys = stored, keys
        self.pending: dict[str, Any] = {}

    def identifier(self) -> str:
        return self._stored.identifier

    def mutableCopy(self) -> "Contact":  # noqa: N802
        return Contact(self._stored, set(self._keys))

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("_") or name == "pending":
            raise AttributeError(name)
        if name.startswith("set") and name.endswith("_"):
            key = name[3].lower() + name[4:-1]

            def setter(value: Any) -> None:
                self._need(key)
                self.pending[key] = value

            return setter
        return lambda: self._read(name)

    def _need(self, key: str) -> None:
        if key not in self._keys:
            raise RuntimeError(f"CNPropertyNotFetchedException {key}")

    def _read(self, key: str) -> Any:
        self._need(key)
        return self._stored.fields.get(key, [])


class Request:
    def __init__(self, keys: list[str]) -> None:
        self.keys = keys
        self.predicate: Any = None
        self.unify: bool | None = None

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


class Saving:
    """A save request: the cards it updates, in order, and nothing else can be added to it."""

    def __init__(self) -> None:
        self.updates: list[Contact] = []

    @staticmethod
    def alloc() -> "Saving":
        return Saving()

    def init(self) -> "Saving":
        return self

    def updateContact_(self, contact: Contact) -> None:  # noqa: N802
        self.updates.append(contact)


class Container:
    def __init__(self, identifier: str, kind: int) -> None:
        self._identifier, self._kind = identifier, kind

    def identifier(self) -> str:
        return self._identifier

    def type(self) -> int:
        return self._kind


class Store:
    answer = True
    fails: set[str] = set()
    containers: list[Container] = []
    cards: list[Stored] = []
    requests: list[Request] = []
    saved: list[Saving] = []

    @staticmethod
    def alloc() -> "Store":
        return Store()

    def init(self) -> "Store":
        return self

    def defaultContainerIdentifier(self) -> str:  # noqa: N802
        return "cloud"

    def containersMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Container] | None, Any]:
        return (None, ERROR_TEXT) if "containers" in Store.fails else (Store.containers, None)

    def groupsMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Any], Any]:
        return [], None

    def enumerateContactsWithFetchRequest_error_usingBlock_(  # noqa: N802
        self, request: Request, error: Any, block: Callable[[Contact, Any], None]
    ) -> tuple[bool, Any]:
        Store.requests.append(request)
        if "enumerate" in Store.fails:
            return False, ERROR_TEXT
        kind, wanted = request.predicate
        for stored in Store.cards:
            if (kind == "container" and stored.container == wanted) or (
                kind == "identifiers" and stored.identifier in wanted
            ):
                block(Contact(stored, set(request.keys)), None)
        return True, None

    def executeSaveRequest_error_(self, request: Saving, error: Any) -> tuple[bool, Any]:  # noqa: N802
        Store.saved.append(request)
        if not Store.answer:
            return False, ERROR_TEXT
        # The store keeps every field it has and takes in only what a mutable card set.
        for contact in request.updates:
            stored = next(s for s in Store.cards if s.identifier == contact.identifier())
            stored.fields.update(contact.pending)
        return True, None


def fake_contacts() -> types.ModuleType:
    module = types.ModuleType("Contacts")
    module.CNContactIdentifierKey = "identifier"  # type: ignore[attr-defined]
    module.CNContactDatesKey = "dates"  # type: ignore[attr-defined]
    module.CNContactGivenNameKey = "givenName"  # type: ignore[attr-defined]
    module.CNContactStore = Store  # type: ignore[attr-defined]
    module.CNContactFetchRequest = RequestClass  # type: ignore[attr-defined]
    module.CNSaveRequest = Saving  # type: ignore[attr-defined]
    module.CNLabeledValue = types.SimpleNamespace(  # type: ignore[attr-defined]
        labeledValueWithLabel_value_=Labeled
    )
    module.CNContact = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForContactsInContainerWithIdentifier_=lambda identifier: ("container", identifier),
        predicateForContactsWithIdentifiers_=lambda identifiers: ("identifiers", identifiers),
    )
    module.CNGroup = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForGroupsInContainerWithIdentifier_=lambda identifier: ("groups", identifier)
    )
    return module


@pytest.fixture
def updater(monkeypatch: pytest.MonkeyPatch) -> PyObjCUpdater:
    foundation = types.ModuleType("Foundation")
    foundation.NSDateComponents = Day  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "Contacts", fake_contacts())
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    Store.answer, Store.fails, Store.requests, Store.saved = True, set(), [], []
    Store.containers = [Container("cloud", 3), Container("mine", 1)]
    Store.cards = [bob("mine", "a"), bob("mine", "b"), bob("cloud", "c")]
    return PyObjCUpdater()


def bob(container: str, identifier: str, **fields: Any) -> Stored:
    """A stored card with the fields an operator's card has and a marker never touches."""
    base: dict[str, Any] = {
        "givenName": "Bob",
        "familyName": "Sample",
        "nickname": "SENTINEL-NICKNAME",
        "note": "SENTINEL-NOTE the operator's own words",
        "imageData": b"SENTINEL-PHOTO",
        "postalAddresses": ["SENTINEL-POSTAL-ADDRESS"],
        "birthday": Day(1990, 1, 2),
        "phoneNumbers": ["+4915550101"],
        "emailAddresses": ["bob@example.test"],
        "dates": [Labeled("anniversary", Day(2001, 2, 3))],
    }
    return Stored(container, identifier, **{**base, **fields})


def stored(identifier: str) -> Stored:
    return next(s for s in Store.cards if s.identifier == identifier)


def labels_of(card: Stored) -> list[str]:
    return [field.label() for field in card.fields["dates"]]


DAY = date(2026, 12, 21)


# -- the adapter's code over it


def test_the_fake_refuses_a_property_that_was_not_fetched_and_a_setter_of_it() -> None:
    contact = Contact(bob("mine", "a"), {"identifier"})

    with pytest.raises(RuntimeError, match="CNPropertyNotFetchedException"):
        contact.givenName()
    with pytest.raises(RuntimeError, match="CNPropertyNotFetchedException"):
        contact.mutableCopy().setDates_([])


def test_the_card_is_fetched_as_stored_in_its_container_with_its_dates_and_picked_by_identifier(
    updater: PyObjCUpdater,
) -> None:
    updater.add_marker("mine", "a", DAY)

    # One fetch, the probe's: the container's cards as stored (never unified), the identifier
    # and the dates key and no other, and never a fetch of a card by its identifier alone, which
    # the operator's run of GLB-4.03 had refused (error 134092) on a card with a note.
    [fetched] = Store.requests
    assert (fetched.keys, fetched.predicate, fetched.unify) == (
        ["identifier", "dates"],
        ("container", "mine"),
        False,
    )
    assert "note" not in fetched.keys


def test_one_save_request_updates_one_card_and_sets_only_its_dates(updater: PyObjCUpdater) -> None:
    saved = updater.add_marker("mine", "a", DAY)

    assert saved.ok
    [request] = Store.saved
    [contact] = request.updates
    assert contact.identifier() == "a" and set(contact.pending) == {"dates"}


def test_the_mark_is_one_more_date_with_the_words_and_the_day_and_the_others_stay(
    updater: PyObjCUpdater,
) -> None:
    anniversary = stored("a").fields["dates"][0]

    updater.add_marker("mine", "a", DAY)

    dates = stored("a").fields["dates"]
    assert dates[0] is anniversary and labels_of(stored("a")) == ["anniversary", MARKER]
    assert dates[1].value().parts == {"year": 2026, "month": 12, "day": 21}


def test_no_other_field_of_the_card_changes_and_no_other_card_does(updater: PyObjCUpdater) -> None:
    before = {s.identifier: dict(s.fields) for s in Store.cards}

    updater.add_marker("mine", "a", DAY)

    after = {s.identifier: dict(s.fields) for s in Store.cards}
    assert {k: v for k, v in after["a"].items() if k != "dates"} == {
        k: v for k, v in before["a"].items() if k != "dates"
    }
    assert after["b"] == before["b"] and after["c"] == before["c"]
    assert after["a"]["note"] == "SENTINEL-NOTE the operator's own words"
    assert after["a"]["imageData"] == b"SENTINEL-PHOTO"
    assert after["a"]["postalAddresses"] == ["SENTINEL-POSTAL-ADDRESS"]


def test_a_card_that_has_no_dates_gets_the_mark_alone(updater: PyObjCUpdater) -> None:
    Store.cards.append(bob("mine", "d", dates=[]))

    updater.add_marker("mine", "d", DAY)

    assert labels_of(stored("d")) == [MARKER]


def test_a_card_that_has_the_mark_is_refused_and_nothing_is_saved(updater: PyObjCUpdater) -> None:
    stored("a").fields["dates"].append(Labeled(MARKER, Day(2026, 1, 2)))

    with pytest.raises(UpdaterFailed):
        updater.add_marker("mine", "a", DAY)

    assert Store.saved == [] and labels_of(stored("a")) == ["anniversary", MARKER]


@pytest.mark.parametrize(
    ("container", "card"),
    [
        ("mine", "c"),  # a card of another container
        ("cloud", "a"),
        ("mine", "no-such-card"),
        ("", "a"),  # an empty container identifier would mean the default container
        ("mine", ""),
        ("no-such-container", "a"),
    ],
)
def test_a_card_that_the_named_container_does_not_hold_is_refused_and_never_saved(
    updater: PyObjCUpdater, container: str, card: str
) -> None:
    with pytest.raises(UpdaterFailed):
        updater.add_marker(container, card, DAY)

    assert Store.saved == []


@pytest.mark.parametrize(("container", "card"), [("", "a"), ("mine", "")])
def test_an_empty_identifier_is_refused_before_anything_is_asked_of_the_framework(
    updater: PyObjCUpdater, container: str, card: str
) -> None:
    with pytest.raises(UpdaterFailed):
        updater.add_marker(container, card, DAY)

    assert Store.requests == [] and Store.saved == []


def test_a_save_the_framework_refuses_is_not_ok_and_the_card_is_as_it_was(
    updater: PyObjCUpdater,
) -> None:
    Store.answer = False

    saved = updater.add_marker("mine", "a", DAY)

    assert not saved.ok and labels_of(stored("a")) == ["anniversary"]


@pytest.mark.parametrize("failing", ["enumerate", "containers"])
def test_a_read_that_fails_is_a_failure_with_no_text_of_the_framework(
    updater: PyObjCUpdater, failing: str
) -> None:
    Store.fails = {failing}

    with pytest.raises(UpdaterFailed) as failed:
        updater.add_marker("mine", "a", DAY) if failing == "enumerate" else updater.containers()

    assert str(failed.value) == "" and Store.saved == []


@pytest.mark.parametrize("raising", ["mutableCopy", "execute"])
def test_an_exception_of_the_framework_is_a_failure_with_none_of_its_text(
    updater: PyObjCUpdater, monkeypatch: pytest.MonkeyPatch, raising: str
) -> None:
    def boom(*args: Any) -> Any:
        raise RuntimeError(ERROR_TEXT)

    if raising == "mutableCopy":
        monkeypatch.setattr(Contact, "mutableCopy", boom)
    else:
        monkeypatch.setattr(Store, "executeSaveRequest_error_", boom)

    with pytest.raises(UpdaterFailed) as failed:
        updater.add_marker("mine", "a", DAY)

    assert str(failed.value) == "" and failed.value.__cause__ is None


def test_the_listing_is_the_readers_with_counts_and_no_card_field(updater: PyObjCUpdater) -> None:
    found = updater.containers()

    assert [(each.identifier, each.cards, each.is_default) for each in found] == [
        ("cloud", 1, True),
        ("mine", 2, False),
    ]
    assert all(request.keys == ["identifier"] for request in Store.requests)


def adapter_as_updater(adapter: PyObjCUpdater) -> CardUpdater:
    """Never called: the type check is the proof that the adapter satisfies the protocol."""
    return adapter
