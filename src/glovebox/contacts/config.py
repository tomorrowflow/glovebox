"""The `contacts` section of the sidecar's config file (GLB-3.05,
`docs/prd/contacts-source-of-truth.md`, "Containers, and the isolation of tests"):

    {"gate_db": "~/glovebox.db",
     "contacts": {"container": "IDENTIFIER", "test": false, "default_region": "DE",
                  "marker": "date_field"}}

`container` is the pin: the identifier `glovebox contacts check --ids` shows. There is no default,
and with none nothing is read or written. `test` marks a container that holds only the fictional
cast; a marked container must not be the system's default and holds at most 50 cards. `marker` is
where the mark `added by Glovebox` of a card the sidecar made is looked for: `date_field` (a date
field with that label, which the framework reads without an entitlement) or `note` (a note needs
Apple's entitlement, `docs/prd/contacts-source-of-truth.md`, "The marker"; use it only if the probe
found it readable). The file is the one `label suggest` reads (mode 0600); a key this section does
not know is refused, so that a slip in `test` cannot leave a production config behind.

The file's `sync` section (GLB-4.04) is the Contacts sync's own: `{"sync": {"write_contacts":
false}}`. `write_contacts` is false unless the operator switches it on, and until then the sync
writes nothing to Contacts (no addition to a card, no candidate card, no group, no hint removed);
an unknown key of the section is refused as in `contacts`. The thresholds are fixed in the code.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from glovebox.contacts.marker import DATE_FIELD, MARKER_FORMS
from glovebox.suggest.config import read_document
from glovebox.suggest.events import SuggestError
from glovebox.suggest.numbers import COUNTRY_CODES

KEYS = frozenset({"container", "test", "default_region", "marker"})
SYNC_KEYS = frozenset({"write_contacts"})


@dataclass(frozen=True)
class ContactsConfig:
    gate_db: Path | None  # the gate's database; `contacts check` needs none
    container: str  # the pin; "" is none
    test: bool
    default_region: str | None
    marker: str
    write_contacts: bool = False  # the sync writes to Contacts only where the operator says so


def load_contacts_config(path: Path) -> ContactsConfig:
    """The contacts settings of the config file `path`, which must have mode 0600."""
    document = read_document(path)
    if not isinstance(document, dict):
        raise SuggestError("the config file is a JSON object")
    gate_db = document.get("gate_db")
    if gate_db is not None and (not isinstance(gate_db, str) or not gate_db):
        raise SuggestError("`gate_db` is the path of the gate's database")
    section = document.get("contacts", {})
    if not isinstance(section, dict):
        raise SuggestError("`contacts` is an object")
    unknown = set(section) - KEYS
    if unknown:
        raise SuggestError(f"unknown key in `contacts`; the keys are {', '.join(sorted(KEYS))}")
    container = section.get("container", "")
    if not isinstance(container, str):
        raise SuggestError("`container` is the identifier text of the pinned container")
    test = section.get("test", False)
    if not isinstance(test, bool):
        raise SuggestError("`test` is true or false")
    marker = section.get("marker", DATE_FIELD)
    if marker not in MARKER_FORMS:
        raise SuggestError(f"`marker` is {' or '.join(MARKER_FORMS)}")
    return ContactsConfig(
        gate_db=None if gate_db is None else Path(os.path.expanduser(gate_db)),
        container=container,
        test=test,
        default_region=_region(section.get("default_region")),
        marker=marker,
        write_contacts=_write_contacts(document.get("sync", {})),
    )


def _write_contacts(section: object) -> bool:
    if not isinstance(section, dict):
        raise SuggestError("`sync` is an object")
    unknown = set(section) - SYNC_KEYS
    if unknown:
        raise SuggestError(f"unknown key in `sync`; the keys are {', '.join(sorted(SYNC_KEYS))}")
    write = section.get("write_contacts", False)
    if not isinstance(write, bool):
        raise SuggestError("`write_contacts` is true or false")
    return write


def _region(value: object) -> str | None:
    if value is None:
        return None
    region = value.strip().upper() if isinstance(value, str) else ""
    if region not in COUNTRY_CODES:
        raise SuggestError(f"`default_region` is one of: {', '.join(COUNTRY_CODES)}")
    return region
