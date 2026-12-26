"""The handover over the real PyObjC reader and group writer, a fake of the framework's module and a
fake of the Contacts application, on a container whose cards carry a note, a photo and a postal
address (GLB-4.03, the operator's runs of 2026-12-26: every save of a card with a note through the
framework was refused with Core Data error 134092, a group membership included).

What the handover must do with such a card: never ask the framework for its note (no fetch of the
whole run names the note key, none is unified), never ask the framework to save it (the only save
request the framework gets is the one that makes an empty group: none updates a card or adds a
member, which the fake would refuse as the mini did), and mark it and add it to a group through the
application, by arguments, leaving its note, photo and postal address as they were. The real
framework and application are the operator's run.
"""

import json
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts.framework import PyObjCFramework
from glovebox.contacts.marker import DATE_FIELD
from glovebox.contacts.updater import SCRIPT, ContactsAppUpdater
from tests.fake_osascript import FakeAnswer
from tests.reconcile_world import Result, Terminal, World, make_world

NOTE_KEY = "note"
REFUSED_CODE = 134092
NOTE_TEXT = "SENTINEL-NOTE the operator's own words"
PHOTO = b"SENTINEL-PHOTO"
POSTAL = ["SENTINEL-POSTAL-ADDRESS"]
FIRST, SECOND, THIRD, SHARED = "+4915550101", "+4915550102", "+4915550103", "+4915550104"
KEYS = {
    "Identifier": "identifier",
    "GivenName": "givenName",
    "FamilyName": "familyName",
    "OrganizationName": "organizationName",
    "Nickname": "nickname",
    "PhoneNumbers": "phoneNumbers",
    "EmailAddresses": "emailAddresses",
    "Dates": "dates",
    "Note": NOTE_KEY,
}


class Day:
    def __init__(self, year: int, month: int, day: int) -> None:
        self._parts = (year, month, day)

    def year(self) -> int:
        return self._parts[0]

    def month(self) -> int:
        return self._parts[1]

    def day(self) -> int:
        return self._parts[2]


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

    def stringValue(self) -> str:  # noqa: N802
        return self._text


class NSError:
    def __init__(self, code: int) -> None:
        self._code = code

    def code(self) -> int:
        return self._code


class Stored:
    """One card as the store holds it, with every field it has."""

    def __init__(self, container: str, identifier: str, **fields: Any) -> None:
        self.container, self.identifier = container, identifier
        self.fields: dict[str, Any] = fields


class Contact:
    """What a fetch hands out. It refuses a property whose key was not fetched, as `CNContact` does,
    and one fetched with the note is a card the framework would refuse to save."""

    def __init__(self, stored: Stored, keys: set[str]) -> None:
        self.stored, self.keys = stored, keys

    def identifier(self) -> str:
        return self.stored.identifier

    def __getattr__(self, name: str) -> Callable[[], Any]:
        if name in ("stored", "keys"):
            raise AttributeError(name)
        return lambda: self._read(name)

    def _read(self, key: str) -> Any:
        if key not in self.keys:
            raise RuntimeError(f"CNPropertyNotFetchedException {key}")
        return self.stored.fields.get(key, [])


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


class Group:
    def __init__(self, identifier: str = "", name: str = "") -> None:
        self._identifier, self._name = identifier, name
        self.members: list[str] = []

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


class Saving:
    """A save request. What it carries of a card is recorded: the framework must carry none."""

    def __init__(self) -> None:
        self.groups: list[tuple[Group, str]] = []
        self.carried: list[Contact] = []

    @staticmethod
    def alloc() -> "Saving":
        return Saving()

    def init(self) -> "Saving":
        return self

    def addGroup_toContainerWithIdentifier_(self, group: Group, container: str) -> None:  # noqa: N802
        self.groups.append((group, container))

    def addMember_toGroup_(self, contact: Contact, group: Group) -> None:  # noqa: N802
        self.carried.append(contact)

    def updateContact_(self, contact: Contact) -> None:  # noqa: N802
        self.carried.append(contact)


class Container:
    def __init__(self, identifier: str, kind: int) -> None:
        self._identifier, self._kind = identifier, kind

    def identifier(self) -> str:
        return self._identifier

    def type(self) -> int:
        return self._kind


