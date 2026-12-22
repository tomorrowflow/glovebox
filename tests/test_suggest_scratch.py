"""`scripts/suggest_scratch.py` (GLB-3.06): the synthetic stores and the scratch gate database of
the operator's run in the test container. The tests build them in a temporary folder and run
`label suggest --contacts` over them with the fake book of the cast; nothing touches Contacts.
"""

import importlib.util
import os
import stat
from pathlib import Path
from types import ModuleType

import pytest

from glovebox.access import Access
from glovebox.contacts.card import Card
from glovebox.suggest import command
from tests.fake_book import FakeBook
from tests.suggest_fixtures import NOW_AT
from tests.suggest_world import Terminal

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "suggest_scratch.py"
BOB = Card(given_name="Bob", family_name="Sample", numbers=("+4915550101",))
CARA = Card(given_name="Cara", family_name="Stone", numbers=("+4915550102",))


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("suggest_scratch", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_scratch_run_finds_the_cast_and_ties_the_lid_to_bobs_number(
    script: ModuleType, tmp_path: Path
) -> None:
    config = script.make_scratch(tmp_path / "scratch", "SENTINEL-TEST-CONTAINER")
    out = Terminal()

    status = command.run(
        None,
        config,
        top=100,
        region=None,
        yes=False,
        now=NOW_AT,
        out=out,
        stdin=Terminal("y\nOnly An ID\n"),
        live=FakeBook(BOB, CARA),
    )

    assert status == 0
    gate = Access(tmp_path / "scratch" / "gate.db")
    labels = dict(gate.contact_labels())
    assert labels["+4915550101"] == labels["98765432101234@lid"] == "Bob Sample"
    assert labels["+4915550102"] == "Cara Stone"
    assert labels["98765432109999@lid"] == "Only An ID"
    assert gate.contact_ties() == [("98765432101234@lid", "+4915550101")]


def test_the_scratch_files_are_private_and_hold_a_test_config(
    script: ModuleType, tmp_path: Path
) -> None:
    config = script.make_scratch(tmp_path / "scratch", "ID-1")

    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "scratch").stat().st_mode) == 0o700
    assert '"test": true' in config.read_text() and '"container": "ID-1"' in config.read_text()
    assert Access(tmp_path / "scratch" / "gate.db").contact_labels() == []


def test_the_command_prints_where_the_config_is_and_the_clock_and_no_name(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert script.main([str(tmp_path / "scratch"), "--container", "ID-1"]) == 0

    printed = capsys.readouterr().out
    assert f"config: {tmp_path / 'scratch' / 'sidecar.json'}" in printed
    assert "GLOVEBOX_FIXED_NOW=2026-01-10T12:00:00Z" in printed
    assert "Bob" not in printed and "Cara" not in printed


def test_an_existing_folder_is_refused_and_left_as_it_is(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "scratch").mkdir()

    assert script.main([str(tmp_path / "scratch"), "--container", "ID-1"]) == 1

    assert os.listdir(tmp_path / "scratch") == []
    assert "exists already" in capsys.readouterr().err
