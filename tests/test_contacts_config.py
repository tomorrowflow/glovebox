"""The `contacts` section of the sidecar's own config file (GLB-3.05): the pin, the test mark, the
default region and the form of the marker, in the file `label suggest` reads, which holds the
same secrets-adjacent paths and so must have mode 0600 too."""

import json
import os
from pathlib import Path

import pytest

from glovebox.contacts.config import ContactsConfig, load_contacts_config
from glovebox.suggest.config import load_config
from glovebox.suggest.events import SuggestError


def write(tmp_path: Path, document: object, mode: int = 0o600) -> Path:
    path = tmp_path / "sidecar.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(mode)
    return path


def test_the_section_names_the_pin_the_test_mark_the_region_and_the_marker(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        {
            "gate_db": "~/glovebox.db",
            "contacts": {
                "container": "ID-1",
                "test": True,
                "default_region": "de",
                "marker": "note",
            },
        },
    )

    assert load_contacts_config(path) == ContactsConfig(
        gate_db=Path(os.path.expanduser("~/glovebox.db")),
        container="ID-1",
        test=True,
        default_region="DE",
        marker="note",
    )


def test_a_config_with_no_section_pins_nothing_and_is_no_test(tmp_path: Path) -> None:
    assert load_contacts_config(write(tmp_path, {"gate_db": "g.db"})) == ContactsConfig(
        gate_db=Path("g.db"), container="", test=False, default_region=None, marker="date_field"
    )


def test_the_database_is_optional_here_because_contacts_check_needs_none(tmp_path: Path) -> None:
    assert load_contacts_config(write(tmp_path, {"contacts": {"container": "X"}})).gate_db is None


def test_the_file_the_suggest_command_reads_may_carry_the_section(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        {
            "gate_db": "g.db",
            "sources": [{"kind": "imessage", "path": "chat.db"}],
            "contacts": {"container": "X", "test": False},
        },
    )

    assert load_config(path).gate_db == Path("g.db")
    assert load_contacts_config(path).container == "X"


def test_a_file_open_to_group_or_others_is_refused_before_it_is_read(tmp_path: Path) -> None:
    with pytest.raises(SuggestError, match="mode 0600"):
        load_contacts_config(write(tmp_path, {"contacts": {}}, mode=0o644))


@pytest.mark.parametrize(
    ("document", "problem"),
    [
        ([], "JSON object"),
        ({"gate_db": 3}, "gate_db"),
        ({"contacts": []}, "`contacts` is an object"),
        ({"contacts": {"container": 3}}, "`container`"),
        ({"contacts": {"test": "yes"}}, "`test` is true or false"),
        ({"contacts": {"default_region": "ZZ"}}, "`default_region` is one of"),
        ({"contacts": {"default_region": 49}}, "`default_region` is one of"),
        ({"contacts": {"marker": "sticker"}}, "`marker` is"),
        ({"contacts": {"tset": True}}, "unknown key"),
    ],
)
def test_a_section_that_is_not_what_it_says_is_refused_and_never_guessed_at(
    tmp_path: Path, document: object, problem: str
) -> None:
    with pytest.raises(SuggestError, match=problem):
        load_contacts_config(write(tmp_path, document))


def test_a_mistyped_test_key_does_not_leave_a_production_config(tmp_path: Path) -> None:
    # The dangerous slip is a test config that silently reads the whole book.
    with pytest.raises(SuggestError, match="unknown key"):
        load_contacts_config(write(tmp_path, {"contacts": {"container": "X", "Test": True}}))