class Store:
    cards: list[Stored] = []
    containers: list[Container] = []
    named: dict[str, list[Group]] = {}
    requests: list[Request] = []
    saved: list[Saving] = []

    @staticmethod
    def alloc() -> "Store":
        return Store()

    def init(self) -> "Store":
        return self

    @classmethod
    def authorizationStatusForEntityType_(cls, entity: int) -> int:  # noqa: N802
        return 3

    def defaultContainerIdentifier(self) -> str:  # noqa: N802
        return "cloud"

    def containersMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Container], Any]:
        return Store.containers, None

    def groupsMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Group], Any]:
        return list(Store.named.get(predicate[1], [])), None

    def enumerateContactsWithFetchRequest_error_usingBlock_(  # noqa: N802
        self, request: Request, error: Any, block: Callable[[Contact, Any], None]
    ) -> tuple[bool, Any]:
        Store.requests.append(request)
        kind, wanted = request.predicate
        if kind == "group":
            held = {m for groups in Store.named.values() for g in groups for m in g.members}
            members = {
                m
                for groups in Store.named.values()
                for g in groups
                if g.identifier() == wanted
                for m in g.members
            }
            matching = [s for s in Store.cards if s.identifier in members & held]
        else:
            matching = [s for s in Store.cards if s.container == wanted]
        for stored in matching:
            block(Contact(stored, set(request.keys)), None)
        return True, None

    def executeSaveRequest_error_(self, request: Saving, error: Any) -> tuple[bool, Any]:  # noqa: N802
        Store.saved.append(request)
        if request.carried:
            # What the framework answered on the mini to a save of a card that carries a note.
            return False, NSError(REFUSED_CODE)
        for group, container in request.groups:
            group._identifier = f"group-{len(Store.saved)}-{group.name()}"
            Store.named.setdefault(container, []).append(group)
        return True, None


def contacts_module() -> types.ModuleType:
    module = types.ModuleType("Contacts")
    module.CNEntityTypeContacts = 0  # type: ignore[attr-defined]
    for name, value in KEYS.items():
        setattr(module, f"CNContact{name}Key", value)
    module.CNContactStore = Store  # type: ignore[attr-defined]
    module.CNContactFetchRequest = RequestClass  # type: ignore[attr-defined]
    module.CNSaveRequest = Saving  # type: ignore[attr-defined]
    module.CNMutableGroup = Group  # type: ignore[attr-defined]
    module.CNContact = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForContactsInContainerWithIdentifier_=lambda i: ("container", i),
        predicateForContactsInGroupWithIdentifier_=lambda i: ("group", i),
    )
    module.CNGroup = types.SimpleNamespace(  # type: ignore[attr-defined]
        predicateForGroupsInContainerWithIdentifier_=lambda i: ("groups", i)
    )
    return module


class Application:
    """The Contacts application as the script drives it: a card and a group by identifier, the one
    date `added by Glovebox` or one membership. It records every argument list it was given."""

    def __init__(self) -> None:
        self.runs: list[list[str]] = []

    def __call__(self, arguments: Any) -> FakeAnswer:
        self.runs.append(list(arguments))
        _, operation, card, *rest = arguments
        if operation == "mark":
            year, month, day = (int(each) for each in rest)
            stored = next(s for s in Store.cards if s.identifier == card)
            stored.fields["dates"].append(Labeled("added by Glovebox", Day(year, month, day)))
        else:
            for groups in Store.named.values():
                for group in groups:
                    if group.identifier() == rest[0]:
                        group.members.append(card)
        return FakeAnswer(0, "ok\n")


def card(container: str, identifier: str, given: str, number: str, **more: Any) -> Stored:
    fields: dict[str, Any] = {
        "givenName": given,
        "familyName": "Sample",
        "organizationName": "",
        "nickname": "",
        "phoneNumbers": [Labeled("home", Number(number))],
        "emailAddresses": [],
        "dates": [Labeled("anniversary", Day(2001, 2, 3))],
        **more,
    }
    return Stored(container, identifier, **fields)


def with_note(container: str, identifier: str, given: str, number: str) -> Stored:
    return card(
        container,
        identifier,
        given,
        number,
        note=NOTE_TEXT,
        imageData=PHOTO,
        postalAddresses=POSTAL,
    )


class Scene:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, test: bool) -> None:
        monkeypatch.setitem(sys.modules, "Contacts", contacts_module())
        Store.requests, Store.saved, Store.named = [], [], {}
        Store.containers = [Container("cloud", 3), Container("mine", 1)]
        marked = Labeled("added by Glovebox", Day(2026, 12, 1))
        Store.cards = [
            with_note("mine", "a", "Ann", FIRST),
            with_note("mine", "b", "Ben", SECOND),
            card("mine", "c", "Cy", THIRD),
            card("mine", "d1", "Dee", SHARED, dates=[marked]),
            card("mine", "d2", "Dee", SHARED),
            card("cloud", "z", "Zed", "+4915550199"),
        ]
        self.world: World = make_world(tmp_path)
        for number, label in (
            (FIRST, "Ann Sample"),
            (SECOND, "Ben Sample"),
            (SHARED, "Dee Sample"),
        ):
            self.world.label(number, label)
        self.application = Application()
        self.config = tmp_path / "sidecar.json"
        document = {
            "gate_db": str(self.world.db),
            "contacts": {"container": "mine", "test": test, "default_region": "DE"},
        }
        self.config.write_text(json.dumps(document), encoding="utf-8")
        self.config.chmod(0o600)

    def run(self, typed: str) -> Result:
        return self.world.cli(
            ["contacts", "handover", "--config", str(self.config)],
            stdin=Terminal(typed),
            out=Terminal(),
            framework=PyObjCFramework,
            updater=lambda: ContactsAppUpdater(PyObjCFramework(DATE_FIELD), self.application),
        )

    def fields(self, identifier: str) -> dict[str, Any]:
        return dict(next(s for s in Store.cards if s.identifier == identifier).fields)


