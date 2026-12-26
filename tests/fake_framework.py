"""A fake of Apple's Contacts framework for the live reader (GLB-3.05): the `Framework` protocol
over containers a test fills with the fictional cast.

It records every call by name, so that a test can say what was never asked (the cards of a
container that is not the pinned test container, every card at all after a refusal), and it can
fail any call the way the framework does, with an exception that holds a sentinel the output must
never show. Its only writes are the two of the protocol (GLB-3.08): a group of a reserved name
with members, and the removal of one. It has no call that changes or deletes a card; a test merges
two cards the way the operator does, by hand, with `FakeContainer.merge`.
"""

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field

from glovebox.contacts.card import Card
from glovebox.contacts.framework_api import (
    AUTHORIZED,
    RESERVED_GROUP,
    FrameworkFailed,
    GroupRecord,
    NotInstalled,
    StoredCard,
)
from glovebox.contacts.guard import ContainerRecord

ERROR_TEXT = "SENTINEL-FRAMEWORK-ERROR-TEXT"


@dataclass
class FakeGroup:
    """A group as a container holds it: its name and the identifiers of its member cards."""

    identifier: str
    name: str
    members: list[str] = field(default_factory=list)
    # What the operator saw on the mini (GLB-3.08, operator run A6): a group in which cards were
    # merged is not deleted while it holds cards; the save is refused with a Core Data error.
    refuses_delete_while_full: bool = False


REFUSED_CODE = 134092  # the number of that error; it says nothing of a card


@dataclass
class FakeContainer:
    identifier: str
    kind: str = "local"
    is_default: bool = False
    cards: list[Card] = field(default_factory=list)
    groups: int = 0  # groups that are only counted, as `contacts check` shows them
    # How many cards the container holds as the listing counts them; the cards a test gives are
    # what a read returns, and a test that needs a larger container sets the count alone.
    counted: int | None = None
    # Groups with a name and members: the operator's own and the sidecar's.
    named: list[FakeGroup] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)  # one identifier per card, in the cards' order
    made: int = 0
    # The identifiers of the cards that carry a hint (GLB-4.04): a related name labeled with the
    # hint's words. The reader never sees one; `hinted_cards` answers yes or no for a card.
    hinted: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.ids = [self.fresh("card") for _ in self.cards]

    def fresh(self, kind: str) -> str:
        self.made += 1
        return f"SENTINEL-{kind}-{self.identifier}-{self.made}"

    def replace(self, *cards: Card) -> None:
        """The cards the container holds from now on, each with a new identifier."""
        self.cards[:] = cards
        self.ids[:] = [self.fresh("card") for _ in cards]

    def add(self, card: Card) -> str:
        self.cards.append(card)
        self.ids.append(self.fresh("card"))
        return self.ids[-1]

    def merge(self, first: str, second: str, into: Card) -> str:
        """What the operator does in Contacts with "Merge Selected Cards": two cards become one,
        which has a new identifier, and the groups that held them hold it."""
        merged = self.fresh("card")
        for identifier in (first, second):
            at = self.ids.index(identifier)
            del self.cards[at], self.ids[at]
        self.cards.append(into)
        self.ids.append(merged)
        for group in self.named:
            held = [member for member in group.members if member not in (first, second)]
            if len(held) < len(group.members):
                held.append(merged)
                group.refuses_delete_while_full = True
            group.members = held
        return merged

    def record(self) -> ContainerRecord:
        count = len(self.cards) if self.counted is None else self.counted
        return ContainerRecord(
            self.identifier, self.kind, count, self.groups + len(self.named), self.is_default
        )

    def group_names(self) -> list[str]:
        return sorted(group.name for group in self.named)


