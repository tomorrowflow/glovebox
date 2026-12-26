"""A scene for the tests of `glovebox contacts sync` (GLB-4.02): the world of the reconciliation
tests, a sidecar config that names its gate database, and the command run in this process over a
`FakeBook`. Nothing here touches Contacts; every name, number and address is fictional.
"""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from glovebox.contacts.card import Card
from tests.fake_book import FakeBook
from tests.fake_writer import PIN
from tests.reconcile_world import NOW, Result, World, make_world, person

__all__ = ["NOW", "PIN", "Scene", "at", "make_scene", "numbered"]


def at(minutes: float = 0, hours: float = 0) -> datetime:
    """A time `minutes` and `hours` after the world's `NOW`."""
    return NOW + timedelta(minutes=minutes, hours=hours)


def numbered(count: int, start: int = 100) -> list[str]:
    """`count` fictional numbers, +4915550100 and up, none of them on the cast's cards."""
    return [f"+49155502{number:02d}" for number in range(start, start + count)]


@dataclass
class Scene:
    world: World
    config: Path

    def sync(
        self, book: FakeBook, *args: str, now: datetime = NOW, scheduled: bool = False
    ) -> Result:
        flags = ["--scheduled"] if scheduled else []
        return self.world.cli(
            ["contacts", "sync", "--config", str(self.config), *flags, *args], book=book, now=now
        )

    def status(self, *args: str, now: datetime = NOW) -> Result:
        return self.world.cli(["contacts", "status", *args], now=now)

    def write_config(self, **contacts: object) -> None:
        document = {
            "gate_db": str(self.world.db),
            "contacts": {"container": PIN, "default_region": "DE", **contacts},
        }
        self.config.write_text(json.dumps(document), encoding="utf-8")
        self.config.chmod(0o600)

    def labeled_from_contacts(self, count: int, label: str = "Gone") -> list[str]:
        """`count` numbers that Contacts labeled once and that no card holds now."""
        identities = numbered(count)
        for number, identity in enumerate(identities):
            self.world.label(identity, f"{label} {chr(ord('A') + number)}", "contacts")
        return identities

    def rows(self, sql: str) -> list[tuple[object, ...]]:
        with closing(sqlite3.connect(self.world.db)) as database:
            return database.execute(sql).fetchall()

    def record_dump(self) -> str:
        """Everything the sync keeps of its own, as text."""
        tables = ("contacts_sync", "contacts_baseline", "contacts_missing", "contacts_removals")
        return "\n".join(repr(self.rows(f"select * from {table}")) for table in tables)


def make_scene(tmp_path: Path) -> Scene:
    scene = Scene(make_world(tmp_path), tmp_path / "sidecar.json")
    scene.write_config()
    return scene


def cast() -> list[Card]:
    """Two adopted people: Bob (a number) and Ella (an address)."""
    return [
        person("Robert", "Sample", numbers=("+4915550101",)),
        person("Ella", "Aaltonen", emails=("ella@example.test",)),
    ]
