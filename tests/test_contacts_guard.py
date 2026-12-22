"""The test-container guard (GLB-3.01)."""

import pytest

from glovebox.contacts.guard import (
    MAX_TEST_CARDS,
    ContainerRecord,
    GuardRefused,
    check_test_container,
)


def container(
    identifier: str, *, cards: int = 3, default: bool = False, kind: str = "local"
) -> ContainerRecord:
    return ContainerRecord(identifier, kind, cards, 0, default)


def test_a_named_container_that_is_not_the_default_and_is_small_passes() -> None:
    containers = [container("cloud", default=True, kind="carddav", cards=1573), container("mine")]

    assert check_test_container(containers, "mine") == container("mine")


def test_the_limit_is_fifty_cards_inclusive() -> None:
    assert MAX_TEST_CARDS == 50
    assert check_test_container([container("a", cards=50)], "a").cards == 50
    with pytest.raises(GuardRefused) as refused:
        check_test_container([container("a", cards=51)], "a")
    assert refused.value.reason == "container_holds_more_than_50_cards"


@pytest.mark.parametrize(
    ("containers", "named", "reason"),
    [
        ([container("a")], "", "no_container_named"),
        ([container("a")], "b", "container_not_found"),
        ([], "a", "container_not_found"),
        ([container("a"), container("a")], "a", "container_ambiguous"),
        ([container("a", default=True)], "a", "container_is_default"),
    ],
)
def test_every_other_case_is_refused_with_a_fixed_reason(
    containers: list[ContainerRecord], named: str, reason: str
) -> None:
    with pytest.raises(GuardRefused) as refused:
        check_test_container(containers, named)

    assert refused.value.reason == reason


def test_a_small_default_container_is_still_refused() -> None:
    with pytest.raises(GuardRefused) as refused:
        check_test_container([container("a", cards=0, default=True)], "a")

    assert refused.value.reason == "container_is_default"