class FakeFramework:
    def __init__(
        self,
        *containers: FakeContainer,
        status: str = AUTHORIZED,
        status_after_request: str | None = None,
        fails: Iterable[str] = (),
    ) -> None:
        self._containers = list(containers)
        self.status = status
        # What the operator's answer to the prompt makes the status; None leaves it unanswered.
        self.status_after_request = status_after_request
        self.fails = set(fails)
        # A write call that fails the nth time it is made, as an interrupted run does.
        self.fail_on_call: dict[str, int] = {}
        self.calls: list[str] = []

    def authorization_status(self) -> str:
        self.calls.append("authorization_status")
        return self.status

    def request_access(self, timeout: float) -> None:
        self.calls.append("request_access")
        if self.status_after_request is not None:
            self.status = self.status_after_request

    def containers(self) -> Sequence[ContainerRecord]:
        self.calls.append("containers")
        self._fail("containers")
        return [container.record() for container in self._containers]

    def all_cards(self) -> Sequence[Card]:
        self.calls.append("all_cards")
        self._fail("all_cards")
        return [card for container in self._containers for card in container.cards]

    def container_cards(self, container: str) -> Sequence[Card]:
        self.calls.append(f"container_cards:{container}")
        self._fail("container_cards")
        return [
            card for each in self._containers if each.identifier == container for card in each.cards
        ]

    def stored_cards(self, container: str) -> Sequence[StoredCard]:
        self.calls.append(f"stored_cards:{container}")
        self._fail("stored_cards")
        return [
            StoredCard(identifier, container, card)
            for each in self._containers
            if each.identifier == container
            for identifier, card in zip(each.ids, each.cards, strict=True)
        ]

    def groups(self, container: str) -> Sequence[GroupRecord]:
        self.calls.append(f"groups:{container}")
        self._fail("groups")
        return [
            GroupRecord(group.identifier, group.name)
            for each in self._containers
            if each.identifier == container
            for group in each.named
        ]

    def card_identifiers(self, container: str) -> frozenset[str]:
        self.calls.append(f"card_identifiers:{container}")
        self._fail("card_identifiers")
        if not container:
            raise FrameworkFailed(ERROR_TEXT)
        return frozenset(
            identifier
            for each in self._containers
            if each.identifier == container
            for identifier in each.ids
        )

    def group_members(self, group: str) -> frozenset[str]:
        self.calls.append(f"group_members:{group}")
        self._fail("group_members")
        return frozenset(
            member
            for each in self._containers
            for g in each.named
            if g.identifier == group
            for member in g.members
        )

    def hinted_cards(self, container: str, cards: Collection[str]) -> frozenset[str]:
        self.calls.append(f"hinted_cards:{container}")
        self._fail("hinted_cards")
        if not container:
            raise FrameworkFailed(ERROR_TEXT)
        return frozenset(
            identifier
            for each in self._containers
            if each.identifier == container
            for identifier in each.hinted
            if identifier in cards and identifier in each.ids
        )

    def add_group(self, container: str, name: str, members: Sequence[str]) -> None:
        """One save request. It fails, with nothing saved, as the framework does for a container
        that is not named or not there, a name that is not a reserved one and a member that is not
        in the container; `fail_on_call` makes the nth call fail the way an interruption does."""
        self.calls.append(f"add_group:{container}")
        self._fail_on_call("add_group")
        found = [each for each in self._containers if each.identifier == container]
        held = {identifier for each in found for identifier in each.ids}
        if not (container and found and RESERVED_GROUP.fullmatch(name) and set(members) <= held):
            raise FrameworkFailed(ERROR_TEXT)
        found[0].named.append(FakeGroup(found[0].fresh("group"), name, list(members)))

    def remove_group(self, container: str, group: str) -> None:
        """One save request that deletes a group of a reserved name and leaves its cards."""
        self.calls.append(f"remove_group:{container}")
        self._fail_on_call("remove_group")
        found = [each for each in self._containers if each.identifier == container]
        named = [g for each in found for g in each.named if g.identifier == group]
        if not (container and named and RESERVED_GROUP.fullmatch(named[0].name)):
            raise FrameworkFailed(ERROR_TEXT)
        if named[0].refuses_delete_while_full and named[0].members:
            raise FrameworkFailed(ERROR_TEXT, code=REFUSED_CODE)
        found[0].named.remove(named[0])

    def empty_group(self, container: str, group: str) -> None:
        """One save request that takes every card out of a group of a reserved name: no card is
        changed, and the group stays."""
        self.calls.append(f"empty_group:{container}")
        self._fail_on_call("empty_group")
        found = [each for each in self._containers if each.identifier == container]
        named = [g for each in found for g in each.named if g.identifier == group]
        if not (container and named and RESERVED_GROUP.fullmatch(named[0].name)):
            raise FrameworkFailed(ERROR_TEXT)
        named[0].members.clear()

    def read_calls(self) -> list[str]:
        """The calls that fetched the fields of cards."""
        return [
            call
            for call in self.calls
            if call.startswith(("all_cards", "container_cards", "stored_cards"))
        ]

    def write_calls(self) -> list[str]:
        return [
            call
            for call in self.calls
            if call.startswith(("add_group", "remove_group", "empty_group"))
        ]

    def _fail(self, call: str) -> None:
        if call in self.fails:
            raise FrameworkFailed(ERROR_TEXT)

    def stop_failing(self) -> None:
        self.fail_on_call.clear()

    def fail_next(self, call: str, nth: int) -> None:
        """Make the `nth` call of `call` from now on fail, as an interrupted run does."""
        made = sum(1 for each in self.calls if each.startswith(f"{call}:"))
        self.fail_on_call[call] = made + nth

    def _fail_on_call(self, call: str) -> None:
        """The nth call of `call` fails when `fail_on_call` says so (counting from 1)."""
        count = sum(1 for each in self.calls if each.startswith(f"{call}:"))
        if self.fail_on_call.get(call) == count:
            raise FrameworkFailed(ERROR_TEXT)
        self._fail(call)


def factory_of(
    framework: FakeFramework | None, markers: list[str] | None = None
) -> Callable[[str], FakeFramework]:
    """The framework factory a `LiveReader` takes, over `framework`; None is a Mac without the
    `contacts` extra. The marker form each construction was asked for goes to `markers`."""

    def make(marker: str) -> FakeFramework:
        if markers is not None:
            markers.append(marker)
        if framework is None:
            raise NotInstalled
        return framework

    return make
