"""Read mail over IMAP (mailbox.org, iCloud, any IMAPS server), without changing the mailbox.

The gate logs in as the operator, opens the inbox with `EXAMINE` (read-only) and fetches the
messages of the retrieval window with `BODY.PEEK`, which does not set `\\Seen`. From each it
takes the sender, the thread's root message ID, the received time the server recorded
(`INTERNALDATE`, not the sender-written `Date`), the `\\Seen` flag, whether the structure
holds an attachment and the subject and body text, which goes to the quarantined classifier
and nowhere else. Recipients, names, filenames, MIME parameters and every other header are
never read out of the message (ADR 0004). Nothing is copied: the mail is read where it is.

A read is incremental. The caller says which messages of the window it already holds (`known`,
by UIDVALIDITY and UID): only their `FLAGS` are fetched again, a thousand UIDs to a command, and
the text of the others is fetched, newest first. A message does not change once it is delivered,
so what the gate stored of a known one stays true except its read state. A read that fails after
it has fetched some messages hands them on (`IncompleteRead`), so that a first read of a mailbox
too large for the time limit is continued by the next one.

After the inbox the read looks at the operator's Sent folder, for `answered` and for the
commitments. It finds the folder the way `glovebox label suggest` does (`find_sent_folder`: the
`\\Sent` flag of `LIST`, asked for with `(SPECIAL-USE)` where the server has it, never guessed
from a name), opens it with `EXAMINE` and fetches, peeking, the server's `INTERNALDATE` and the
`References`, `In-Reply-To` and `Message-ID` headers of each message of the window: the minute,
the thread ids and the message's own place in the folder (`SentMessage.key`), no body, subject
or recipient, and no message becomes an item. A Sent folder that is not marked or cannot be read
leaves `InboxRead.sent` None, and every item `unknown` for `answered`, which the inbox being
served does not change.

The text of the Sent folder is read apart from that, only by the background worker
(`read_inbox(settled=...)`): the inbox is not read, and the messages of the window that the
caller does not name as settled are fetched the way inbox messages are (`_Fetched.read`, newest
first, `BODY.PEEK`, under the same cap and the same time limit, and a read cut off hands on what
it fetched). A message whose text cannot be read, or has none, is handed over with no text.

Only these IMAP commands past login are ever sent: `CAPABILITY` and `LIST` (to find the Sent
folder), `EXAMINE`, `UID SEARCH`, `UID FETCH` with peeking items, `IDLE` and its `DONE` (only
while the gate waits for mail to arrive, `idle_inbox`, which fetches nothing), and `LOGOUT`. That is
gateway-enforced read-only: an IMAP login can also write, mailbox.org documents no read-only
credential for it (docs/mailbox-org-mail.md) and neither does iCloud (docs/imap.md), so the
protection is that the gate has no code path that sends anything else (ADR 0003).

A message is fetched whole when its `RFC822.SIZE` says it fits the cap, and only past the cap
as a range. A range that reaches past the end of a message is what iCloud mis-sizes: it adds an
`Original-recipient` header to the message and announces the literal without it, so the
library reads that header as a response and aborts. A response like that leaves the connection
unusable, so the read opens a new one and skips that one message. Only an abort while the text
is fetched counts so: the metadata of the same messages had just been answered. The text read
of a message is bounded whatever its `RFC822.SIZE` said, which a server can get wrong: while
the text is fetched no literal announced larger than the cap is taken in (`WatchedConnection.read`),
nothing of it is buffered and the connection is dropped, and the message is fetched again alone
as a range.

The IMAP library is IMAPClient. This module raises its own errors, with no detail on purpose:
what a server or a message says stays out of exceptions, logs and responses.
"""

import imaplib
import ipaddress
import logging
import math
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Any, cast
from urllib.parse import urlsplit

from imapclient import IMAPClient
from imapclient.exceptions import LoginError, ProtocolError
from imapclient.imap_utf7 import decode as decode_folder

from glovebox.credentials import Secret

# Everything IMAPClient logs would carry what the server said, and so would its imaplib
# traffic log; none of it may reach the gate's log.
logging.getLogger("imapclient").setLevel(logging.CRITICAL)

