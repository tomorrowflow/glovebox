"""Mail events over IMAP: who the operator wrote to (Sent) and who wrote back (INBOX).

The sidecar logs in with the operator's own app password, in the credentials file format of the
gate's IMAP accounts, and sends only these commands: `LOGIN`, `CAPABILITY` and `LIST` (with
`(SPECIAL-USE)` where the server has it, plain otherwise) to find the Sent folder, `EXAMINE`
(never `SELECT`), `UID SEARCH SINCE`, `UID FETCH` of
`BODY.PEEK[HEADER.FIELDS (...)]` and `INTERNALDATE`, and `LOGOUT`. No body, subject, flag or
other header is ever asked for, and nothing is stored, copied or changed on the server. The
gate's `imapmail` command set is a different one, but the two find the Sent folder with the
same function, `imapmail.find_sent_folder`.

The events of a message are those of `suggest.mail`; their time is the server's `INTERNALDATE`,
never the `Date` header the sender wrote, and the only fields asked for are `To`, `Cc` and `From`:
a subject and every other header are never asked for. An address field comes whole, so the server's
answer can hold a display name beside each address: `_addresses` keeps the addresses and discards
the names as it parses, and nothing else of them is used.
"""

import imaplib
import re
import ssl
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from email import message_from_bytes
from email.utils import getaddresses
from typing import Any

from glovebox.credentials import CredentialsError, read_credentials
from glovebox.imapmail import Location, find_sent_folder, location_of, location_problem, login_of
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import Event, SourceRead, SuggestError
from glovebox.suggest.mail import Mail, distinct, events_of

CHANNEL = "imap"
BATCH_SIZE = 1000  # UIDs to a fetch
SENT_FIELDS = ("To", "Cc")
CONNECT_TIMEOUT_SECONDS = 60
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
INTERNAL_DATE = re.compile(
    rb'INTERNALDATE "\s*(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d\d):(\d\d):(\d\d) ([+-])(\d\d)(\d\d)"'
)
# The answer of a fetch comes in pieces (imaplib splits it at each literal); one message's first
# piece starts with its sequence number, the pieces after it with a space or a bracket.
MESSAGE_START = re.compile(rb"^\d+ \(")
# A SEARCH answer is one line holding every UID of the window: a mailbox of 100,000 messages is
# more than imaplib's default limit for a line.
MAX_ANSWER_LINE = 16 * 1024 * 1024


@contextmanager
def _long_answer_lines() -> Iterator[None]:
    """Raise imaplib's limit for a line while this source is read, and put it back: the limit is
    the library's, shared by everything else in the process."""
    saved = imaplib._MAXLINE  # type: ignore[attr-defined]
    imaplib._MAXLINE = MAX_ANSWER_LINE  # type: ignore[attr-defined]
    try:
        yield
    finally:
        imaplib._MAXLINE = saved  # type: ignore[attr-defined]


class _NoCapabilityRequest:
    """imaplib asks `CAPABILITY` after the greeting, before the login, and keeps the answer.
    The sidecar asks once, after the login (`find_sent_folder`), and nothing depends on the
    greeting's answer."""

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
    folder = source.options.get("sent_folder")
    if folder is not None and (not isinstance(folder, str) or not folder):
        raise SuggestError("`sent_folder` of an imap source is the name of a folder")
    problem = location_problem(str(source.options["source"]))
    if problem is not None:
        raise SuggestError(problem)


def read_events(source: SourceConfig, since: datetime) -> SourceRead:
    """The events of the source since `since`, of every address: which are on a card is decided
    when the events are ranked. The entry has passed `check`."""
    started = time.monotonic()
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
    name = source.name()
    who = f"imap {name}" if name else "imap"
    events: list[Event] = []
    try:
        with _long_answer_lines():
            connection = _connect(location)
            try:
                try:
                    connection.login(login.username, login.password.reveal())
                except imaplib.IMAP4.error:
                    raise SuggestError("the server refused the login") from None
                sent = source.options.get("sent_folder") or _sent_folder(connection)
                sent_mail = _mail(connection, f"{who}, Sent folder", str(sent), since, SENT_FIELDS)
                for mail in sent_mail:
                    events += events_of(mail, CHANNEL, "sent")
                for mail in _mail(connection, f"{who}, INBOX", "INBOX", since, ("From",)):
                    events += events_of(mail, CHANNEL, "received")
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
    """The folder the server marks `\\Sent`, found as the gate finds it (`find_sent_folder`)."""
    sent = find_sent_folder(connection)
    if sent is None:
        raise SuggestError("the server names no Sent folder: set `sent_folder` in the config")
    return sent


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
    if typ != "OK":
        raise SuggestError("a folder could not be searched")
    uids = (found[0] or b"").split()
    items = f"(INTERNALDATE BODY.PEEK[HEADER.FIELDS ({' '.join(fields)})])"
    for start in range(0, len(uids), BATCH_SIZE):
        batch = uids[start : start + BATCH_SIZE]
        typ, data = connection.uid("FETCH", b",".join(batch).decode(), items)
        if typ != "OK":
            raise SuggestError("a folder could not be read")
        for when, header in _fetched(data):
            if when >= since:
                yield Mail(when, _addresses(header, fields))
        print(f"{what}: {start + len(batch)} of {len(uids)} messages", file=sys.stderr, flush=True)


def _addresses(header: bytes, fields: tuple[str, ...]) -> tuple[str, ...]:
    """The distinct addresses of the `fields` of a header block; a display name beside an address
    is parsed and dropped here."""
    message = message_from_bytes(header)
    values = [str(value) for name in fields for value in message.get_all(name, [])]
    return distinct(address for _, address in getaddresses(values))


def _fetched(data: list[Any]) -> list[tuple[datetime, bytes]]:
    """The time and the header block of every message of a fetch answer."""
    found: list[tuple[datetime, bytes]] = []
    when: datetime | None = None
    header: bytes | None = None
    for entry in data:
        text, literal = entry if isinstance(entry, tuple) else (entry, None)
        if MESSAGE_START.match(text or b""):  # `12 (UID 7 ...`: a new message
            if when is not None and header is not None:
                found.append((when, header))
            when, header = None, None
        stamp = INTERNAL_DATE.search(text or b"")
        if stamp is not None:
            when = _time_of(stamp)
        if literal is not None:
            header = literal
    if when is not None and header is not None:
        found.append((when, header))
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