@pytest.fixture(params=[True, False], ids=["test container", "pinned live container"])
def scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Scene:
    # The second reads every container, as the first iCloud write does.
    return Scene(tmp_path, monkeypatch, test=request.param)


def test_the_whole_run_over_cards_with_a_note_marks_and_groups_and_changes_nothing_else(
    scene: Scene,
) -> None:
    before = {identifier: scene.fields(identifier) for identifier in ("a", "b", "c", "d2")}

    result = scene.run("y\ny\n")

    assert result.status == 0 and result.err == ""
    assert result.out.endswith("created 1 group\nmarked 2 of 2 cards\n")
    for identifier in ("a", "b"):
        after = scene.fields(identifier)
        assert [d.label() for d in after["dates"]] == ["anniversary", "added by Glovebox"]
        assert {k: v for k, v in after.items() if k != "dates"} == {
            k: v for k, v in before[identifier].items() if k != "dates"
        }
        assert after["note"] == NOTE_TEXT and after["imageData"] == PHOTO
        assert after["postalAddresses"] == POSTAL
    assert scene.fields("c") == before["c"] and scene.fields("d2") == before["d2"]
    [group] = Store.named["mine"]
    assert group.name() == "Glovebox: duplicates 1" and sorted(group.members) == ["d1", "d2"]


def test_the_application_gets_only_the_script_and_arguments_and_never_a_note(scene: Scene) -> None:
    scene.run("y\ny\n")

    assert scene.application.runs
    for run in scene.application.runs:
        assert run[0] == str(SCRIPT) and run[1] in ("mark", "member")
        assert NOTE_TEXT not in " ".join(run) and "-e" not in run[:2]
    marks = [run for run in scene.application.runs if run[1] == "mark"]
    members = [run for run in scene.application.runs if run[1] == "member"]
    assert [run[2] for run in marks] == ["a", "b"] and [run[2] for run in members] == ["d1", "d2"]


def test_the_framework_is_never_asked_to_save_a_card_or_a_membership(scene: Scene) -> None:
    scene.run("y\ny\n")

    # Its one save is the empty group: the fake would answer 134092 to anything that carried a card.
    assert len(Store.saved) == 1 and Store.saved[0].carried == []
    assert [group.name() for group, _ in Store.saved[0].groups] == ["Glovebox: duplicates 1"]


def test_no_fetch_of_the_run_asks_for_the_note_or_for_a_unified_card(scene: Scene) -> None:
    scene.run("y\ny\n")

    assert Store.requests
    assert [r.keys for r in Store.requests if NOTE_KEY in r.keys] == []
    assert [r.keys for r in Store.requests if r.unify is not False] == []
    assert {r.predicate[0] for r in Store.requests} <= {"container", "group"}
    # What is fetched is the reader's keys, the dates and the identifier, and nothing beyond them.
    allowed = {"identifier", "givenName", "familyName", "organizationName", "nickname"}
    allowed |= {"phoneNumbers", "emailAddresses", "dates"}
    assert {key for r in Store.requests for key in r.keys} <= allowed


def test_a_second_run_over_the_same_cards_fetches_no_note_and_offers_nothing(scene: Scene) -> None:
    scene.run("y\ny\n")
    Store.requests.clear()
    runs = len(scene.application.runs)

    again = scene.run("y\n")

    assert again.out.endswith("nothing to change\n") and len(scene.application.runs) == runs
    assert Store.requests and [r for r in Store.requests if NOTE_KEY in r.keys] == []


def test_the_pipe_never_sees_the_notes_text_and_nothing_is_asked_of_the_application(
    scene: Scene,
) -> None:
    import io

    piped = scene.world.cli(
        ["contacts", "handover", "--config", str(scene.config)],
        stdin=io.StringIO("y\ny\n"),
        out=io.StringIO(),
        framework=PyObjCFramework,
        updater=lambda: ContactsAppUpdater(PyObjCFramework(DATE_FIELD), scene.application),
    )

    assert NOTE_TEXT not in piped.out + piped.err
    assert scene.application.runs == [] and not Store.saved