FOLDER = "INBOX"
DEFAULT_TLS_PORT = 993
PLAIN_PORT = 143
# How much of each message is fetched: enough for the headers and the text the classifier
# is shown, not the attachments.
MAX_MESSAGE_BYTES = 64 * 1024
# The messages of the window that are not stored yet are read, this many to a command, so no
# one response is unbounded; the read state of the stored ones, this many to a command.
BATCH_SIZE = 100
FLAG_BATCH_SIZE = 1000
# The most Sent messages one read of their text fetches: a backlog is taken in pieces, each
# classified before the next is fetched, so that no read is long and none holds the worker from
# an item that has come in.
SENT_TEXTS_PER_READ = 100
CONNECT_TIMEOUT_SECONDS = 10
# One read, from the name lookup to logout, is cut off after this long wherever the server stalls:
# a read that has not finished by then is an outage, never a smaller success.
DEFAULT_READ_DEADLINE = timedelta(seconds=120)
FLAG_ITEMS = ["FLAGS"]
# What is asked of a Sent message by a read: the time and the headers that name the thread it is
# in and itself, peeking. No body, subject, recipient or flag.
SENT_ITEMS = ["INTERNALDATE", "BODY.PEEK[HEADER.FIELDS (REFERENCES IN-REPLY-TO MESSAGE-ID)]"]
# A reply's thread ids kept from each end of the list it names (a long thread's list is long).
REPLY_IDS_KEPT = 8
META_ITEMS = ["FLAGS", "INTERNALDATE", "BODYSTRUCTURE", "RFC822.SIZE"]
WHOLE_BODY = ["BODY.PEEK[]"]
CAPPED_BODY = [f"BODY.PEEK[]<0.{MAX_MESSAGE_BYTES}>"]
WHOLE_BODY_KEY = b"BODY[]"
CAPPED_BODY_KEY = b"BODY[]<0>"
# What imaplib says when a server's response is not one it can read, as opposed to a connection
# that went away (`socket error: EOF`): only the first is one message's doing.
UNREADABLE_RESPONSE = "unexpected response"
SEEN_LOWER = b"\\seen"  # system flags are case-insensitive (RFC 9051, 2.3.2): compare lowercased
# Parts that are no attachment: a signature is part of a signed message, not a file.
SIGNATURE_SUBTYPES = frozenset({b"PGP-SIGNATURE", b"PKCS7-SIGNATURE", b"X-PKCS7-SIGNATURE"})
ATTACHMENT = b"ATTACHMENT"
# Where a leaf part's Content-Disposition sits in its BODYSTRUCTURE (RFC 3501, 7.4.2): after
# the size, the line count of a text part, and the envelope, structure and line count of an
# embedded message.
DISPOSITION_OF_TEXT, DISPOSITION_OF_MESSAGE, DISPOSITION_OF_OTHER = 9, 11, 8


class MailboxError(Exception):
    """The mailbox could not be read or understood. It carries no detail."""


class MailboxBlocked(MailboxError):
    """The server refused the login, or the login or the address is unusable."""


class LiteralTooLong(Exception):
    """A literal was announced larger than the connection's limit. It leaves the connection
    unusable. Not a MailboxError: `_Fetched` answers it."""


class UnreadableText(Exception):
    """The server broke the connection while sending the text of some messages. Not a
    MailboxError: `_Fetched` turns it into skips, and it never ends a read."""


@dataclass(frozen=True)
class Location:
    host: str
    port: int
    tls: bool


@dataclass(frozen=True)
class Login:
    username: str
    password: Secret = field(repr=False)


@dataclass(frozen=True)
class InboxMessage:
    key: str  # unique for the message in this mailbox, stable across reads
    sender: str  # the raw From value
    thread: str  # the message ID of the thread's root, as far as the headers say
    received: datetime  # UTC
    read: bool
    has_attachments: bool
    text: str = field(repr=False)


@dataclass(frozen=True)
class SentMessage:
    """One message of the operator's Sent folder: when the server recorded it, where it is in
    the folder, the thread it is in and the thread ids its headers name. Nothing else of it is
    kept but, for the background worker alone, its text."""

    key: str  # the folder's UIDVALIDITY and the UID: stable for the message, across reads
    sent: datetime  # UTC
    # The thread's root as an incoming message names it (`_thread_of`): the first message ID of
    # `References`, else the parent's, else the message's own, else its `key`.
    thread: str
    # The ids a reply names, for `answered`; none for a message that starts a thread.
    threads: tuple[str, ...]
    # The subject and the readable body, or None if there is none or it could not be read.
    # Only a read of the text has it.
    text: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SentRead:
    messages: list[SentMessage]
    # Messages the server listed whose time or headers could not be read. Any of them may be the
    # reply that answers an item, so there is no saying that an item has none.
    unplaced: int = 0


@dataclass(frozen=True)
class InboxRead:
    messages: list[InboxMessage]  # the messages that were fetched in full
    skipped: int = 0  # messages the server held that could not be understood, or did not fit
    # The read state of the messages the caller already had (`known`), by key: not fetched again.
    refreshed: dict[str, bool] = field(default_factory=dict)
    # The operator's messages of the window. None: they were not read, because the server marks
    # no Sent folder or it could not be read, or because the caller did not ask for them
    # (`with_outgoing=False`). A read of the text (`settled`) has only those it was not told were
    # settled, and has their text.
    sent: SentRead | None = None


class IncompleteRead(MailboxError):
    """A read failed after it had fetched some messages. They are kept in `read`, so that the
    next read can continue where this one stopped. It carries no detail of the failure."""

    def __init__(self, read: InboxRead) -> None:
        super().__init__()
        self.read = read


# Which of some message keys the caller already holds.
KnownKeys = Callable[[Sequence[str]], Collection[str]]


def no_keys(keys: Sequence[str]) -> Collection[str]:
    return ()


