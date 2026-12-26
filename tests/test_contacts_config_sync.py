"""The `sync` section of the sidecar's config file (GLB-4.04): `write_contacts`, off until the
operator switches it on."""

import json
from pathlib import Path

import pytest

from glovebox.contacts.config import load_contacts_config
from glovebox.suggest.events import SuggestError


def write(tmp_path: Path, document: object) -> Path:
    path = tmp_path / "sidecar.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_the_sync_writes_nothing_to_contacts_unless_the_config_says_so(tmp_path: Path) -> None:
    pin = {"container": "ID"}

    assert not load_contacts_config(write(tmp_path, {"contacts": pin})).write_contacts
    assert not load_contacts_config(write(tmp_path, {"sync": {}})).write_contacts
    on = {"contacts": pin, "sync": {"write_contacts": True}}
    off = {"contacts": pin, "sync": {"write_contacts": False}}
    assert load_contacts_config(write(tmp_path, on)).write_contacts is True
    assert load_contacts_config(write(tmp_path, off)).write_contacts is False


@pytest.mark.parametrize(
    "section", [{"write_contact": True}, {"write_contacts": "yes"}, {"write_contacts": 1}, [True]]
)
def test_a_sync_section_with_an_unknown_key_or_a_value_that_is_no_boolean_is_refused(
    tmp_path: Path, section: object
) -> None:
    path = write(tmp_path, {"contacts": {"container": "ID"}, "sync": section})

    with pytest.raises(SuggestError):
        load_contacts_config(path)


def test_the_switch_is_not_a_key_of_the_contacts_section(tmp_path: Path) -> None:
    path = write(tmp_path, {"contacts": {"container": "ID", "write_contacts": True}})

    with pytest.raises(SuggestError):
        load_contacts_config(path)
