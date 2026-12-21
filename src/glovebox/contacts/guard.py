"""The test-container guard (GLB-3.01; GLB-3.05 reuses it for the sidecar's `test` config).

A test container is one that holds only the fictional cast. The guard works on plain records
and decides from the container's identifier, its type, its card count and whether the system
treats it as the default, so that the iCloud container cannot be taken for a test one.
"""

from collections.abc import Sequence
from dataclasses import dataclass

# A test container holds the fictional cast and what a probe adds; more than this means the
# operator named a real address book.
MAX_TEST_CARDS = 50


@dataclass(frozen=True)
class ContainerRecord:
    """What a container is, never what is in it: no name, no card."""

    identifier: str
    kind: str  # "local", "carddav", "exchange" or "unassigned"
    cards: int
    groups: int
    is_default: bool


class GuardRefused(Exception):
    """The container may not be written to. `reason` is a fixed word, safe to print."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def check_test_container(containers: Sequence[ContainerRecord], identifier: str) -> ContainerRecord:
    """Return the container the operator named, or raise `GuardRefused` with the reason."""
    if not identifier:
        raise GuardRefused("no_container_named")
    matches = [container for container in containers if container.identifier == identifier]
    if not matches:
        raise GuardRefused("container_not_found")
    if len(matches) > 1:
        raise GuardRefused("container_ambiguous")
    container = matches[0]
    if container.is_default:
        raise GuardRefused("container_is_default")
    if container.cards > MAX_TEST_CARDS:
        raise GuardRefused(f"container_holds_more_than_{MAX_TEST_CARDS}_cards")
    return container
