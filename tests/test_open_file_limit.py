import resource

import pytest

from tests.conftest import raise_open_file_limit


def test_raises_the_soft_open_file_limit_to_the_hard_limit() -> None:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard == resource.RLIM_INFINITY:
        pytest.skip("no finite hard limit to raise to")
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(256, hard), hard))
    try:
        raise_open_file_limit()
        assert resource.getrlimit(resource.RLIMIT_NOFILE) == (hard, hard)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def simulate_limits(
    monkeypatch: pytest.MonkeyPatch, soft: int, hard: int, refusing: bool = False
) -> list[tuple[int, int]]:
    """Make the process report these open-file limits, and record what it is asked to set, so
    that no real limit is touched: an OS may refuse a value (macOS, an unlimited hard limit)."""
    asked: list[tuple[int, int]] = []

    def getrlimit(which: int) -> tuple[int, int]:
        assert which == resource.RLIMIT_NOFILE
        return soft, hard

    def setrlimit(which: int, limits: tuple[int, int]) -> None:
        assert which == resource.RLIMIT_NOFILE
        asked.append(limits)
        if refusing:
            raise ValueError("current limit exceeds maximum limit")

    monkeypatch.setattr(resource, "getrlimit", getrlimit)
    monkeypatch.setattr(resource, "setrlimit", setrlimit)
    return asked


@pytest.mark.parametrize("limit", [4096, resource.RLIM_INFINITY])
def test_leaves_a_soft_limit_that_is_already_at_the_hard_limit(
    monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    asked = simulate_limits(monkeypatch, soft=limit, hard=limit)

    raise_open_file_limit()

    assert asked == []


def test_tolerates_a_hard_limit_the_platform_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = simulate_limits(monkeypatch, soft=256, hard=resource.RLIM_INFINITY, refusing=True)

    raise_open_file_limit()

    assert asked == [(resource.RLIM_INFINITY, resource.RLIM_INFINITY)]
