"""The handover over the real PyObjC adapters (the reader, its group writes and the updater) and a
fake of the framework's modules, on a container whose cards carry a note, a photo and a postal
address (GLB-4.03, the operator's run of 2026-12-26: every save of a card with a note was refused
with Core Data error 134092, `marked 0 of 2 cards`).

What the run must not do is ask for the note: no fetch of the whole handover (the plan's two reads,
the groups' members, the read before and after each save, the updater's fetch) names the note key,
none fetches a unified card, and no object that is saved was fetched with the note, so that a save
cannot carry it. The fake refuses, as the entitlement does, a save of an object that was fetched
with the note, so a run that asked for it would end in `134092` here too; and it keeps every field
of a stored card that the saved object lacks, so that the note, the photo and the postal address are
shown unchanged. The real framework is the operator's run.
"""

import io
import json
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from glovebox.contacts.framework import PyObjCFramework
from glovebox.contacts.updater import PyObjCUpdater
from tests.reconcile_world import Result, Terminal, World, make_world
from tests.test_contacts_updater import (
    Contact,
    Container,
    Day,
    Labeled,
    Request,
    Saving,
    Store,
    Stored,
    fake_contacts,
)

NOTE_KEY = "note"
REFUSED_CODE = 134092
NOTE_TEXT = "SENTINEL-NOTE the operator's own words"
PHOTO = b"SENTINEL-PHOTO"
POSTAL = ["SENTINEL-POSTAL-ADDRESS"]
FIRST, SECOND, THIRD, SHARED = "+4915550101", "+4915550102", "+4915550103", "+4915550104"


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


class GroupSaving(Saving):
    """A save request that can add a group and members as well as update a card."""

    def __init__(self) -> None:
        super().__init__()
        self.groups: list[tuple[Group, str]] = []
        self.members: list[tuple[Contact, Group]] = []

    @staticmethod
    def alloc() -> "GroupSaving":
        return GroupSaving()

    def init(self) -> "GroupSaving":
        return self

    def addGroup_toContainerWithIdentifier_(self, group: Group, container: str) -> None:  # noqa: N802
        self.groups.append((group, container))

    def addMember_toGroup_(self, contact: Contact, group: Group) -> None:  # noqa: N802
        self.members.append((contact, group))


class GroupStore(Store):
    """The store of the fake, with groups, a permission and the refusal of a note."""

    named: dict[str, list[Group]] = {}

    @staticmethod
    def alloc() -> "GroupStore":
        return GroupStore()

    def init(self) -> "GroupStore":
        return self

    @classmethod
    def authorizationStatusForEntityType_(cls, entity: int) -> int:  # noqa: N802
        return 3

    def groupsMatchingPredicate_error_(  # noqa: N802
        self, predicate: Any, error: Any
    ) -> tuple[list[Group], Any]:
        return list(GroupStore.named.get(predicate[1], [])), None

    def enumerateContactsWithFetchRequest_error_usingBlock_(  # noqa: N802
        self, request: Request, error: Any, block: Callable[[Contact, Any], None]
    ) -> tuple[bool, Any]:
        if request.predicate[0] == "identifiers":
            # The hypothesis about the operator's run: a card fetched by its identifier alone
            # comes back unified, carrying the note whatever keys were asked for, and a save of it
            # is refused. A run that fetched so would end in 134092 here as it did on the mini.
            def unified(contact: Contact, stop: Any) -> None:
                if "note" in contact._stored.fields:
                    contact._keys.add(NOTE_KEY)
                block(contact, stop)

            return super().enumerateContactsWithFetchRequest_error_usingBlock_(
                request, error, unified
            )
        if request.predicate[0] != "group":
            return super().enumerateContactsWithFetchRequest_error_usingBlock_(
                request, error, block
            )
        Store.requests.append(request)
        held = {m for groups in GroupStore.named.values() for g in groups for m in g.members}
        wanted = {
            m
            for groups in GroupStore.named.values()
            for g in groups
            if g.identifier() == request.predicate[1]
            for m in g.members
        }
        for stored in Store.cards:
            if stored.identifier in wanted & held:
                block(Contact(stored, set(request.keys)), None)
        return True, None

    def executeSaveRequest_error_(self, request: Saving, error: Any) -> tuple[bool, Any]:  # noqa: N802
        assert isinstance(request, GroupSaving)
        Store.saved.append(request)
        carried = [*request.updates, *(contact for contact, _ in request.members)]
        if any(NOTE_KEY in contact._keys for contact in carried):
            # What the framework does with a card whose note it was asked for and may not write.
            return False, NSError(REFUSED_CODE)
        for contact in request.updates:
            stored = next(s for s in Store.cards if s.identifier == contact.identifier())
            stored.fields.update(contact.pending)
        for group, container in request.groups:
            group._identifier = f"group-{len(Store.saved)}-{group.name()}"
            GroupStore.named.setdefault(container, []).append(group)
        for contact, group in request.members:
            group.members.append(contact.identifier())
        return True, None