@dataclass
class _Fetched[T]:
    """The messages of one folder a read has fetched in full so far, and the one place that
    decides how a batch of them is read, retried and counted.

    `Session` makes the single attempts and replaces a connection a response broke; what to
    try next, which messages are already in, and which are skips is decided here. A message goes
    into `messages` the moment its text is read, in the batch and in each retry, so that a read
    that runs out of time anywhere hands on all it has read (`_Kept.read`), and a retry omits
    what is in `done`.
    """

    # Makes a message of its key, metadata and raw bytes (None if the answer held none), or None
    # if it cannot be understood.
    build: Callable[[str, dict[bytes, Any], Any], T | None]
    messages: list[T] = field(default_factory=list)
    skipped: int = 0
    done: set[int] = field(default_factory=set)  # the UIDs kept or skipped, which a retry omits

    def read(
        self, session: "Session", uids: Sequence[int], since: datetime, budget: "Budget"
    ) -> None:
        """Read `uids`, a batch at a time, into this folder's messages."""
        for start in range(0, len(uids), BATCH_SIZE):
            self._read_batch(session, uids[start : start + BATCH_SIZE], since, budget)

    def _read_batch(
        self, session: "Session", uids: Sequence[int], since: datetime, budget: "Budget"
    ) -> None:
        """Add a batch of messages, each as `build` makes it, and count those that could not be
        understood or that the server did not answer for.

        A response the library cannot take is retried a message at a time, so that one malformed
        message costs one skip and not the batch. Text that breaks the connection (iCloud's
        mis-sized literal) is retried on a new connection the same way; a connection that went
        away, or a server that cannot answer for the messages at all, is an outage and ends the
        read.
        """
        budget.check()
        try:
            answered = session.metadata(uids)
            # A message received before `since` is only counted: its text is not asked for.
            found = {uid: data for uid, data in answered.items() if not _before(data, since)}
            whole = [uid for uid, data in found.items() if _fits(data.get(b"RFC822.SIZE"))]
            self._read_texts(session, whole, True, found)
            self._read_texts(session, [uid for uid in found if uid not in whole], False, found)
            for uid, data in found.items():
                if uid not in self.done:
                    self._keep(session, uid, data, None)
        except (ProtocolError, UnreadableText):
            budget.check()  # a cut-off connection can look like a malformed response
            for uid in uids:
                if uid in self.done:
                    continue
                if len(uids) == 1:
                    self._record(uid, None)
                else:
                    self._read_batch(session, [uid], since, budget)
            return
        # Asked for, and neither answered nor left out for its time.
        self.skipped += len(uids) - len(answered)

    def _read_texts(
        self,
        session: "Session",
        uids: Sequence[int],
        whole: bool,
        found: dict[int, dict[bytes, Any]],
    ) -> None:
        """Keep the text of each of `uids` the server answers, with its metadata in `found`. A
        message fetched whole that turns out longer than its `RFC822.SIZE` said is fetched alone,
        and then as a range from the start; a range that is too long is a message the server
        cannot be read from (`UnreadableText`)."""
        if not uids:
            return
        try:
            bodies = session.texts(uids, whole)
        except LiteralTooLong:
            if not whole:
                raise UnreadableText from None
            if len(uids) > 1:  # one at a time, to find the message that is longer than said
                for one in uids:
                    self._read_texts(session, [one], True, found)
            else:
                self._read_texts(session, uids, False, found)
            return
        for uid, raw in bodies.items():
            self._keep(session, uid, found[uid], raw)

    def _keep(self, session: "Session", uid: int, data: dict[bytes, Any], raw: Any) -> None:
        self._record(uid, self.build(f"{session.validity}:{uid}", data, raw))

    def _record(self, uid: int, message: T | None) -> None:
        """Record one message the moment it is read. A message that could not be understood is a
        skip."""
        self.done.add(uid)
        if message is None:
            self.skipped += 1
        else:
            self.messages.append(message)


@dataclass
class _Kept:
    """What a read has fetched so far, which a failed read hands on."""

    inbox: _Fetched[InboxMessage] = field(default_factory=lambda: _Fetched(_message))
    sent: _Fetched[SentMessage] = field(default_factory=lambda: _Fetched(_sent_message))
    refreshed: dict[str, bool] = field(default_factory=dict)

    def read(self) -> InboxRead:
        """The read so far. Only a read of the Sent folder's text has fetched any of its
        messages in full: they are its `sent`, as far as it got."""
        fetched = self.sent.messages or self.sent.skipped
        sent = SentRead(list(self.sent.messages), self.sent.skipped) if fetched else None
        return InboxRead(list(self.inbox.messages), self.inbox.skipped, dict(self.refreshed), sent)


def is_loopback_host(host: str) -> bool:
    """Whether a host name or address is this host: `localhost`, or a loopback address."""
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def location_problem(source: str) -> str | None:
    """Why an IMAP location may not be used, in fixed text, or None.

    The login goes only over TLS (`imaps://`) or to this host (`imap://` on loopback, which
    is how the test tier's stand-in is reached), never in clear across a network.
    """
    parts = urlsplit(source)
    try:
        port = parts.port
    except ValueError:
        port = -1
    if parts.scheme not in ("imap", "imaps") or not parts.hostname or port == -1:
        return "an IMAP source is imaps://HOST or imaps://HOST:PORT"
    if parts.path not in ("", "/"):
        return "an IMAP source names a server only; the inbox is always the one that is read"
    if parts.scheme == "imap" and not is_loopback_host(parts.hostname):
        return "the login is sent only over TLS or to this host: use an imaps:// source"
    return None


def location_of(source: str) -> Location:
    """The server an IMAP source names. Raises MailboxBlocked if it may not be used."""
    if location_problem(source) is not None:
        raise MailboxBlocked
    parts = urlsplit(source)
    tls = parts.scheme == "imaps"
    assert parts.hostname is not None
    return Location(parts.hostname, parts.port or (DEFAULT_TLS_PORT if tls else PLAIN_PORT), tls)


def login_of(secret: Secret) -> Login | None:
    """The login in a credentials file: the user name on the first line, the password on the
    second. None if the file is not that."""
    lines = secret.reveal().splitlines()
    if len(lines) != 2 or not all(line.strip() for line in lines):
        return None
    return Login(lines[0].strip(), Secret(lines[1]))


LIST_ENTRY = re.compile(
    rb'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>\S.*)$', re.DOTALL
)


