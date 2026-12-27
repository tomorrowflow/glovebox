"""The groups of `glovebox contacts duplicates`, as the live book reads and writes them (GLB-3.08,
`docs/prd/contacts-source-of-truth.md`, "`glovebox contacts duplicates`").

This is the one place that writes to Contacts so far, and what it may write is exactly this: a group
named `Glovebox: duplicates N` in the pinned container, with cards of that container in it, and the
removal of a group of such a name from that container. The names are reserved (`RESERVED_GROUP`),
so a group of that name is the sidecar's whoever made it, and no group of any other name is read as
one, listed or removed. A card is never changed, deleted, merged or linked, and a group's removal
leaves its cards. Every save is made for the pinned container: there is no default.

Like `live.LiveReader`, everything that decides anything is here, over the `Framework` protocol and
so over a fake in the tests: the permission states, the pin, the guard of a test container, that a
read is the whole book or a refusal, how a removal that the framework refuses is asked again, and
the lock that lets one run at a time check its plan and write.
"""

import tempfile
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import (
    RESERVED_GROUP,
    Framework,
    FrameworkFailed,
    GroupRecord,
    StoredCard,
    duplicates_group_name,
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
from glovebox.contacts.lock import container_lock
from glovebox.contacts.writer_api import CONFIRM_GROUP_NAME, is_confirm_name


@dataclass(frozen=True)
class NewGroup:
    """A group to make for the set `number` of the plan. It is named for that number unless a
    group that stays holds the name (`GroupBook.replace` then takes the next free one)."""

    number: int
    members: tuple[str, ...]  # identifiers of cards of the pinned container

    @property
    def name(self) -> str:
        return duplicates_group_name(self.number)


@dataclass(frozen=True)
class GroupRead:
    """One whole read. `container` is the pinned container in fixed words, `pinned` its identifier
    (never shown), `cards` every card as stored (a test container's alone, otherwise every
    container's) and `earlier` the groups of a reserved name in the pinned container."""

    container: str
    pinned: str
    cards: tuple[StoredCard, ...]
    earlier: tuple[GroupRecord, ...]
    # The identifiers of the cards each group of `earlier` (and of `named`) holds, by the group's
    # identifier: read for the handover (GLB-4.03), which does not offer a group for a set that has
    # one, and for the sync (GLB-4.04), which reads who is in `Glovebox` and `Glovebox: to confirm`.
    members: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # The groups of the pinned container that carry one of the names the caller asked for (the
    # sync asks for `Glovebox` and `Glovebox: to confirm`, and a group quoted as iCloud quotes
    # the latter is listed with it): none, one or several of each name.
    named: tuple[GroupRecord, ...] = ()


@dataclass(frozen=True)
class Renumbered:
    """A group made under another number than its set's, because a kept group holds that name."""

    set_number: int
    group_number: int

    @property
    def group_name(self) -> str:
        return duplicates_group_name(self.group_number)


@dataclass(frozen=True)
class Replaced:
    """What a `replace` did, in counts. `kept` are the groups the framework would not remove,
    `unmade` the groups whose save failed, `codes` the numbers of the framework's errors, which
    say nothing of a card, and `renumbered` the groups that were made under another number than
    their set's."""

    removed: int
    created: int
    kept: int
    unmade: int
    codes: tuple[int, ...]
    renumbered: tuple[Renumbered, ...] = ()

    @property
    def complete(self) -> bool:
        return not (self.kept or self.unmade)


class GroupBook:
    """Contacts as `contacts duplicates` uses it. Nothing is cached, and each call connects
    again."""

    def __init__(
        self,
        config: ContactsConfig,
        factory: FrameworkFactory | None = None,
        lock_dir: Path | None = None,
    ) -> None:
        if not config.container:
            raise BookRefused(Refusal.NO_PIN)
        refuse_live_gate(config)
        self._config = config
        self._factory = factory or pyobjc_framework
        self._lock_dir = lock_dir or Path(tempfile.gettempdir())

    def read(
        self,
        *,
        with_cards: bool = True,
        with_members: bool = False,
        with_named: Collection[str] = (),
    ) -> GroupRead:
        """The groups of the pinned container and, unless `with_cards` is False, every card (a
        test container's alone), and with `with_members` the cards of each group. `with_named`
        also lists the groups of those exact names, with their members (the sync reads who is in
        `Glovebox` and `Glovebox: to confirm`), and with `Glovebox: to confirm` the one quoted
        form of it that iCloud gave it (GLB-4.06; whose it is, `outward.Scene` decides)."""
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
            named = [
                group
                for group in framework.groups(pinned.identifier)
                if group.name in with_named
                or (CONFIRM_GROUP_NAME in with_named and is_confirm_name(group.name))
            ]
            listed = [*earlier, *named] if with_members else named
            members = {
                group.identifier: framework.group_members(group.identifier) for group in listed
            }
        except FrameworkFailed:
            raise BookRefused(Refusal.ENUMERATION) from None
        earlier.sort(key=lambda group: (group.name, group.identifier))
        named.sort(key=lambda group: (group.name, group.identifier))
        return GroupRead(
            describe(pinned, test=self._config.test),
            pinned.identifier,
            tuple(cards),
            tuple(earlier),
            members,
            tuple(named),
        )

    def hinted(self, cards: Collection[str]) -> frozenset[str]:
        """Which of the cards `cards` of the pinned container carry the hint (GLB-4.04): the
        framework's yes or no for each, and nothing of a related name."""
        framework = connect(self._factory, self._config.marker)
        try:
            open_access(framework)
            pinned = pinned_container(framework.containers(), self._config)
            return framework.hinted_cards(pinned.identifier, cards)
        except FrameworkFailed:
            raise BookRefused(Refusal.ENUMERATION) from None

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold the lock of the pinned container (`contacts/lock.py`) while the plan is checked
        again and the groups are replaced, so that two runs that both confirmed cannot both pass
        the check before either writes, nor one while the Contacts sync runs. A run that finds it
        held writes nothing (`GROUPS_BUSY`). The lock file is in `lock_dir`: the directory of the
        gate's database where the config names one, else the temporary directory."""
        with container_lock(self._lock_dir, self._config.container):
            yield

    def replace(
        self,
        remove: Sequence[GroupRecord],
        create: Sequence[NewGroup],
        stay: Collection[str] = (),
    ) -> Replaced:
        """Remove the groups `remove`, then make the groups `create`, in the pinned container,
        each in a save request of its own. `stay` are the names of groups that are there and are
        not removed (the handover removes none), which are held like the groups that were kept.
        A group that fails does not stop the others: what is done stays, and the counts say what
        is not. A removal the framework refuses is asked
        again once after the group is emptied, which takes its cards out of it and changes none
        (the framework refused to delete a group in which the operator had merged cards, with a
        Core Data error); a group that still will not go is kept as it is. No two groups carry
        one name: a set keeps the number of its plan unless a kept group holds that name, and
        is then made under the next free number (`allocate`), so that a group that is stuck
        does not keep the others from being made. A group whose name is not a reserved one is
        never removed."""
        framework = connect(self._factory, self._config.marker)
        try:
            open_access(framework)
            pinned = pinned_container(framework.containers(), self._config).identifier
        except FrameworkFailed:
            raise BookRefused(Refusal.GROUPS_UNREACHABLE) from None
        codes: set[int] = set()
        kept: list[GroupRecord] = []
        removed = created = unmade = 0
        for group in remove:
            if not RESERVED_GROUP.fullmatch(group.name):
                continue
            failure = _removal_failure(framework, pinned, group)
            if failure is None:
                removed += 1
            else:
                kept.append(group)
                codes.update(_numbers(failure))
        renumbered: list[Renumbered] = []
        for new, number in allocate(create, {group.name for group in kept} | set(stay)):
            try:
                framework.add_group(pinned, duplicates_group_name(number), new.members)
            except FrameworkFailed as failed:
                unmade += 1
                codes.update(_numbers(failed))
            else:
                created += 1
                if number != new.number:
                    renumbered.append(Renumbered(new.number, number))
        return Replaced(
            removed, created, len(kept), unmade, tuple(sorted(codes)), tuple(renumbered)
        )


def allocate(create: Sequence[NewGroup], held: Collection[str]) -> list[tuple[NewGroup, int]]:
    """The number each group is made under, in the order of `create`. A set whose name is not
    one of `held` (the names of the groups that stay) keeps its number; each of the others takes
    the next number above its own that is not held, not another set's own and not given out
    before, so that no name is used twice. A number given to a group whose save then fails is
    not used again in the run."""
    made_under = {new.number: new.number for new in create if new.name not in held}
    taken = set(held) | {duplicates_group_name(number) for number in made_under}
    for new in create:
        if new.number in made_under:
            continue
        number = new.number + 1
        while duplicates_group_name(number) in taken:
            number += 1
        made_under[new.number] = number
        taken.add(duplicates_group_name(number))
    return [(new, made_under[new.number]) for new in create]


def _numbers(failure: FrameworkFailed) -> list[int]:
    return [] if failure.code is None else [failure.code]


def _removal_failure(
    framework: Framework, container: str, group: GroupRecord
) -> FrameworkFailed | None:
    """None once the group is gone, else why it is not (the refusal of the framework that carries
    a number: the first one, if the later steps have none). A deletion the framework refuses is
    asked again after the group is emptied; if the deletion then fails again, the group stays
    empty."""
    try:
        framework.remove_group(container, group.identifier)
        return None
    except FrameworkFailed as refused:
        first = refused
    try:
        framework.empty_group(container, group.identifier)
        framework.remove_group(container, group.identifier)
    except FrameworkFailed as failed:
        return failed if failed.code is not None else first
    return None
