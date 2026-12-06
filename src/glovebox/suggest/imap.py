"""Mail events over IMAP: who the operator wrote to (Sent) and who wrote back (INBOX).

The sidecar logs in with the operator's own app password, in the credentials file format of the
gate's IMAP accounts, and sends only these commands: `LOGIN`, `CAPABILITY` and `LIST` (with
`(SPECIAL-USE)` where the server has it, plain otherwise) to find the Sent folder, `EXAMINE`
(never `SELECT`), `UID SEARCH SINCE`, `UID FETCH` of
`BODY.PEEK[HEADER.FIELDS (...)]` and `INTERNALDATE`, and `LOGOUT`. No body, subject, flag or
other header is ever asked for, and nothing is stored, copied or changed on the server. The
gate's `imapmail` command set is a different one and stays as it is.

The events of a message are those of `suggest.mail`; their time is the server's `INTERNALDATE`.
"""

import imaplib
import re
import ssl
import sys
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from email import message_from_bytes
from email.utils import getaddresses
from typing import Any

from glovebox.credentials import CredentialsError, read_credentials
from glovebox.imapmail import Location, location_of, location_problem, login_of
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
LIST_ENTRY = re.compile(
    rb'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>\S.*)$', re.DOTALL
)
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
    The sidecar asks once, after the login (`_has_special_use`), and nothing depends on the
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


def read_events(source: SourceConfig, since: datetime, identities: Collection[str]) -> SourceRead:
    """The events of the source since `since`, of the `identities` only: an address that is on
    no card is never kept. The entry has passed `check`."""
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
                    events += events_of(mail, CHANNEL, "sent", identities)
                for mail in _mail(connection, f"{who}, INBOX", "INBOX", since, ("From",)):
                    events += events_of(mail, CHANNEL, "received", identities)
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
    """The folder the server marks `\\Sent` (RFC 6154), as the server spells it. A server that
    has `SPECIAL-USE` is asked for the folders with a use only; one that lacks it, or refuses
    that command as iCloud does with `BAD`, is asked for all folders, and the flag is looked for
    in that list, where servers put it too."""
    sent = None
    if _has_special_use(connection):
        try:
            sent = _flagged_sent(connection, '(SPECIAL-USE) ""')
        except imaplib.IMAP4.error:
            pass  # `BAD`: this server does not know the selection option
    if sent is None:
        sent = _flagged_sent(connection, '""')
    if sent is None:
        raise SuggestError("the server names no Sent folder: set `sent_folder` in the config")
    return sent


def _has_special_use(connection: imaplib.IMAP4) -> bool:
    try:
        typ, data = connection.capability()
    except imaplib.IMAP4.error:
        return False  # a server that refuses `CAPABILITY` is read as one without the extension
    words = b" ".join(line for line in data if isinstance(line, bytes)).upper().split()
    return typ == "OK" and b"SPECIAL-USE" in words


def _flagged_sent(connection: imaplib.IMAP4, selection: str) -> str | None:
    """The name of the first mailbox of `LIST selection "*"` that carries `\\Sent`."""
    typ, data = connection.list(selection, '"*"')
    for entry in data if typ == "OK" else ():
        listed = _list_entry(entry)
        if listed is not None:
            flags, name = listed
            if b"\\sent" in (flag.lower() for flag in flags):
                return name.decode("ascii", "replace")
    return None


def _list_entry(entry: bytes | tuple[bytes, bytes] | None) -> tuple[list[bytes], bytes] | None:
    """The flags and the name of one `LIST` answer, `(\\UnMarked \\Sent) "/" Sent` or
    `(\\Sent) "/" "Sent Messages"`: any flags, the delimiter quoted or `NIL`, the name quoted or
    not. A name sent as a literal (imaplib hands it over as a pair) is not read."""
    found = LIST_ENTRY.match(entry if isinstance(entry, bytes) else b"")
    if found is None:
        return None
    name = found.group("name").strip()
    if name.startswith(b'"') and name.endswith(b'"'):
        name = name[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
    return found.group("flags").split(), name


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
