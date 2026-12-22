"""`glovebox contacts check` (GLB-3.05): the permission status and, per container, its type, its
number of cards and groups and whether it is the system's default (`docs/prd/contacts-source-of-
truth.md`, "Containers, and the isolation of tests"). It reads Contacts and writes nothing: a
card is counted by its identifier and no field of one is read, no database is opened or made, and
every line is a fixed word or a count. The identifiers, which the operator needs to pin a
container, are shown with `--ids` on a terminal only.

With a config it also says which container the pin names, and refuses what a run would refuse
(a pin that matches none or more than one container, a test container that is the default or
holds more than 50 cards, a test config over a gate database that holds a live account).
"""

from typing import TextIO

from glovebox.access import AccessError
from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import FrameworkFailed
from glovebox.contacts.live import (
    KIND_WORDS,
    FrameworkFactory,
    access_status,
    connect,
    pinned_container,
    refuse_live_gate,
    refuse_status,
)
from glovebox.contacts.marker import DATE_FIELD

IDS_ON_A_TERMINAL = "--ids shows identifiers on a terminal only"
_PERMISSION_WORDS = {
    "authorized": "full access",
    "not_determined": "not determined",
    "denied": "denied",
    "restricted": "restricted",
    "limited": "limited",
}


def check(
    config: ContactsConfig | None,
    factory: FrameworkFactory,
    *,
    ids: bool,
    terminal: bool,
    out: TextIO,
) -> int:
    """Print the report; a refusal, after what was learned is printed, is raised for the command
    to say in its fixed line and exit 1."""
    if ids and not terminal:
        raise AccessError(IDS_ON_A_TERMINAL)
    if config is not None:
        refuse_live_gate(config)
    framework = connect(factory, config.marker if config is not None else DATE_FIELD)
    try:
        status = access_status(framework)
        print(f"permission: {_PERMISSION_WORDS.get(status, 'unknown')}", file=out)
        refuse_status(status)
        containers = framework.containers()
    except FrameworkFailed:
        raise BookRefused(Refusal.ENUMERATION) from None
    print(f"containers: {len(containers)}", file=out)
    for number, container in enumerate(containers, start=1):
        kind = KIND_WORDS.get(container.kind, "unassigned")
        default = "default" if container.is_default else "not default"
        print(
            f"container {number}: {kind}, cards {container.cards}, groups {container.groups},"
            f" {default}",
            file=out,
        )
        if ids:
            print(f"container {number} id: {container.identifier}", file=out)
    if config is None or not config.container:
        if config is not None and config.test:
            # A config marked test that pins nothing is one a run refuses.
            print("pin: refused", file=out)
            raise BookRefused(Refusal.NO_PIN)
        print("pin: none", file=out)
        return 0
    try:
        pinned = pinned_container(containers, config)
    except BookRefused:
        print("pin: refused", file=out)
        raise
    number = containers.index(pinned) + 1
    print(f"pin: container {number}{', test' if config.test else ''}", file=out)
    return 0
