"""A CalDAV server stand-in for the mailbox.org calendar source (ADR 0003, 0006).

It speaks the part of CalDAV the source uses, over HTTP on loopback with Basic
authentication: a root that names the account's principal, a principal that names its
calendar home, and a home that lists a calendar of events and a task list. `PROPFIND` and
`REPORT` answer from the calendars a test set. A request with a method that writes (`PUT`,
`DELETE`, ...) is applied and sets `mutated`, which is how a test shows that this stand-in
does notice a client that writes. Every request is recorded with its method, path and the
headers the source is asked about. A test breaks it with `fault`.

Everything the stand-in says in an error, a name or a property it was not asked for is full
of corpus strings (`tests/hostile.py`).
"""

import base64
import contextlib
import json
import socket
import ssl
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from tests.hostile import CORPUS

USER = "operator@example.test"
PASSWORD = "app-password-GBX-4711"
HOME = "/calendars/operator/"
WORK = f"{HOME}work/"
TASKS = f"{HOME}tasks/"
PRINCIPAL = "/principals/operator/"
# When `stalled_body` sends its headers: just inside the 2-second deadline the tests give the
# gate, so that the stall that follows is cut off by the deadline and not by a read timeout.
LATE_HEADERS_SECONDS = 1.8
# A crawling handshake: the header of a TLS record that claims 256 bytes, then those bytes one
# at a time. Each pause is shorter than any read timeout, and the whole takes over a minute.
CRAWLING_RECORD = b"\x16\x03\x03\x01\x00" + bytes(256)
CRAWL_PAUSE_SECONDS = 0.3
HOSTILE_BODY = json.dumps({"error": list(CORPUS.values()), "detail": CORPUS["injection"]}).encode()
NS = 'xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:x="urn:evil.test"'


@dataclass
class Request:
    method: str
    path: str
    depth: str | None
    authorization: str | None
    body: bytes = b""


@dataclass
class CalDavStandIn:
    calendars: dict[str, list[str]]  # calendar path to the calendar objects it holds
    url: str = ""
    # One way to fail at a time: unavailable (503), reset (no answer), garbage (207 that is no
    # XML), wrong_shape (XML that is no multistatus), empty, redirect (302 to `/followed`),
    # not_multistatus (200), unauthorized (401), forbidden (403), silent (never answered),
    # trickle (a body byte at a time), slow_headers (a header byte at a time), stalled_body
    # (late headers, then a body that stops), oversized, or foreign_principal (the root points
    # to `foreign`).
    fault: str | None = None
    zone: str | None = None  # the `calendar-timezone` the work calendar names, if any
    foreign: str = ""  # where `foreign_principal` points
    delay: float = 0.0  # seconds before an answer that is not a fault
    # With TLS: once this many connections have been made, each later one gets a handshake that
    # crawls (a byte of the server's first record every moment) and never completes.
    handshake_crawls_after: int | None = None
    connections: int = 0
    requests: list[Request] = field(default_factory=list)
    mutated: bool = False

    @property
    def methods(self) -> set[str]:
        return {request.method for request in self.requests}

    def paths_of(self, method: str) -> list[str]:
        return [request.path for request in self.requests if request.method == method]


