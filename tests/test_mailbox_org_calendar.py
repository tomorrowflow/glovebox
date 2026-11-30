"""Acceptance tests of the read-only CalDAV calendar sources (ADR 0003, 0004, 0006).

Everything goes through MCP tool calls from a real client against a running gate whose
`mailbox_org_calendar` account reads a CalDAV stand-in (`tests/caldav_standin.py`) over a real
socket. The stand-in records every request it receives and notices a client that writes, so
"reading changes nothing" is a fact about requests and about the calendar, not a promise.
What mailbox.org itself does is checked by the operator (docs/mailbox-org-calendar.md).
The generic `caldav` kind is the same reader under another name (docs/caldav.md): every test
here runs once for each of the two kinds.
"""

import http.client
import json
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from glovebox.access import Access
from glovebox.credentials import Secret
from glovebox.davcalendar import READ_METHODS, CalDavCalendarSource, _connect, _Shutdown
from glovebox.sources import SourceError
from tests.caldav_standin import (
    HOME,
    PASSWORD,
    PRINCIPAL,
    TASKS,
    USER,
    WORK,
    CalDavStandIn,
    caldav_serving,
    calendar_object,
    event,
    hostile_resources,
)
from tests.client import (
    ACCOUNTS_TOOL,
    AVAILABILITY_TOOL,
    CALENDAR_TOOLS,
    EVENTS_TOOL,
    OVERLAPS_TOOL,
    agent_client,
)
from tests.conftest import GateStarter, RunningGate, operator
from tests.hostile import CORPUS, OK_CALLS, assert_no_corpus, observe_gate
from tests.imap_standin import self_signed_certificate
from tests.test_calendar import events_of, spans_of, windows_of
from tests.test_failures import account_of
from tests.test_gate import storage_files
from tests.test_queries import call

ACCOUNT = "cal"
KIND = "mailbox_org_calendar"  # the kind under test; `use_each_kind` sets it for every test
KINDS = ["mailbox_org_calendar", "caldav"]
LOGIN = f"{USER}\n{PASSWORD}\n"
FIRST_SYNC = "2026-01-10T12:00Z"
DEADLINE_VAR = "GLOVEBOX_MAILBOX_READ_DEADLINE_SECONDS"
DEADLINE_TOLERANCE = 1.5  # seconds a read may take beyond its deadline: a wake-up, a teardown
LOOK_AHEAD = ("20260110T120000Z", "20260410T120000Z")
# What the stand-in says about itself, with the faults that look like an outage, and the ones
# that look like access that is not granted.
OUTAGES = [
    "unavailable",
    "reset",
    "garbage",
    "wrong_shape",
    "empty",
    "redirect",
    "not_multistatus",
    "oversized",
    "foreign_principal",
]
BLOCKS = ["unauthorized", "forbidden"]


@pytest.fixture(autouse=True, params=KINDS)
def use_each_kind(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "KIND", request.param)


def week() -> str:
    """One calendar object with a plain, a time-zone, a recurring, an all-day, a free, a
    cancelled, a declined and a tentative event, and an overlap, in the week of 12 January."""
    return calendar_object(
        event("standup@x", "20260112T090000Z", "20260112T093000Z"),
        event("review@x", "20260112T091500Z", "20260112T100000Z"),
        event("berlin@x", "20260112T120000", "20260112T130000", zone="Europe/Berlin"),
        event(
            "weekly@x",
            "20260113T100000Z",
            "20260113T110000Z",
            "RRULE:FREQ=WEEKLY;COUNT=3",
            "EXDATE:20260120T100000Z",
        ),
        # The third occurrence, moved to the afternoon and left tentative.
        event(
            "weekly@x",
            "20260127T140000Z",
            "20260127T150000Z",
            "RECURRENCE-ID:20260127T100000Z",
            "STATUS:TENTATIVE",
        ),
        event("offsite@x", "20260115", "20260117", all_day=True),
        event("gym@x", "20260114T170000Z", "20260114T180000Z", "TRANSP:TRANSPARENT"),
        event("cancelled@x", "20260114T190000Z", "20260114T200000Z", "STATUS:CANCELLED"),
        event(
            "declined@x",
            "20260114T210000Z",
            "20260114T220000Z",
            f"ATTENDEE;PARTSTAT=DECLINED:mailto:{USER.upper()}",
        ),
        event(
            "unanswered@x",
            "20260114T080000Z",
            "20260114T090000Z",
            "ORGANIZER:mailto:boss@example.test",
            f"ATTENDEE:mailto:{USER}",
        ),
    )


