"""Read the operator's calendar over CalDAV (mailbox.org, Synology, Nextcloud, ...), unchanged.

The gate logs in as the operator and asks the server for the events of the look-ahead. Only
two HTTP methods are ever sent: `PROPFIND`, to find the account's calendars, and `REPORT`
with a `calendar-query`, to read their events. Nothing that creates, changes, answers or
deletes an event is sent, because no code path builds such a request. That is gateway-enforced
read-only: a CalDAV login can also write, and the protocol has no read-only credential
(docs/mailbox-org-calendar.md, docs/caldav.md), so what holds the line is the gate (ADR 0003).

The calendar library is iCalendar with recurring-ical-events, which parse the events and
expand the recurring ones. This module does the CalDAV exchange itself, so that its two
requests are the only ones and every one is bounded: no redirect is followed, the server
must stay on the origin of the source, the login goes only over TLS or to this host, and one
read is cut off at a deadline. It hands the gate what `glovebox.calendars` defines: events
with a start, an end, an all-day flag and a busy status. The server sends each event whole,
so the text reaches this process, but titles, descriptions, locations, attendees, organizers,
URLs, attachments, comments, categories and every other value are never taken out of an event
(ADR 0004); of the attendees, only the participation status of the one that is the operator
is read, and a UID is read only for the handle registry.
What the server says in an error never leaves this module: errors carry no detail.
"""

import base64
import contextlib
import http.client
import socket
import ssl
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import cast
from urllib.parse import urljoin, urlsplit

import icalendar
import recurring_ical_events

from glovebox.calendars import (
    MAX_CANDIDATES,
    SourceCalendar,
    SourceEvent,
    busy_status_of,
    identified,
    identity,
    look_ahead,
    midnight,
    minute,
    time_zone,
)
from glovebox.credentials import Secret
from glovebox.imapmail import Login, login_of
from glovebox.sources import (
    BLOCKED_HTTP_STATUSES,
    FETCH_TIMEOUT_SECONDS,
    HTTP_SCHEMES,
    SourceBlocked,
    SourceError,
    SourceKind,
    bearer_may_travel,
)