def find_sent_folder(connection: imaplib.IMAP4) -> str | None:
    """The folder the server marks `\\Sent` (RFC 6154), as the server spells it, or None if it
    marks none. A server that has `SPECIAL-USE` is asked for the folders with a use only; one
    that lacks it, or refuses that command as iCloud does with `BAD`, is asked for all folders,
    and the flag is looked for in that list, where servers put it too. The name is never
    guessed. Shared with `glovebox label suggest`, which finds the folder the same way."""
    sent = None
    if _has_special_use(connection):
        try:
            sent = _flagged_sent(connection, '(SPECIAL-USE) ""')
        except imaplib.IMAP4.error:
            pass  # `BAD`: this server does not know the selection option
    return sent if sent is not None else _flagged_sent(connection, '""')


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


class Budget:
    """The time one read may take, from the name lookup to the end of the logout.

    It is checked before every step, so retries and the end of the read count too. And it is
    enforced during one: the lookup and each connect attempt get only the time left, and every
    socket the read opens is watched from the moment it is connected and at the limit is shut
    down, which ends a TLS handshake, a greeting or a command that waits on a server that
    stalls or trickles bytes, where no socket timeout would. Use it as a context manager.
    """

    def __init__(self, limit: timedelta) -> None:
        self._end = time.monotonic() + limit.total_seconds()
        self._spent = threading.Event()
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._timer: threading.Timer | None = None

    def __enter__(self) -> "Budget":
        self.start()
        return self

    def __exit__(self, *exception: object) -> None:
        self.stop()

    def start(self) -> None:
        """Start the clock; `stop` ends it when the read is over."""
        self._timer = threading.Timer(max(0.0, self._end - time.monotonic()), self._expire)
        self._timer.daemon = True
        self._timer.start()

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()

    def check(self) -> None:
        """Raises MailboxError once the limit has passed."""
        if self._spent.is_set() or time.monotonic() > self._end:
            raise MailboxError

    def spent(self) -> bool:
        return self._spent.is_set()

    def remaining(self, cap: float = math.inf) -> float:
        """The seconds left, at most `cap`, for a step that must not outlast the read.
        Raises MailboxError if there are none."""
        self.check()
        return min(cap, self._end - time.monotonic())

    def watch(self, connection: socket.socket) -> None:
        """Put a socket under the clock. Raises MailboxError if the limit has passed."""
        with self._lock:
            self.check()
            self._sockets.append(connection)

    def _expire(self) -> None:
        with self._lock:
            self._spent.set()
            watched = list(self._sockets)
        for connection in watched:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed: the read has ended one way or the other


class WatchedConnection(imaplib.IMAP4):
    """The connection of one read, plain or TLS, set up under the read's clock: the name
    lookup and each connect attempt get the time left, and the socket is watched as soon as
    it is connected, before the TLS handshake and the greeting, which a server can stall or
    trickle like any other answer."""

    def __init__(
        self, host: str, port: int, context: ssl.SSLContext | None, budget: Budget
    ) -> None:
        self._context = context
        self._budget = budget
        self.literal_limit: int | None = None  # the largest literal that is taken in, if any
        super().__init__(host, port)

    def read(self, size: int) -> bytes:
        """The next `size` bytes of a literal, unless the limit says it is too long: then none
        are read, and the connection is left for `Session.reopen` to drop. What a server
        announces is all that is known of a literal before it arrives, so this is where the
        bound is: nothing past it is buffered, or received once the connection is dropped."""
        if self.literal_limit is not None and size > self.literal_limit:
            raise LiteralTooLong
        return super().read(size)

    def _create_socket(self, timeout: float | None = None) -> socket.socket:
        connection = self._reach_server()
        try:
            if self._context is not None:
                # A wrapped socket takes over the plain one's descriptor: watch the wrapped
                # one, and only then handshake.
                connection = self._context.wrap_socket(
                    connection, server_hostname=self.host, do_handshake_on_connect=False
                )
            self._budget.watch(connection)
            if isinstance(connection, ssl.SSLSocket):
                connection.do_handshake()
        except BaseException:
            connection.close()  # imaplib closes nothing of a connection that failed to open
            raise
        return connection

    def _reach_server(self) -> socket.socket:
        """A connected socket to the first address that answers, within the time left."""
        for family, kind, protocol, _, address in self._resolve():
            attempt = socket.socket(family, kind, protocol)
            try:
                attempt.settimeout(self._budget.remaining(CONNECT_TIMEOUT_SECONDS))
                attempt.connect(address)
            except OSError:
                attempt.close()  # the next address may answer
                continue
            except BaseException:
                attempt.close()
                raise
            return attempt
        raise OSError("no address answered")

    def _resolve(self) -> list[Any]:
        """The addresses of the host. The system resolver cannot be interrupted, so it runs
        on a thread that is left behind, harmlessly, if the time runs out first."""
        found: list[Any] = []

        def look() -> None:
            try:
                found.extend(socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM))
            except OSError:
                pass  # no addresses: handled as a host that does not answer

        lookup = threading.Thread(target=look, daemon=True)
        lookup.start()
        lookup.join(self._budget.remaining())
        self._budget.check()
        return found


