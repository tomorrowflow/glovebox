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
    monkeypatch: pytest.MonkeyPatch, soft: int, hard: int, refuse: bool = False
) -> list[tuple[int, int]]:
    """Make the process report these limits, and record what it is asked to set. The real limits
    are never touched, since an OS may refuse some values (macOS an unlimited soft limit)."""
    asked: list[tuple[int, int]] = []

    def setrlimit(which: int, limits: tuple[int, int]) -> None:
        asked.append(limits)
        if refuse:
            raise ValueError("current limit exceeds maximum limit")

    monkeypatch.setattr(resource, "getrlimit", lambda which: (soft, hard))
    monkeypatch.setattr(resource, "setrlimit", setrlimit)
    return asked


def test_leaves_a_soft_limit_that_is_already_at_the_hard_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for limit in (4096, resource.RLIM_INFINITY):
        asked = simulate_limits(monkeypatch, limit, limit)

        raise_open_file_limit()

        assert asked == []


def test_tolerates_a_hard_limit_the_platform_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = simulate_limits(monkeypatch, 256, resource.RLIM_INFINITY, refuse=True)

    raise_open_file_limit()

    assert asked == [(resource.RLIM_INFINITY, resource.RLIM_INFINITY)]