def note_contacts() -> types.ModuleType:
    module = fake_contacts()
    module.CNEntityTypeContacts = 0  # type: ignore[attr-defined]
    for key in ("givenName", "familyName", "organizationName", "nickname", "phoneNumbers"):
        setattr(module, f"CNContact{key[0].upper()}{key[1:]}Key", key)
    module.CNContactEmailAddressesKey = "emailAddresses"  # type: ignore[attr-defined]
    module.CNContactNoteKey = NOTE_KEY  # type: ignore[attr-defined]
    module.CNContactStore = GroupStore  # type: ignore[attr-defined]
    module.CNSaveRequest = GroupSaving  # type: ignore[attr-defined]
    module.CNMutableGroup = Group  # type: ignore[attr-defined]
    module.CNContact.predicateForContactsInGroupWithIdentifier_ = lambda identifier: (
        "group",
        identifier,
    )
    return module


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
        foundation = types.ModuleType("Foundation")
        foundation.NSDateComponents = Day  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "Contacts", note_contacts())
        monkeypatch.setitem(sys.modules, "Foundation", foundation)
        Store.answer, Store.fails, Store.requests, Store.saved = True, set(), [], []
        GroupStore.named = {}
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
            updater=PyObjCUpdater,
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
    [group] = GroupStore.named["mine"]
    assert group.name() == "Glovebox: duplicates 1" and sorted(group.members) == ["d1", "d2"]


def test_no_fetch_of_the_run_asks_for_the_note_or_for_a_unified_card(scene: Scene) -> None:
    scene.run("y\ny\n")

    assert Store.requests
    assert [r.keys for r in Store.requests if NOTE_KEY in r.keys] == []
    assert [r.keys for r in Store.requests if r.unify is not False] == []
    # Every fetch is of a container or of a group, as the probe's were: never a card by its
    # identifier alone (the updater's first fetch of the operator's run of GLB-4.03).
    assert {r.predicate[0] for r in Store.requests} <= {"container", "group"}
    # What is fetched is the reader's keys, the dates and the identifier, and nothing beyond them.
    allowed = {"identifier", "givenName", "familyName", "organizationName", "nickname"}
    allowed |= {"phoneNumbers", "emailAddresses", "dates"}
    assert {key for r in Store.requests for key in r.keys} <= allowed


def test_no_object_that_is_saved_was_fetched_with_the_note_and_each_card_save_sets_only_dates(
    scene: Scene,
) -> None:
    scene.run("y\ny\n")

    requests = [request for request in Store.saved if isinstance(request, GroupSaving)]
    saved = [contact for request in requests for contact in request.updates]
    members = [contact for request in requests for contact, _ in request.members]
    assert len(saved) == 2 and len(members) == 2
    for contact in [*saved, *members]:
        assert NOTE_KEY not in contact._keys
    assert all(set(contact.pending) == {"dates"} for contact in saved)
    assert all(contact._keys <= {"identifier", "dates"} for contact in saved)
    assert all(contact._keys == {"identifier"} for contact in members)


def test_the_fake_refuses_a_save_of_an_object_fetched_with_the_note(scene: Scene) -> None:
    # The check above is not empty: a save that carried the note is refused as the mini refused it.
    request = GroupSaving()
    request.updateContact_(Contact(Store.cards[0], {"identifier", "dates", NOTE_KEY}))

    ok, error = GroupStore().executeSaveRequest_error_(request, None)

    assert not ok and error.code() == REFUSED_CODE
    assert [d.label() for d in scene.fields("a")["dates"]] == ["anniversary"]


def test_a_card_fetched_by_its_identifier_alone_is_refused_as_the_mini_refused_it(
    scene: Scene,
) -> None:
    # What the updater did in the run that failed: the fake carries the note into such a fetch, so
    # that the by-identifier path cannot come back unnoticed.
    contacts = sys.modules["Contacts"]
    fetch = contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(["identifier", "dates"])
    fetch.setPredicate_(contacts.CNContact.predicateForContactsWithIdentifiers_(["a"]))
    fetch.setUnifyResults_(False)
    found: list[Contact] = []
    GroupStore().enumerateContactsWithFetchRequest_error_usingBlock_(
        fetch, None, lambda contact, stop: found.append(contact)
    )
    request = GroupSaving()
    request.updateContact_(found[0].mutableCopy())

    ok, error = GroupStore().executeSaveRequest_error_(request, None)

    assert not ok and error.code() == REFUSED_CODE


def test_a_second_run_over_the_same_cards_fetches_no_note_either(scene: Scene) -> None:
    scene.run("y\ny\n")
    Store.requests.clear()

    again = scene.run("y\n")

    assert again.out.endswith("nothing to change\n")
    assert Store.requests and [r for r in Store.requests if NOTE_KEY in r.keys] == []


def test_the_pipe_never_sees_the_notes_text(scene: Scene) -> None:
    piped = scene.world.cli(
        ["contacts", "handover", "--config", str(scene.config)],
        stdin=io.StringIO("y\ny\n"),
        out=io.StringIO(),
        framework=PyObjCFramework,
        updater=PyObjCUpdater,
    )

    assert NOTE_TEXT not in piped.out + piped.err and not Store.saved