def add_account(
    tmp_path: Path, url: str, login: str = LOGIN, mode: int = 0o600
) -> subprocess.CompletedProcess[str]:
    """The operator adds a mailbox.org calendar account the way the documentation says."""
    credentials = tmp_path / "mailbox-login"
    credentials.write_text(login)
    credentials.chmod(mode)
    return operator(
        tmp_path / "glovebox.db",
        *("account", "add", ACCOUNT, "--kind", KIND, "--source", url),
        *("--credentials", str(credentials)),
    )


def serving_gate(
    start_gate: GateStarter, tmp_path: Path, standin: CalDavStandIn, **extra: Any
) -> AbstractContextManager[RunningGate]:
    """A gate whose mailbox.org calendar account reads the stand-in."""
    added = add_account(tmp_path, standin.url)
    assert added.returncode == 0, added.stderr
    return start_gate(accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: KIND}, **extra)


def assert_clean(gate: RunningGate, *results: dict[str, Any]) -> None:
    """No corpus string and no password in the results or in anything the gate logged."""
    channels = {f"result {index}": json.dumps(result) for index, result in enumerate(results)}
    channels["log"] = gate.log.read_text()
    assert_no_corpus(channels)
    assert all(PASSWORD not in channel for channel in channels.values())


# --- what an event is ------------------------------------------------------------------------


