"""Classification on arrival, not on read (GLB-5.03): the watches and the watcher.

In process, with the clock of the watches shortened to milliseconds: what each watch says and
when, and what the watcher does with it (a refresh of the account that was signalled, once for a
burst, none for an account that is gone). The gate end to end, with a stand-in for each source and
no read by an agent, is `tests/test_arrival_gate.py`.
"""

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from glovebox.access import Account
from glovebox.arrival import (
    ArrivalWatcher,
    BridgeNotice,
    Files,
    Polling,
    Timing,
    Watch,
    watch_for,
)
from glovebox.credentials import Secret

FAST = Timing(poll=0.05, settle=0.05, stat=0.01, safety=30.0, notice_wait=0.3, reconcile=0.02)


def until(condition: Callable[[], bool], what: str, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.005)


def account(kind: str, source: str, handle: str = "h1", credentials: Path | None = None) -> Account:
    return Account(name=handle, handle=handle, kind=kind, source=source, credentials=credentials)


class Waiting:
    """`watch.wait(stop)` on a thread, so that a test can ask what it has said so far."""

    def __init__(self, watch: Watch) -> None:
        self.stop = threading.Event()
        self.said: list[bool] = []
        self._watch = watch
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self.stop.is_set():
            self.said.append(self._watch.wait(self.stop))

    def close(self) -> None:
        self.stop.set()
        self._thread.join(timeout=5)
        assert not self._thread.is_alive()


# --- polling ------------------------------------------------------------------------------------


def test_polling_says_so_at_its_interval_and_returns_false_once_stopped() -> None:
    stop = threading.Event()
    watch = Polling(0.02)
    assert watch.wait(stop) is True
    stop.set()
    assert watch.wait(stop) is False


# --- files: a store that changes when a message arrives -----------------------------------------


def test_a_change_of_a_watched_file_is_an_arrival_and_an_unchanged_one_is_not(
    tmp_path: Path,
) -> None:
    store = tmp_path / "chat.db"
    store.write_bytes(b"one")
    waiting = Waiting(Files([store, tmp_path / "chat.db-wal"], FAST))
    try:
        time.sleep(0.2)
        assert waiting.said == []  # nothing changed: quiet, not a poll
        (tmp_path / "chat.db-wal").write_bytes(b"a write that only reached the log")
        until(lambda: waiting.said == [True], "the log's change")
        store.write_bytes(b"two!")
        until(lambda: waiting.said == [True, True], "the store's change")
    finally:
        waiting.close()


def test_a_file_that_appears_or_disappears_is_a_change(tmp_path: Path) -> None:
    waiting = Waiting(Files([tmp_path / "SESSION_REVOKED"], FAST))
    try:
        (tmp_path / "SESSION_REVOKED").write_bytes(b"")
        until(lambda: waiting.said == [True], "the marker to appear")
        (tmp_path / "SESSION_REVOKED").unlink()
        until(lambda: waiting.said == [True, True], "the marker to go")
    finally:
        waiting.close()


def test_a_burst_of_writes_is_one_arrival_after_it_goes_quiet(tmp_path: Path) -> None:
    store = tmp_path / "wacli.db"
    store.write_bytes(b"")
    timing = replace(FAST, settle=0.15)
    waiting = Waiting(Files([store], timing))
    try:
        for count in range(1, 30):  # 350 messages in a quiet week would be this, only longer
            store.write_bytes(b"x" * count)
            time.sleep(0.01)
        until(lambda: bool(waiting.said), "the arrival")
        time.sleep(0.4)
        assert waiting.said == [True]
    finally:
        waiting.close()


def test_a_store_that_never_goes_quiet_is_still_an_arrival_after_a_bound(tmp_path: Path) -> None:
    store = tmp_path / "chat.db"
    store.write_bytes(b"")
    timing = replace(FAST, settle=0.05)
    waiting = Waiting(Files([store], timing))
    chatter = threading.Event()

    def write() -> None:
        count = 0
        while not chatter.is_set():
            count += 1
            store.write_bytes(b"x" * count)
            time.sleep(0.01)

    thread = threading.Thread(target=write, daemon=True)
    thread.start()
    try:
        until(lambda: bool(waiting.said), "an arrival in the middle of the chatter")
    finally:
        chatter.set()
        thread.join()
        waiting.close()


