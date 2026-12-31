"""Arrival: an account is refreshed, and what is new classified, when a message arrives, not
when an agent happens to read (GLB-5.03).

A read refreshes the accounts it selects and wakes the background classifier (ADR 0002,
`refresh.py`). Nothing else did, so a week without a read left every message that arrived in it
unclassified, and the first questions of the next read (what is urgent, what waits for a reply)
were answered from the few items that had been. This module is the other trigger: one watch for
each account says that something may have arrived, and the watcher then makes the same refresh a
read makes, which stores what the source gave and wakes the same worker. The source is read
with no lock held, so that a slow one holds up no read; the lock is taken to store.
Nothing here reads a message, keeps one or classifies one.

A watch is only a signal, and a signal that is wrong costs one refresh, so each is the cheapest
thing that says something about its kind of source:

- A messenger's own store (Messages' `chat.db`, wacli's `wacli.db`) is watched by looking at the
  size and time of its files and their write-ahead logs, never opening them (`Files`).
- The Signal bridge tells the gate when `signal-cli` has delivered a notification: a long request
  to its `/arrivals` that is answered when something arrived (`BridgeNotice`).
- IMAP waits in `IDLE` on the examined inbox where the server offers it (`imapmail.idle_inbox`),
  and every other source, a bridge or stand-in that cannot say, an Office 365 inbox, a server
  without `IDLE`, is asked again at a modest interval (`Polling`).

A burst is one refresh: a watch answers once the store has been quiet for a moment, the watcher
waits a moment more, and what arrives during a refresh is noticed by the watch afterwards,
because every watch compares with what it saw before the refresh began. A refresh a read has
made since the signal makes this one unnecessary (`MailboxRefresh.refresh_arrived`).
"""

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Protocol

from glovebox import imapmail
from glovebox.access import Account
from glovebox.credentials import CredentialsError, Secret, read_credentials
from glovebox.sources import (
    CALENDAR_KINDS,
    FETCH_TIMEOUT_SECONDS,
    IMAP_MAIL_KINDS,
    MAX_NOTICE_WAIT_SECONDS,
    NOTICE_PATH,
    NoRedirects,
    arrival_files,
    bridge_problem,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Timing:
    """How often each watch looks, in seconds. Production uses the defaults but `poll`, which
    is the operator's (`GLOVEBOX_ARRIVAL_POLL_SECONDS`); tests shorten all of them."""

    poll: float = 120.0  # between refreshes of a source that cannot say when something came
    settle: float = 1.0  # quiet that makes a burst one arrival, and the least between refreshes
    stat: float = 1.0  # between looks at the files of a local store
    safety: float = 600.0  # a local store is refreshed this often even if it looked unchanged
    notice_wait: float = MAX_NOTICE_WAIT_SECONDS  # how long one request to the bridge may wait
    idle: float = 1500.0  # one IDLE session, which the server may end after 30 minutes
    reconcile: float = 5.0  # between looks at which accounts there are


class Watch(Protocol):
    def begin(self) -> None:
        """Take the point to compare with, before the refresh that catches up, so that what
        arrives while it runs is noticed by `wait`. Never raises."""
        ...

    def wait(self, stop: threading.Event) -> bool:
        """Block until something may have arrived (True) or `stop` is set (False). A watch
        that cannot tell says True once in `poll` seconds, and never raises."""
        ...


class Polling:
    """No signal: ask again after a while."""

    def __init__(self, interval: float) -> None:
        self._interval = interval

    def begin(self) -> None:
        """Nothing to compare with."""

    def wait(self, stop: threading.Event) -> bool:
        return not stop.wait(self._interval)


class Files:
    """A local store: the size and modification time of its files, looked at every `stat`
    seconds (a file that is not there is a state of its own). A change is an arrival once the
    files have stayed as they were for `settle` seconds, or after ten times that however busy,
    so that a burst is one arrival and chatter is never waited on for ever."""

    def __init__(self, paths: Sequence[Path], timing: Timing) -> None:
        self.paths = list(paths)
        self._timing = timing
        self._seen = self._signature()

    def begin(self) -> None:
        self._seen = self._signature()

    def _signature(self) -> tuple[tuple[int, int] | None, ...]:
        found: list[tuple[int, int] | None] = []
        for path in self.paths:
            try:
                status = path.stat()
            except OSError:
                found.append(None)
            else:
                found.append((status.st_mtime_ns, status.st_size))
        return tuple(found)

    def wait(self, stop: threading.Event) -> bool:
        timing = self._timing
        safety_at = time.monotonic() + timing.safety
        while not stop.wait(timing.stat):
            changed = self._signature()
            if changed != self._seen:
                quiet_by = time.monotonic() + 10 * timing.settle
                while time.monotonic() < quiet_by:
                    if stop.wait(timing.settle):
                        return False
                    again = self._signature()
                    if again == changed:
                        break
                    changed = again
                self._seen = changed
                return True
            if time.monotonic() >= safety_at:
                return True
        return False


class BridgeNotice:
    """The Signal bridge's notice: `GET /arrivals?after=N&wait=S`, answered with the bridge's
    count of notifications from `signal-cli` once it differs from `N` (or after `S` seconds).

    The first answer is where the watch starts. A count that differs in either direction is an
    arrival, so a bridge that restarted and counts from the start again is one. A bridge that has
    no such path, or cannot be reached, is polled (a refresh says what is wrong with it: `stale`
    or `blocked`). The bridge token goes where it goes for a read, over the same restrictions.
    """

    def __init__(self, location: str, bearer: Secret | None, timing: Timing) -> None:
        self._location = location.rstrip("/")
        self._bearer = bearer
        self._timing = timing
        self._after: int | None = None

    def begin(self) -> None:
        try:
            self._after = self._ask()
        except _NoNotice:
            pass  # the first `wait` starts it, or polls

    def wait(self, stop: threading.Event) -> bool:
        while not stop.is_set():
            try:
                count = self._ask()
            except _NoNotice:
                return not stop.wait(self._timing.poll)
            if self._after is None or count != self._after:
                # With no count yet (`begin` could not take it), the first one may hold a
                # message that came after the refresh that caught up: it is an arrival too.
                self._after = count
                return True
        return False

    def _ask(self) -> int:
        """The bridge's count, after it differs from the last one seen (if there is one)."""
        wait = 0.0 if self._after is None else self._timing.notice_wait
        query = f"wait={wait:g}" if self._after is None else f"after={self._after}&wait={wait:g}"
        request = urllib.request.Request(f"{self._location}{NOTICE_PATH}?{query}", method="GET")
        if self._bearer is not None:
            request.add_header("Authorization", f"Bearer {self._bearer.reveal()}")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects)
        try:
            with opener.open(request, timeout=wait + FETCH_TIMEOUT_SECONDS) as response:
                count = json.loads(response.read(1024))["arrivals"]
        except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
            raise _NoNotice from None
        if not isinstance(count, int) or isinstance(count, bool):
            raise _NoNotice
        return count


