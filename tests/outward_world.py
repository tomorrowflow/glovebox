"""A scene for the tests of the sync's gate to Contacts (GLB-4.04): a test container of the
fictional cast over `FakeFramework`, a scratch gate database, synthetic message stores (`wacli.db`,
the LID map of `session.db`, `chat.db`), the writer of candidate cards and the updater that runs the
script of the Contacts application over a fake `osascript`. The command runs in this process through
`cli.run`, as the operator's does. Nothing here touches Contacts; every name, number and address is
fictional.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from glovebox.contacts.card import Card
from glovebox.contacts.updater import ContactsAppUpdater
from glovebox.contacts.updater_api import CardUpdater
from glovebox.contacts.writer_api import CONFIRM_GROUP_NAME, GROUP_NAME
from tests.fake_container_writer import ContainerWriter
from tests.fake_framework import FakeContainer, FakeFramework, FakeGroup, factory_of
from tests.fake_osascript import FakeOsascript
from tests.fake_writer import PIN
from tests.reconcile_world import Result, World, make_world, person
from tests.suggest_fixtures import NOW_AT, Messages, Session, Wacli

__all__ = ["NOW_AT", "PIN", "Scene", "later", "make_scene"]

ANNA = "+4915550150"
ANNA_JID = "4915550150@s.whatsapp.net"
ANNA_LID = "98765432150150@lid"
BEN = "+4915550151"
BEN_JID = "4915550151@s.whatsapp.net"
CLARA = "+4915550152"
CLARA_JID = "4915550152@s.whatsapp.net"


def later(minutes: float = 0, hours: float = 0) -> datetime:
    """A time `minutes` and `hours` after the scene's clock."""
    return NOW_AT + timedelta(minutes=minutes, hours=hours)


@dataclass
class Scene:
    world: World
    config: Path
    container: FakeContainer
    framework: FakeFramework
    writer: ContainerWriter
    osascript: FakeOsascript
    wacli: Wacli
    session: Session
    messages: Messages
    updater: CardUpdater | None = None
    options: dict[str, object] = field(default_factory=dict)

    # -- the world

    def add(self, card: Card) -> str:
        """A card of the pinned container; its identifier."""
        return self.container.add(card)

    def group(self, name: str, *members: str) -> FakeGroup:
        """The group `name` of the container, made if it is not there, holding `members` too."""
        found = [each for each in self.container.named if each.name == name]
        group = found[0] if found else FakeGroup(self.container.fresh("group"), name)
        if not found:
            self.container.named.append(group)
        group.members.extend(member for member in members if member not in group.members)
        return group

    def converse(self, jid: str, *, sent: tuple[int, ...] = (5, 10, 20), received: int = 5) -> None:
        """A two-way WhatsApp chat: messages sent on each of `sent` days ago and one received."""
        for age in sent:
            self.wacli.message(jid, age=age, sent=True)
        self.wacli.message(jid, age=received, sent=False)

    def named(self, identifier: str, given: str, family: str = "", *, marked: bool = True) -> None:
        """The operator types a name on the card."""
        at = self.container.ids.index(identifier)
        card = self.container.cards[at]
        self.container.cards[at] = Card(
            given_name=given,
            family_name=family,
            emails=card.emails,
            numbers=card.numbers,
            marked=marked and card.marked,
        )

    def cards_holding(self, identity: str) -> list[str]:
        return [
            identifier
            for identifier, card in zip(self.container.ids, self.container.cards, strict=True)
            if identity in card.numbers or identity in card.emails
        ]

    def members(self, name: str) -> list[str]:
        return [m for group in self.container.named if group.name == name for m in group.members]

    # -- the command

    def sync(self, now: datetime = NOW_AT, *, scheduled: bool = False) -> Result:
        flags = ["--scheduled"] if scheduled else []
        return self.world.cli(
            ["contacts", "sync", "--config", str(self.config), *flags],
            framework=factory_of(self.framework),
            writer=lambda: self.writer,
            updater=lambda: self.updater or ContactsAppUpdater(self.framework, self.osascript),
            now=now,
        )

    def write_config(self, contacts: dict[str, object] | None = None, **sync: object) -> None:
        document = {
            "gate_db": str(self.world.db),
            "contacts": {
                "container": PIN,
                "test": True,
                "default_region": "DE",
                **(contacts or {}),
            },
            "sync": {"write_contacts": True, **sync},
            "sources": [
                {"kind": "whatsapp", "path": str(self.wacli.path)},
                {"kind": "imessage", "path": str(self.messages.path)},
            ],
            **self.options,
        }
        self.config.write_text(json.dumps(document), encoding="utf-8")
        self.config.chmod(0o600)

    def records(self) -> list[tuple[str, str]]:
        """(kind, state) of every record of the gate, in the order of their digests."""
        written = self.world.access.written()
        return [(each.kind, each.state) for each in written.entries.values()]

    def state_of(self, identity: str) -> tuple[str, str] | None:
        entry = self.world.access.written().entry(identity)
        return None if entry is None else (entry.kind, entry.state)


def make_scene(tmp_path: Path, *cards: Card) -> Scene:
    world = make_world(tmp_path)
    container = FakeContainer(PIN, "local", cards=list(cards))
    framework = FakeFramework(container)
    stores = tmp_path / "stores"
    stores.mkdir()
    scene = Scene(
        world=world,
        config=tmp_path / "sidecar.json",
        container=container,
        framework=framework,
        writer=ContainerWriter(container),
        osascript=FakeOsascript([container]),
        wacli=Wacli(stores / "wacli.db"),
        session=Session(stores / "session.db"),
        messages=Messages(stores / "chat.db"),
    )
    scene.write_config()
    return scene


def adopted(scene: Scene, label_given: str, label_family: str, *identities: str) -> str:
    """A marked card of the cast that is adopted: it holds `identities`, each of which the gate
    labels with the card's name (origin `contacts`). Its identifier."""
    numbers = tuple(i for i in identities if i.startswith("+"))
    emails = tuple(i for i in identities if not i.startswith("+"))
    card = person(label_given, label_family, numbers=numbers, emails=emails, marked=True)
    identifier = scene.add(card)
    for identity in identities:
        scene.world.label(identity, f"{label_given} {label_family}".strip(), "contacts")
    return identifier


__all__ += ["ANNA", "ANNA_JID", "ANNA_LID", "BEN", "BEN_JID", "CLARA", "CLARA_JID"]
__all__ += ["CONFIRM_GROUP_NAME", "GROUP_NAME", "adopted"]
