"""The PyObjC writer of new cards (GLB-3.07) and the walls around it.

The writer cannot run on the factory nodes, so two kinds of test stand for it, as for the reader
(`tests/test_contacts_framework.py`). Structural ones read what the code can do: its interface
has no call that updates or deletes anything, its source names no such call, the framework is
loaded lazily, and no module the gate or the command line loads reaches it. And a fake of the
framework's own modules (`Contacts` and `Foundation`, built from Apple's documentation) runs the
adapter's code: what a save request holds, which container it names, what a card is made of. The
real framework is the operator's acceptance run on the mini.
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

from glovebox.contacts import writer as adapter_module
from glovebox.contacts.framework_api import NotInstalled
from glovebox.contacts.writer import PyObjCWriter
from glovebox.contacts.writer_api import (
    AddCard,
    AddGroup,
    CardWriter,
    Marker,
    NewCard,
    SaveRequest,
    WriterFailed,
)
from tests.test_contacts_probe import loaded_modules

ADAPTER = Path(adapter_module.__file__ or "")
# Names of the framework that change or delete a card, a group or a container, or merge or link.
FORBIDDEN_CALLS = (
    "updateContact",
    "deleteContact",
    "deleteGroup",
    "removeMember",
    "updateGroup",
    "deleteContainer",
    "mutableCopy",
)
# The fields of a card the writer may not set. It may set the name, the numbers, the addresses, the
# mark and, on a candidate card (GLB-4.04), the one related name that holds the hint.
FORBIDDEN_FIELDS = (
    "setOrganizationName_",
    "setNickname_",
    "setPostalAddresses_",
    "setImageData_",
    "setBirthday_",
    "setUrlAddresses_",
    "setSocialProfiles_",
    "setInstantMessageAddresses_",
    "setMiddleName_",
    "setNamePrefix_",
    "setNameSuffix_",
    "setJobTitle_",
    "setDepartmentName_",
)


def public_methods(cls: type) -> set[str]:
    return {name for name, _ in inspect.getmembers(cls, inspect.isfunction) if name[0] != "_"}


def code_of(path: Path) -> str:
    """The module without its docstring, which says what the code does not do."""
    return path.read_text(encoding="utf-8").split('"""', 2)[2]


# -- what the interface and the source can do


def test_the_interface_is_three_reads_and_one_save_and_nothing_that_changes_or_deletes() -> None:
    assert public_methods(CardWriter) == {"containers", "groups", "members", "save"}


def test_the_adapter_offers_the_interface_and_nothing_more() -> None:
    assert public_methods(PyObjCWriter) == public_methods(CardWriter)


def test_the_adapter_names_no_call_that_updates_deletes_merges_or_links() -> None:
    code = code_of(ADAPTER)

    assert [call for call in FORBIDDEN_CALLS if call in code] == []
    assert [field for field in FORBIDDEN_FIELDS if field in code] == []
    assert not re.search(r"merge|link", code, re.IGNORECASE)
    # The related names are set in one place, for the hint alone, under the label of the hint.
    assert code.count("setContactRelations_") == 1 and code.count("HINT_LABEL") == 2


def test_the_adapter_saves_in_one_place_and_adds_only_a_group_a_card_and_a_membership() -> None:
    code = code_of(ADAPTER)

    assert code.count("executeSaveRequest_error_") == 1
    added = set(re.findall(r"framework_request\.(\w+)\(", code))
    assert added == {
        "addGroup_toContainerWithIdentifier_",
        "addContact_toContainerWithIdentifier_",
        "addMember_toGroup_",
    }


def test_the_adapter_fetches_the_identifier_of_a_card_and_no_other_key() -> None:
    assert set(re.findall(r"CNContact(\w+)Key", code_of(ADAPTER))) == {"Identifier"}