class MailClient(IMAPClient):  # type: ignore[misc]  # the library has no type information
    """IMAPClient over a `WatchedConnection`, which is under the read's clock.

    The library builds its connection in `_create_IMAP4`, which is the one place to give it
    ours; the version is pinned exactly, and a test connects through this path.
    """

    def __init__(self, location: Location, context: ssl.SSLContext | None, budget: Budget) -> None:
        self._budget = budget
        super().__init__(
            location.host,
            location.port,
            ssl=location.tls,
            ssl_context=context,
            timeout=CONNECT_TIMEOUT_SECONDS,
        )

    def _create_IMAP4(self) -> WatchedConnection:
        # A TLS connection never goes without a context: that would be a plain one.
        context = (self.ssl_context or ssl.create_default_context()) if self.ssl else None
        return WatchedConnection(self.host, self.port, context, self._budget)

    def sent_folder(self) -> str | None:
        """The folder the server marks `\\Sent`, by the library's own connection (`LIST` and
        `CAPABILITY`, which change nothing), as the server spells it."""
        return find_sent_folder(self._imap)

    @property
    def literal_limit(self) -> int | None:
        return cast(int | None, self._imap.literal_limit)

    @literal_limit.setter
    def literal_limit(self, limit: int | None) -> None:
        self._imap.literal_limit = limit


def read_inbox(
    location: Location,
    login: Login,
    since: datetime,
    limit: timedelta = DEFAULT_READ_DEADLINE,
    known: KnownKeys = no_keys,
    with_outgoing: bool = True,
    settled: KnownKeys | None = None,
) -> InboxRead:
    """The inbox window: messages received on or after `since` (UTC), to the minute.

    A message whose key is among those `known` says it holds is not fetched: only its read
    state is, with the others of the window in flags-only fetches (`InboxRead.refreshed`). A key
    is the UIDVALIDITY and the UID, so that a renumbered mailbox has no known message. The rest
    are fetched in full, newest first. With `with_outgoing`, the Sent folder's window is read after
    the inbox, for the threads the operator replied in (`InboxRead.sent`).

    With `settled`, which says which of some Sent messages' keys need no text (the commitment of
    each is made), the inbox is not read: the Sent folder's other messages of the window are
    fetched in full, newest first, with their text (`InboxRead.sent`), and `with_outgoing` is
    not looked at.

    Raises MailboxBlocked if the server refuses the login and MailboxError for any other
    failure, including a read that takes longer than `limit`. A failure after some messages
    were fetched is an IncompleteRead, which holds them.
    """
    budget = Budget(limit)
    kept = _Kept()
    try:
        with budget:
            return _read(location, login, since, budget, known, kept, with_outgoing, settled)
    except Exception as failure:
        raise _outage(failure, budget, kept) from None


@dataclass(frozen=True)
class Idled:
    """What one `IDLE` session found out. `supported` is false if the server offers no `IDLE`
    (nothing else was done), `arrived` if a message came during the session or since `seen`,
    and `next_uid` is the inbox's `UIDNEXT` when the session ended, to be handed to the next."""

    supported: bool
    arrived: bool = False
    next_uid: int | None = None


# What an IDLE session's budget has beyond its wait: the login and the end of the session.
IDLE_MARGIN = timedelta(seconds=30)
# How long a session waits for the server before it looks at whether it is to stop.
IDLE_SLICE_SECONDS = 1.0


def idle_inbox(
    location: Location,
    login: Login,
    seen: int | None,
    limit: timedelta,
    stop: threading.Event | None = None,
) -> Idled:
    """Wait for new mail in the examined inbox: one connection, `IDLE` for at most `limit`, or
    until `stop` is set (looked at every second).

    Read-only like every other read (`EXAMINE`, never `SELECT`); `IDLE`, `DONE` and a second
    `EXAMINE` to learn `UIDNEXT` are all it adds. A session that begins with an inbox whose
    `UIDNEXT` is not `seen` has no need to wait: something arrived since the last one. Only
    new messages (`EXISTS`) count; a flag that changed is not an arrival.

    Raises MailboxBlocked if the server refuses the login and MailboxError for any other failure,
    including a session that outlasts `limit` by more than a margin.
    """
    budget = Budget(limit + IDLE_MARGIN)
    try:
        with budget:
            return _idle(location, login, seen, limit, budget, stop or threading.Event())
    except Exception as failure:
        raise _outage(failure, budget, _Kept()) from None


def _idle(
    location: Location,
    login: Login,
    seen: int | None,
    limit: timedelta,
    budget: Budget,
    stop: threading.Event,
) -> Idled:
    context = ssl.create_default_context() if location.tls else None
    with MailClient(location, context, budget) as client:
        client.login(login.username, login.password.reveal())
        if b"IDLE" not in client.capabilities():
            return Idled(supported=False)
        upcoming = _upcoming(client.select_folder(FOLDER, readonly=True))
        if seen is not None and upcoming != seen:
            return Idled(supported=True, arrived=True, next_uid=upcoming)
        client.idle()
        heard: list[Any] = []
        try:
            end = time.monotonic() + limit.total_seconds()
            while not stop.is_set() and not _exists(heard) and end > time.monotonic():
                heard += client.idle_check(timeout=min(IDLE_SLICE_SECONDS, end - time.monotonic()))
        finally:
            _, closing = client.idle_done()
        arrived = _exists([*heard, *closing])
        if arrived:
            upcoming = _upcoming(client.select_folder(FOLDER, readonly=True))
        return Idled(supported=True, arrived=arrived, next_uid=upcoming)


def _exists(responses: Sequence[Any]) -> bool:
    """Whether the server said a message came (`* N EXISTS`)."""
    return any(len(line) > 1 and line[1] == b"EXISTS" for line in responses)


def _upcoming(folder: dict[bytes, Any]) -> int | None:
    found = folder.get(b"UIDNEXT")
    return found if isinstance(found, int) else None