def test_an_old_store_is_polled_once_in_a_long_while_as_a_safety_net(tmp_path: Path) -> None:
    store = tmp_path / "chat.db"
    store.write_bytes(b"")
    waiting = Waiting(Files([store], replace(FAST, safety=0.1)))
    try:
        until(lambda: len(waiting.said) >= 2, "two safety polls")
        assert set(waiting.said) == {True}
    finally:
        waiting.close()


def test_a_stopped_file_watch_returns_false(tmp_path: Path) -> None:
    stop = threading.Event()
    stop.set()
    assert Files([tmp_path / "chat.db"], FAST).wait(stop) is False


# --- the Signal bridge's notice -----------------------------------------------------------------


class Notices:
    """A bridge that answers `GET /arrivals?after=N&wait=S` as the real one does, with a counter
    a test moves."""

    def __init__(self, token: str | None = None, supported: bool = True) -> None:
        self.counter = 0
        self.asked: list[tuple[str | None, str | None]] = []
        self.paths: list[str] = []
        self.authorizations: list[str | None] = []
        self.refuse = False
        self.changed = threading.Condition()
        notices = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                notices.paths.append(self.path)
                notices.authorizations.append(self.headers.get("Authorization"))
                if not supported:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if notices.refuse:
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                query = parse_qs(urlsplit(self.path).query)
                after = query.get("after", [None])[0]
                wait = float(query.get("wait", ["0"])[0])
                notices.asked.append((after, query.get("wait", [None])[0]))
                with notices.changed:
                    if after is not None:
                        notices.changed.wait_for(lambda: str(notices.counter) != after, wait)
                    body = json.dumps({"arrivals": notices.counter}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def arrive(self) -> None:
        with self.changed:
            self.counter += 1
            self.changed.notify_all()

    def close(self) -> None:
        with self.changed:
            self.counter += 1000  # release a long poll
            self.changed.notify_all()
        self.server.shutdown()
        self.server.server_close()


@contextmanager
def notices(**options: object) -> Iterator[Notices]:
    bridge = Notices(**options)  # type: ignore[arg-type]
    try:
        yield bridge
    finally:
        bridge.close()


def test_the_bridge_notice_is_an_arrival_when_the_counter_moves_and_not_before() -> None:
    with notices() as bridge:
        watch = BridgeNotice(bridge.url, Secret("t"), FAST)
        watch.begin()  # where the watch starts, before the refresh that catches up
        waiting = Waiting(watch)
        try:
            until(lambda: len(bridge.asked) >= 2, "the first long poll")
            assert waiting.said == []  # nothing came since the start
            bridge.arrive()
            until(lambda: waiting.said == [True], "the arrival")
            bridge.arrive()
            bridge.arrive()
            until(lambda: len(waiting.said) >= 2, "the next arrival")
        finally:
            waiting.close()
    # The first question has no `after` and no wait; the next ones carry the counter they saw.
    assert bridge.asked[0] == (None, "0")
    assert bridge.asked[1][0] == "0"
    assert {path.split("?")[0] for path in bridge.paths} == {"/arrivals"}


def test_a_count_taken_only_after_begin_failed_is_an_arrival_and_not_a_baseline() -> None:
    with notices() as bridge:
        bridge.refuse = True  # down when the watch begins
        watch = BridgeNotice(bridge.url, None, FAST)
        watch.begin()
        bridge.refuse = False  # and back after the refresh that caught up
        waiting = Waiting(watch)
        try:
            # The first count it gets may hold a message the catch-up did not read.
            until(lambda: waiting.said == [True], "the count to be taken as an arrival")
            time.sleep(0.2)
            assert waiting.said == [True]  # and only that once
        finally:
            waiting.close()


def test_a_message_that_comes_between_begin_and_the_first_wait_is_an_arrival() -> None:
    with notices() as bridge:
        watch = BridgeNotice(bridge.url, None, FAST)
        watch.begin()  # before the refresh that catches up
        bridge.arrive()  # while it runs
        waiting = Waiting(watch)
        try:
            until(lambda: waiting.said == [True], "the arrival to be noticed")
        finally:
            waiting.close()


def test_the_bridge_notice_sends_the_token_to_the_bridge_and_to_nobody_else() -> None:
    with notices() as bridge:
        waiting = Waiting(BridgeNotice(bridge.url, Secret("bridge-token"), FAST))
        try:
            until(lambda: len(bridge.authorizations) >= 1, "a request")
        finally:
            waiting.close()
    assert set(bridge.authorizations) == {"Bearer bridge-token"}


def test_a_bridge_without_notices_is_polled() -> None:
    with notices(supported=False) as bridge:
        waiting = Waiting(BridgeNotice(bridge.url, None, FAST))
        try:
            until(lambda: len(waiting.said) >= 3, "three polls")
        finally:
            polls = list(waiting.said)
            waiting.close()
    assert set(polls) == {True}


def test_an_unreachable_bridge_is_polled_so_that_the_read_can_say_what_is_wrong() -> None:
    with notices() as bridge:
        url = bridge.url
    waiting = Waiting(BridgeNotice(url, None, FAST))
    try:
        until(lambda: len(waiting.said) >= 2, "two polls")
    finally:
        polls = list(waiting.said)
        waiting.close()
    assert set(polls) == {True}


def test_a_bridge_that_restarted_is_an_arrival_even_though_its_counter_went_down() -> None:
    with notices() as bridge:
        bridge.counter = 57
        waiting = Waiting(BridgeNotice(bridge.url, None, FAST))
        try:
            until(lambda: len(bridge.asked) >= 2, "the baseline")
            bridge.counter = 0  # a new process counts from the start
            with bridge.changed:
                bridge.changed.notify_all()
            until(lambda: waiting.said == [True], "the restart to be noticed")
        finally:
            waiting.close()


def test_a_token_that_may_not_travel_is_never_sent_and_the_bridge_is_polled() -> None:
    watch = watch_for(account("signal", "http://203.0.113.9:1"), FAST)
    assert isinstance(watch, Polling)


# --- which watch an account gets ----------------------------------------------------------------


def test_each_source_gets_the_cheapest_watch_that_tells_it_something(tmp_path: Path) -> None:
    messages = tmp_path / "chat.db"
    store = tmp_path / "wacli"
    store.mkdir()
    assert isinstance(watch_for(account("imessage", str(messages)), FAST), Files)
    assert isinstance(watch_for(account("whatsapp", str(store)), FAST), Files)
    assert isinstance(watch_for(account("imessage", "http://127.0.0.1:9"), FAST), Polling)
    assert isinstance(watch_for(account("whatsapp", "http://127.0.0.1:9"), FAST), Polling)
    assert isinstance(watch_for(account("signal", "http://127.0.0.1:9"), FAST), BridgeNotice)
    assert isinstance(watch_for(account("o365_mail", "https://graph.example/v1.0"), FAST), Polling)
    assert isinstance(watch_for(account("fixture_messenger", "http://127.0.0.1:9"), FAST), Polling)
    assert isinstance(watch_for(account("fixture_mail", str(messages)), FAST), Polling)


def test_the_files_watched_are_the_store_its_log_and_the_revocation_marker(tmp_path: Path) -> None:
    messages = tmp_path / "chat.db"
    watch = watch_for(account("imessage", str(messages)), FAST)
    assert isinstance(watch, Files)
    assert watch.paths == [messages, tmp_path / "chat.db-wal"]
    store = tmp_path / "wacli"
    watch = watch_for(account("whatsapp", str(store)), FAST)
    assert isinstance(watch, Files)
    assert {path.name for path in watch.paths} == {
        "wacli.db",
        "wacli.db-wal",
        "messages.db",
        "messages.db-wal",
        "SESSION_REVOKED",
    }


# --- the watcher --------------------------------------------------------------------------------


class Refreshes:
    """What the watcher asks the gate to refresh, and when."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []
        self.lock = threading.Lock()
        self.fail = False  # raises
        self.unreadable = False  # answers that the source could not be read
        self.duration = 0.0

    def __call__(self, found: Account, signalled_at: float) -> bool:
        with self.lock:
            self.calls.append((found.handle, signalled_at))
        time.sleep(self.duration)
        if self.fail:
            raise RuntimeError("the source said: private text")
        return self.unreadable

    def handles(self) -> list[str]:
        with self.lock:
            return [handle for handle, _ in self.calls]


@contextmanager
def watching(
    accounts: list[Account], refreshes: Refreshes, timing: Timing = FAST
) -> Iterator[ArrivalWatcher]:
    current = list(accounts)
    watcher = ArrivalWatcher(lambda: list(current), refreshes, timing)
    watcher.accounts = current  # type: ignore[attr-defined]
    watcher.start()
    try:
        yield watcher
    finally:
        watcher.stop()


def test_every_account_is_refreshed_once_at_the_start_to_catch_up(tmp_path: Path) -> None:
    refreshes = Refreshes()
    first, second = tmp_path / "one.db", tmp_path / "two.db"
    first.write_bytes(b"")
    second.write_bytes(b"")
    accounts = [account("imessage", str(first), "a"), account("imessage", str(second), "b")]
    with watching(accounts, refreshes):
        until(lambda: sorted(refreshes.handles()) == ["a", "b"], "both accounts")
        time.sleep(0.2)
        # A store that has not changed is not asked about again.
        assert sorted(refreshes.handles()) == ["a", "b"]


def test_a_source_that_cannot_say_is_refreshed_at_the_poll_interval() -> None:
    refreshes = Refreshes()
    with watching([account("o365_mail", "https://graph.example/v1.0")], refreshes):
        until(lambda: len(refreshes.calls) >= 3, "the catch-up and two polls")


def test_an_arrival_refreshes_that_account_and_no_other(tmp_path: Path) -> None:
    refreshes = Refreshes()
    first, second = tmp_path / "one.db", tmp_path / "two.db"
    first.write_bytes(b"")
    second.write_bytes(b"")
    with watching(
        [account("imessage", str(first), "a"), account("imessage", str(second), "b")], refreshes
    ):
        until(lambda: sorted(refreshes.handles()) == ["a", "b"], "the catch-up")
        began = time.monotonic()
        first.write_bytes(b"new")
        until(lambda: refreshes.handles().count("a") == 2, "a's arrival")
        assert refreshes.handles().count("b") == 1
        # The refresh is told when the arrival was noticed, to tell it from one a read has done.
        assert refreshes.calls[-1][1] >= began


def test_a_burst_during_a_refresh_is_one_more_refresh_not_one_each(tmp_path: Path) -> None:
    refreshes = Refreshes()
    refreshes.duration = 0.3
    store = tmp_path / "chat.db"
    store.write_bytes(b"")
    with watching([account("imessage", str(store))], refreshes):
        until(lambda: len(refreshes.calls) == 1, "the catch-up to begin")
        for count in range(1, 40):  # arriving while the catch-up refresh is still running
            store.write_bytes(b"x" * count)
            time.sleep(0.005)
        until(lambda: len(refreshes.calls) >= 2, "the refresh after the burst")
        time.sleep(1.0)
        assert len(refreshes.calls) == 2


def test_a_refresh_that_fails_does_not_stop_the_watch_and_says_nothing_about_the_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    refreshes = Refreshes()
    refreshes.fail = True
    store = tmp_path / "chat.db"
    store.write_bytes(b"")
    with watching([account("imessage", str(store))], refreshes):
        # The store never changes: what failed is asked for again after the poll interval.
        until(lambda: len(refreshes.calls) >= 3, "the catch-up and two more tries")
    assert "private text" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_a_source_that_could_not_be_read_is_asked_again_and_then_left_to_its_watch(
    tmp_path: Path,
) -> None:
    refreshes = Refreshes()
    refreshes.unreadable = True
    store = tmp_path / "chat.db"
    store.write_bytes(b"")
    with watching([account("imessage", str(store))], refreshes):
        until(lambda: len(refreshes.calls) >= 3, "the catch-up and two more tries")
        refreshes.unreadable = False
        time.sleep(0.2)  # the next try works, and no more follow it
        settled = len(refreshes.calls)
        time.sleep(0.4)
        assert len(refreshes.calls) == settled  # a quiet store is not asked again


class Marked:
    """A watch that says when it was told to begin, against the refreshes."""

    def __init__(self, events: list[str]) -> None:
        self._events = events

    def begin(self) -> None:
        self._events.append("begin")

    def wait(self, stop: threading.Event) -> bool:
        stop.wait(10)
        return False


def test_the_watch_takes_its_baseline_before_the_first_refresh_and_not_after(
    tmp_path: Path,
) -> None:
    events: list[str] = []

    def refresh(found: Account, signalled_at: float) -> bool:
        events.append("refresh")
        return False

    watcher = ArrivalWatcher(
        lambda: [account("signal", "http://127.0.0.1:9")], refresh, FAST, lambda *_: Marked(events)
    )
    watcher.start()
    try:
        until(lambda: events == ["begin", "refresh"], "the begin and the refresh")
    finally:
        watcher.stop()


@contextmanager
def made_watches(accounts: list[Account], refreshes: Refreshes) -> Iterator[list[str]]:
    """Follow the accounts with a watch that does nothing, and say which watches were made."""
    made: list[str] = []

    def make(found: Account, timing: Timing) -> Watch:
        made.append(found.handle)
        return Marked([])

    current = list(accounts)
    watcher = ArrivalWatcher(lambda: list(current), refreshes, FAST, make)
    watcher.start()
    try:
        yield made
    finally:
        watcher.stop()


@pytest.mark.parametrize("change", ["in place", "new file in its place", "same size"])
def test_a_credentials_file_that_was_rewritten_replaces_the_watch_made_before_it(
    tmp_path: Path, change: str
) -> None:
    refreshes = Refreshes()
    login = tmp_path / "login"
    login.write_text("user\nold password\n")
    login.chmod(0o600)
    mail = account("imap", "imap://127.0.0.1:9", credentials=login)
    with made_watches([mail], refreshes) as made:
        until(lambda: made == ["h1"], "the first watch")
        time.sleep(0.15)  # several looks at the file, none of which changes anything
        assert made == ["h1"]
        if change == "in place":
            login.write_text("user\nthe new password, longer\n")
        elif change == "same size":
            login.write_text("user\nnew password!!!\n")
        else:
            replacement = tmp_path / "login.new"
            replacement.write_text("user\nthe new password\n")
            replacement.chmod(0o600)
            replacement.replace(login)
        # Compared with how the file was when the first watch began, not with another look now.
        until(lambda: made == ["h1", "h1"], "the watch to be replaced")
        time.sleep(0.15)
        assert made == ["h1", "h1"]  # and the new one is left alone


def test_a_credentials_file_that_is_not_the_watchs_does_not_replace_it(tmp_path: Path) -> None:
    refreshes = Refreshes()
    login = tmp_path / "login"
    login.write_text("a token")
    login.chmod(0o600)
    # An Office 365 login is rewritten by MSAL as tokens are refreshed; its watch holds none.
    mail = account("o365_mail", "https://graph.example/v1.0", credentials=login)
    with made_watches([mail], refreshes) as made:
        until(lambda: made == ["h1"], "the first watch")
        login.write_text("a refreshed token")
        time.sleep(0.2)
        assert made == ["h1"]


def test_an_account_added_changed_or_removed_while_running_is_followed(tmp_path: Path) -> None:
    refreshes = Refreshes()
    first, second = tmp_path / "one.db", tmp_path / "two.db"
    first.write_bytes(b"")
    second.write_bytes(b"")
    with watching([account("imessage", str(first), "a")], refreshes) as watcher:
        until(lambda: refreshes.handles() == ["a"], "the first catch-up")
        accounts = watcher.accounts  # type: ignore[attr-defined]
        accounts.append(account("imessage", str(second), "b"))
        until(lambda: refreshes.handles().count("b") == 1, "the new account's catch-up")
        # A new source for the same account is caught up on too, and then watched.
        accounts[0] = account("imessage", str(second), "a")
        until(lambda: refreshes.handles().count("a") == 2, "the new source's catch-up")
        first.write_bytes(b"changed: no longer a's")
        time.sleep(0.2)
        assert refreshes.handles().count("a") == 2
        # An account that is removed is not refreshed again.
        del accounts[0]
        time.sleep(0.25)  # the watcher looks at the accounts again within its reconcile period
        before = len(refreshes.calls)
        second.write_bytes(b"changed")
        until(lambda: refreshes.handles().count("b") == 2, "b's arrival")
        time.sleep(0.2)
        assert refreshes.handles().count("a") == 2 and len(refreshes.calls) == before + 1


def test_a_calendar_account_is_not_watched() -> None:
    refreshes = Refreshes()
    with watching([account("fixture_calendar", "x"), account("caldav", "y", "c2")], refreshes):
        time.sleep(0.3)
    assert refreshes.calls == []


def test_a_stopped_watcher_leaves_no_thread_refreshing(tmp_path: Path) -> None:
    refreshes = Refreshes()
    store = tmp_path / "chat.db"
    store.write_bytes(b"")
    with watching([account("imessage", str(store))], refreshes) as watcher:
        until(lambda: len(refreshes.calls) == 1, "the catch-up")
    count = len(refreshes.calls)
    store.write_bytes(b"after the stop")
    time.sleep(0.3)
    assert len(refreshes.calls) == count
    assert not watcher.running()


def test_a_watch_that_cannot_be_made_is_polled_and_the_watcher_goes_on(tmp_path: Path) -> None:
    # A credentials file that cannot be read: the refresh will say `blocked`; the watch polls.
    missing = tmp_path / "no-such-file"
    watch = watch_for(account("signal", "http://127.0.0.1:9", credentials=missing), FAST)
    assert isinstance(watch, Polling)
