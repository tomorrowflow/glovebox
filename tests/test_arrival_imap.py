"""Mail arrives: IMAP `IDLE` where the server has it, a poll where it does not (GLB-5.03).

Against the IMAP stand-in, which can say `IDLE` and tell a client of each message delivered and
each flag changed. The gate end to end, with the stand-in that has no `IDLE`, is
`tests/test_arrival_gate.py`.
"""

import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from glovebox import imapmail
from glovebox.access import Account
from glovebox.arrival import ImapIdle, Polling, Timing, watch_for
from glovebox.credentials import Secret
from tests.imap_standin import (
    PASSWORD,
    READ_COMMANDS,
    USER,
    ImapStandIn,
    Mail,
    imap_serving,
    mail,
)
from tests.test_arrival import FAST, Waiting, until


def login() -> imapmail.Login:
    return imapmail.Login(USER, Secret(PASSWORD))


def a_mail(uid: int) -> Mail:
    return mail(uid, f"s{uid}@example.test", "2026-01-05T09:00:00Z", subject=f"Subject {uid}")


def idle_once(standin: ImapStandIn, seen: int | None = None, limit: float = 5.0) -> imapmail.Idled:
    return imapmail.idle_inbox(
        imapmail.location_of(standin.url), login(), seen, timedelta(seconds=limit)
    )


def test_a_message_delivered_during_idle_ends_it_and_moves_uidnext() -> None:
    with imap_serving([a_mail(1), a_mail(2)]) as standin:
        standin.idle = True
        timer = threading.Timer(0.2, standin.deliver, args=(a_mail(3),))
        timer.start()
        began = time.monotonic()
        found = idle_once(standin, seen=3)
        timer.join()

    assert found == imapmail.Idled(supported=True, arrived=True, next_uid=4)
    assert time.monotonic() - began < 4  # told, not waited out
    # Only what a read-only reader may send: the inbox is examined, never selected.
    assert set(standin.commands) <= READ_COMMANDS
    assert standin.commands.count("IDLE") == 1 and "EXAMINE" in standin.commands
    assert "SELECT" not in standin.commands


def test_a_flag_that_changes_is_not_an_arrival() -> None:
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        timer = threading.Timer(0.1, standin.flag_event)
        timer.start()
        found = idle_once(standin, seen=2, limit=0.5)
        timer.join()

    assert found == imapmail.Idled(supported=True, arrived=False, next_uid=2)


def test_a_message_that_came_since_the_last_session_is_an_arrival_without_waiting() -> None:
    with imap_serving([a_mail(1), a_mail(2), a_mail(3)]) as standin:
        standin.idle = True
        began = time.monotonic()
        found = idle_once(standin, seen=2)  # the last session ended when UIDNEXT was 2

    assert found == imapmail.Idled(supported=True, arrived=True, next_uid=4)
    assert time.monotonic() - began < 2
    assert "IDLE" not in standin.commands


def test_the_first_session_has_nothing_to_compare_with_and_waits() -> None:
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        found = idle_once(standin, seen=None, limit=0.3)

    assert found == imapmail.Idled(supported=True, arrived=False, next_uid=2)
    assert standin.commands.count("IDLE") == 1


def test_a_server_without_idle_is_said_so_and_asked_nothing_more() -> None:
    with imap_serving([a_mail(1)]) as standin:
        found = idle_once(standin)

    assert found == imapmail.Idled(supported=False)
    assert set(standin.commands) <= {"CAPABILITY", "LOGIN", "LOGOUT"}


def test_a_refused_login_is_blocked_and_a_server_that_is_down_is_an_outage() -> None:
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        location = imapmail.location_of(standin.url)
        wrong = imapmail.Login(USER, Secret("not the password"))
        with pytest.raises(imapmail.MailboxBlocked):
            imapmail.idle_inbox(location, wrong, None, timedelta(seconds=1))
    with pytest.raises(imapmail.MailboxError):
        imapmail.idle_inbox(location, login(), None, timedelta(seconds=1))