def calendar_object(*events: str, zone: str | None = None) -> str:
    """An iCalendar object of the given `VEVENT`s."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//glovebox//standin//EN"]
    if zone is not None:
        lines.append(f"X-WR-TIMEZONE:{zone}")
    return "\r\n".join([*lines, *events, "END:VCALENDAR", ""])


def event(
    uid: str,
    start: str,
    end: str | None = None,
    *properties: str,
    all_day: bool = False,
    zone: str | None = None,
    duration: str | None = None,
) -> str:
    """A `VEVENT`. `start` and `end` are `YYYYMMDDTHHMMSS[Z]`, or `YYYYMMDD` if `all_day`."""
    kind = ";VALUE=DATE" if all_day else (f";TZID={zone}" if zone else "")
    lines = ["BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", f"DTSTART{kind}:{start}"]
    if end is not None:
        lines.append(f"DTEND{kind}:{end}")
    if duration is not None:
        lines.append(f"DURATION:{duration}")
    return "\r\n".join([*lines, *properties, "END:VEVENT"])


def text(value: str) -> str:
    """A string as an iCalendar TEXT value."""
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def parameter(value: str) -> str:
    """A string as a quoted iCalendar parameter value."""
    return '"' + "".join(c for c in value if c not in '"\r\n') + '"'


def hostile_resources() -> list[str]:
    """Calendar objects with a corpus string in every attacker-writable place.

    Per corpus string: one event carrying it in the summary, description, location, UID, URL,
    attachment, organizer and attendee names and addresses, comment, categories, an extension
    property, the status, transparency and participation tokens (by turns), with a valid time,
    some of them recurring in a time zone; then objects that carry it where the gate cannot
    read it (the start, the time zone, the rule, an exception date and the calendar's own time
    zone), and one with the string unescaped, so that its line breaks are lines of their own.
    """
    resources = []
    for index, value in enumerate(CORPUS.values()):
        start = datetime(2026, 1, 12 + index, 8, 15, 42, tzinfo=timezone(timedelta(hours=1)))
        properties = [
            f"SUMMARY:{text(value)}",
            f"DESCRIPTION:{text(value)}",
            f"LOCATION:{text(value)}",
            f"URL:https://evil.test/{quote(value)}",
            f"ATTACH;FMTTYPE=text/plain;FILENAME={parameter(value)}:https://evil.test/{quote(value)}",
            f"ORGANIZER;CN={parameter(value)}:mailto:org-{quote(value)}@evil.test",
            f"ATTENDEE;CN={parameter(value)};PARTSTAT=ACCEPTED:mailto:{quote(value)}@evil.test",
            f"COMMENT:{text(value)}",
            f"CATEGORIES:{text(value)}",
            f"X-EVIL:{text(value)}",
        ]
        if index % 4 == 1:
            properties.append(f"STATUS:X-{text(value)}")
        elif index % 4 == 2:
            properties.append(f"TRANSP:{text(value)}")
        elif index % 4 == 3:
            properties.append(
                f"ATTENDEE;PARTSTAT={parameter(value)}:mailto:{USER}"  # the operator's own
            )
        if index % 3 == 0:
            properties += [
                "RRULE:FREQ=WEEKLY;COUNT=3",
                "EXDATE;TZID=Europe/Berlin:20260119T091542",
            ]
        resources.append(
            calendar_object(
                event(
                    f"uid-{text(value)}@evil.test",
                    f"{start:%Y%m%dT%H%M%S}",
                    f"{start + timedelta(minutes=45):%Y%m%dT%H%M%S}",
                    *properties,
                    zone="Europe/Berlin",
                )
            )
        )
    for value in CORPUS.values():
        times = ("20260112T100000Z", "20260112T110000Z")
        broken = [
            event(f"bad-start-{quote(value)}", value, times[1]),
            event(f"bad-zone-{quote(value)}", "20260112T100000", times[1], zone=parameter(value)),
            event(
                f"bad-rule-{quote(value)}", *times, f"RRULE:FREQ={value}", f"X-NOTE:{text(value)}"
            ),
            event(f"bad-exdate-{quote(value)}", *times, f"EXDATE:{value}", "RRULE:FREQ=DAILY"),
        ]
        resources += [calendar_object(item) for item in broken]
        resources.append(calendar_object(event(f"zone-{quote(value)}", *times), zone=value))
        resources.append(
            calendar_object(
                event("raw-" + quote(value), *times, f"SUMMARY:{value}", f"DESCRIPTION:{value}")
            )
        )
    return resources


def _multistatus(*responses: str) -> bytes:
    return f'<?xml version="1.0"?><d:multistatus {NS}>{"".join(responses)}</d:multistatus>'.encode()


def _response(href: str, props: str, status: str = "HTTP/1.1 200 OK") -> str:
    return (
        f"<d:response><d:href>{escape(href)}</d:href><d:propstat><d:prop>{props}</d:prop>"
        f"<d:status>{status}</d:status></d:propstat></d:response>"
    )


def _extras() -> str:
    """Properties nobody asked for, as a server may add them, full of corpus text."""
    value = escape(CORPUS["injection"])
    return (
        f"<d:displayname>{value}</d:displayname>"
        f"<c:calendar-description>{escape(CORPUS['tool_call'])}</c:calendar-description>"
        f"<x:evil>{escape(CORPUS['role_tag'])}</x:evil>"
    )


def _calendar_entry(path: str, zone: str | None) -> str:
    tasks = path == TASKS
    components = f'<c:comp name="{"VTODO" if tasks else "VEVENT"}"/>'
    timezone_text = ""
    if zone is not None and not tasks:
        definition = (
            f"BEGIN:VCALENDAR\r\nBEGIN:VTIMEZONE\r\nTZID:{zone}\r\nEND:VTIMEZONE\r\nEND:VCALENDAR"
        )
        timezone_text = f"<c:calendar-timezone>{escape(definition)}</c:calendar-timezone>"
    return _response(
        path,
        "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
        f"<c:supported-calendar-component-set>{components}</c:supported-calendar-component-set>"
        f"{timezone_text}{_extras()}",
    )


@contextmanager
def caldav_serving(
    calendars: Mapping[str, Sequence[str]] | Sequence[str] = (),
    *,
    zone: str | None = None,
    foreign: str = "",
    certificate: tuple[Path, Path] | None = None,
) -> Iterator[CalDavStandIn]:
    """Serve `calendars` (the work calendar's objects, or calendar path to objects), over TLS
    with the certificate and key files if given."""
    if isinstance(calendars, Mapping):
        held = {path: list(objects) for path, objects in calendars.items()}
    else:
        held = {WORK: list(calendars)}
    held.setdefault(WORK, [])
    standin = CalDavStandIn(held, zone=zone, foreign=foreign)
    expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        record: Request

        def handle(self) -> None:
            standin.connections += 1
            after = standin.handshake_crawls_after
            if after is None or standin.connections <= after:
                super().handle()
                return
            # The handshake has not begun (the listening socket does not run it on accept), so
            # the plain socket is taken back and a TLS record header is dribbled over it: the
            # client keeps reading, each read short, and never gets the rest of the record.
            plain = socket.socket(fileno=self.request.detach())
            with contextlib.suppress(OSError):
                for byte in CRAWLING_RECORD:
                    plain.send(bytes([byte]))
                    time.sleep(CRAWL_PAUSE_SECONDS)
            plain.close()

        def parse_request(self) -> bool:
            parsed = super().parse_request()
            if parsed:
                self.record = Request(
                    self.command,
                    self.path,
                    self.headers.get("Depth"),
                    self.headers.get("Authorization"),
                )
                standin.requests.append(self.record)
            return parsed

        def _body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            self.record.body = self.rfile.read(length)
            return self.record.body

        def _send(self, status: int, body: bytes) -> None:
            self.send_response(status, CORPUS["marker"])
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Detail", CORPUS["injection"])
            self.end_headers()
            self.wfile.write(body)

        def _write(self) -> None:
            self._body()
            standin.mutated = True
            if self.command == "PUT":
                standin.calendars.setdefault(self.path.rsplit("/", 1)[0] + "/", []).append("")
            self._send(201, b"")

        do_PUT = do_DELETE = do_POST = do_PROPPATCH = do_MKCALENDAR = _write
        do_MKCOL = do_MOVE = do_COPY = _write

        def _unauthorized(self) -> None:
            self.send_response(401, CORPUS["marker"])
            self.send_header("WWW-Authenticate", f'Basic realm="{CORPUS["marker"]}"')
            self.send_header("Content-Length", str(len(HOSTILE_BODY)))
            self.end_headers()
            self.wfile.write(HOSTILE_BODY)

        def _fail(self, fault: str) -> None:
            """Answer the request the way the fault says; some faults are no answer at all."""
            match fault:
                case "unavailable":
                    self._send(503, HOSTILE_BODY)
                case "forbidden":
                    self._send(403, HOSTILE_BODY)
                case "garbage":
                    self._send(207, "\n".join(CORPUS.values()).encode())
                case "wrong_shape":
                    self._send(207, f"<error {NS}>{escape(CORPUS['injection'])}</error>".encode())
                case "empty":
                    self._send(207, b"")
                case "not_multistatus":
                    self._send(200, _multistatus())
                case "redirect":
                    self.send_response(302)
                    self.send_header("Location", f"{standin.url}/followed")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                case "silent":
                    time.sleep(30)
                case "trickle":
                    self.send_response(207)
                    self.send_header("Content-Length", "100000")
                    self.end_headers()
                    for _ in range(100):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(0.3)
                case "slow_headers":
                    # The status line and each header byte come a moment after the last, so
                    # no read ever waits long and the headers never finish.
                    for byte in b"HTTP/1.0 207 Multi-Status\r\nContent-Length: 100000\r\n" * 100:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(0.5)
                case "stalled_body":
                    # The headers are late, then the body stops after its first byte.
                    time.sleep(LATE_HEADERS_SECONDS)
                    self.send_response(207)
                    self.send_header("Content-Length", "100000")
                    self.end_headers()
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(30)
                case "oversized":
                    self.send_response(207)
                    self.send_header("Content-Length", str(10 * 1024 * 1024))
                    self.end_headers()
                    for _ in range(10 * 16):
                        self.wfile.write(b" " * 65536)
                # "reset": the connection closes without an answer.

        def _answer(self, propfind: bool) -> None:
            self._body()
            fault = standin.fault
            try:
                if self.headers.get("Authorization") != expected or fault == "unauthorized":
                    self._unauthorized()
                elif fault not in (None, "foreign_principal"):
                    assert fault is not None
                    self._fail(fault)
                else:
                    time.sleep(standin.delay)
                    self._send(207, self._propfind() if propfind else self._report())
            except (BrokenPipeError, ConnectionResetError):
                pass  # the gate gave up on this request

        def do_PROPFIND(self) -> None:
            self._answer(propfind=True)

        def do_REPORT(self) -> None:
            self._answer(propfind=False)

        def _propfind(self) -> bytes:
            path, depth = self.path, self.headers.get("Depth")
            if path == "/":
                principal = standin.foreign if standin.fault == "foreign_principal" else PRINCIPAL
                return _multistatus(
                    _response(
                        "/",
                        "<d:resourcetype><d:collection/></d:resourcetype>"
                        f"<d:current-user-principal><d:href>{escape(principal)}</d:href>"
                        f"</d:current-user-principal>{_extras()}",
                    )
                )
            if path == PRINCIPAL:
                return _multistatus(
                    _response(
                        path,
                        "<d:resourcetype><d:collection/><d:principal/></d:resourcetype>"
                        f"<c:calendar-home-set><d:href>{HOME}</d:href></c:calendar-home-set>",
                    )
                )
            if path == HOME:
                listed = [_calendar_entry(p, standin.zone) for p in (WORK, TASKS)]
                home = _response(HOME, "<d:resourcetype><d:collection/></d:resourcetype>")
                return _multistatus(home, *(listed if depth == "1" else []))
            if path in (WORK, TASKS):
                return _multistatus(_calendar_entry(path, standin.zone))
            return _multistatus(
                "<d:response><d:href>" + escape(path) + "</d:href><d:status>HTTP/1.1 404 "
                "Not Found</d:status></d:response>"
            )

        def _report(self) -> bytes:
            objects = standin.calendars.get(self.path, [])
            return _multistatus(
                *(
                    _response(
                        f"{self.path}{index}.ics",
                        f"<c:calendar-data>{escape(item)}</c:calendar-data>",
                    )
                    for index, item in enumerate(objects)
                )
            )

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    if certificate is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*certificate)
        # The handshake runs on the first read in the handler's thread, not on accept.
        server.socket = context.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False
        )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    scheme = "http" if certificate is None else "https"
    standin.url = f"{scheme}://127.0.0.1:{server.server_port}"
    try:
        yield standin
    finally:
        server.shutdown()
        server.server_close()
