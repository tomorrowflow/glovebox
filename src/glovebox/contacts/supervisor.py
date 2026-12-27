"""The deadline of a Contacts sync run, enforced from outside the work that can stall (GLB-4.05,
`docs/prd/contacts-sync.md`, "Runtime and permission": "a run that outlasts 5 minutes ends itself
with the state `blocked`").

launchd starts no second run of a job that is still running, so one run that hangs would stop the
schedule for good. A hang can be inside a call that never returns into Python (a native call of the
Contacts framework), where no timer, signal handler or thread of the same process is run, and it can
be before the work begins (the reader and the database are set up first). So the work runs in a
**worker**, a process of its own (`glovebox contacts sync ... --worker`), and the process the
operator or launchd started only **supervises** it: it waits up to the limit, from its own start,
and then kills the worker's whole process group (the worker, and an `osascript` it started). The
operating system releases the lock of the container, a file lock the worker held, as the process
dies, and the supervisor records the state `blocked` and says so in one fixed line; the next run
starts from what both stores hold. The supervisor imports no framework and opens no card.

What a killed worker leaves is what a crash would: a transaction of the gate's database is rolled
back by SQLite, one that had committed stays, and a save to Contacts that was made without its
record settled is joined by the next run through the written record (spec, "The written record").
"""

import contextlib
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import FrameType
from typing import Any

RUN_LIMIT_SECONDS = 300  # 5 minutes
TIMED_OUT = (
    f"the Contacts sync ran longer than {RUN_LIMIT_SECONDS // 60} minutes and was stopped: "
    "the state is blocked, and the next run starts again from what both stores hold"
)
DIED = (
    "the Contacts sync ended without finishing (the program was killed or crashed): "
    "the state is blocked, and the next run starts again from what both stores hold"
)
WORKER_FLAG = "--worker"


@dataclass(frozen=True)
class Supervised:
    """How a worker ended: its exit status, or the reason it is not one. `timed_out` is a worker
    that was still running at the limit and was killed; `died` a worker a signal ended."""

    status: int
    timed_out: bool = False
    died: bool = False


def worker_command(argv: Sequence[str]) -> list[str]:
    """The command that runs the sync `argv` (its arguments after the program name) as the worker,
    with this interpreter: the same program, so what it has been allowed to do is the same."""
    # `-u`: the worker's output goes to a file, and what a killed worker had not yet flushed (the
    # line that says when the run began) would be lost with it.
    return [sys.executable, "-u", "-m", "glovebox", *argv, WORKER_FLAG]


def is_supervised(argv: Sequence[str]) -> bool:
    """Whether `argv` is a `contacts sync` that this process supervises rather than does: it is
    one, and it is not the worker (`--worker`) and not a request for help."""
    return (
        list(argv[:2]) == ["contacts", "sync"]
        and WORKER_FLAG not in argv
        and not {"-h", "--help"} & set(argv)
    )


def supervise(
    command: Sequence[str], *, limit: float, env: Mapping[str, str] | None = None
) -> Supervised:
    """Run `command` as a worker in a process group of its own and wait for it for `limit`
    seconds from now: its status, or, past the limit, the whole group killed. A termination or an
    interrupt that reaches the supervisor (launchd's `bootout`) kills the group too, so that no
    worker outlives the job."""
    started: list[subprocess.Popen[bytes]] = []
    earlier = _forward_termination(started)  # before the worker exists: no gap to orphan it in
    try:
        worker = subprocess.Popen(  # noqa: S603 - this interpreter and the program's own arguments
            list(command), env=None if env is None else dict(env), start_new_session=True
        )
        started.append(worker)
        try:
            status = worker.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            _kill(worker)
            return Supervised(1, timed_out=True)
        return Supervised(1 if status < 0 else status, died=status < 0)
    finally:
        for each in started:  # whatever ended this early, no worker outlives the job
            _kill(each)
        for number, handler in earlier.items():
            signal.signal(number, handler)


def _kill(worker: subprocess.Popen[bytes]) -> None:
    """End the worker's process group and reap the worker, if it is still running: a worker that
    is gone is not signalled again, since its number may be another process's by now."""
    if worker.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(worker.pid, signal.SIGKILL)
    worker.wait()


def _forward_termination(started: list[subprocess.Popen[bytes]]) -> dict[int, Any]:
    """On SIGTERM, SIGINT or SIGHUP kill the worker's group and exit with the signal's
    conventional status. A second signal while that is done is ignored, so that it cannot wait for
    the worker twice. Only the main thread can take a signal; elsewhere nothing is installed."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    numbers = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

    def stop(number: int, frame: FrameType | None) -> None:
        for each in numbers:
            signal.signal(each, signal.SIG_IGN)
        for worker in started:
            _kill(worker)
        raise SystemExit(128 + number)

    earlier = {number: signal.signal(number, stop) for number in numbers}
    return {number: signal.SIG_DFL if old is None else old for number, old in earlier.items()}