def _outage(failure: Exception, budget: Budget, kept: _Kept) -> MailboxError:
    """What a failed read raises. Anything but a MailboxError is the edge of the library and
    of a server: a refused or dropped connection, a timeout, a TLS failure, a response the
    library cannot parse, a structure that is nested too deeply. All are an unreadable source,
    and none may say anything more."""
    outage: MailboxError
    if isinstance(failure, MailboxError):
        outage = failure
    elif isinstance(failure, LoginError):
        # A login cut off by the time limit is a stall, not a refusal.
        outage = MailboxError() if budget.spent() else MailboxBlocked()
    else:
        outage = MailboxError()
    fetched = kept.inbox.messages or kept.sent.messages
    if fetched and not isinstance(outage, MailboxBlocked):
        return IncompleteRead(kept.read())
    return outage


class Session:
    """The read-only connection of one read: logged in, with a folder examined, the inbox to
    begin with and the Sent folder once `enter_sent` has opened it.

    A response the library cannot take leaves its connection unusable: `reopen` replaces it
    with a new one, with the same folder examined. Use it as a context manager, which logs out
    of the current connection.
    """

    def __init__(self, location: Location, login: Login, budget: Budget) -> None:
        self._location = location
        self._login = login
        self._budget = budget
        self._folder = FOLDER
        self.validity = 0
        self._client = self._open()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exception: object) -> None:
        self._client.__exit__(None, None, None)  # logs out, and closes whatever is left

    def _open(self) -> MailClient:
        self._budget.check()
        context = ssl.create_default_context() if self._location.tls else None
        client = MailClient(self._location, context, self._budget)
        try:
            client.normalise_times = False  # keep the offset the server gave
            client.login(self._login.username, self._login.password.reveal())
            validity = self._examine(client)
        except BaseException:
            client.__exit__(None, None, None)
            raise
        self.validity = validity
        return client

    def _examine(self, client: MailClient) -> int:
        """Open the session's folder read-only and return its `UIDVALIDITY`. Raises MailboxError
        if there is none, or if it is not the one this folder had before."""
        folder: dict[bytes, Any] = client.select_folder(self._folder, readonly=True)
        validity = folder.get(b"UIDVALIDITY")
        if not isinstance(validity, int) or self.validity not in (0, validity):
            raise MailboxError
        return validity

    def enter_sent(self) -> bool:
        """Examine the folder the server marks `\\Sent` instead of the inbox, which is no longer
        the open folder. False, with nothing changed, if the server marks no such folder."""
        name = self._client.sent_folder()
        if name is None:
            return False
        self._folder = decode_folder(name)
        self.validity = 0
        self.validity = self._examine(self._client)
        return True

    def reopen(self) -> None:
        try:
            self._client.shutdown()  # no logout: what it would read is what broke it
        except Exception:
            pass  # already closed
        self._client = self._open()

    def search(self, since: datetime) -> list[int]:
        # SINCE compares dates only, in the server's zone: start a day early, and let the
        # gate drop what falls outside the window.
        found: list[int] = self._client.search(["SINCE", since.date() - timedelta(days=1)])
        return sorted(found)

    def flags(self, uids: Sequence[int]) -> dict[int, bool]:
        """Whether each message the server answered for is read: a fetch of the flags and
        nothing else."""
        found: dict[int, dict[bytes, Any]] = self._client.fetch(uids, FLAG_ITEMS)
        return {uid: _is_read(data) for uid, data in found.items()}

    def sent(self, since: datetime) -> SentRead | None:
        """The operator's messages of the window, read from the folder the server marks
        `\\Sent`: the time the server recorded, the thread ids of the headers `References` and
        `In-Reply-To` and the message's own ID, nothing else, peeking. None if the server marks
        no such folder. The inbox is no longer the open folder afterwards."""
        if not self.enter_sent():
            return None
        found: list[SentMessage] = []
        unplaced = 0
        uids = self.search(since)
        for start in range(0, len(uids), FLAG_BATCH_SIZE):
            self._budget.check()
            batch = uids[start : start + FLAG_BATCH_SIZE]
            answered: dict[int, dict[bytes, Any]] = self._client.fetch(batch, SENT_ITEMS)
            unplaced += len(batch) - len(answered)
            for uid, data in answered.items():
                message = _sent_headers(f"{self.validity}:{uid}", data)
                if message is None:
                    unplaced += 1
                else:
                    found.append(message)
        return SentRead(found, unplaced)

    def metadata(self, uids: Sequence[int]) -> dict[int, dict[bytes, Any]]:
        """The flags, received time, structure and size of each message the server answers for."""
        answered: dict[int, dict[bytes, Any]] = self._client.fetch(uids, META_ITEMS)
        return answered

    def texts(self, uids: Sequence[int], whole: bool) -> dict[int, Any]:
        """One fetch of the raw text of `uids`, whole or as a range from the start, by the UIDs
        the server answers for (None for an answer that held none); which messages go whole and
        which as a range is the caller's choice (see the module's text for why not always as a
        range). No literal larger than the cap is taken in.

        Raises UnreadableText if the response broke the connection, and LiteralTooLong if a
        literal was longer than the cap, after replacing the connection either way. What to try
        then is for the caller to say.
        """
        items, key = (WHOLE_BODY, WHOLE_BODY_KEY) if whole else (CAPPED_BODY, CAPPED_BODY_KEY)
        self._client.literal_limit = MAX_MESSAGE_BYTES
        try:
            bodies: dict[int, dict[bytes, Any]] = self._client.fetch(uids, items)
        except imaplib.IMAP4.abort as failure:
            if UNREADABLE_RESPONSE not in str(failure):
                raise
            # The server answered the metadata fine and broke on the text: that is these
            # messages' doing, where a server that cannot answer anything is not.
            self.reopen()
            raise UnreadableText from None
        except LiteralTooLong:
            self.reopen()
            raise
        finally:
            self._client.literal_limit = None
        return {uid: data.get(key) for uid, data in bodies.items()}


