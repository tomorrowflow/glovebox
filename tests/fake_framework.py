"""A fake of Apple's Contacts framework for the live reader (GLB-3.05): the `Framework` protocol
over containers a test fills with the fictional cast.

It records every call by name, so that a test can say what was never asked (the cards of a
container that is not the pinned test container, every card at all after a refusal), and it can
fail any call the way the framework does, with an exception that holds a sentinel the output must
never show. It has no write call because the protocol has none.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from glovebox.contacts.card import Card
from glovebox.contacts.framework_api import AUTHORIZED, FrameworkFailed, NotInstalled
from glovebox.contacts.guard import ContainerRecord

ERROR_TEXT = "SENTINEL-FRAMEWORK-ERROR-TEXT"


@dataclass
class FakeContainer:
    identifier: str
    kind: str = "local"
    is_default: bool = False
    cards: list[Card] = field(default_factory=list)
    groups: int = 0
    # How many cards the container holds as the listing counts them; the cards a test gives are
    # what a read returns, and a test that needs a larger container sets the count alone.
    counted: int | None = None

    def record(self) -> ContainerRecord:
        count = len(self.cards) if self.counted is None else self.counted
        return ContainerRecord(self.identifier, self.kind, count, self.groups, self.is_default)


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

    def read_calls(self) -> list[str]:
        """The calls that fetched the fields of cards."""
        return [call for call in self.calls if call.startswith(("all_cards", "container_cards"))]

    def _fail(self, call: str) -> None:
        if call in self.fails:
            raise FrameworkFailed(ERROR_TEXT)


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