class _NoNotice(Exception):
    """The bridge gave no count: it has no notice, or is down, or said something else."""


class ImapIdle:
    """IMAP `IDLE` on the examined inbox, one session after another, each with a new
    connection. `UIDNEXT`, which every new message raises, is compared when a session begins
    and ends, so a message that arrives between two sessions is an arrival too. A server
    without `IDLE`, or that cannot be reached, is polled."""

    def __init__(
        self,
        location: imapmail.Location,
        login: imapmail.Login,
        timing: Timing,
    ) -> None:
        self._location = location
        self._login = login
        self._timing = timing
        self._seen: int | None = None
        self._supported = True  # until a server has said it has no IDLE, which it keeps saying

    def begin(self) -> None:
        """A session that waits for nothing learns where the inbox is."""
        try:
            self._session(timedelta(0), threading.Event())
        except imapmail.MailboxError:
            pass  # the first `wait` starts it, or polls

    def wait(self, stop: threading.Event) -> bool:
        while not stop.is_set():
            if not self._supported:
                return not stop.wait(self._timing.poll)
            try:
                if self._seen is None and self._take_baseline(stop):
                    return True
                if self._supported and self._session(timedelta(seconds=self._timing.idle), stop):
                    return True
            except imapmail.MailboxError:
                return not stop.wait(self._timing.poll)
        return False

    def _take_baseline(self, stop: threading.Event) -> bool:
        """Take the baseline `begin` could not, with a session that waits for nothing. True if
        there is one now: it may include a message that came after the refresh that caught up,
        so it is an arrival, said at once and not after a whole session of waiting."""
        self._session(timedelta(0), stop)
        return self._seen is not None

    def _session(self, limit: timedelta, stop: threading.Event) -> bool:
        idled = imapmail.idle_inbox(self._location, self._login, self._seen, limit, stop)
        self._supported = idled.supported
        if idled.supported:
            self._seen = idled.next_uid
        return idled.arrived


def watch_for(account: Account, timing: Timing) -> Watch:
    """The watch that tells the most about this account's source, and a poll where it cannot be
    made (a credentials file that cannot be used is a `blocked` account, which a refresh says)."""
    try:
        return _watch_of(account, timing)
    except (CredentialsError, imapmail.MailboxError):
        return Polling(timing.poll)


def _watch_of(account: Account, timing: Timing) -> Watch:
    kind, source = account.kind, account.source
    files = arrival_files(kind, source)
    if files is not None:
        return Files(files, timing)
    if kind == "signal":
        bearer = None if account.credentials is None else read_credentials(account.credentials)
        if bridge_problem(source, bearer is not None) is not None:
            return Polling(timing.poll)
        return BridgeNotice(source, bearer, timing)
    if kind in IMAP_MAIL_KINDS and account.credentials is not None:
        login = imapmail.login_of(read_credentials(account.credentials))
        if login is not None:
            return ImapIdle(imapmail.location_of(source), login, timing)
    return Polling(timing.poll)