def test_the_adapter_loads_without_pyobjc_and_neither_the_gate_nor_the_cli_reaches_it() -> None:
    assert not {"Contacts", "objc"} & loaded_modules("glovebox.contacts.writer")
    assert not {m for m in loaded_modules("glovebox.server") if m.startswith("glovebox.contacts")}
    for module in ("glovebox.cli", "glovebox.contacts.live", "glovebox.contacts.newcards"):
        assert "glovebox.contacts.writer" not in loaded_modules(module)


@pytest.mark.skipif(sys.platform == "darwin", reason="the framework may be installed here")
def test_without_pyobjc_building_the_writer_says_not_installed() -> None:
    with pytest.raises(NotInstalled):
        PyObjCWriter()


# -- a fake of the framework's modules


class Day:
    def __init__(self) -> None:
        self.parts: dict[str, int] = {}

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


class Labeled:
    def __init__(self, label: str, value: Any) -> None:
        self.label, self.value = label, value


class Mutable:
    """A mutable card or group: whatever is set on it is recorded, and nothing else exists."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.set: dict[str, Any] = {}
        self.ident = f"{kind}-{id(self)}"

    def identifier(self) -> str:
        return self.ident

    def __getattr__(self, name: str) -> Callable[[Any], None]:
        if not name.startswith("set") or not name.endswith("_"):
            raise AttributeError(name)

        def setter(value: Any) -> None:
            self.set[name] = value

        return setter


class MutableClass:
    def __init__(self, kind: str) -> None:
        self.kind = kind

    def alloc(self) -> "MutableClass":
        return self

    def init(self) -> Mutable:
        return Mutable(self.kind)


class Saving:
    """A save request: what was added to it, in order."""

    instances: list["Saving"] = []

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    @staticmethod
    def alloc() -> "Saving":
        return Saving()

    def init(self) -> "Saving":
        Saving.instances.append(self)
        return self

    def addGroup_toContainerWithIdentifier_(self, group: Any, container: str) -> None:  # noqa: N802
        self.calls.append(("addGroup", (group, container)))

    def addContact_toContainerWithIdentifier_(  # noqa: N802
        self, contact: Any, container: str
    ) -> None:
        self.calls.append(("addContact", (contact, container)))

    def addMember_toGroup_(self, contact: Any, group: Any) -> None:  # noqa: N802
        self.calls.append(("addMember", (contact, group)))


class Group:
    def __init__(self, identifier: str, name: str) -> None:
        self._identifier, self._name = identifier, name

    def identifier(self) -> str:
        return self._identifier

    def name(self) -> str:
        return self._name


class Member:
    def __init__(self, identifier: str) -> None:
        self._identifier = identifier

    def identifier(self) -> str:
        return self._identifier


class Fetch:
    def __init__(self, keys: list[str]) -> None:
        self.keys = keys
        self.predicate: Any = None
        self.unify: bool | None = None

    @staticmethod
    def alloc() -> "type[Fetch]":
        return Fetch

    @staticmethod
    def initWithKeysToFetch_(keys: list[str]) -> "Fetch":  # noqa: N802
        return Fetch(list(keys))

    def setPredicate_(self, predicate: Any) -> None:  # noqa: N802
        self.predicate = predicate

    def setUnifyResults_(self, unify: bool) -> None:  # noqa: N802
        self.unify = unify


class Store:
    groups: list[Group] = []
    members: dict[str, list[str]] = {}
    executed: list[Saving] = []
    answer = True
    fails: set[str] = set()
    fetches: list[Fetch] = []

    @staticmethod
    def alloc() -> "Store":
        return Store()

    def init(self) -> "Store":
        return self

    def groupsMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Group] | None, Any]:
        return (None, "error") if "groups" in Store.fails else (list(Store.groups), None)

    def enumerateContactsWithFetchRequest_error_usingBlock_(  # noqa: N802
        self, request: Fetch, error: Any, block: Callable[[Member, Any], None]
    ) -> tuple[bool, Any]:
        Store.fetches.append(request)
        if "members" in Store.fails:
            return False, "error"
        for identifier in Store.members.get(request.predicate[1], []):
            block(Member(identifier), None)
        return True, None

    def executeSaveRequest_error_(self, request: Saving, error: Any) -> tuple[bool, Any]:  # noqa: N802
        Store.executed.append(request)
        return Store.answer, None if Store.answer else "error"


def fake_modules() -> tuple[types.ModuleType, types.ModuleType]:
    contacts = types.ModuleType("Contacts")
    contacts.CNContactIdentifierKey = "identifier"  # type: ignore[attr-defined]
    contacts.CNLabelOther = "other"  # type: ignore[attr-defined]
    contacts.CNContactStore = Store  # type: ignore[attr-defined]
    contacts.CNContactFetchRequest = Fetch  # type: ignore[attr-defined]
    contacts.CNSaveRequest = Saving  # type: ignore[attr-defined]
    contacts.CNMutableContact = MutableClass("card")  # type: ignore[attr-defined]
    contacts.CNMutableGroup = MutableClass("group")  # type: ignore[attr-defined]
    contacts.CNLabeledValue = types.SimpleNamespace(  # type: ignore[attr-defined]
        labeledValueWithLabel_value_=Labeled
    )
    contacts.CNContactRelation = types.SimpleNamespace(  # type: ignore[attr-defined]
        contactRelationWithName_=lambda text: ("relation", text)
    )
    contacts.CNPhoneNumber = types.SimpleNamespace(  # type: ignore[attr-defined]
        phoneNumberWithStringValue_=lambda text: ("number", text)
    )
    contacts.CNContact = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForContactsInGroupWithIdentifier_=lambda identifier: ("group", identifier)
    )
    contacts.CNGroup = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForGroupsInContainerWithIdentifier_=lambda identifier: ("groups", identifier)
    )
    foundation = types.ModuleType("Foundation")
    foundation.NSDateComponents = Day  # type: ignore[attr-defined]
    return contacts, foundation


@pytest.fixture
def framework(monkeypatch: pytest.MonkeyPatch) -> PyObjCWriter:
    contacts, foundation = fake_modules()
    monkeypatch.setitem(sys.modules, "Contacts", contacts)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    Store.groups, Store.members, Store.executed = [Group("g1", "Glovebox")], {}, []
    Store.answer, Store.fails, Store.fetches = True, set(), []
    Saving.instances = []
    return PyObjCWriter()


def card(
    marker: Marker, *, numbers: tuple[str, ...] = ("+4915550101",), emails: tuple[str, ...] = ()
) -> NewCard:
    return NewCard("Bob", "Sample", numbers, emails, marker)


# -- the adapter's code over it


def test_a_card_save_adds_one_card_to_the_named_container_and_to_the_named_group(
    framework: PyObjCWriter,
) -> None:
    saved = framework.save(
        SaveRequest(
            "PIN",
            (AddCard(card(Marker(day=date(2026, 12, 21)), emails=("b@example.test",)), "g1"),),
        )
    )

    assert saved.ok
    [request] = Store.executed
    [(add, (contact, container)), (member, (joined, group))] = request.calls
    assert (add, container, member) == ("addContact", "PIN", "addMember")
    assert joined is contact and group.name() == "Glovebox"
    assert set(contact.set) == {
        "setGivenName_",
        "setFamilyName_",
        "setPhoneNumbers_",
        "setEmailAddresses_",
        "setDates_",
    }
    assert contact.set["setGivenName_"] == "Bob" and contact.set["setFamilyName_"] == "Sample"
    [number] = contact.set["setPhoneNumbers_"]
    assert number.value == ("number", "+4915550101")
    [address] = contact.set["setEmailAddresses_"]
    assert address.value == "b@example.test"
    [mark] = contact.set["setDates_"]
    assert mark.label == "added by Glovebox" and mark.value.parts == {
        "year": 2026,
        "month": 12,
        "day": 21,
    }


def test_a_candidate_card_has_no_name_and_one_hint_in_a_related_name_of_its_own_label(
    framework: PyObjCWriter,
) -> None:
    candidate = NewCard(
        "", "", ("+4915550101",), (), Marker(day=date(2026, 12, 21)), hint="Anna Sender"
    )

    assert framework.save(SaveRequest("PIN", (AddCard(candidate, "g1"),))).ok

    [request] = Store.executed
    [(_, (contact, _)), _] = request.calls
    assert contact.set["setGivenName_"] == "" and contact.set["setFamilyName_"] == ""
    assert "setOrganizationName_" not in contact.set and "setNickname_" not in contact.set
    assert "setNote_" not in contact.set
    [relation] = contact.set["setContactRelations_"]
    assert relation.label == "name chosen by sender (Glovebox hint)"
    assert relation.value == ("relation", "Anna Sender")


def test_a_card_without_a_hint_sets_no_related_name(framework: PyObjCWriter) -> None:
    framework.save(SaveRequest("PIN", (AddCard(card(Marker(day=date(2026, 12, 21))), "g1"),)))

    [(_, (contact, _)), _] = Store.executed[0].calls
    assert "setContactRelations_" not in contact.set


def test_the_note_form_of_the_mark_sets_a_note_and_no_date(framework: PyObjCWriter) -> None:
    framework.save(
        SaveRequest("PIN", (AddCard(card(Marker(note="added by Glovebox 2026-12-21")), None),))
    )

    [(_, (contact, _))] = Store.executed[0].calls
    assert contact.set["setNote_"] == "added by Glovebox 2026-12-21"
    assert "setDates_" not in contact.set


def test_a_card_with_no_group_is_added_to_the_container_alone(framework: PyObjCWriter) -> None:
    framework.save(SaveRequest("PIN", (AddCard(card(Marker(day=date(2026, 12, 21))), None),)))

    assert [name for name, _ in Store.executed[0].calls] == ["addContact"]


def test_a_group_save_adds_a_group_with_its_name_to_the_container(framework: PyObjCWriter) -> None:
    framework.save(SaveRequest("PIN", (AddGroup("Glovebox"),)))

    [(name, (group, container))] = Store.executed[0].calls
    assert (name, container, group.set) == ("addGroup", "PIN", {"setName_": "Glovebox"})


def test_a_request_with_no_container_builds_and_saves_nothing(framework: PyObjCWriter) -> None:
    with pytest.raises(WriterFailed):
        framework.save(SaveRequest("", (AddGroup("Glovebox"),)))

    assert Saving.instances == [] and Store.executed == []


def test_a_refused_save_is_not_ok_and_a_group_that_is_not_there_is_a_failure(
    framework: PyObjCWriter,
) -> None:
    Store.answer = False
    assert not framework.save(SaveRequest("PIN", (AddGroup("Glovebox"),))).ok

    Store.answer = True
    with pytest.raises(WriterFailed):
        framework.save(SaveRequest("PIN", (AddCard(card(Marker(day=date(2026, 12, 21))), "gone"),)))


def test_the_groups_of_a_container_and_the_members_of_a_group_are_plain_records(
    framework: PyObjCWriter,
) -> None:
    Store.members = {"g1": ["card-1", "card-2"]}

    assert [(g.identifier, g.name) for g in framework.groups("PIN")] == [("g1", "Glovebox")]
    assert framework.members("g1") == frozenset({"card-1", "card-2"})
    [fetch] = Store.fetches
    assert fetch.keys == ["identifier"] and fetch.unify is False


def test_a_failed_read_is_a_failure_with_no_text_of_the_framework(framework: PyObjCWriter) -> None:
    Store.fails = {"groups", "members"}

    with pytest.raises(WriterFailed) as groups:
        framework.groups("PIN")
    with pytest.raises(WriterFailed) as members:
        framework.members("g1")

    assert str(groups.value) == "" and str(members.value) == ""
