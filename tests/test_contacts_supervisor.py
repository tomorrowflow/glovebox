"""The 5-minute limit of a Contacts sync run, held from outside the work (GLB-4.05,
`docs/prd/contacts-sync.md`, "Runtime and permission": "a run that outlasts 5 minutes ends itself
with the state `blocked`"; the review of round 0: a stall in a native call, or before the reader and
the database are set up, is not one an alarm of the same process can end).

The worker is a fake: a child process that takes the container's lock and then **stops itself**
(`SIGSTOP`), so that no Python of it runs again, no handler, no timer and no thread, which is what a
hung native call looks like from outside. Nothing touches Contacts and no launchd job is read.
"""

import contextlib
import io
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from glovebox import __main__ as entry
from glovebox import cli
from glovebox.contacts.book import Refusal
from glovebox.contacts.lock import container_lock, lock_path
from glovebox.contacts.supervisor import (
    DIED,
    TIMED_OUT,
    WORKER_FLAG,
    is_supervised,
    supervise,
    worker_command,
)
from tests.fake_book import FakeBook
from tests.fake_writer import PIN
from tests.reconcile_world import BOB, NOW
from tests.sync_world import BOB_CARD, Scene, at, make_scene

LIMIT = 2.5  # seconds: long enough for a bare interpreter to start and take the lock, even loaded

# Takes the lock the way the run does (a file lock of the operating system), starts a child of its
# own that would outlive it, says where it is, and freezes.
FREEZE = """
import fcntl, os, signal, subprocess, sys
lock, marker = sys.argv[1:3]
descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
open(marker, "w").write(str(child.pid))
os.kill(os.getpid(), signal.SIGSTOP)
"""


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    return make_scene(tmp_path)


def freezing(scene: Scene, marker: Path) -> list[str]:
    return [sys.executable, "-c", FREEZE, str(lock_path(scene.world.db.parent, PIN)), str(marker)]


def gone(pid: int) -> bool:
    """Whether the process is no more, or is only a zombie waiting to be reaped."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        stat = subprocess.run(  # noqa: S603, S607 - `ps` with a number
            ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
        ).stdout.strip()
        if not stat or stat.startswith("Z"):
            return True
        time.sleep(0.05)
    return False


def supervised(scene: Scene, command: list[str], *flags: str) -> tuple[int, str]:
    err = io.StringIO()
    argv = ["contacts", "sync", "--config", str(scene.config), *flags]
    status = cli.supervised_sync(argv, os.environ, err, command=command, limit=LIMIT, now=NOW)
    return status, err.getvalue()


def test_a_worker_that_cannot_return_to_python_is_killed_at_the_limit_with_its_children(
    tmp_path: Path, scene: Scene
) -> None:
    marker = tmp_path / "child.pid"
    started = time.monotonic()

    outcome = supervise(freezing(scene, marker), limit=LIMIT)

    assert outcome.timed_out and outcome.status == 1
    assert time.monotonic() - started < LIMIT + 8
    assert gone(int(marker.read_text()))  # the child of the worker went with its group


def test_a_run_that_stalls_is_recorded_as_blocked_and_the_next_run_takes_the_lock(
    tmp_path: Path, scene: Scene
) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    marker = tmp_path / "child.pid"

    status, err = supervised(scene, freezing(scene, marker), "--scheduled")

    assert marker.exists()  # the worker had the lock when it froze
    assert status == 1 and err == f"glovebox: {TIMED_OUT}\n"
    record = scene.world.access.sync_record()
    assert record is not None and record.last_scheduled_run == NOW
    assert scene.status().out.startswith("contacts sync: blocked")
    assert scene.world.labels() == {BOB: ("Bob Old", "contacts")}  # nothing was applied
    with container_lock(scene.world.db.parent, PIN):  # the system let the lock go with the process
        pass
    result = scene.sync(FakeBook(BOB_CARD), now=at(15), scheduled=True)
    assert result.status == 0 and "state: ok" in result.out
    assert scene.world.labels() == {BOB: ("Robert Sample", "contacts")}
    assert scene.status(now=at(15)).out.startswith("contacts sync: ok")


def test_a_worker_that_a_signal_ends_is_recorded_as_blocked_too(scene: Scene) -> None:
    command = [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"]

    status, err = supervised(scene, command, "--scheduled")

    assert status == 1 and err == f"glovebox: {DIED}\n"
    assert scene.status().out.startswith("contacts sync: blocked")


def test_the_signal_handlers_of_the_caller_are_back_after_a_run(scene: Scene) -> None:
    numbers = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    before = [signal.getsignal(number) for number in numbers]

    supervised(scene, [sys.executable, "-c", "pass"])
    supervised(scene, [sys.executable, "-c", "import time; time.sleep(60)"])

    assert [signal.getsignal(number) for number in numbers] == before


def test_a_worker_that_ends_in_time_is_not_touched_and_its_status_is_the_runs(
    scene: Scene,
) -> None:
    status, err = supervised(scene, [sys.executable, "-c", "raise SystemExit(3)"], "--scheduled")

    assert status == 3 and err == ""
    assert scene.world.access.sync_record() is None  # the worker records; the supervisor does not


def test_the_supervisor_leaves_the_record_to_another_command_that_holds_the_lock(
    scene: Scene,
) -> None:
    sleeper = [sys.executable, "-c", "import time; time.sleep(600)"]

    with container_lock(scene.world.db.parent, PIN):
        status, err = supervised(scene, sleeper, "--scheduled")

    assert status == 1 and err.startswith(f"glovebox: {TIMED_OUT}\n")
    assert f"nothing was recorded: {Refusal.GROUPS_BUSY.value}" in err
    assert scene.world.access.sync_record() is None


def test_a_termination_of_the_supervisor_ends_the_worker_too(tmp_path: Path) -> None:
    """launchd's `bootout` ends the job: no worker may be left running behind it."""
    marker = tmp_path / "worker.pid"
    worker = f"import os, time; open({str(marker)!r}, 'w').write(str(os.getpid())); time.sleep(600)"
    supervisor = (
        "import sys; from glovebox.contacts.supervisor import supervise;"
        f" supervise([sys.executable, '-c', {worker!r}], limit=600)"
    )
    process = subprocess.Popen([sys.executable, "-c", supervisor])  # noqa: S603 - this interpreter
    deadline = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists()
    pid = int(marker.read_text())

    process.terminate()

    assert process.wait(timeout=10) == 128 + signal.SIGTERM
    assert gone(pid)


