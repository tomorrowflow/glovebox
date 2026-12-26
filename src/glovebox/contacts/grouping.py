"""The duplicates groups of the handover (GLB-4.03, `docs/prd/contacts-sync.md`, "The handover").

A group is made in two steps, because the framework refuses to save a card that carries a note,
and a membership is such a save: the framework makes the **empty** group of the reserved name
`Glovebox: duplicates N` in the pinned container (`GroupBook.replace`, which removes none), and the
Contacts application adds each card (`CardUpdater.add_to_group`, one call for each card). **What is
there decides and never what a call answered**: before the caller marks any card, the book is read
again through the framework and a group counts as made only if it is there exactly once, under the
number it was made under, in the pinned container, and holds every card it was to hold. A group
that is absent, holds fewer cards, or cannot be read is **not made**, and the counts say so
(`Made`): a save that returned normally and persisted nothing is not a group.

A group that is not made stops the handover before any card is marked. What was done stays: a
group that was made empty, or with some of its cards, is left as it is, never removed (the
handover removes no group) and never made again under its name, so a run again makes the set's
group under the next free number; `contacts duplicates --cleanup` removes such groups. Before each
call the guard of a test container is checked on a fresh listing, so that every call is for the
pinned container.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from glovebox.contacts.book import BookRefused, Refusal
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import NotInstalled, duplicates_group_name
from glovebox.contacts.group_book import GroupBook, GroupRead, NewGroup, Renumbered, allocate
from glovebox.contacts.live import pinned_container
from glovebox.contacts.updater_api import CardUpdater, UpdaterFailed

type UpdaterFactory = Callable[[], CardUpdater]


@dataclass(frozen=True)
class Made:
    """What a run did, in counts: `created` groups are read back with every card they were to
    hold, `unmade` are not, `codes` are the numbers of the framework's errors, which say nothing of
    a card, and `renumbered` are the groups made under another number than their set's."""

    created: int
    unmade: int
    codes: tuple[int, ...] = ()
    renumbered: tuple[Renumbered, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.unmade


class GroupMaker:
    def __init__(self, config: ContactsConfig, book: GroupBook, factory: UpdaterFactory) -> None:
        self._config = config
        self._book = book
        self._factory = factory

    def make(self, create: Sequence[NewGroup], stay: Collection[str]) -> Made:
        """Make a group for each of `create` in the pinned container, `stay` being the names of
        the groups that are there and stay, and read each back. A refusal of the read itself (the
        permission, the pin) is raised before anything is saved."""
        try:
            updater = self._factory()
        except NotInstalled:
            raise BookRefused(Refusal.NO_READER) from None
        numbers = {new.number: number for new, number in allocate(create, stay)}
        renumbered = tuple(
            Renumbered(new.number, numbers[new.number])
            for new in create
            if numbers[new.number] != new.number
        )
        made = self._book.replace([], [NewGroup(new.number, ()) for new in create], stay)
        wanted = {duplicates_group_name(numbers[new.number]): new for new in create}
        try:
            groups = self._book.read(with_cards=False, with_members=True)
            for name, new in wanted.items():
                if not self._fill(updater, groups, name, new):
                    break
            held = self._book.read(with_cards=False, with_members=True)
        except (BookRefused, UpdaterFailed):
            # What could not be read cannot be counted: no group is claimed.
            return Made(0, len(create), made.codes, renumbered)
        created = sum(1 for name, new in wanted.items() if _holds(held, name, new))
        return Made(created, len(create) - created, made.codes, renumbered)

    def _fill(self, updater: CardUpdater, groups: GroupRead, name: str, new: NewGroup) -> bool:
        """Add the cards of `new` to the group named `name`, if it is there exactly once: one call
        for each card, after the guard of a test container on a fresh listing. What a call answered
        is not looked at: the read after them all decides. A call that could not be made or did
        not finish (`UpdaterFailed`: no process, a timeout of minutes, a card that is not in the
        container) ends the run's calls, so that no further call waits as long; False then."""
        found = [group for group in groups.earlier if group.name == name]
        if len(found) != 1:
            return True
        for card in new.members:
            pinned = pinned_container(updater.containers(), self._config)
            try:
                updater.add_to_group(pinned.identifier, found[0].identifier, card)
            except UpdaterFailed:
                return False
        return True


def _holds(groups: GroupRead, name: str, new: NewGroup) -> bool:
    """The group named `name` is there exactly once and holds every card of `new`."""
    found = [group for group in groups.earlier if group.name == name]
    return len(found) == 1 and set(new.members) <= groups.members.get(
        found[0].identifier, frozenset()
    )