_Source = tuple[str, str, Path | None, tuple[int, int, int, int] | None]


@dataclass
class _Following:
    account: Account
    # What the account's watch depends on, as it was before the watch was made (`_source_of`).
    # It is kept so that a change is a difference from this, never from another look just now.
    source: _Source
    stop: threading.Event
    thread: threading.Thread


class ArrivalWatcher:
    """One watch and one thread for each mail and messenger account, kept to the accounts there
    are: an account that is added, changed (another source or credentials file) or removed while
    the service runs is followed, dropped or followed anew, and every account is refreshed once
    when it is first followed, for what came while nothing was watching.

    `refresh(account, signalled_at)` is the gate's refresh of the account (`signalled_at` is
    `time.monotonic()` at the signal), True if the source could not be read, which is tried
    again after `poll` seconds, as is one that raises: only the exception's type is logged, since
    its message may hold a message's text. It runs on the account's thread.
    """

    def __init__(
        self,
        accounts: Callable[[], Sequence[Account]],
        refresh: Callable[[Account, float], bool],
        timing: Timing,
        make_watch: Callable[[Account, Timing], Watch] = watch_for,
    ) -> None:
        self._accounts = accounts
        self._refresh = refresh
        self._timing = timing
        self._make_watch = make_watch
        self._following: dict[str, _Following] = {}
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="arrival", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Stop following. Threads never keep the process alive; one blocked in a request to a
        bridge is left to end with it."""
        self._stopped.set()
        end = time.monotonic() + 2.0
        # The watcher's own thread first: it is what starts the others, and once it is done none
        # is added to the ones stopped here.
        self._thread.join(max(0.0, end - time.monotonic()))
        following = list(self._following.values())
        for each in following:
            each.stop.set()
        for each in following:
            each.thread.join(max(0.0, end - time.monotonic()))

    def running(self) -> bool:
        """Whether any thread of the watcher is still alive."""
        return self._thread.is_alive() or any(
            each.thread.is_alive() for each in list(self._following.values())
        )

    def _run(self) -> None:
        while not self._stopped.is_set():
            try:
                self.reconcile()
            except Exception as error:
                # The database could not be read: the thread must not die with it.
                logger.error("arrival watch failed: %s", type(error).__name__)
            if self._stopped.wait(self._timing.reconcile):
                return

    def reconcile(self) -> None:
        """Follow exactly the mail and messenger accounts there are now."""
        wanted = {
            account.handle: account
            for account in self._accounts()
            if account.kind not in CALENDAR_KINDS
        }
        for handle, following in list(self._following.items()):
            account = wanted.get(handle)
            if account is None or _source_of(account) != following.source:
                following.stop.set()
                del self._following[handle]
        for handle, account in wanted.items():
            if handle not in self._following and not self._stopped.is_set():
                # Taken before the watch reads the credentials: a file rewritten in between is
                # followed anew once more, and one rewritten after is a difference from this.
                source = _source_of(account)
                stop = threading.Event()
                thread = threading.Thread(
                    target=self._follow, args=(account, stop), name="arrival-account", daemon=True
                )
                self._following[handle] = _Following(account, source, stop, thread)
                thread.start()

    def _follow(self, account: Account, stop: threading.Event) -> None:
        watch = self._make_watch(account, self._timing)
        try:
            watch.begin()
        except Exception as error:
            logger.error("arrival watch failed: %s", type(error).__name__)
        arrived = True  # the first refresh is for what came while nothing watched
        while not stop.is_set():
            failed = False
            if arrived:
                signalled_at = time.monotonic()
                if stop.wait(self._timing.settle):
                    return
                try:
                    failed = self._refresh(account, signalled_at)
                except Exception as error:
                    logger.error("arrival refresh failed: %s", type(error).__name__)
                    failed = True
            try:
                # What could not be read is asked for again, whatever the watch has to say.
                arrived = not stop.wait(self._timing.poll) if failed else watch.wait(stop)
            except Exception as error:
                logger.error("arrival watch failed: %s", type(error).__name__)
                arrived = not stop.wait(self._timing.poll)


# The kinds whose watch holds the account's credentials (a login or a bridge token).
CREDENTIAL_WATCH_KINDS = frozenset({"signal", *IMAP_MAIL_KINDS})


def _source_of(account: Account) -> _Source:
    """What an account's watch depends on: when it changes, the account is followed anew. A
    watch that holds a login or a token also depends on its file, by its identity, size and
    times, so that a password the operator changed, in place or by a new file put in its
    place, is not tried on every poll with the old one."""
    stamp = None
    if account.kind in CREDENTIAL_WATCH_KINDS and account.credentials is not None:
        try:
            status = account.credentials.stat()
        except OSError:
            pass
        else:
            stamp = (status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)
    return account.kind, account.source, account.credentials, stamp
