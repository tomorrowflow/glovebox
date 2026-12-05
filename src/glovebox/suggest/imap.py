"""Mail events over IMAP: who the operator wrote to (Sent) and who wrote back (INBOX).

The sidecar logs in with the operator's own app password, in the credentials file format of the
gate's IMAP accounts, and sends only these commands: `LOGIN`, `LIST (SPECIAL-USE)` to find the
Sent folder, `EXAMINE` (never `SELECT`), `UID SEARCH SINCE`, `UID FETCH` of
`BODY.PEEK[HEADER.FIELDS (...)]` and `INTERNALDATE`, and `LOGOUT`. No body, subject, flag or
other header is ever asked for, and nothing is stored, copied or changed on the server. The
gate's `imapmail` command set is a different one and stays as it is.
"""

import imaplib
import re
import ssl
import sys
import time
from datetime import UTC, datetime, timedelta, timezone
from email import message_from_bytes
from email.utils import getaddresses
from typing import Any

from glovebox.credentials import CredentialsError, read_credentials
from glovebox.imapmail import Location, location_of, location_problem, login_of
from glovebox.label_import import address_identity
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import Event, SourceRead, SuggestError

CHANNEL = "imap"
CONNECT_TIMEOUT_SECONDS = 60
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
INTERNAL_DATE = re.compile(
    rb'INTERNALDATE "\s*(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d\d):(\d\d):(\d\d) ([+-])(\d\d)(\d\d)"'
)
UID = re.compile(rb"\bUID (\d+)")
SPECIAL_USE_LIST = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$', re.DOTALL)
# A SEARCH answer is one line of every UID in the window: a mailbox of 100,000 messages is more
# than imaplib's default line limit.
imaplib._MAXLINE = 16 * 1024 * 1024  # type: ignore[attr-defined]


class _NoCapabilityRequest:
    """imaplib asks `CAPABILITY` after the greeting. The sidecar's command set has no place for
    it, and nothing here depends on the answer."""

    capabilities: tuple[str, ...]

    def _get_capabilities(self) -> None:
        self.capabilities = ("IMAP4REV1",)


class _Plain(_NoCapabilityRequest, imaplib.IMAP4):
    pass


class _Tls(_NoCapabilityRequest, imaplib.IMAP4_SSL):
    pass


def check(source: SourceConfig) -> None:
    """Raises SuggestError if the source's entry in the config is not usable as written."""
    for key in ("source", "credentials"):
        if not isinstance(source.options.get(key), str) or not source.options[key]:
            raise SuggestError(f"an imap source needs `{key}`")
    problem = location_problem(str(source.options["source"]))
    if problem is not None:
        raise SuggestError(problem)


def read_events(source: SourceConfig, since: datetime) -> SourceRead:
    started = time.monotonic()
    check(source)
    location = location_of(str(source.options["source"]))
    try:
        secret = read_credentials(source.path("credentials"))
    except CredentialsError as error:
        raise SuggestError(str(error)) from None
    login = login_of(secret)
    if login is None:
        raise SuggestError(
            "the credentials file holds the user name on its first line and the password "
            "on the second"
        )
    events: list[Event] = []
    try:
        connection = _connect(location)
        try:
            connection.login(login.username, login.password.reveal())
            sent = _sent_folder(connection)
            events += _events(connection, sent, since, "To Cc", "sent")
            events += _events(connection, "INBOX", since, "From", "received")
        finally:
            _close(connection)
    except (imaplib.IMAP4.error, OSError, ValueError):
        raise SuggestError("the IMAP server could not be read") from None
    return SourceRead(CHANNEL, events, time.monotonic() - started)


def _connect(location: Location) -> imaplib.IMAP4:
    if location.tls:
        return _Tls(
            location.host,
            location.port,
            ssl_context=ssl.create_default_context(),
            timeout=CONNECT_TIMEOUT_SECONDS,
        )
    return _Plain(location.host, location.port, timeout=CONNECT_TIMEOUT_SECONDS)


def _close(connection: imaplib.IMAP4) -> None:
    try:
        connection.logout()
    except (imaplib.IMAP4.error, OSError):
        pass  # the read is over either way


def _sent_folder(connection: imaplib.IMAP4) -> str:
    """The folder the server marks `\\Sent` (RFC 6154), as the server spells it."""
    typ, data = connection.list('(SPECIAL-USE) ""', '"*"')
    for entry in data if typ == "OK" else ():
        text = entry[0] + entry[1] if isinstance(entry, tuple) else entry
        found = SPECIAL_USE_LIST.match(text or b"")
        if found is not None and b"\\sent" in found.group("flags").lower().split():
            return _folder_name(found.group("name"))
    raise SuggestError("the server names no Sent folder")


def _folder_name(raw: bytes) -> str:
    name = raw.strip()
    if name.startswith(b'"') and name.endswith(b'"'):
        name = name[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
    return name.decode("ascii", "replace")


def _events(
    connection: imaplib.IMAP4, folder: str, since: datetime, fields: str, direction: str
) -> list[Event]:
    quoted = '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'
    typ, _ = connection.select(quoted, readonly=True)  # sends `EXAMINE`
    if typ != "OK":
        raise SuggestError("a folder could not be opened")
    day = since - timedelta(days=1)  # SINCE compares dates in the server's zone
    typ, found = connection.uid(
        "SEARCH", "SINCE", f"{day.day}-{MONTHS[day.month - 1]}-{day.year}"
    )
    uids = (found[0] or b"").split() if typ == "OK" else []
    if not uids:
        return []
    typ, data = connection.uid(
        "FETCH", b",".join(uids).decode(), f"(INTERNALDATE BODY.PEEK[HEADER.FIELDS ({fields})])"
    )
    events = []
    for when, header in _fetched(data):
        if when < since:
            continue
        message = message_from_bytes(header)
        addresses = getaddresses([str(value) for name in fields.split() for value in message.get_all(name, [])])
        for _, address in addresses:
            identity, _ = address_identity(address)
            if identity is not None:
                events.append(Event(identity, CHANNEL, direction, when))  # type: ignore[arg-type]
    return events


def _fetched(data: list[Any]) -> list[tuple[datetime, bytes]]:
    """The time and the header block of every message of a fetch answer."""
    found: list[tuple[datetime, bytes]] = []
    when: datetime | None = None
    header = b""
    for entry in data:
        text = entry[0] if isinstance(entry, tuple) else entry
        if isinstance(entry, tuple):
            header = entry[1]
        stamp = INTERNAL_DATE.search(text or b"")
        if stamp is not None:
            when = _time_of(stamp)
        if when is not None and isinstance(entry, tuple):
            found.append((when, header))
            when = None
    return found


def _time_of(stamp: re.Match[bytes]) -> datetime:
    day, month, year, hour, minute, second, sign, zone_hours, zone_minutes = stamp.groups()
    offset = timedelta(hours=int(zone_hours), minutes=int(zone_minutes))
    zone = timezone(-offset if sign == b"-" else offset)
    local = datetime(
        int(year),
        MONTHS.index(month.decode().title()) + 1,
        int(day),
        int(hour),
        int(minute),
        int(second),
        tzinfo=zone,
    )
    return local.astimezone(UTC)


def progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
