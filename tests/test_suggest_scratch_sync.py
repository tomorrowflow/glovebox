"""`scripts/suggest_scratch.py --for-sync` (GLB-4.04): the three cases of the Contacts sync in the
operator's run in the test container, made over the same synthetic stores and a scratch gate. The
tests run the sync over them with a fake framework and the fake application; nothing touches
Contacts."""

import importlib.util
import io
import stat
from datetime import timedelta
from pathlib import Path
from types import ModuleType

import pytest

from glovebox import cli
from glovebox.access import Access
from glovebox.contacts.card import Card
from glovebox.contacts.updater import ContactsAppUpdater
from tests.conftest import clean_environment
from tests.fake_container_writer import ContainerWriter
from tests.fake_framework import FakeContainer, FakeFramework, factory_of
from tests.fake_osascript import FakeOsascript
from tests.fake_writer import PIN
from tests.suggest_fixtures import NOW_AT

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "suggest_scratch.py"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("suggest_scratch_sync", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_for_sync_makes_a_label_and_a_tie_for_a_lid_whose_number_changed(
    script: ModuleType, tmp_path: Path
) -> None:
    config = script.make_scratch(tmp_path / "scratch", PIN, for_sync=True)

    gate = Access(tmp_path / "scratch" / "gate.db")
    assert dict(gate.contact_labels()) == {
        "+4915550134": "Fay Sample",
        "98765432104444@lid": "Fay Sample",
    }
    assert gate.contact_ties() == [("98765432104444@lid", "+4915550134")]
    assert stat.S_IMODE(config.stat().st_mode) == 0o600


def test_without_for_sync_the_gate_is_empty(script: ModuleType, tmp_path: Path) -> None:
    script.make_scratch(tmp_path / "scratch", PIN)

    assert Access(tmp_path / "scratch" / "gate.db").contact_labels() == []


def test_the_sync_over_the_scratch_stores_adds_the_number_and_makes_the_candidates(
    script: ModuleType, tmp_path: Path
) -> None:
    config = script.make_scratch(tmp_path / "scratch", PIN, for_sync=True)
    gate = tmp_path / "scratch" / "gate.db"
    text = config.read_text(encoding="utf-8")
    config.write_text(text[:-1] + ', "sync": {"write_contacts": true}}', encoding="utf-8")
    fay = Card(given_name="Fay", family_name="Sample", numbers=("+4915550134",), marked=True)
    container = FakeContainer(PIN, "local", cards=[fay])
    framework = FakeFramework(container)
    updater = ContactsAppUpdater(framework, FakeOsascript([container]))

    def sync(minutes: int) -> str:
        out = io.StringIO()
        status = cli.run(
            ["contacts", "sync", "--config", str(config)],
            clean_environment(gate),
            out,
            io.StringIO(),
            io.StringIO(),
            framework=factory_of(framework),
            writer=lambda: ContainerWriter(container),
            updater=lambda: updater,
            now=NOW_AT + timedelta(minutes=minutes),
        )
        assert status == 0, out.getvalue()
        return out.getvalue()

    first = sync(0)
    sync(15)

    # Fay's new number is on her card. The stores also hold Bob, Cara, Dana and Erik, two-way and on
    # no card: three candidate cards in the first run, and the fourth in the next.
    assert sorted(tuple(sorted(card.numbers)) for card in container.cards) == [
        ("+4915550101",),
        ("+4915550102",),
        ("+4915550131",),
        ("+4915550132",),
        ("+4915550134", "+4915550135"),
    ]
    assert "1 numbers added, 3 candidate cards" in first
    # Only Dana chose a name: Erik, Bob and Cara hold none, so the other candidates carry no hint.
    [hinted] = container.hinted
    assert container.cards[container.ids.index(hinted)].numbers == ("+4915550131",)