def _fits(size: object) -> bool:
    return isinstance(size, int) and size <= MAX_MESSAGE_BYTES


def _before(data: dict[bytes, Any], since: datetime) -> bool:
    """Whether a message was received before `since`, to the minute the gate keeps it to. A
    message with no readable time is not: it is skipped when it is understood."""
    received = data.get(b"INTERNALDATE")
    return (
        isinstance(received, datetime)
        and received.tzinfo is not None
        and received < since.replace(second=0, microsecond=0)
    )


def _is_read(data: dict[bytes, Any]) -> bool:
    return any(flag.lower() == SEEN_LOWER for flag in data[b"FLAGS"])


def _read(
    location: Location,
    login: Login,
    since: datetime,
    budget: Budget,
    known: KnownKeys,
    kept: _Kept,
    with_outgoing: bool,
    settled: KnownKeys | None,
) -> InboxRead:
    with Session(location, login, budget) as session:  # logs out on the way out
        if settled is None:
            _read_inbox(session, since, budget, known, kept)
        sent = (
            _read_sent(session, since, budget, kept, settled)
            if with_outgoing or settled is not None
            else None
        )
    # A read that ran out of time on its last command, or on the logout whose failure the
    # client swallows, is no success either.
    budget.check()
    return replace(kept.read(), sent=sent)


def _read_inbox(
    session: Session, since: datetime, budget: Budget, known: KnownKeys, kept: _Kept
) -> None:
    wanted = session.search(since)
    keys = {uid: f"{session.validity}:{uid}" for uid in wanted}
    have = set(known(list(keys.values())))
    stored = [uid for uid in wanted if keys[uid] in have]
    for start in range(0, len(stored), FLAG_BATCH_SIZE):
        budget.check()
        batch = stored[start : start + FLAG_BATCH_SIZE]
        kept.refreshed.update({keys[uid]: read for uid, read in session.flags(batch).items()})
    new = [uid for uid in reversed(wanted) if keys[uid] not in have]  # the newest first
    kept.inbox.read(session, new, since, budget)


def _read_sent(
    session: Session, since: datetime, budget: Budget, kept: _Kept, settled: KnownKeys | None
) -> SentRead | None:
    """The Sent folder's window, or None if it cannot be had. Where the inbox is read this runs
    after it, and a Sent folder that is missing, refused or unreadable costs the answer to
    `answered` and the commitments only: the items are then `unknown`, which is the truth. A read
    that ran out of time is another thing, and an outage.

    With `settled`, the messages that are not are fetched in full, and a failure part way leaves
    those of them already fetched (`kept`) as its read."""
    try:
        if settled is None:
            return session.sent(since)
        if not session.enter_sent():
            return None
        _keep_sent_texts(session, since, budget, kept, settled)
        return SentRead(list(kept.sent.messages), kept.sent.skipped)
    except Exception:
        budget.check()  # raises MailboxError if the whole read's time is spent
        return kept.read().sent


def _keep_sent_texts(
    session: Session, since: datetime, budget: Budget, kept: _Kept, settled: KnownKeys
) -> None:
    """Fetch, newest first, the newest `SENT_TEXTS_PER_READ` messages of the Sent folder's window
    whose keys `settled` does not name."""
    uids = session.search(since)
    keys = {uid: f"{session.validity}:{uid}" for uid in uids}
    done = set(settled(list(keys.values())))
    new = [uid for uid in reversed(uids) if keys[uid] not in done][:SENT_TEXTS_PER_READ]
    kept.sent.read(session, new, since, budget)


def _message(key: str, data: dict[bytes, Any], raw: Any) -> InboxMessage | None:
    """One fetched message as an item, or None if it cannot be understood."""
    try:
        received = data[b"INTERNALDATE"]
        if received.tzinfo is None or not isinstance(raw, bytes):
            return None
        parsed = message_from_bytes(raw, policy=policy.default)
        assert isinstance(parsed, EmailMessage)
        sender = str(parsed["From"] or "").strip()
        if not sender:
            return None
        return InboxMessage(
            key=key,
            sender=sender,
            thread=_thread_of(parsed) or key,
            received=received.astimezone(UTC),
            read=_is_read(data),
            has_attachments=has_attachment(data[b"BODYSTRUCTURE"]),
            text=_text_of(parsed),
        )
    except Exception:
        # Whatever is wrong with this one message is its sender's doing: it is skipped.
        return None


def _sent_headers(key: str, data: dict[bytes, Any]) -> SentMessage | None:
    """One answer of the Sent fetch of headers as a message, or None if its time or its header
    block is missing or cannot be read."""
    try:
        sent = _sent_time(data)
        header = next(
            value
            for name, value in data.items()
            if name.upper().startswith(b"BODY[HEADER.FIELDS") and isinstance(value, bytes)
        )
        if sent is None:
            return None
        parsed = message_from_bytes(header, policy=policy.default)
        assert isinstance(parsed, EmailMessage)
        return SentMessage(key, sent, _thread_of(parsed) or key, _threads_named(parsed))
    except Exception:
        return None  # whatever is wrong with this message is not the gate's to explain


