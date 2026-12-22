"""The groups of `glovebox contacts duplicates`, as the live book reads and writes them (GLB-3.08,
`docs/prd/contacts-source-of-truth.md`, "`glovebox contacts duplicates`").

This is the one place that writes to Contacts so far, and what it may write is exactly this: a group
named `Glovebox: duplicates N` in the pinned container, with cards of that container in it, and the
removal of a group of such a name from that container. The names are reserved (`RESERVED_GROUP`),
so a group of that name is the sidecar's whoever made it, and no group of any other name is read as
one, listed or removed. A card is never changed, deleted, merged or linked, and a group's removal
leaves its cards. Every save is made for the pinned container: there is no default.

Like `live.LiveReader`, everything that decides anything is here, over the `Framework` protocol and
so over a fake in the tests: the permission states, the pin, the guard of a test container, and
that a read is the whole book or a refusal.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import (
    RESERVED_GROUP,
    FrameworkFailed,
    GroupRecord,
    StoredCard,
)
from glovebox.contacts.live import (
    FrameworkFactory,
    connect,
    describe,
    open_access,
    pinned_container,
    pyobjc_framework,
    refuse_live_gate,
)


@dataclass(frozen=True)
class NewGroup:
    name: str
    members: tuple[str, ...]  # identifiers of cards of the pinned container


@dataclass(frozen=True)
class GroupRead:
    """One whole read. `container` is the pinned container in fixed words, `pinned` its identifier
    (never shown), `cards` every card as stored (a test container's alone, otherwise every
    container's) and `earlier` the groups of a reserved name in the pinned container."""

    container: str
    pinned: str
    cards: tuple[StoredCard, ...]
    earlier: tuple[GroupRecord, ...]


class GroupBook:
    """Contacts as `contacts duplicates` uses it. Nothing is cached, and each call connects
    again."""

    def __init__(self, config: ContactsConfig, factory: FrameworkFactory | None = None) -> None:
        if not config.container:
            raise BookRefused(Refusal.NO_PIN)
        refuse_live_gate(config)
        self._config = config
        self._factory = factory or pyobjc_framework

    def read(self, *, with_cards: bool = True) -> GroupRead:
        """The groups of the pinned container and, unless `with_cards` is False, every card."""
        framework = connect(self._factory, self._config.marker)
        try:
            open_access(framework)
            containers = framework.containers()
            pinned = pinned_container(containers, self._config)
            cards: list[StoredCard] = []
            if with_cards:
                # A test container is the only thing read: no card of the book is fetched.
                wanted = [pinned] if self._config.test else containers
                for container in wanted:
                    cards += framework.stored_cards(container.identifier)
            earlier = [
                group
                for group in framework.groups(pinned.identifier)
                if RESERVED_GROUP.fullmatch(group.name)
            ]
        except FrameworkFailed:
            raise BookRefused(Refusal.ENUMERATION) from None
        earlier.sort(key=lambda group: (group.name, group.identifier))
        return GroupRead(
            describe(pinned, test=self._config.test),
            pinned.identifier,
            tuple(cards),
            tuple(earlier),
        )

    def replace(self, remove: Sequence[GroupRecord], create: Sequence[NewGroup]) -> None:
        """Remove the groups `remove`, then make the groups `create`, in the pinned container,
        each in a save request of its own. A failure stops at once: what was done stays, and the
        next run, which removes every group of a reserved name and makes the ones it finds, is
        the repair. A group whose name is not a reserved one is never removed."""
        framework = connect(self._factory, self._config.marker)
        try:
            open_access(framework)
            pinned = pinned_container(framework.containers(), self._config)
            for group in remove:
                if RESERVED_GROUP.fullmatch(group.name):
                    framework.remove_group(pinned.identifier, group.identifier)
            for new in create:
                framework.add_group(pinned.identifier, new.name, new.members)
        except FrameworkFailed:
            raise BookRefused(Refusal.GROUP_WRITE) from None