TERMINATIONS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


@pytest.mark.parametrize("number", TERMINATIONS)
def test_a_termination_between_the_worker_and_its_registration_still_stops_the_worker_group(
    monkeypatch: pytest.MonkeyPatch, number: signal.Signals
) -> None:
    """The window the signal handler used to miss: the worker exists, the supervisor does not yet
    know it. The signal is delivered there, from a wrapper of `Popen`, as launchd's would be.

    The child is real, and could not be a fake: what the supervisor must end is a process group
    that the operating system holds (`start_new_session`, `killpg`), and only a live process shows
    that the group is gone before the supervisor exits. It runs a bounded `sleep` (30 seconds, and
    the test kills it in any case): no Contacts, no launchd, no sync."""
    real = subprocess.Popen
    created: list[subprocess.Popen[bytes]] = []
    stopped_before_exit = False

    def popen_then_signal(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        worker = real(*args, **kwargs)
        created.append(worker)
        os.kill(os.getpid(), number)
        return worker

    before = [signal.getsignal(each) for each in TERMINATIONS]
    try:
        # Only for the call under test: `gone` below starts `ps` through the same `Popen`.
        with monkeypatch.context() as patch, pytest.raises(SystemExit) as raised:
            patch.setattr("glovebox.contacts.supervisor.subprocess.Popen", popen_then_signal)
            supervise([sys.executable, "-c", "import time; time.sleep(30)"], limit=60)
        stopped_before_exit = created[0].poll() is not None
    finally:
        for worker in created:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(worker.pid, signal.SIGKILL)
            worker.wait()

    assert raised.value.code == 128 + number
    assert stopped_before_exit  # the group was ended, and reaped, before the exit
    assert gone(created[0].pid)
    assert [signal.getsignal(each) for each in TERMINATIONS] == before


def test_the_real_worker_runs_in_a_process_of_its_own_and_its_words_reach_the_stream(
    scene: Scene, capfd: pytest.CaptureFixture[str]
) -> None:
    """The default command, `python -m glovebox contacts sync ... --worker`: on a node with no
    Contacts framework the worker ends at once with one fixed line and the status 1."""
    argv = ["contacts", "sync", "--config", str(scene.config), "--scheduled"]

    status = cli.supervised_sync(argv, os.environ, io.StringIO(), limit=60, now=NOW)

    assert status == 1
    assert f"glovebox: {Refusal.NO_READER.value}" in capfd.readouterr().err


def test_only_a_contacts_sync_that_is_not_the_worker_is_supervised() -> None:
    assert is_supervised(["contacts", "sync", "--config", "c.json", "--scheduled"])
    assert not is_supervised(["contacts", "sync", "--config", "c.json", WORKER_FLAG])
    assert not is_supervised(["contacts", "sync", "--help"])
    assert not is_supervised(["contacts", "status"])
    assert not is_supervised(["label", "import"])
    assert not is_supervised([])


def test_the_worker_command_is_the_same_sync_with_the_worker_flag() -> None:
    argv = ["contacts", "sync", "--config", "c.json", "--scheduled"]
    command = worker_command(argv)

    # Unbuffered, so that what a killed worker had printed is in the log.
    assert command[:4] == [sys.executable, "-u", "-m", "glovebox"]
    parsed = cli.build_parser().parse_args(command[4:])
    assert (parsed.command, parsed.action, parsed.scheduled, parsed.worker) == (
        "contacts",
        "sync",
        True,
        True,
    )
    assert cli.build_parser().parse_args(argv).worker is False
    assert is_supervised(command[4:]) is False


def test_the_entry_point_supervises_a_sync_and_runs_everything_else_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def doing(name: str) -> Callable[..., int]:
        def call(*args: object, **kwargs: object) -> int:
            calls.append(name)
            return 0

        return call

    monkeypatch.setattr(entry, "supervised_sync", doing("supervised"))
    monkeypatch.setattr(entry, "run", doing("run"))

    for argv in (["contacts", "sync", "--config", "c"], ["contacts", "status"]):
        monkeypatch.setattr(sys, "argv", ["glovebox", *argv])
        with pytest.raises(SystemExit):
            entry.main()

    assert calls == ["supervised", "run"]
