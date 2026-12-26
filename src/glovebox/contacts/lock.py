"""The lock of a pinned container: one command at a time changes it or the labels that follow it
(GLB-3.08, GLB-4.02, `docs/prd/contacts-sync.md`, "The sync run").

The Contacts sync holds it for its whole run, and `contacts duplicates`, the card writers and the
gate write of `label import --contacts` hold it while they write. It is the operating system's
(`flock`, non-blocking), released when the block ends by whatever way, and the empty file (mode
`0600`, named by a hash of the pin) stays and holds nothing. A command that finds it held writes
nothing and says so (`Refusal.GROUPS_BUSY`); it never waits, and a block never takes it twice. The
file is beside the gate's database, because a job of launchd and a Terminal window need not share
a temporary directory.
"""

import fcntl
import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from glovebox.contacts.book import BookRefused, Refusal


def lock_path(directory: Path, pin: str) -> Path:
    """The lock file of the container `pin`, named by a hash of the pin."""
    name = hashlib.sha256(pin.encode()).hexdigest()[:16]
    return directory / f"glovebox-contacts-{name}.lock"


@contextmanager
def container_lock(directory: Path, pin: str) -> Iterator[None]:
    """Hold the lock of the container `pin` for the block, or `BookRefused` where it cannot be
    made (`GROUPS_LOCK`) or another command holds it (`GROUPS_BUSY`)."""
    try:
        descriptor = os.open(
            lock_path(directory, pin), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
    except OSError:
        raise BookRefused(Refusal.GROUPS_LOCK) from None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BookRefused(Refusal.GROUPS_BUSY) from None
        yield
    finally:
        os.close(descriptor)