@pytest.mark.anyio
async def test_events_of_the_look_ahead_are_served_with_times_and_a_busy_status(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with caldav_serving([week()]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                result = await call(client, EVENTS_TOOL)

    (sync,) = result["accounts"]
    assert (sync["source_kind"], sync["status"], sync["skipped_items"]) == (KIND, "current", "0")
    assert [(e["start"], e["end"], e["busy_status"], e["all_day"]) for e in result["events"]] == [
        ("2026-01-12T09:00Z", "2026-01-12T09:30Z", "busy", False),
        ("2026-01-12T09:15Z", "2026-01-12T10:00Z", "busy", False),
        ("2026-01-12T11:00Z", "2026-01-12T12:00Z", "busy", False),  # 12:00 in Berlin
        ("2026-01-13T10:00Z", "2026-01-13T11:00Z", "busy", False),
        ("2026-01-14T08:00Z", "2026-01-14T09:00Z", "tentative", False),  # not yet answered
        ("2026-01-14T17:00Z", "2026-01-14T18:00Z", "free", False),  # transparent
        ("2026-01-14T19:00Z", "2026-01-14T20:00Z", "free", False),  # cancelled
        ("2026-01-14T21:00Z", "2026-01-14T22:00Z", "free", False),  # declined
        ("2026-01-15T00:00Z", "2026-01-17T00:00Z", "busy", True),
        ("2026-01-27T14:00Z", "2026-01-27T15:00Z", "tentative", False),  # the moved one
    ]
    assert all(set(e) >= {"event_handle", "account_handle"} for e in result["events"])


@pytest.mark.anyio
async def test_busy_and_free_windows_and_overlaps_are_worked_out_from_the_events(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    window = {"range_from": "2026-01-12T00:00Z", "range_to": "2026-01-14T00:00Z"}
    with caldav_serving([week()]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                windows = await windows_of(client, **window)
                overlaps = await spans_of(client, OVERLAPS_TOOL, **window)

    assert windows == [
        ("2026-01-12T00:00Z", "2026-01-12T09:00Z", "free"),
        ("2026-01-12T09:00Z", "2026-01-12T10:00Z", "busy"),
        ("2026-01-12T10:00Z", "2026-01-12T11:00Z", "free"),
        ("2026-01-12T11:00Z", "2026-01-12T12:00Z", "busy"),
        ("2026-01-12T12:00Z", "2026-01-13T10:00Z", "free"),
        ("2026-01-13T10:00Z", "2026-01-13T11:00Z", "busy"),
        ("2026-01-13T11:00Z", "2026-01-14T00:00Z", "free"),
    ]
    assert overlaps == [
        "2026-01-12T09:00Z/2026-01-12T09:30Z",
        "2026-01-12T09:15Z/2026-01-12T10:00Z",
    ]


@pytest.mark.anyio
async def test_a_series_keeps_its_wall_clock_time_across_a_change_to_summer_time(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    series = calendar_object(
        event(
            "series@x",
            "20260302T090000",
            "20260302T100000",
            "RRULE:FREQ=WEEKLY;COUNT=5",
            zone="Europe/Berlin",
        )
    )
    with caldav_serving([series]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                spans = await spans_of(client, EVENTS_TOOL)

    # Berlin changes to summer time on 29 March: nine o'clock is 08:00Z before, 07:00Z after.
    assert spans == [
        "2026-03-02T08:00Z/2026-03-02T09:00Z",
        "2026-03-09T08:00Z/2026-03-09T09:00Z",
        "2026-03-16T08:00Z/2026-03-16T09:00Z",
        "2026-03-23T08:00Z/2026-03-23T09:00Z",
        "2026-03-30T07:00Z/2026-03-30T08:00Z",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("zone_of_calendar", "zone_of_object", "start"),
    [
        (None, None, "2026-01-15T00:00Z"),  # nothing says: UTC
        ("Europe/Berlin", None, "2026-01-14T23:00Z"),  # the calendar's own time zone
        ("Europe/Berlin", "America/New_York", "2026-01-15T05:00Z"),  # the object's wins
    ],
)
async def test_an_all_day_event_spans_midnight_to_midnight_in_the_calendars_time_zone(
    start_gate: GateStarter,
    tmp_path: Path,
    zone_of_calendar: str | None,
    zone_of_object: str | None,
    start: str,
) -> None:
    day = calendar_object(event("day@x", "20260115", "20260116", all_day=True), zone=zone_of_object)
    with caldav_serving([day], zone=zone_of_calendar) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                (served,) = await events_of(client)

    moved = datetime.fromisoformat(start.replace("Z", ":00+00:00"))
    assert served["start"] == start
    assert served["end"] == (moved + timedelta(days=1)).strftime("%Y-%m-%dT%H:%MZ")
    assert served["all_day"] is True


@pytest.mark.anyio
async def test_events_that_end_before_the_look_ahead_or_start_after_it_are_not_served(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    objects = [
        calendar_object(event("past@x", "20260105T090000Z", "20260105T100000Z")),
        calendar_object(event("far@x", "20260601T090000Z", "20260601T100000Z")),
        calendar_object(event("running@x", "20260110T110000Z", "20260110T130000Z")),
    ]
    with caldav_serving(objects) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                spans = await spans_of(client, EVENTS_TOOL)

    assert spans == ["2026-01-10T11:00Z/2026-01-10T13:00Z"]


@pytest.mark.anyio
async def test_a_new_changed_or_removed_event_shows_up_at_the_next_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    first = calendar_object(event("a@x", "20260112T090000Z", "20260112T100000Z"))
    with caldav_serving([first]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                before = await events_of(client)
                standin.calendars[WORK] = [
                    calendar_object(event("a@x", "20260112T110000Z", "20260112T120000Z")),
                    calendar_object(event("b@x", "20260113T090000Z", "20260113T100000Z")),
                ]
                changed = await events_of(client)
                standin.calendars[WORK] = []
                emptied = await events_of(client)

    assert [e["start"] for e in changed] == ["2026-01-12T11:00Z", "2026-01-13T09:00Z"]
    assert changed[0]["event_handle"] == before[0]["event_handle"]  # the same event, moved
    assert emptied == []


@pytest.mark.anyio
async def test_only_calendars_of_events_are_read_not_task_lists(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    mine = calendar_object(event("mine@x", "20260112T090000Z", "20260112T100000Z"))
    chores = calendar_object(event("chore@x", "20260112T110000Z", "20260112T120000Z"))
    with caldav_serving({WORK: [mine], TASKS: [chores]}) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                spans = await spans_of(client, EVENTS_TOOL)

    assert spans == ["2026-01-12T09:00Z/2026-01-12T10:00Z"]
    assert standin.paths_of("REPORT") == [WORK]


@pytest.mark.anyio
@pytest.mark.parametrize("path", [HOME, WORK])
async def test_a_source_that_names_the_calendar_home_or_one_calendar_is_read_too(
    start_gate: GateStarter, tmp_path: Path, path: str
) -> None:
    mine = calendar_object(event("mine@x", "20260112T090000Z", "20260112T100000Z"))
    with caldav_serving({WORK: [mine]}) as standin:
        added = add_account(tmp_path, standin.url + path)
        assert added.returncode == 0, added.stderr
        source = standin.url + path
        with start_gate(accounts={ACCOUNT: source}, kinds={ACCOUNT: KIND}) as gate:
            async with agent_client(gate) as client:
                spans = await spans_of(client, EVENTS_TOOL)

    assert spans == ["2026-01-12T09:00Z/2026-01-12T10:00Z"]


@pytest.mark.parametrize(
    ("series", "expected"),
    [
        ("DTSTART:20200101T090000Z\r\nRRULE:FREQ=DAILY", "expanded"),  # from long ago, cheap
        ("DTSTART:18000101T090000Z\r\nRRULE:FREQ=DAILY", "unknown"),  # too many steps to reach
        ("DTSTART:20260111T090000Z\r\nRRULE:FREQ=SECONDLY", "unknown"),  # finer than a day
        ("DTSTART:20260111T090000Z\r\nRRULE:FREQ=DAILY;BYHOUR=1,2,3,4,5", "unknown"),
        ("DTSTART:20260111T090000Z\r\nRRULE:FREQ=DAILY;INTERVAL=0", "unknown"),
        # A series that has ended, or has few occurrences, is cheap however long ago it began.
        ("DTSTART:18000101T090000Z\r\nRRULE:FREQ=DAILY;UNTIL=18010101T090000Z", "ended"),
        ("DTSTART:18000101T090000Z\r\nRRULE:FREQ=DAILY;COUNT=3", "ended"),
        # One step lists seven days, so it makes seven times the occurrences.
        ("DTSTART:18000101T090000Z\r\nRRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR,SA,SU", "unknown"),
    ],
)
@pytest.mark.anyio
async def test_a_series_is_expanded_or_marks_its_time_unknown_and_never_free(
    start_gate: GateStarter, tmp_path: Path, series: str, expected: str
) -> None:
    lines = f"BEGIN:VEVENT\r\nUID:series@x\r\nDTSTAMP:20260101T000000Z\r\n{series}\r\n"
    lines += "DURATION:PT1H\r\nEND:VEVENT"
    start = time.monotonic()
    with caldav_serving([calendar_object(lines)]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                windows = await windows_of(client)

    assert time.monotonic() - start < 30
    states = {state for _, _, state in windows}
    assert (
        states
        == {
            "unknown": {"unknown"},
            "ended": {"free"},  # nothing of it is in the look-ahead
            "expanded": {"free", "busy"},
        }[expected]
    )


@pytest.mark.anyio
async def test_an_all_day_event_that_ends_on_its_start_day_is_that_one_day(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    day = calendar_object(event("day@x", "20260115", "20260115", all_day=True))
    with caldav_serving([day]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                spans = await spans_of(client, EVENTS_TOOL)

    assert spans == ["2026-01-15T00:00Z/2026-01-16T00:00Z"]


# --- nothing is ever changed -----------------------------------------------------------------


@pytest.mark.anyio
async def test_the_source_sends_nothing_that_creates_changes_answers_or_deletes_an_event(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with caldav_serving([week()]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                for tool in (*CALENDAR_TOOLS, ACCOUNTS_TOOL):
                    await call(client, tool, **OK_CALLS.get(tool, {}))
                for fault in ("unavailable", "garbage", "unauthorized"):
                    standin.fault = fault
                    await call(client, EVENTS_TOOL)

    assert standin.requests
    assert standin.methods == {"PROPFIND", "REPORT"} == set(READ_METHODS)
    assert not standin.mutated
    assert {request.path for request in standin.requests} <= {"/", PRINCIPAL, HOME, WORK}
    for request in standin.requests:
        assert request.authorization is not None and request.authorization.startswith("Basic ")
    for report in (r for r in standin.requests if r.method == "REPORT"):
        # A query of the look-ahead: no body that could change anything is in it.
        body = report.body.decode()
        assert "calendar-query" in body
        assert f'start="{LOOK_AHEAD[0]}" end="{LOOK_AHEAD[1]}"' in body
        assert "<c:calendar-data/>" in body


def test_the_stand_in_does_notice_a_client_that_writes() -> None:
    """The witness for the test above: a write is recorded and applied, not ignored."""
    with caldav_serving([week()]) as standin:
        for method in ("PUT", "DELETE", "PROPPATCH"):
            request = urllib.request.Request(standin.url + WORK + "x.ics", data=b"", method=method)
            urllib.request.urlopen(request, timeout=10).close()

    assert standin.mutated
    assert {"PUT", "DELETE", "PROPPATCH"} <= standin.methods


@pytest.mark.anyio
async def test_the_account_reports_that_read_only_is_enforced_by_the_gateway(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with caldav_serving([week()]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                accounts = await call(client, ACCOUNTS_TOOL)
                events = await call(client, EVENTS_TOOL)

    for result in (accounts, events):
        (entry,) = result["accounts"]
        assert (entry["source_kind"], entry["read_only_enforcement"]) == (KIND, "gateway")


def test_a_request_after_the_deadline_is_not_sent_and_an_answer_after_it_is_not_taken() -> None:
    """Below the seam on purpose: the clock is one the test sets, not the gate's."""
    now = datetime(2026, 1, 10, 12, tzinfo=UTC)
    with caldav_serving([week()]) as standin:
        late = CalDavCalendarSource(KIND, standin.url, Secret(LOGIN), timedelta(seconds=-1))
        with pytest.raises(SourceError):
            late.fetch_events(now)
        assert standin.requests == []

        standin.fault = "slow_headers"
        slow = CalDavCalendarSource(KIND, standin.url, Secret(LOGIN), timedelta(seconds=0.3))
        started = time.monotonic()
        with pytest.raises(SourceError):
            slow.fetch_events(now)
        assert time.monotonic() - started < 0.3 + DEADLINE_TOLERANCE


@pytest.mark.anyio
async def test_the_servers_certificate_is_verified_before_the_login_is_sent(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    certificate = self_signed_certificate(tmp_path)
    with caldav_serving([week()], certificate=certificate) as standin:
        with serving_gate(start_gate, tmp_path, standin) as untrusted:
            async with agent_client(untrusted) as client:
                refused = await call(client, EVENTS_TOOL)
        trust = {"SSL_CERT_FILE": str(certificate[0])}
        restarted = start_gate(
            accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: KIND}, extra_env=trust
        )
        with restarted as trusted:
            async with agent_client(trusted) as client:
                served = await call(client, EVENTS_TOOL)

    assert refused["error"] == "source_unavailable"
    assert account_of(refused)["status"] == "stale"
    assert account_of(served)["status"] == "current" and served["events"]
    assert all(request.authorization for request in standin.requests)  # only once trusted


@pytest.mark.anyio
async def test_a_tls_handshake_that_crawls_is_cut_off_at_the_deadline_of_the_whole_read(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """The first request uses most of the 2-second budget, and the handshake of the next one
    crawls, so the read ends at the deadline of the whole read, not after the handshake.

    Through the gate the handshake is also under the connection's own timeout, which is the
    time left, so this does not tell the shutdown from that timeout; the test below does."""
    certificate = self_signed_certificate(tmp_path)
    trust = {"SSL_CERT_FILE": str(certificate[0]), DEADLINE_VAR: "2"}
    with caldav_serving([week()], certificate=certificate) as standin:
        standin.delay = 1.5
        standin.handshake_crawls_after = 1
        with serving_gate(start_gate, tmp_path, standin, extra_env=trust) as gate:
            started = time.monotonic()
            async with agent_client(gate) as client:
                crawled = await call(client, EVENTS_TOOL)
            took = time.monotonic() - started
            standin.delay = 0
            standin.handshake_crawls_after = None
            async with agent_client(gate) as client:
                mended = await call(client, EVENTS_TOOL)

    assert took < 2 + DEADLINE_TOLERANCE
    assert crawled["error"] == "source_unavailable"
    assert account_of(crawled)["status"] == "stale"
    assert account_of(mended)["status"] == "current" and mended["events"]


def test_the_deadline_reaches_a_tls_handshake_that_has_no_timeout_of_its_own(
    tmp_path: Path,
) -> None:
    """Below the seam on purpose: in the gate a handshake is also under the connection's own
    timeout, which is the time left, so only a connection with none shows that the shutdown
    reaches the TLS socket and not the TCP socket the TLS layer has detached."""
    certificate = self_signed_certificate(tmp_path)
    with caldav_serving([], certificate=certificate) as standin:
        standin.handshake_crawls_after = 0
        parts = urlsplit(standin.url)
        connection = http.client.HTTPSConnection("127.0.0.1", parts.port)
        shutdown = _Shutdown(connection)
        timer = threading.Timer(0.5, shutdown)
        timer.start()
        started = time.monotonic()
        try:
            with pytest.raises(OSError):
                _connect(connection, shutdown)
        finally:
            timer.cancel()
            connection.close()

    assert shutdown.fired
    assert time.monotonic() - started < 0.5 + DEADLINE_TOLERANCE


@pytest.mark.anyio
async def test_the_login_goes_only_to_the_server_of_the_source(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with caldav_serving([week()]) as other, caldav_serving([week()]) as standin:
        standin.fault = "foreign_principal"
        standin.foreign = other.url + PRINCIPAL
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                result = await call(client, EVENTS_TOOL)

    assert result["error"] == "source_unavailable"
    assert other.requests == []


# --- outages, refusals and malformed data (ticket 08) -------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("fault", OUTAGES)
async def test_an_outage_is_a_fixed_error_with_the_status_stale_and_recovers_by_itself(
    start_gate: GateStarter, tmp_path: Path, fault: str
) -> None:
    with caldav_serving([week()], foreign="http://127.0.0.1:1/") as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                standin.fault = fault
                never = await call(client, EVENTS_TOOL)
                standin.fault = None
                good = await call(client, EVENTS_TOOL)
                standin.fault = fault
                down = await call(client, AVAILABILITY_TOOL)
                standin.fault = None
                mended = await call(client, AVAILABILITY_TOOL)

    assert never["error"] == "source_unavailable" and never["events"] == []
    assert (account_of(never)["status"], account_of(never)["last_sync"]) == ("stale", None)
    assert account_of(good)["status"] == "current"
    assert down["error"] == "source_unavailable" and down["windows"] == []
    assert (account_of(down)["status"], account_of(down)["last_sync"]) == ("stale", FIRST_SYNC)
    assert account_of(mended)["status"] == "current" and mended["windows"]
    assert "/followed" not in {request.path for request in standin.requests}
    assert_clean(gate, never, good, down, mended)


@pytest.mark.anyio
@pytest.mark.parametrize("fault", BLOCKS)
async def test_a_refused_login_is_blocked_and_never_an_empty_calendar(
    start_gate: GateStarter, tmp_path: Path, fault: str
) -> None:
    with caldav_serving([week()]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                standin.fault = fault
                refused = await call(client, EVENTS_TOOL)
                standin.fault = None
                granted = await call(client, EVENTS_TOOL)

    assert refused["error"] == "source_unavailable" and refused["events"] == []
    assert account_of(refused)["status"] == "blocked"
    assert account_of(granted)["status"] == "current" and granted["events"]
    assert_clean(gate, refused, granted)


@pytest.mark.anyio
async def test_a_wrong_password_is_blocked(start_gate: GateStarter, tmp_path: Path) -> None:
    with caldav_serving([week()]) as standin:
        added = add_account(tmp_path, standin.url, login=f"{USER}\nnot-the-password\n")
        assert added.returncode == 0, added.stderr
        with start_gate(accounts={ACCOUNT: standin.url}, kinds={ACCOUNT: KIND}) as gate:
            async with agent_client(gate) as client:
                result = await call(client, EVENTS_TOOL)

    assert result["error"] == "source_unavailable"
    assert account_of(result)["status"] == "blocked"
    assert_clean(gate, result)


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["silent", "trickle", "slow_headers", "stalled_body"])
async def test_a_server_that_stalls_or_trickles_is_cut_off_at_the_deadline(
    start_gate: GateStarter, tmp_path: Path, fault: str
) -> None:
    """The whole exchange is under one clock: a server that never goes quiet for long, one that
    dribbles its headers, and one that answers late and then stops, all end at the deadline."""
    with caldav_serving([week()]) as standin:
        standin.fault = fault
        with serving_gate(start_gate, tmp_path, standin, extra_env={DEADLINE_VAR: "2"}) as gate:
            started = time.monotonic()
            async with agent_client(gate) as client:
                result = await call(client, EVENTS_TOOL)
            took = time.monotonic() - started
            standin.fault = None
            async with agent_client(gate) as client:
                mended = await call(client, EVENTS_TOOL)

    assert took < 2 + DEADLINE_TOLERANCE
    assert result["error"] == "source_unavailable"
    assert account_of(result)["status"] == "stale"
    assert account_of(mended)["status"] == "current" and mended["events"]


@pytest.mark.anyio
async def test_objects_that_cannot_be_understood_are_skipped_and_counted_not_served(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    objects = [
        calendar_object(event("good@x", "20260112T090000Z", "20260112T100000Z")),
        "this is no calendar object",
        calendar_object("BEGIN:VEVENT\r\nDTSTART:20260112T090000Z\r\nEND:VEVENT"),  # no UID
        calendar_object(event("backwards@x", "20260112T110000Z", "20260112T100000Z")),
        calendar_object("BEGIN:VEVENT\r\nUID:nostart@x\r\nEND:VEVENT"),  # no start
        calendar_object(event("instant@x", "20260112T120000Z", "20260112T120000Z")),  # no length
    ]
    with caldav_serving(objects) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                result = await call(client, EVENTS_TOOL)

    (sync,) = result["accounts"]
    assert [(e["start"], e["end"]) for e in result["events"]] == [
        ("2026-01-12T09:00Z", "2026-01-12T10:00Z")
    ]
    assert sync["status"] == "incomplete"
    assert sync["skipped_items"] == "4"


# --- the hostile corpus ----------------------------------------------------------------------


@pytest.mark.anyio
async def test_no_corpus_string_reaches_any_channel_from_a_hostile_calendar(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with caldav_serving(hostile_resources()) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            channels = await observe_gate(gate)
            async with agent_client(gate) as client:
                events = await events_of(client, limit=50)

    assert len(events) >= len(CORPUS)
    assert {"call-get_availability", "call-list_events", "call-list_overlaps"} <= set(channels)
    everything: dict[str, str | bytes] = {
        **channels,
        **storage_files(gate.db),
        "log": gate.log.read_bytes(),
    }
    assert_no_corpus(everything)
    served = b"".join(c if isinstance(c, bytes) else c.encode() for c in everything.values())
    assert PASSWORD.encode() not in served
    for entry in events:
        assert entry["busy_status"] in {"busy", "tentative", "free", "unknown"}
    assert standin.methods == {"PROPFIND", "REPORT"} and not standin.mutated


@pytest.mark.anyio
async def test_raw_event_text_is_not_persisted(start_gate: GateStarter, tmp_path: Path) -> None:
    """Below the seam on purpose: retention is a property of the stored files."""
    with caldav_serving(hostile_resources()) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            async with agent_client(gate) as client:
                events = await events_of(client, limit=50)

    files = storage_files(gate.db)

    assert events
    assert_no_corpus(files)
    assert b"evil.test" not in b"".join(files.values())
    assert PASSWORD.encode() not in b"".join(files.values())


# --- setting the account up ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "login", "mode", "complaint"),
    [
        ("http://dav.mailbox.org", LOGIN, 0o600, "only over TLS"),
        ("ftp://dav.mailbox.org", LOGIN, 0o600, "https://HOST"),
        ("https://dav.mailbox.org:notaport", LOGIN, 0o600, "https://HOST"),
        ("https://user:secret@dav.mailbox.org", LOGIN, 0o600, "credentials out of the source"),
        ("https://dav.mailbox.org", "only-one-line\n", 0o600, "first line"),
        ("https://dav.mailbox.org", "user\npassword\nextra\n", 0o600, "first line"),
        ("https://dav.mailbox.org", "a:b\npassword\n", 0o600, "first line"),
        ("https://dav.mailbox.org", LOGIN, 0o644, "accessible to group or others"),
    ],
)
def test_an_account_the_gate_could_not_use_safely_is_refused_when_it_is_added(
    tmp_path: Path, url: str, login: str, mode: int, complaint: str
) -> None:
    added = add_account(tmp_path, url, login, mode)

    assert added.returncode == 1
    assert complaint in added.stderr
    assert "secret" not in added.stderr.replace("credentials out of the source", "")
    assert operator(tmp_path / "glovebox.db", "account", "list").stdout == ""


def test_a_mailbox_org_calendar_account_needs_a_credentials_file(tmp_path: Path) -> None:
    added = operator(
        tmp_path / "glovebox.db",
        *("account", "add", ACCOUNT, "--kind", KIND, "--source", "https://dav.mailbox.org"),
    )

    assert added.returncode == 1 and "needs a credentials file" in added.stderr


@pytest.mark.parametrize(
    "url",
    [
        "https://dav.mailbox.org",
        "http://127.0.0.1:9102",
        "https://synology.example.net:5001/caldav.php/",
        "https://cloud.example.net/remote.php/dav",
    ],
)
def test_the_documented_source_and_the_stand_in_can_be_added(tmp_path: Path, url: str) -> None:
    added = add_account(tmp_path, url)

    assert added.returncode == 0, added.stderr
    (line,) = operator(tmp_path / "glovebox.db", "account", "list").stdout.splitlines()
    assert line.split("\t")[2:4] == [KIND, url]


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["mode", "format", "source"])
async def test_an_account_whose_setup_changed_is_blocked_and_nothing_is_sent(
    start_gate: GateStarter, tmp_path: Path, change: str
) -> None:
    with caldav_serving([week()]) as standin:
        with serving_gate(start_gate, tmp_path, standin) as gate:
            credentials = tmp_path / "mailbox-login"
            if change == "mode":
                credentials.chmod(0o644)
            elif change == "format":
                credentials.write_text("one line only\n")
            else:
                Access(gate.db).set_source(ACCOUNT, "http://192.0.2.1")
            async with agent_client(gate) as client:
                result = await call(client, EVENTS_TOOL)

    assert result["error"] == "source_unavailable"
    assert account_of(result)["status"] == "blocked"
    assert standin.requests == []