def test_a_server_that_never_greets_ends_with_the_session_budget_and_not_a_hang(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(imapmail, "IDLE_MARGIN", timedelta(seconds=0.3))
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        standin.fault = "greeting_stall"
        began = time.monotonic()
        with pytest.raises(imapmail.MailboxError):
            idle_once(standin, limit=0.1)
        standin.released.set()

    assert time.monotonic() - began < 5


# --- the watch ----------------------------------------------------------------------------------


def test_the_watch_says_so_when_a_message_is_delivered_and_not_for_a_flag() -> None:
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        timing = Timing(poll=0.05, idle=0.4, settle=0.01)
        watch = ImapIdle(imapmail.location_of(standin.url), login(), timing)
        watch.begin()
        waiting = Waiting(watch)
        try:
            time.sleep(0.2)
            standin.flag_event()
            time.sleep(0.6)
            assert waiting.said == []  # sessions came and went, and none had news
            standin.deliver(a_mail(2))
            until(lambda: waiting.said == [True], "the arrival")
        finally:
            waiting.close()


def test_the_watch_polls_where_the_server_has_no_idle_and_logs_in_once_to_find_out() -> None:
    with imap_serving([a_mail(1)]) as standin:
        watch = ImapIdle(imapmail.location_of(standin.url), login(), Timing(poll=0.05, idle=0.4))
        watch.begin()
        waiting = Waiting(watch)
        try:
            until(lambda: len(waiting.said) >= 3, "three polls")
            polls = list(waiting.said)
        finally:
            waiting.close()

    assert set(polls) == {True}
    assert "IDLE" not in standin.commands
    assert standin.commands.count("LOGIN") == 1  # not at every poll


def test_a_message_that_comes_between_begin_and_the_first_wait_is_an_arrival() -> None:
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        timing = Timing(poll=0.05, idle=0.4)
        watch = ImapIdle(imapmail.location_of(standin.url), login(), timing)
        watch.begin()  # before the refresh that catches up
        standin.deliver(a_mail(2))  # while it runs
        waiting = Waiting(watch)
        try:
            until(lambda: waiting.said == [True], "the arrival to be noticed")
        finally:
            waiting.close()


def test_a_baseline_taken_only_after_begin_was_refused_is_an_arrival_and_not_a_baseline() -> None:
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        standin.idle_refusals = 1  # the session of `begin` is refused
        watch = ImapIdle(
            imapmail.location_of(standin.url), login(), Timing(poll=0.05, idle=0.4, settle=0.01)
        )
        watch.begin()
        waiting = Waiting(watch)
        try:
            # The next session learns where the inbox is, which may be past what the refresh that
            # caught up has read: so it says so, once.
            until(lambda: waiting.said == [True], "the recovered baseline to be an arrival")
            time.sleep(0.6)
            assert waiting.said == [True]
        finally:
            waiting.close()


def test_a_session_ends_within_a_second_of_the_stop_and_does_not_outlive_it() -> None:
    with imap_serving([a_mail(1)]) as standin:
        standin.idle = True
        watch = ImapIdle(imapmail.location_of(standin.url), login(), Timing(poll=0.05, idle=600))
        watch.begin()
        standin.commands.clear()
        waiting = Waiting(watch)
        until(lambda: standin.commands.count("IDLE") == 1, "the session to be idling")
        began = time.monotonic()
        waiting.close()  # asserts that the thread ended

    assert time.monotonic() - began < 4
    assert waiting.said == [False]
    assert standin.commands[-1] == "LOGOUT"


def test_the_watch_polls_where_the_server_cannot_be_reached() -> None:
    with imap_serving([a_mail(1)]) as standin:
        location = imapmail.location_of(standin.url)
    waiting = Waiting(ImapIdle(location, login(), Timing(poll=0.05, idle=0.4)))
    try:
        until(lambda: len(waiting.said) >= 2, "two polls")
        polls = list(waiting.said)
    finally:
        waiting.close()

    assert set(polls) == {True}


def test_a_mail_account_with_a_login_gets_the_idle_watch_and_any_other_a_poll(
    tmp_path: Path,
) -> None:
    credentials = tmp_path / "login"
    credentials.write_text(f"{USER}\n{PASSWORD}\n")
    credentials.chmod(0o600)
    with imap_serving([a_mail(1)]) as standin:
        url = standin.url

    def account(kind: str, source: str, path: Path | None) -> Account:
        return Account("mail", "h", kind, source, path)

    assert isinstance(watch_for(account("imap", url, credentials), FAST), ImapIdle)
    assert isinstance(watch_for(account("mailbox_org_mail", url, credentials), FAST), ImapIdle)
    # No login, an unusable one, or a source that is not allowed: the read will say `blocked`.
    assert isinstance(watch_for(account("imap", url, None), FAST), Polling)
    credentials.chmod(0o644)
    assert isinstance(watch_for(account("imap", url, credentials), FAST), Polling)
    credentials.chmod(0o600)
    elsewhere = account("imap", "imap://mail.example.org", credentials)
    assert isinstance(watch_for(elsewhere, FAST), Polling)
