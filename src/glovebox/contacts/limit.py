"""The time limit of a Contacts sync run (GLB-4.05, `docs/prd/contacts-sync.md`, "Runtime and
permission": "a run that outlasts 5 minutes ends itself with the state `blocked`").

launchd starts no second run of a job that is still running, so a run that hangs on the
application or the framework would stop the schedule for good. `run_limit` ends such a run from the
inside: an interval timer (`SIGALRM`) raises `RunTimedOut` in the main thread wherever Python code
is running or a call is waiting for a signal, a child process (the Contacts application's script)
included, which `subprocess.run` then kills. The caller records the state and says so.

What it cannot end is a call that never returns into Python (a hung framework call in C): the
signal is handled when that call returns. The run is then still running, launchd starts no other,
and the state reads `stopped` once its last scheduled run is 45 minutes old, which is how the
operator is told ("Notices, and what the operator can see"). The command line is always the main
thread; elsewhere (a test that runs the command on a thread) no limit is set.
"""

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType

RUN_LIMIT_SECONDS = 300  # 5 minutes


class RunTimedOut(BaseException):
    """The run outlasted its limit. Not an `Exception`, so that the broad handlers of the
    framework adapter (which turn a failure of one card into an unreadable card) cannot swallow
    it: the timer fires once, and a lost timeout would leave the run hanging."""


@contextmanager
def run_limit(seconds: float) -> Iterator[None]:
    """End the block with `RunTimedOut` once `seconds` have passed, and restore the earlier
    handler and timer however the block ends."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def expire(signum: int, frame: FrameType | None) -> None:
        raise RunTimedOut

    earlier = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, earlier)