DAV = "DAV:"
CALDAV = "urn:ietf:params:xml:ns:caldav"
# The only methods this module ever sends. Both read.
READ_METHODS = ("PROPFIND", "REPORT")
MULTI_STATUS = 207
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_RESOURCE_CHARS = 1024 * 1024  # one calendar object: a larger one is not understood
MAX_CALENDARS = 100
READ_CHUNK_BYTES = 64 * 1024
# The least a step of each frequency advances, in days; a rule that needs more than
# MAX_CANDIDATES steps to reach the look-ahead is not expanded. A rule with a step of less
# than a day, or with parts that make several occurrences of one day, is not expanded either.
STEP_DAYS = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 28, "YEARLY": 365}
SUBDAY_PARTS = ("BYHOUR", "BYMINUTE", "BYSECOND")
# The parts of a rule that list several days or months within one step.
REPEATING_PARTS = ("BYDAY", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO", "BYMONTH")

PROPFIND_BODY = b"""<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
    <d:resourcetype/>
    <d:current-user-principal/>
    <c:calendar-home-set/>
    <c:supported-calendar-component-set/>
    <c:calendar-timezone/>
  </d:prop>
</d:propfind>
"""
REPORT_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><c:calendar-data/></d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="VEVENT">
        <c:time-range start="{start}" end="{end}"/>
      </c:comp-filter>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>
"""
CALDAV_TIME = "%Y%m%dT%H%M%SZ"


def location_problem(source: str) -> str | None:
    """Why a CalDAV location may not be used, in fixed text, or None.

    The login goes only over TLS (`https://`) or to this host (`http://` on loopback, which
    is how the test tier's stand-in is reached), never in clear across a network.
    """
    parts = urlsplit(source)
    try:
        port = parts.port
    except ValueError:
        port = -1
    if parts.scheme not in HTTP_SCHEMES or not parts.hostname or port == -1:
        return "a CalDAV source is https://HOST or https://HOST:PORT, with an optional path"
    if not bearer_may_travel(source):
        return "the login is sent only over TLS or to this host: use an https source"
    return None


def login_problem(login: Login | None) -> str | None:
    """Why a credentials file cannot be a CalDAV login, in fixed text, or None."""
    if login is None or ":" in login.username:
        return (
            "the credentials file holds the CalDAV user name on its first line "
            "and the password on its second, and nothing else"
        )
    return None


class CalDavCalendarSource:
    """The operator's calendars on one CalDAV server, read and never changed.

    One reader for every CalDAV server: `kind` is only the name the account goes by,
    `mailbox_org_calendar` for mailbox.org and `caldav` for any other server (Synology,
    Nextcloud, ...). The source is the server's root, e.g. `https://dav.mailbox.org`, or the
    address of one calendar or of the calendar home if discovery from the root does not work;
    the credentials file holds the login, the user name on the first line and the password on
    the second. Every event of the look-ahead is read afresh at each fetch, and none is kept
    here.
    """

    def __init__(self, kind: str, source: str, credentials: Secret, deadline: timedelta) -> None:
        self.kind = cast(SourceKind, kind)  # `open_calendar` passes one of CALDAV_KINDS
        self._source = source
        self._credentials = credentials
        self._deadline = deadline

    def fetch_events(self, now: datetime) -> SourceCalendar:
        login = login_of(self._credentials)
        if login is None or login_problem(login) or location_problem(self._source):
            raise SourceBlocked
        server = _Server(self._source, login, time.monotonic() + self._deadline.total_seconds())
        try:
            return _read_calendars(server, self._source, login.username.lower(), now)
        except SourceError:
            raise
        except (OSError, http.client.HTTPException, ET.ParseError, ValueError):
            # A broken connection, an answer that is no XML, bytes that are no text.
            raise SourceError from None


@dataclass(frozen=True)
class _Entry:
    """One resource of a multistatus answer, with the properties the server returned."""

    url: str
    props: dict[str, ET.Element]


@dataclass(frozen=True)
class _Calendar:
    url: str
    zone: tzinfo | None  # the calendar's own time zone, if it names one


def _origin(url: str) -> tuple[str, str | None, int]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


class _Server:
    """One CalDAV server, spoken to with the read methods only, within one deadline."""

    def __init__(self, source: str, login: Login, deadline_at: float) -> None:
        self._origin = _origin(source)
        self._authorization = "Basic " + base64.b64encode(
            f"{login.username}:{login.password.reveal()}".encode()
        ).decode("ascii")
        self._deadline_at = deadline_at

    def propfind(self, url: str, depth: int) -> list[_Entry]:
        return _entries(self._request("PROPFIND", url, PROPFIND_BODY, depth), url)

    def report(self, url: str, body: bytes) -> list[_Entry]:
        return _entries(self._request("REPORT", url, body, 1), url)

    def out_of_time(self) -> bool:
        return time.monotonic() > self._deadline_at

    def _request(self, method: str, url: str, body: bytes, depth: int) -> bytes:
        if method not in READ_METHODS:
            raise ValueError(method)
        if _origin(url) != self._origin:
            # A server that points elsewhere is not followed there with the login.
            raise SourceError
        remaining = self._deadline_at - time.monotonic()
        if remaining <= 0:
            raise SourceError
        parts = urlsplit(url)
        if parts.hostname is None:
            raise SourceError
        connection_class = (
            http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_class(
            parts.hostname, parts.port, timeout=min(FETCH_TIMEOUT_SECONDS, remaining)
        )
        # The exchange is under one clock. A socket timeout is per read, and a server that
        # sends a byte every few seconds never trips it, so at the deadline the socket is shut
        # down, whatever the exchange is doing: the TLS handshake, the wait for the headers or
        # a body that has begun.
        shutdown = _Shutdown(connection)
        timer = threading.Timer(remaining, shutdown)
        timer.daemon = True
        timer.start()
        try:
            _connect(connection, shutdown)
            if shutdown.fired:  # the deadline came while the socket was still being made
                raise SourceError
            connection.request(
                method,
                (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                body=body,
                headers={
                    "Authorization": self._authorization,
                    "Content-Type": "application/xml; charset=utf-8",
                    "Depth": str(depth),
                },
            )
            reply = connection.getresponse()
            if reply.status in BLOCKED_HTTP_STATUSES:
                raise SourceBlocked
            if reply.status != MULTI_STATUS:  # a redirect is no answer either
                raise SourceError
            answer = self._read(reply)
        finally:
            timer.cancel()
            connection.close()
        # A shut-down socket ends a read as if the server had finished, so an answer cut off by
        # the deadline is told by that, and a name lookup, the one step the shutdown cannot
        # reach, by the clock: a read that ends after the deadline is no read.
        if shutdown.fired or self.out_of_time():
            raise SourceError
        return answer

    def _read(self, reply: http.client.HTTPResponse) -> bytes:
        """The whole answer, cut off at the size limit and at the deadline."""
        chunks: list[bytes] = []
        size = 0
        while chunk := reply.read1(READ_CHUNK_BYTES):
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES or self.out_of_time():
                raise SourceError
            chunks.append(chunk)
        return b"".join(chunks)


class _Shutdown:
    """Ends whatever a connection is waiting for when called: its blocked read sees the end of
    the stream.

    Once the response is taken the connection lets go of its socket, so `keep_socket` holds it
    from the moment it is the live one. The plain socket's method is used, so that a TLS socket
    is not asked to close its session from a thread that is not the one reading it.
    """

    def __init__(self, connection: http.client.HTTPConnection) -> None:
        self._connection = connection
        self._kept: socket.socket | None = None
        self.fired = False

    def keep_socket(self) -> None:
        self._kept = self._connection.sock

    def __call__(self) -> None:
        self.fired = True
        sock = self._kept or self._connection.sock
        if sock is not None:
            with contextlib.suppress(OSError):
                socket.socket.shutdown(sock, socket.SHUT_RDWR)


def _connect(connection: http.client.HTTPConnection, shutdown: _Shutdown) -> None:
    """Open the connection, with its live socket known to `shutdown` before any TLS handshake.

    `HTTPSConnection.connect` hands the TCP socket to the TLS layer, which detaches it and
    runs the handshake before the connection has the TLS socket, so for that long a shutdown
    would reach a socket that is no longer there. Here the TLS socket is made first, with the
    handshake left for after, and the certificate and the host name are checked in it as ever.
    """
    http.client.HTTPConnection.connect(connection)
    tls: ssl.SSLSocket | None = None
    if isinstance(connection, http.client.HTTPSConnection):
        context = ssl.create_default_context()
        context.set_alpn_protocols(["http/1.1"])  # as `HTTPSConnection` does
        tls = context.wrap_socket(
            connection.sock, server_hostname=connection.host, do_handshake_on_connect=False
        )
        connection.sock = tls
    shutdown.keep_socket()
    if shutdown.fired:  # the deadline came while the TCP connection was being made
        raise SourceError
    if tls is not None:
        tls.do_handshake()


def _entries(body: bytes, requested: str) -> list[_Entry]:
    """The resources of a multistatus answer, each with the properties the server gave a
    successful status for. Raises SourceError for an answer that is not a multistatus."""
    root = ET.fromstring(body)
    if root.tag != f"{{{DAV}}}multistatus":
        raise SourceError
    entries = []
    for response in root.findall(f"{{{DAV}}}response"):
        href = (response.findtext(f"{{{DAV}}}href") or "").strip()
        if not href:
            continue
        props: dict[str, ET.Element] = {}
        for propstat in response.findall(f"{{{DAV}}}propstat"):
            status = (propstat.findtext(f"{{{DAV}}}status") or "").split()
            if len(status) < 2 or not status[1].startswith("2"):
                continue
            for prop in propstat.findall(f"{{{DAV}}}prop"):
                props.update({child.tag: child for child in prop})
        entries.append(_Entry(urljoin(requested, href), props))
    return entries


def _hrefs(entries: Sequence[_Entry], tag: str) -> list[str]:
    """The addresses a property of the entries holds, made absolute."""
    return [
        urljoin(entry.url, (href.text or "").strip())
        for entry in entries
        if (prop := entry.props.get(tag)) is not None
        for href in prop.findall(f"{{{DAV}}}href")
        if (href.text or "").strip()
    ]


def _calendars(entries: Sequence[_Entry]) -> list[_Calendar]:
    """The entries that are calendars of events."""
    found = []
    for entry in entries:
        kind = entry.props.get(f"{{{DAV}}}resourcetype")
        if kind is None or kind.find(f"{{{CALDAV}}}calendar") is None:
            continue
        components = entry.props.get(f"{{{CALDAV}}}supported-calendar-component-set")
        if components is not None and not any(
            component.get("name", "").upper() == "VEVENT" for component in components
        ):
            continue  # a task list, not a calendar of events
        zone = entry.props.get(f"{{{CALDAV}}}calendar-timezone")
        found.append(
            _Calendar(entry.url, _zone_of_definition(zone.text if zone is not None else None))
        )
    return found


def _zone_of_definition(text: str | None) -> tzinfo | None:
    """The time zone a calendar's `calendar-timezone` names, or None."""
    if not text:
        return None
    try:
        zones = icalendar.Calendar.from_ical(text).walk("VTIMEZONE")
        return time_zone(str(zones[0].get("TZID"))) if zones else None
    except Exception:  # a server's text, parsed by a library: any failure is no zone
        return None


def _find_calendars(server: _Server, source: str) -> list[_Calendar]:
    """The calendars of the account: the source itself if it is one, else those in the
    calendar home, which the source names or the account's principal points to."""
    entries = server.propfind(source, 0)
    found = _calendars(entries)
    if not found:
        homes = _hrefs(entries, f"{{{CALDAV}}}calendar-home-set")
        if not homes:
            for principal in _hrefs(entries, f"{{{DAV}}}current-user-principal")[:1]:
                homes = _hrefs(server.propfind(principal, 0), f"{{{CALDAV}}}calendar-home-set")
        for home in homes or [source]:
            found += _calendars(server.propfind(home, 1))
    unique = list({calendar.url: calendar for calendar in found}.values())
    # No calendar found is not an empty calendar: it is a source that cannot be read.
    if not unique or len(unique) > MAX_CALENDARS:
        raise SourceError
    return unique


def _read_calendars(server: _Server, source: str, address: str, now: datetime) -> SourceCalendar:
    window_start, window_end = look_ahead(now)
    query = REPORT_TEMPLATE.format(
        start=window_start.strftime(CALDAV_TIME), end=window_end.strftime(CALDAV_TIME)
    ).encode()
    events: list[SourceEvent] = []
    skipped = 0
    unexpanded = False
    for calendar in _find_calendars(server, source):
        for entry in server.report(calendar.url, query):
            if server.out_of_time():
                raise SourceError
            data = entry.props.get(f"{{{CALDAV}}}calendar-data")
            parsed = parse_resource(
                data.text if data is not None else None, calendar.zone, address, now
            )
            events += parsed.events
            skipped += parsed.skipped
            unexpanded = unexpanded or parsed.unexpanded
    return SourceCalendar(
        events=identified(events),
        skipped=skipped,
        incomplete_from=window_start if unexpanded else None,
    )


@dataclass(frozen=True)
class ParsedResource:
    """What one calendar object held, as the gate keeps it."""

    events: list[SourceEvent]
    skipped: int = 0  # events, or the whole object, that could not be understood
    unexpanded: bool = False  # a recurring event whose occurrences could not be worked out


def parse_resource(
    text: str | None, calendar_zone: tzinfo | None, address: str, now: datetime
) -> ParsedResource:
    """The occurrences in the look-ahead of the events of one iCalendar object.

    `address` is the operator's own, lowercased: the one attendee whose participation is
    read. `calendar_zone` is where an all-day event's midnights are, if the object names no
    zone of its own, and where a time with no zone is. An object that cannot be understood
    counts as one skipped event.
    """
    if not text or len(text) > MAX_RESOURCE_CHARS:
        return ParsedResource([], skipped=1)
    try:
        return _parse_resource(text, calendar_zone, address, now)
    except Exception:  # a third-party parser of attacker-written text can fail any way
        return ParsedResource([], skipped=1)


def _parse_resource(
    text: str, calendar_zone: tzinfo | None, address: str, now: datetime
) -> ParsedResource:
    calendar = icalendar.Calendar.from_ical(text)
    window_start, window_end = look_ahead(now)
    components = calendar.walk("VEVENT")
    recurring = {_uid(c) for c in components if _is_recurring(c)}
    # What the library is not given: a series it cannot expand within bounds, and with it the
    # moved or cancelled occurrences of that series; and an event that ends before it starts,
    # which the library would turn round and so serve as an event the source never held.
    unexpandable_uids = {_uid(c) for c in components if not _expandable(c, window_end)}
    backwards = {id(c) for c in components if _runs_backwards(c)}
    calendar.subcomponents = [
        c
        for c in calendar.subcomponents
        if c.name != "VEVENT" or (_uid(c) not in unexpandable_uids and id(c) not in backwards)
    ]
    zone = _zone_named_by(calendar) or calendar_zone or UTC
    # A day either side, so that an all-day event at the edge in a far zone is not missed; the
    # gate cuts what it is given to the look-ahead.
    padding = timedelta(days=1)
    found: list[SourceEvent] = []
    skipped = len(backwards)
    for occurrence in recurring_ical_events.of(calendar, components=["VEVENT"]).between(
        window_start - padding, window_end + padding
    ):
        try:
            event = _event_of(occurrence, zone, address, recurring)
        except (ValueError, OverflowError, KeyError, TypeError, AttributeError, IndexError):
            event = None
        if event is None:
            skipped += 1
        elif event.start != event.end:  # an event with no length holds no time
            found.append(event)
    return ParsedResource(found, skipped=skipped, unexpanded=bool(unexpandable_uids))


def _zone_named_by(calendar: icalendar.Calendar) -> tzinfo | None:
    return time_zone(str(calendar["X-WR-TIMEZONE"])) if "X-WR-TIMEZONE" in calendar else None


def _uid(component: icalendar.Component) -> str:
    return str(component.get("UID") or "")


def _is_recurring(component: icalendar.Component) -> bool:
    return any(name in component for name in ("RRULE", "RDATE", "RECURRENCE-ID"))


def _runs_backwards(component: icalendar.Component) -> bool:
    start, end = component.get("DTSTART"), component.get("DTEND")
    if start is None or end is None:
        return False
    try:
        return bool(end.dt < start.dt)
    except TypeError:  # a date against a time, or a time with a zone against one without
        return False


def _expandable(component: icalendar.Component, window_end: datetime) -> bool:
    """Whether the recurrence rule of an event can be expanded within bounds.

    A rule of whole days or longer, with no part that makes several occurrences of one day,
    and that does not need more than MAX_CANDIDATES occurrences to be worked out up to the
    look-ahead, or up to its own end if that comes first.
    """
    rules = component.get("RRULE")
    start = component.get("DTSTART")
    if rules is None or start is None:
        return True
    first = _day_of(start.dt)
    for rule in rules if isinstance(rules, list) else [rules]:
        frequency = (rule.get("FREQ") or [""])[0]
        interval = (rule.get("INTERVAL") or [1])[0]
        if frequency not in STEP_DAYS or any(part in rule for part in SUBDAY_PARTS):
            return False
        if not isinstance(interval, int) or interval < 1:
            return False
        last = window_end.date()
        if rule.get("UNTIL"):
            last = min(last, _day_of(rule["UNTIL"][0]))
        steps = (last - first).days / (STEP_DAYS[frequency] * interval)
        if rule.get("COUNT"):
            steps = min(steps, rule["COUNT"][0])
        # A rule that lists several days or months to a step makes that many occurrences.
        listed = max((len(rule.get(part, [])) for part in REPEATING_PARTS), default=1)
        if steps * max(listed, 1) > MAX_CANDIDATES:
            return False
    return True


def _event_of(
    occurrence: icalendar.Event, zone: tzinfo, address: str, recurring: set[str]
) -> SourceEvent | None:
    """One occurrence as the gate keeps it, or None if it cannot be understood."""
    uid = _uid(occurrence)
    span = _span_of(occurrence.start, occurrence.end, zone)
    if not uid or span is None:
        return None
    start, end = span
    day = _day_of(occurrence.decoded("RECURRENCE-ID")) if uid in recurring else None
    raw: dict[str, object] = {}
    for key, name in (("status", "STATUS"), ("transparency", "TRANSP")):
        if name in occurrence:
            raw[key] = _vocabulary(occurrence.get(name))
    participation = _participation(occurrence, address)
    if participation is not None:
        raw["participation"] = participation
    return SourceEvent(
        upstream_id=identity(uid, day),
        start=minute(start),
        end=minute(end),
        all_day=not isinstance(occurrence.start, datetime),
        busy_status=busy_status_of(raw),
    )


def _span_of(start: object, end: object, zone: tzinfo) -> tuple[datetime, datetime] | None:
    """The start and end of an event in UTC. A date is a day in `zone`, the end exclusive; a
    time with no zone is in `zone`. None if they do not make a span that runs forward."""
    if isinstance(start, datetime) and isinstance(end, datetime):
        begin, finish = (
            moment.replace(tzinfo=zone) if moment.tzinfo is None else moment
            for moment in (start, end)
        )
        span = begin.astimezone(UTC), finish.astimezone(UTC)
    elif (
        isinstance(start, date)
        and isinstance(end, date)
        and not isinstance(start, datetime)
        and not isinstance(end, datetime)
    ):
        # An all-day event ending on the day it starts is, as clients mean it, that one day.
        last = start + timedelta(days=1) if end == start else end
        span = midnight(start, zone), midnight(last, zone)
    else:
        return None
    return span if minute(span[0]) <= minute(span[1]) else None


def _day_of(moment: date | datetime) -> date:
    return moment.date() if isinstance(moment, datetime) else moment


def _vocabulary(value: object) -> object:
    """A status, transparency or participation value as the gate's vocabulary spells it.
    A value that is not text stays as it is, and so is outside the vocabulary."""
    return str(value).lower().replace("-", "_") if isinstance(value, str) else value


def _participation(occurrence: icalendar.Event, address: str) -> object | None:
    """The participation status of the attendee that is the operator, else None.

    Only that attendee's status is read. An attendee with no status is, by the standard,
    one whose answer is still needed.
    """
    attendees = occurrence.get("ATTENDEE")
    if attendees is None:
        return None
    for attendee in attendees if isinstance(attendees, list) else [attendees]:
        if str(attendee).strip().lower() != f"mailto:{address}":
            continue
        status = getattr(attendee, "params", {}).get("PARTSTAT")
        return _vocabulary(status) if status is not None else "needs_action"
    return None