def _sent_message(key: str, data: dict[bytes, Any], raw: Any) -> SentMessage | None:
    """One Sent message fetched in full as a message with its text, or None if its time is
    missing or cannot be read. A message that cannot be parsed has no thread of its own and no
    text, and a text that cannot be had or holds no word is None."""
    sent = _sent_time(data)
    if sent is None:
        return None
    try:
        parsed = message_from_bytes(raw, policy=policy.default)
        assert isinstance(parsed, EmailMessage)
        thread, threads = _thread_of(parsed) or key, _threads_named(parsed)
    except Exception:
        return SentMessage(key, sent, key, ())
    try:
        text: str | None = _text_of(parsed)
    except Exception:
        text = None  # whatever is wrong with the text is not the gate's to explain
    return SentMessage(key, sent, thread, threads, text if text and text.strip() else None)


def _sent_time(data: dict[bytes, Any]) -> datetime | None:
    """When the server recorded a message, in UTC, or None if it says nothing that can be read."""
    sent = data.get(b"INTERNALDATE")
    if not isinstance(sent, datetime) or sent.tzinfo is None:
        return None
    return sent.astimezone(UTC)


def _threads_named(message: EmailMessage) -> tuple[str, ...]:
    """The thread ids a reply carries: every ID of `References` and `In-Reply-To`, of which the
    first few and the last few are kept (none for a message that starts a thread). An incoming
    message takes its thread from one of these (`_thread_of`: the first of `References`, else its
    parent, else its own ID), and a reply names the ancestors of its parent and the parent
    itself, so that the thread of whatever it answers is among them however that message's own
    headers were written."""
    named = dict.fromkeys(
        identifier
        for header in ("References", "In-Reply-To")
        for identifier in message_ids(str(message[header] or ""))
    )
    ids = list(named)
    return tuple(dict.fromkeys([*ids[:REPLY_IDS_KEPT], *ids[-REPLY_IDS_KEPT:]]))


def _thread_of(message: EmailMessage) -> str:
    """The ID of the message that started the thread: the first of its References, else the
    one it replies to, else its own."""
    for header in ("References", "In-Reply-To", "Message-ID"):
        identifier = first_message_id(str(message[header] or ""))
        if identifier is not None:
            return identifier
    return ""


# One msg-id (RFC 5322, 3.6.4): `<`, an atom or quoted-string, `@`, an atom or a domain
# literal, `>`. Folding whitespace may stand inside the brackets. An atom here is any run of
# characters that cannot end or split an ID, a little looser than a dot-atom.
_ATOM = r'[^\s<>@"()\[\]\\,;:]+'
_MESSAGE_ID = re.compile(
    rf'<\s*(?P<local>"(?:[^"\\]|\\.)*"|{_ATOM})@(?P<domain>{_ATOM}|\[[^\[\]\\\s]*\])\s*>',
    re.DOTALL,  # a quoted pair may escape a line break
)


def message_ids(header: str) -> Iterator[str]:
    """The message IDs in a header value, in order.

    IDs are found by their syntax, not by whitespace: they may stand next to each other, with
    comments between. The ID is spelled one way, its domain lowercased and its local part as it
    is, since only the domain is case-insensitive.

    The header is scanned from the left. A comment (parentheses nest, a backslash escapes) is
    skipped whole, so an ID inside it is none; and an ID is matched where it starts, so that
    parentheses within it, in a quoted local part or a domain literal, are not comments.
    """
    position, depth = 0, 0
    while position < len(header):
        char = header[position]
        if depth > 0:
            position += 1 if char != "\\" else 2  # a quoted pair is never a parenthesis
            depth += (char == "(") - (char == ")")
        elif char == "<" and (found := _MESSAGE_ID.match(header, position)):
            yield f"{found['local']}@{found['domain'].lower()}"
            position = found.end()
        else:
            depth += char == "("
            position += 1


def first_message_id(header: str) -> str | None:
    """The first message ID in a header value, or None if there is none."""
    return next(message_ids(header), None)


def has_attachment(structure: Any, related: bool = False) -> bool:
    """Whether a BODYSTRUCTURE holds a part meant as a file.

    A part is one when its disposition says `attachment`, or when it has none and is neither
    text, nor a signature, nor part of a `multipart/related` (the images of an HTML body).
    Only the disposition's type is read, never the name.
    """
    if isinstance(structure[0], list):  # a multipart: its parts, then its subtype
        inside = related or structure[1].upper() == b"RELATED"
        return any(has_attachment(part, inside) for part in structure[0])
    kind, subtype = structure[0].upper(), structure[1].upper()
    index = {b"TEXT": DISPOSITION_OF_TEXT, b"MESSAGE": DISPOSITION_OF_MESSAGE}.get(
        kind, DISPOSITION_OF_OTHER
    )
    disposition = structure[index] if len(structure) > index else None
    if disposition is not None:
        return bool(disposition[0].upper() == ATTACHMENT)
    return kind != b"TEXT" and subtype not in SIGNATURE_SUBTYPES and not related


class _Text(HTMLParser):
    """The visible text of an HTML body."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def _text_of(message: EmailMessage) -> str:
    """The subject and the readable body."""
    subject = str(message["Subject"] or "")
    body = message.get_body(preferencelist=("plain", "html"))
    content = body.get_content() if body is not None else ""
    if body is not None and body.get_content_subtype() == "html":
        extractor = _Text()
        extractor.feed(content)
        content = " ".join(extractor.parts)
    return f"{subject}\n\n{content}"
