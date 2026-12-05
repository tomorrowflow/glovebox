"""Mail events over IMAP: who the operator wrote to (Sent) and who wrote back (INBOX).

The sidecar logs in with the operator's own app password, in the credentials file format of the
gate's IMAP accounts, and sends only these commands: `LOGIN`, `LIST (SPECIAL-USE)` to find the
Sent folder, `EXAMINE` (never `SELECT`), `UID SEARCH SINCE`, `UID FETCH` of
`BODY.PEEK[HEADER.FIELDS (...)]` and `INTERNALDATE`, and `LOGOUT`. No body, subject, flag or
other header is ever asked for, and nothing is stored, copied or changed on the server. The
gate's `imapmail` command set is a different one and stays as it is.

A message in Sent gives a `sent` event to each of its recipients (`To` and `Cc`), unless it went
to more than `MAX_RECIPIENTS` people: that is a circular, not a contact. A message in INBOX
gives a `received` event for its sender. The time of an event is the server's `INTERNALDATE`.
"""

import imaplib
import re
import ssl
import sys
import time
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from email import message_from_bytes
from email.utils import getaddresses
from typing import Any, Literal

from glovebox.credentials import CredentialsError, read_credentials
from glovebox.imapmail import Location, location_of, location_problem, login_of
from glovebox.label_import import address_identity
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import Event, SourceRead, SuggestError

CHANNEL = "imap"
MAX_RECIPIENTS = 5
BATCH_SIZE = 1000  # UIDs to a fetch
CONNECT_TIMEOUT_SECONDS = 60
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
INTERNAL_DATE = re.compile(
    rb'INTERNALDATE "\s*(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d\d):(\d\d):(\d\d) ([+-])(\d\d)(\d\d)"'
)
LIST_ENTRY = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$', re.DOTALL)
# A SEARCH answer is one line holding every UID of the window: a mailbox of 100,000 messages is
# more than imaplib's default limit for a line.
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


@dataclass(frozen=True)
class Mail:
    """What one message tells: when the server got it and the distinct addresses of the header
    fields that were asked for."""

    when: datetime  # UTC
    addresses: tuple[str, ...]


def check(source: SourceConfig) -> None:
    """Raises SuggestError if the source's entry in the config is not usable as written."""
    for key in ("source", "credentials"):
        if not isinstance(source.options.get(key), str) or not source.options[key]:
            raise SuggestError(f"an imap source needs `{key}`")
    folder = source.options.get("sent_folder")
    if folder is not None and (not isinstance(folder, str) or not folder):
        raise SuggestError("`sent_folder` of an imap source is the name of a folder")
    problem = location_problem(str(source.options["source"]))
    if problem is not None:
        raise SuggestError(problem)


def read_events(source: SourceConfig, since: datetime, identities: Collection[str]) -> SourceRead:
    """The events of the source since `since`, of the `identities` only: an address that is on
    no card is never kept."""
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
    who = f"imap {source.name()}" if source.name() else "imap"
    events: list[Event] = []
    try:
        connection = _connect(location)
        try:
            try:
                connection.login(login.username, login.password.reveal())
            except imaplib.IMAP4.error:
                raise SuggestError("the server refused the login") from None
            sent = source.options.get("sent_folder") or _sent_folder(connection)
            for mail in _mail(connection, f"{who}, Sent folder", str(sent), since, ("To", "Cc")):
                if len(mail.addresses) <= MAX_RECIPIENTS:
                    events += _events(mail, "sent", identities)
            for mail in _mail(connection, f"{who}, INBOX", "INBOX", since, ("From",)):
                events += _events(mail, "received", identities)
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
        text = entry[0] + b" " + entry[1] if isinstance(entry, tuple) else entry
        found = LIST_ENTRY.match(text or b"")
        if found is not None and b"\\sent" in found.group("flags").lower().split():
            return _folder_name(found.group("name"))
    raise SuggestError("the server names no Sent folder: set `sent_folder` in the config")


def _folder_name(raw: bytes) -> str:
    name = raw.strip()
    if name.startswith(b'"') and name.endswith(b'"'):
        name = name[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
    return name.decode("ascii", "replace")


def _mail(
    connection: imaplib.IMAP4, what: str, folder: str, since: datetime, fields: tuple[str, ...]
) -> Iterator[Mail]:
    """The messages of `folder` received since `since`, a batch at a time. `what` names the
    folder in the progress lines, never its name: that is the server's text."""
    quoted = '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'
    typ, _ = connection.select(quoted, readonly=True)  # sends `EXAMINE`, not `SELECT`
    if typ != "OK":
        raise SuggestError("a folder could not be opened")
    day = since - timedelta(days=1)  # SINCE compares dates in the server's zone
    typ, found = connection.uid("SEARCH", "SINCE", f"{day.day}-{MONTHS[day.month - 1]}-{day.year}")
    uids = (found[0] or b"").split() if typ == "OK" else []
    items = f"(INTERNALDATE BODY.PEEK[HEADER.FIELDS ({' '.join(fields)})])"
    for start in range(0, len(uids), BATCH_SIZE):
        batch = uids[start : start + BATCH_SIZE]
        typ, data = connection.uid("FETCH", b",".join(batch).decode(), items)
        for when, header in _fetched(data):
            if when >= since:
                yield Mail(when, _addresses(header, fields))
        print(f"{what}: {start + len(batch)} of {len(uids)} messages", file=sys.stderr, flush=True)


def _addresses(header: bytes, fields: tuple[str, ...]) -> tuple[str, ...]:
    message = message_from_bytes(header)
    values = [str(value) for name in fields for value in message.get_all(name, [])]
    return tuple(dict.fromkeys(a.strip().lower() for _, a in getaddresses(values) if a.strip()))


def _events(
    mail: Mail, direction: Literal["sent", "received"], identities: Collection[str]
) -> list[Event]:
    found = (address_identity(address)[0] for address in mail.addresses)
    return [
        Event(i, CHANNEL, direction, mail.when) for i in found if i is not None and i in identities
    ]


def _fetched(data: list[Any]) -> list[tuple[datetime, bytes]]:
    """The time and the header block of every message of a fetch answer."""
    found: list[tuple[datetime, bytes]] = []
    when: datetime | None = None
    for entry in data:
        text = entry[0] if isinstance(entry, tuple) else entry
        stamp = INTERNAL_DATE.search(text or b"")
        if stamp is not None:
            when = _time_of(stamp)
        if when is not None and isinstance(entry, tuple):
            found.append((when, entry[1]))
            when = None
    return found


def _time_of(stamp: re.Match[bytes]) -> datetime:
    day, month, year, hour, minute, second, sign, zone_hours, zone_minutes = stamp.groups()
    offset = timedelta(hours=int(zone_hours), minutes=int(zone_minutes))
    local = datetime(
        int(year),
        MONTHS.index(month.decode().title()) + 1,
        int(day),
        int(hour),
        int(minute),
        int(second),
        tzinfo=timezone(-offset if sign == b"-" else offset),
    )
    return local.astimezone(UTC)
