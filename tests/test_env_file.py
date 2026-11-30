"""`scripts/env.py up` owns the gitignored env file; tier and timer behavior (ADR 0007)."""

import importlib.util
import json
import os
import stat
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest

from glovebox.config import parse_fixed_now

ROOT = Path(__file__).resolve().parent.parent
ENV_SCRIPT = ROOT / "scripts" / "env.py"


def load_env_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("glovebox_env_script", ENV_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_missing_env_file_is_created_with_a_fresh_private_token(tmp_path: Path) -> None:
    env = load_env_module()
    path = tmp_path / ".env"

    assert env.ensure_env_file(path) is True

    name, _, token = path.read_text().strip().partition("=")
    assert name == "GLOVEBOX_TEST_TOKEN"
    assert len(token) >= 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_creating_the_env_file_leaves_nothing_else_behind(tmp_path: Path) -> None:
    env = load_env_module()

    env.ensure_env_file(tmp_path / ".env")

    assert [path.name for path in tmp_path.iterdir()] == [".env"]


def test_the_local_token_comes_from_the_environment_first_then_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = load_env_module()
    monkeypatch.setattr(env, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("GLOVEBOX_TEST_TOKEN", raising=False)
    assert env.read_token("GLOVEBOX_TEST_TOKEN") is None

    (tmp_path / ".env").write_text("GLOVEBOX_TEST_TOKEN=from-the-file\n")
    assert env.read_token("GLOVEBOX_TEST_TOKEN") == "from-the-file"

    monkeypatch.setenv("GLOVEBOX_TEST_TOKEN", "from-the-environment")
    assert env.read_token("GLOVEBOX_TEST_TOKEN") == "from-the-environment"


def test_an_unreadable_env_file_gives_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = load_env_module()
    monkeypatch.setattr(env, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("GLOVEBOX_TEST_TOKEN", raising=False)
    (tmp_path / ".env").write_bytes(b"\xff\xfe\x00 not text")

    assert env.read_token("GLOVEBOX_TEST_TOKEN") is None

    (tmp_path / ".env").unlink()
    (tmp_path / ".env").mkdir()  # a directory where the file should be

    assert env.read_token("GLOVEBOX_TEST_TOKEN") is None


def test_an_existing_env_file_is_left_alone(tmp_path: Path) -> None:
    env = load_env_module()
    path = tmp_path / ".env"
    path.write_text("GLOVEBOX_TEST_TOKEN=chosen-by-the-operator\n")

    assert env.ensure_env_file(path) is False

    assert path.read_text() == "GLOVEBOX_TEST_TOKEN=chosen-by-the-operator\n"


def test_two_new_env_files_get_different_tokens(tmp_path: Path) -> None:
    env = load_env_module()
    env.ensure_env_file(tmp_path / "a")
    env.ensure_env_file(tmp_path / "b")

    assert (tmp_path / "a").read_text() != (tmp_path / "b").read_text()


@pytest.mark.parametrize("name", [".env", ".env.lock"])
def test_env_files_are_gitignored(name: str) -> None:
    result = subprocess.run(["git", "check-ignore", "--quiet", name], cwd=ROOT, check=False)

    assert result.returncode == 0


def run_env(*args: str, tier: str = "throwaway") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ENV_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        # The Docker path, also on a Mac; the native one is tested in test_env_native.
        env={**os.environ, "GLOVEBOX_ENV_TIER": tier, "GLOVEBOX_ENV_BACKEND": "docker"},
    )


def test_ensure_test_refuses_to_move_a_throwaway_checkout() -> None:
    result = run_env("ensure-test")

    assert result.returncode == 2
    assert result.stdout == "ensure-test: runs on the test tier only\n"


def test_install_timer_writes_the_units_for_this_checkout(tmp_path: Path) -> None:
    result = run_env("install-timer", "--no-enable", "--unit-dir", str(tmp_path))

    assert result.returncode == 0
    service = (tmp_path / "glovebox-test-env.service").read_text()
    timer = (tmp_path / "glovebox-test-env.timer").read_text()
    assert f"ExecStart=/usr/bin/env python3 {ROOT}/scripts/env.py ensure-test" in service
    assert "@REPO@" not in service
    assert "OnUnitActiveSec=5min" in timer
    assert "WantedBy=timers.target" in timer


def test_install_timer_is_repeatable(tmp_path: Path) -> None:
    run_env("install-timer", "--no-enable", "--unit-dir", str(tmp_path))
    first = sorted((p.name, p.read_text()) for p in tmp_path.iterdir())

    result = run_env("install-timer", "--no-enable", "--unit-dir", str(tmp_path))

    assert result.returncode == 0
    assert sorted((p.name, p.read_text()) for p in tmp_path.iterdir()) == first


def test_install_timer_will_not_enable_on_a_throwaway_node(tmp_path: Path) -> None:
    result = run_env("install-timer", "--unit-dir", str(tmp_path))

    assert result.returncode == 2
    assert list(tmp_path.iterdir()) == []


def test_an_unknown_tier_is_rejected() -> None:
    result = run_env("reset", tier="production")

    assert result.returncode != 0
    assert "unknown tier" in result.stderr


@pytest.mark.parametrize(
    "command", ["up", "check", "reset", "down", "ensure-test", "install-timer"]
)
def test_every_command_is_listed_in_help(command: str) -> None:
    result = run_env("--help")

    assert command in result.stdout


@pytest.fixture
def clock_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The env module with its env file under tmp_path."""
    module = load_env_module()
    monkeypatch.setattr(module, "ENV_FILE", tmp_path / ".env")
    return module


def test_the_pinned_clock_is_added_to_an_env_file_that_has_only_a_token(
    clock_env: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / ".env"
    path.write_text("GLOVEBOX_TEST_TOKEN=chosen-by-the-operator")  # no final newline

    pinned = clock_env.pin_fixture_clock(path.read_text())

    assert path.read_text() == (
        f"GLOVEBOX_TEST_TOKEN=chosen-by-the-operator\nGLOVEBOX_FIXED_NOW={clock_env.FIXTURE_NOW}\n"
    )
    assert pinned == path.read_text()  # the caller gets the text the file now holds
    assert clock_env.pin_fixture_clock(pinned) == pinned  # repeating it changes nothing
    assert path.read_text().count("GLOVEBOX_FIXED_NOW") == 1


@pytest.mark.parametrize("line", ["GLOVEBOX_FIXED_NOW=2026-01-07T00:00:00Z", "GLOVEBOX_FIXED_NOW="])
def test_a_clock_the_operator_set_or_cleared_in_the_env_file_is_kept(
    clock_env: ModuleType, tmp_path: Path, line: str
) -> None:
    path = tmp_path / ".env"
    path.write_text(f"GLOVEBOX_TEST_TOKEN=abc123\n{line}\n")

    text = path.read_text()

    assert clock_env.pin_fixture_clock(text) == text

    assert path.read_text() == f"GLOVEBOX_TEST_TOKEN=abc123\n{line}\n"


def test_a_comment_that_names_the_clock_does_not_count_as_setting_it(
    clock_env: ModuleType, tmp_path: Path
) -> None:
    text = "# GLOVEBOX_FIXED_NOW=2026-01-07T00:00:00Z\nGLOVEBOX_TEST_TOKEN=abc123\n"
    (tmp_path / ".env").write_text(text)

    assert clock_env.pin_fixture_clock(text) != text


def test_the_pinned_clock_holds_every_item_of_the_cast_in_its_windows() -> None:
    """Mail and messages from the 30 days before the clock, calendar events from it on."""
    pinned = parse_fixed_now(load_env_module().FIXTURE_NOW)
    assert pinned is not None
    services = json.loads((ROOT / "fixtures" / "cast.json").read_text())["services"]
    sent = [
        message["received"]
        for service in services.values()
        for message in service.get("messages", [])
    ]
    sent += [
        message["sent"]
        for service in services.values()
        for conversation in service.get("conversations", [])
        for message in conversation["messages"]
    ]
    starts = [
        event["start"] for service in services.values() for event in service.get("events", [])
    ]

    assert sent and starts
    assert all(pinned - timedelta(days=30) <= datetime.fromisoformat(s) <= pinned for s in sent)
    assert all(datetime.fromisoformat(s) >= pinned for s in starts)


def test_production_is_never_given_a_pinned_clock() -> None:
    """Production has its own gate.env and plist (docs/environments.md); neither names the clock."""
    plist = (ROOT / "deploy" / "launchd" / "glovebox.prod.gate.plist").read_text()
    runbook = (ROOT / "docs" / "environments.md").read_text().split("## Production runbook")[1]

    assert "GLOVEBOX_FIXED_NOW" not in plist
    assert "GLOVEBOX_FIXED_NOW=" not in runbook


def test_the_fixture_stacks_read_the_pinned_clock_from_the_env_file() -> None:
    """Docker reads it from `.env` through compose; an empty value leaves the clock real."""
    compose = (ROOT / "compose.yaml").read_text()

    assert "GLOVEBOX_FIXED_NOW: ${GLOVEBOX_FIXED_NOW:-}" in compose
    assert parse_fixed_now("") is None
