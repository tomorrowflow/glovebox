"""Source adapters: the only code that sees raw upstream structure.

An adapter fetches one account's mail or messenger conversations and hands the gate
normalized records. A record holds the upstream keys the handle registry needs and the few
values that become permitted fields; subjects, names, group names, recipients, reactions,
quotes, previews, filenames, media types and every other upstream value are never read out
of the document (ADR 0004). The one exception is an item's text, its subject and body or its
message text and caption: it is read so that the quarantined classifier can judge it, held in
memory for that, and never stored, logged or served.
"""

import http.client
import ipaddress
import json
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from pathlib import Path
from typing import Final, Literal, Protocol, cast, get_args
from urllib.parse import urlsplit

from glovebox import chatdb, imapmail, whatsappdb
from glovebox.credentials import Secret, read_credentials

ReadStatus = Literal["read", "unread", "unknown"]
MAILBOX_ORG_KIND: Final = "mailbox_org_mail"
MAILBOX_ORG_CALENDAR_KIND: Final = "mailbox_org_calendar"
IMAP_KIND: Final = "imap"
# The kinds read over IMAP, by the one reader in `glovebox.imapmail`.
IMAP_MAIL_KINDS: Final = (MAILBOX_ORG_KIND, IMAP_KIND)
# The kinds read by the CalDAV reader (`glovebox.davcalendar`): one implementation under two
# names, `caldav` for any server and `mailbox_org_calendar` for mailbox.org's.
CALDAV_KINDS: Final = (MAILBOX_ORG_CALENDAR_KIND, "caldav")
SourceKind = Literal[
    "fixture_mail",
    "fixture_messenger",
    "imessage",
    "signal",
    "whatsapp",
    "fixture_calendar",
    "o365_mail",
    "o365_calendar",
    "mailbox_org_mail",
    "mailbox_org_calendar",
    "imap",
    "caldav",
]
# Who stops a write to the source. `provider`: the access method cannot write at all, so the
# gate could not write if it tried. `gateway`: the access method could write and the gate has
# no code path that does (ADR 0003). The two Office 365 sources are the ones whose credential
# cannot write (`docs/o365.md`, `docs/office365-calendar.md`); an IMAP login, mailbox.org's
# and iCloud's included, can.
ReadOnlyEnforcement = Literal["gateway", "provider"]
# How fresh and complete an account's data is. `current`: the last sync read the whole
# source. `incomplete`: it did, but some items could not be understood and are missing.
# `stale`: the last sync failed, so the data is from an earlier one. `blocked`: the last
# sync failed because access is not granted.
SyncStatus = Literal["current", "stale", "incomplete", "blocked"]
SOURCE_KINDS: tuple[str, ...] = get_args(SourceKind)
# The kinds whose account is a calendar, read by the calendar tools; every other kind is
# mail or messenger items, read by the item tools.
CALENDAR_KINDS: frozenset[str] = frozenset({"fixture_calendar", "o365_calendar", *CALDAV_KINDS})
# The kinds whose items are chat messages, whose reads hand over the whole window with its text
# and thread, so that the earlier messages of an item's thread are already in hand
# (`glovebox.thread_context`).
MESSENGER_KINDS: frozenset[str] = frozenset({"fixture_messenger", "imessage", "whatsapp", "signal"})
READ_ONLY_ENFORCEMENT: dict[str, ReadOnlyEnforcement] = {
    **dict.fromkeys(SOURCE_KINDS, "gateway"),
    "o365_mail": "provider",
    "o365_calendar": "provider",
}
# Kinds whose account must name a credentials file. The fixture kinds, the iMessage source (a
# local file, or a stand-in that asks for none) and the Signal source (a bridge on this host,
# or the stand-in) need none.
CREDENTIALS_REQUIRED: frozenset[str] = frozenset(
    {"o365_mail", "o365_calendar", *IMAP_MAIL_KINDS, *CALDAV_KINDS}
)
HTTP_SCHEMES = ("http", "https")
IMAP_SCHEMES = ("imap", "imaps")

# The keys of the messenger document that carry the operator's own messages: a message with
# `from_me: true` is one (it is never an item), and `outgoing_included: true` at the top says
# the source delivers them, which is what lets an item be `answered` `no` and not `unknown`.
# `outgoing_gaps` lists the spans (`from`, `to`) in which it cannot vouch for having all of them:
# an item whose later time is in a gap is `unknown` unless a message shows it answered. The
# `text` of such a message, if it has one, is read by the classifier for a promise.
FROM_ME: Final = "from_me"
OUTGOING_INCLUDED: Final = "outgoing_included"
OUTGOING_GAPS: Final = "outgoing_gaps"
# More gaps than this are no list worth reading: the whole window is then one gap. The Signal
# bridge names at most half as many (`signal_bridge.MAX_GAPS`), so its own list is always read.
MAX_OUTGOING_GAPS = 100

MAX_DOCUMENT_BYTES = 4 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 10
MAX_TEXT_CHARS = 16_000  # what the classifier is shown of one item; the rest is cut off

# HTTP statuses that mean access to the source is not granted, as opposed to it being down.
BLOCKED_HTTP_STATUSES = frozenset({401, 403})


class SourceError(Exception):
    """The source could not be read or understood. It carries no detail on purpose:
    anything an upstream said stays out of exceptions, logs and responses."""


class SourceBlocked(SourceError):
    """The source refused access: credentials or permissions are missing, not the network."""


@dataclass(frozen=True)
class SourceItem:
    """One mail or messenger item as the gate keeps it: upstream keys and values that map to
    permitted fields."""

    upstream_id: str
    sender_key: str
    thread_key: str  # a mail thread, or a messenger conversation
    received: datetime  # UTC, truncated to the minute
    read_status: ReadStatus
    has_attachments: bool
    # What an operator's contact label may name: a messenger's sender ID, or the mailbox
    # address of a mail sender. None for a sender that has no such identity (a From that holds
    # a display name and no address), which no label can name; `sender_key` still tells such
    # senders apart for the handle.
    contact_key: str | None = None
    # The subject and body, for the classifier only. Kept out of repr so that an item that
    # ends up in a log line or a traceback does not carry it.
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class SourceOutgoing:
    """One message of the operator, as the gate keeps it: where and when, never what. Only
    `answered` and the commitments are derived from it; it is never an item. `text` is for the
    classifier alone, as an item's is: a source hands it over with the message and nothing keeps
    it. None where the source gave none, or the message has none.

    A source that does not hand over text with every read (mail: its bodies are read apart from
    a read, by the background worker) names a message by `key`, its upstream ID, so that the
    commitment a read stores for it is the one the worker finds again with the text
    (`Store.prepare_mailbox`). A message with a `key` and no `text` is a commitment that waits
    for it. `answers` is false for a message that starts a thread: it answers none, and is here
    for its commitment alone."""

    thread_key: str  # the same key the thread of an incoming item has
    sent: datetime  # UTC; the store keeps the minute
    text: str | None = field(default=None, repr=False)
    key: str | None = None
    answers: bool = True


@dataclass(frozen=True)
class SourceGap:
    """A span in which the source cannot vouch for having every message of the operator. An end
    that is None is the end of the window, a start that is None its start."""

    start: datetime | None
    end: datetime | None


WHOLE_WINDOW = SourceGap(None, None)


@dataclass(frozen=True)
class SourceMailbox:
    account_key: str
    items: list[SourceItem]
    skipped: int = 0  # items that could not be understood and were left out
    # Items the gate already holds and the source did not hand over again, by upstream ID: only
    # their read status, as the source has it now.
    refreshed: dict[str, ReadStatus] = field(default_factory=dict)
    # The operator's own messages of the window. None: the source does not deliver them, so
    # nothing can be said of whether an item was answered (`unknown`), which is not the same as
    # an empty list (`no`, for every item).
    outgoing: list[SourceOutgoing] | None = None
    # Where those messages are known to be incomplete (a bridge that was not listening, a row
    # that could not be read, a cap): there an item with no message after it is not `no`.
    outgoing_gaps: list[SourceGap] = field(default_factory=list)
    # The source delivers them but could not read them this time (a mailbox whose Sent folder is
    # refused for a moment): `outgoing` is None, as for a source that delivers none, but what is
    # stored of their commitments is kept and not dropped, so that a read that fails does not
    # have the window read again at the next one.
    outgoing_unread: bool = False


class SourceIncomplete(SourceError):
    """A read failed after it had fetched part of the account. What it fetched is in `mailbox`,
    for the gate to keep, so that the next read continues where this one stopped. As an outage
    for the account, it is no more than that: the account is `stale`."""

    def __init__(self, mailbox: SourceMailbox) -> None:
        super().__init__()
        self.mailbox = mailbox


class ItemSource(Protocol):
    kind: SourceKind

    def fetch(self, since: datetime, now: datetime) -> SourceMailbox:
        """Fetch the account's recent items. `since` (UTC) is the start of the retrieval
        window: a source may leave out anything older, and the gate drops it anyway. `now`
        is the gate's clock, for a source that judges its own freshness.

        Raises SourceBlocked if access is not granted and SourceError for any other
        failure, never anything with detail.
        """
        ...


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is a failure: a request that carries a credential must not be sent on."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


class DocumentReader:
    """A JSON document, read from a file or from a stand-in or bridge over HTTP, and the way
    an unreadable one is told apart from one that refuses access. Over HTTP the one request
    is a GET of the location, carrying the bearer token if there is one and any `headers`."""

    def __init__(
        self,
        location: Path | str,
        bearer: Secret | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._location = location
        self._bearer = bearer
        self._headers = headers or {}

    def read_document[T](self, parse: Callable[[object], T]) -> T:
        """The document as `parse` makes of it. Raises SourceBlocked if access is not
        granted and SourceError for any other failure, never anything with detail."""
        try:
            return parse(json.loads(self._read()))
        except SourceError:
            raise
        except urllib.error.HTTPError as error:
            error.close()
            if error.code in BLOCKED_HTTP_STATUSES:
                raise SourceBlocked from None
            raise SourceError from None
        except PermissionError:
            raise SourceBlocked from None
        except (
            OSError,
            ValueError,  # includes bad JSON and bad UTF-8
            RecursionError,
            urllib.error.URLError,
            http.client.HTTPException,
        ):
            raise SourceError from None

    def _read(self) -> bytes:
        if isinstance(self._location, Path):
            with self._location.open("rb") as handle:
                data = handle.read(MAX_DOCUMENT_BYTES + 1)
        else:
            request = urllib.request.Request(
                self._location, headers=dict(self._headers), method="GET"
            )
            if self._bearer is not None:
                if not bearer_may_travel(self._location):
                    raise SourceBlocked
                request.add_header("Authorization", f"Bearer {self._bearer.reveal()}")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects)
            with opener.open(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
                data = response.read(MAX_DOCUMENT_BYTES + 1)
        if len(data) > MAX_DOCUMENT_BYTES:
            raise SourceError
        return data


class FixtureSource(DocumentReader, ABC):
    """An item source that reads a document. A subclass names the kind and parses the
    document into a mailbox."""

    kind: SourceKind

    @abstractmethod
    def parse(self, document: object) -> SourceMailbox: ...

    def fetch(self, since: datetime, now: datetime) -> SourceMailbox:
        return self.read_document(self.parse)


class FixtureMailSource(FixtureSource):
    """Mail from a fixture document.

    The document has the shape the stand-ins serve: an `account` and a list of
    `messages`. Each message needs `id`, `from` and `received`; `thread`, `read` and
    `attachments` are optional. A message that cannot be understood is skipped and
    counted.
    """

    kind: SourceKind = "fixture_mail"

    def parse(self, document: object) -> SourceMailbox:
        return parse_mailbox(document)


class FixtureMessengerSource(FixtureSource):
    """Messenger conversations from a fixture document: the pattern of the live messengers.

    The document has the shape the messenger stand-ins serve: an `account` and a list of
    `conversations`. A conversation needs an `id` and its `messages`, direct or group alike;
    its other keys (participants, names, topics) are never read. A message needs `from` and
    `sent`; `id`, `read`, `media`, `text` and `caption` are optional. A conversation or
    message that cannot be understood is skipped and counted.
    """

    kind: SourceKind = "fixture_messenger"

    def parse(self, document: object) -> SourceMailbox:
        return parse_conversations(document)


def is_loopback(location: str) -> bool:
    """Whether an http(s) location is on this host."""
    host = urlsplit(location).hostname
    if host == "localhost":
        return True
    try:
        return host is not None and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def bearer_may_travel(location: str) -> bool:
    """A bridge token goes only over TLS or to this host, never in clear across a network."""
    return urlsplit(location).scheme == "https" or is_loopback(location)


# The Signal bridge's notice of arrivals (GLB-5.03, `glovebox.arrival`): a GET of this path with
# `after=N&wait=S` is answered with the bridge's count of arrivals once it differs from N, or
# after at most `S` seconds, and never more than this many.
NOTICE_PATH: Final = "/arrivals"
MAX_NOTICE_WAIT_SECONDS: Final = 25


def bridge_problem(location: str, has_credentials: bool) -> str | None:
    """Why a bridge at this http(s) location may not be used, in fixed text, or None.

    A bridge on another host is a separate device: the connection to it is authenticated
    (ADR 0004, ticket 19), so it needs a credentials file holding its bearer token, and the
    token goes only over TLS. Only the stand-in and a bridge on this host may go without.
    """
    if is_loopback(location):
        return None
    if not has_credentials:
        return "a bridge on another host needs --credentials, a file holding its bearer token"
    if not bearer_may_travel(location):
        return "the bridge token is sent only over https or to this host: use an https source"
    return None


def store_item(
    upstream_id: str,
    sender: str,
    chat: str,
    received: datetime,
    read_status: ReadStatus,
    has_attachments: bool,
    text: str,
) -> SourceItem | None:
    """One message of a device's local store as an item, or None if it has no usable sender."""
    sender_key = chat_sender_key_of(sender)
    if sender_key is None:
        return None
    return SourceItem(
        upstream_id=upstream_id,
        sender_key=sender_key,
        thread_key=chat,
        received=received.replace(second=0, microsecond=0),
        read_status=read_status,
        has_attachments=has_attachments,
        contact_key=sender_key,
        text=text[:MAX_TEXT_CHARS],
    )


def outgoing_text(text: str) -> str | None:
    """The text of a message of the operator as the classifier is shown it: cut to the limit,
    and None for a message that has none."""
    return text[:MAX_TEXT_CHARS] or None


def store_mailbox(
    account_key: str,
    candidates: Iterable[SourceItem | None],
    skipped: int,
    sent: Iterable[SourceOutgoing],
    sent_gap_end: datetime | None,
) -> SourceMailbox:
    """The items of a local store, the first of any repeated ID kept; a None is counted. `sent`
    is every message of the operator the store holds: a local store always delivers them, except
    those it could not place or fit, which leave the window up to `sent_gap_end` in doubt."""
    items: dict[str, SourceItem] = {}
    for item in candidates:
        if item is None:
            skipped += 1
        else:
            items.setdefault(item.upstream_id, item)
    return SourceMailbox(
        account_key=account_key,
        items=list(items.values()),
        skipped=skipped,
        outgoing=list(dict.fromkeys(sent)),
        outgoing_gaps=[] if sent_gap_end is None else [SourceGap(None, sent_gap_end)],
    )


class LocalOrBridgeSource(FixtureSource, ABC):
    """A messenger read from the device's own store or from a bridge.

    A file location is the store, read in place and read-only; a subclass says how. An
    http(s) location is a bridge, such as the test tier's stand-in, that answers a GET with
    the messenger document of `FixtureMessengerSource`; the account's credentials file, if
    it has one, holds the bearer token the bridge asks for. Only received messages are
    items: the operator's own, reactions and system messages are not.
    """

    def __init__(
        self,
        location: Path | str,
        bearer: Secret | None = None,
        max_silence: timedelta | None = None,
    ) -> None:
        super().__init__(location, bearer)
        # For the local store only: a bridge answers for its own freshness.
        self._max_silence = max_silence

    def parse(self, document: object) -> SourceMailbox:
        return parse_conversations(document)

    def fetch(self, since: datetime, now: datetime) -> SourceMailbox:
        if isinstance(self._location, Path):
            return self._read_store(self._location, since, now)
        if bridge_problem(self._location, self._bearer is not None) is not None:
            # Also enforced when the account is added; this holds if the stored source or
            # credentials changed since. Nothing is sent: access is not granted.
            raise SourceBlocked
        return super().fetch(since, now)

    @abstractmethod
    def _read_store(self, path: Path, since: datetime, now: datetime) -> SourceMailbox: ...


class WhatsAppSource(LocalOrBridgeSource):
    """WhatsApp conversations, from a bridge's store directory or from a bridge.

    A directory location is the store of a whatsmeow bridge, read in place and read-only; see
    `glovebox.whatsappdb`. The bridge keeps no read state, so every item is `unknown`.
    """

    kind: SourceKind = "whatsapp"

    def _read_store(self, path: Path, since: datetime, now: datetime) -> SourceMailbox:
        try:
            found = whatsappdb.read_messages(path, since, now=now, max_silence=self._max_silence)
        except chatdb.ChatDbBlocked:
            raise SourceBlocked from None
        except chatdb.ChatDbError:
            raise SourceError from None
        return store_mailbox(
            self.kind,
            (
                store_item(
                    f"{message.chat}\0{message.id}",
                    message.sender,
                    message.chat,
                    message.received,
                    "unknown",
                    message.has_attachments,
                    message.text,
                )
                for message in found.messages
            ),
            found.skipped,
            [SourceOutgoing(sent.chat, sent.sent, outgoing_text(sent.text)) for sent in found.sent],
            found.sent_gap_end,
        )


class IMessageSource(LocalOrBridgeSource):
    """iMessage conversations, from the Messages database or from a bridge.

    A file location is the Messages database (`chat.db`); see `glovebox.chatdb`.
    """

    kind: SourceKind = "imessage"

    def _read_store(self, path: Path, since: datetime, now: datetime) -> SourceMailbox:
        try:
            found = chatdb.read_messages(path, since, now=now, max_silence=self._max_silence)
        except chatdb.ChatDbBlocked:
            raise SourceBlocked from None
        except chatdb.ChatDbError:
            raise SourceError from None
        return store_mailbox(
            self.kind,
            (
                store_item(
                    message.guid,
                    message.sender,
                    message.chat,
                    message.received,
                    read_status_of(message.is_read),
                    message.has_attachments,
                    message.text,
                )
                for message in found.messages
            ),
            found.skipped,
            [SourceOutgoing(sent.chat, sent.sent, outgoing_text(sent.text)) for sent in found.sent],
            found.sent_gap_end,
        )


class SignalSource(FixtureSource):
    """Signal conversations, from the Signal bridge (`glovebox.signal_bridge`) or its stand-in.

    The source is the bridge's http(s) address. The bridge answers a GET with the messenger
    document of `FixtureMessengerSource`, one conversation per Signal chat, and holds the
    linked session and the local history; a bridge on another host is authenticated like the
    iMessage one. A bridge answers 403 for a session that was lost or never linked, which is
    `blocked`; any other failure is `stale`. Signal has no read state to give, so every item
    is `unknown`.
    """

    kind: SourceKind = "signal"

    def parse(self, document: object) -> SourceMailbox:
        return parse_conversations(document)

    def fetch(self, since: datetime, now: datetime) -> SourceMailbox:
        if not isinstance(self._location, str):
            raise SourceError
        if bridge_problem(self._location, self._bearer is not None) is not None:
            # Also enforced when the account is added; this holds if the stored source or
            # credentials changed since. Nothing is sent: access is not granted.
            raise SourceBlocked
        return super().fetch(since, now)


class ImapMailSource:
    """The operator's inbox on an IMAP server (mailbox.org, or any IMAPS server under the
    `imap` kind, iCloud's for one), read and never changed; see `glovebox.imapmail`.

    The source is `imaps://imap.mailbox.org` or `imaps://imap.mail.me.com`; the credentials
    file holds the login, the user name on the first line and the password on the second.
    The window is read incrementally: a message `known` says the gate holds is not fetched
    again, only its read status, and the text of the others is fetched and none is kept. A read
    that fails part way raises `SourceIncomplete` with what it fetched.

    The operator's messages of the Sent folder come with the minute, the thread and the key of
    each, and no text. Only a source given `settled` (the keys of those whose commitment is made)
    reads their text, and then reads nothing else: the worker's read of the messages that wait.
    """

    def __init__(
        self,
        kind: SourceKind,
        source: str,
        credentials: Secret,
        deadline: timedelta = imapmail.DEFAULT_READ_DEADLINE,
        known: imapmail.KnownKeys = imapmail.no_keys,
        with_outgoing: bool = True,
        settled: imapmail.KnownKeys | None = None,
    ) -> None:
        self.kind = kind
        self._source = source
        self._credentials = credentials
        self._deadline = deadline
        self._known = known
        self._with_outgoing = with_outgoing
        self._settled = settled

    def fetch(self, since: datetime, now: datetime) -> SourceMailbox:
        try:
            login = imapmail.login_of(self._credentials)
            if login is None:
                raise SourceBlocked
            location = imapmail.location_of(self._source)
            found = imapmail.read_inbox(
                location,
                login,
                since,
                self._deadline,
                self._known,
                self._with_outgoing,
                self._settled,
            )
        except imapmail.MailboxBlocked:
            raise SourceBlocked from None
        except imapmail.IncompleteRead as incomplete:
            raise SourceIncomplete(self._mailbox_of(incomplete.read)) from None
        except imapmail.MailboxError:
            raise SourceError from None
        return self._mailbox_of(found)

    def _mailbox_of(self, found: imapmail.InboxRead) -> SourceMailbox:
        items: dict[str, SourceItem] = {}
        skipped = found.skipped
        for message in found.messages:
            sender_key = sender_key_of(message.sender)
            if sender_key is None:
                skipped += 1
                continue
            items.setdefault(
                message.key,
                SourceItem(
                    upstream_id=message.key,
                    sender_key=sender_key,
                    thread_key=message.thread,
                    received=message.received.replace(second=0, microsecond=0),
                    read_status="read" if message.read else "unread",
                    has_attachments=message.has_attachments,
                    contact_key=mailbox_address_of(sender_key),
                    text=message.text[:MAX_TEXT_CHARS],
                ),
            )
        refreshed: dict[str, ReadStatus] = {
            key: "read" if read else "unread" for key, read in found.refreshed.items()
        }
        outgoing = None
        gaps: list[SourceGap] = []
        if found.sent is not None:
            outgoing = list(
                dict.fromkeys(
                    entry for reply in found.sent.messages for entry in _entries_of(reply)
                )
            )
            gaps = [WHOLE_WINDOW] if found.sent.unplaced else []
        return SourceMailbox(
            self.kind,
            list(items.values()),
            skipped,
            refreshed,
            outgoing,
            gaps,
            outgoing_unread=self._with_outgoing and outgoing is None,
        )


def _entries_of(reply: imapmail.SentMessage) -> Iterator[SourceOutgoing]:
    """A message of the operator's Sent folder as outgoing messages: first as itself, in its own
    thread, with its key and text, and then once more under each other thread id it names, the
    thread of the message it answers being among them (see `imapmail._threads_named`). A message
    that names none starts a thread and answers none."""
    text = None if reply.text is None else outgoing_text(reply.text)
    yield SourceOutgoing(reply.thread, reply.sent, text, reply.key, answers=bool(reply.threads))
    for thread in reply.threads:
        if thread != reply.thread:
            yield SourceOutgoing(thread, reply.sent)


def parse_conversations(document: object) -> SourceMailbox:
    if not isinstance(document, Mapping):
        raise SourceError
    account = document.get("account")
    conversations = document.get("conversations")
    if not isinstance(account, str) or not account or not isinstance(conversations, list):
        raise SourceError
    items: dict[str, SourceItem] = {}
    own: dict[SourceOutgoing, None] = {}
    unplaced = False
    skipped = 0
    for conversation in conversations:
        key = conversation.get("id") if isinstance(conversation, Mapping) else None
        messages = conversation.get("messages") if isinstance(conversation, Mapping) else None
        if not isinstance(key, str) or not key or not isinstance(messages, list):
            # What a conversation held cannot be told, so it counts for what it declared, and
            # some of it may have been the operator's.
            skipped += len(messages) if isinstance(messages, list) else 1
            unplaced = True
            continue
        repeats: dict[tuple[object, object], int] = {}
        for message in messages:
            direction = message.get(FROM_ME, False) if isinstance(message, Mapping) else False
            if direction is False:
                item = parse_chat_message(key, message, repeats)
                if item is None:
                    skipped += 1
                    # One that names a sender other than the operator was not theirs; one that
                    # names none (an empty placeholder, a value that is no message) may have been.
                    if (
                        not isinstance(message, Mapping)
                        or chat_sender_key_of(message.get("from")) is None
                    ):
                        unplaced = True
                elif item.upstream_id not in items:
                    items[item.upstream_id] = item
                continue
            # The operator's own message: only where and when. A flag that is not a real
            # boolean does not establish that the message was received, so it is skipped.
            # It may have answered an item, so the window is then in doubt.
            sent = parse_received(message.get("sent")) if direction is True else None
            if sent is None:
                skipped += 1
                unplaced = True
            else:
                own[SourceOutgoing(key, sent, outgoing_text(chat_text_of(message)))] = None
    included = document.get(OUTGOING_INCLUDED) is True
    gaps = parse_gaps(document.get(OUTGOING_GAPS)) if included else []
    return SourceMailbox(
        account_key=account,
        items=list(items.values()),
        skipped=skipped,
        outgoing=list(own) if included else None,
        outgoing_gaps=[*gaps, WHOLE_WINDOW] if unplaced else gaps,
    )


def parse_gaps(value: object) -> list[SourceGap]:
    """The gaps a document names. A list that is not one, has too many entries or holds one that
    cannot be read is not trusted to name where the messages are missing: the whole window is then
    in doubt."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_OUTGOING_GAPS:
        return [WHOLE_WINDOW]
    gaps: list[SourceGap] = []
    for entry in value:
        start = parse_received(entry.get("from")) if isinstance(entry, Mapping) else None
        end = parse_received(entry.get("to")) if isinstance(entry, Mapping) else None
        if start is None or end is None:
            return [WHOLE_WINDOW]
        gaps.append(SourceGap(start, end))
    return gaps


def parse_chat_message(
    conversation: str, message: object, repeats: dict[tuple[object, object], int]
) -> SourceItem | None:
    """One message of a conversation. A message without an ID is keyed by who sent it and
    when, and by how many alike came before it, so that it keeps its handle."""
    if not isinstance(message, Mapping):
        return None
    sent = message.get("sent")
    received = parse_received(sent)
    sender_key = chat_sender_key_of(message.get("from"))
    if received is None or sender_key is None:
        return None
    message_id = message.get("id")
    if isinstance(message_id, str) and message_id:
        upstream_id = f"{conversation}\0{message_id}"
    else:
        position = (sender_key, sent)
        repeat = repeats.get(position, 0)
        repeats[position] = repeat + 1
        upstream_id = f"{conversation}\0{sender_key}\0{sent}\0{repeat}"
    media = message.get("media")
    return SourceItem(
        upstream_id=upstream_id,
        sender_key=sender_key,
        thread_key=conversation,
        received=received,
        read_status=read_status_of(message.get("read")),
        # Presence only: what the media is, and what it is called, is never read.
        has_attachments=isinstance(media, list) and len(media) > 0,
        contact_key=sender_key,
        text=chat_text_of(message),
    )


def chat_text_of(message: Mapping[str, object]) -> str:
    """The message text and caption, those of them that are strings, cut to the limit."""
    parts = [
        part
        for part in (message.get("text"), message.get("caption"))
        if isinstance(part, str) and part
    ]
    return "\n\n".join(parts)[:MAX_TEXT_CHARS]


def chat_sender_key_of(sender: object) -> str | None:
    """A sender's account-local identifier (a number or an address), lowercased, so that
    one participant is one sender."""
    if not isinstance(sender, str):
        return None
    return sender.strip().lower() or None


def parse_mailbox(document: object) -> SourceMailbox:
    if not isinstance(document, Mapping):
        raise SourceError
    account = document.get("account")
    messages = document.get("messages")
    if not isinstance(account, str) or not account or not isinstance(messages, list):
        raise SourceError
    items: dict[str, SourceItem] = {}
    skipped = 0
    for message in messages:
        item = parse_message(message)
        if item is None:
            skipped += 1
        elif item.upstream_id not in items:
            items[item.upstream_id] = item
    return SourceMailbox(account_key=account, items=list(items.values()), skipped=skipped)


def parse_message(message: object) -> SourceItem | None:
    if not isinstance(message, Mapping):
        return None
    upstream_id = message.get("id")
    sender = message.get("from")
    received = parse_received(message.get("received"))
    if not isinstance(upstream_id, str) or not upstream_id or received is None:
        return None
    sender_key = sender_key_of(sender)
    if sender_key is None:
        return None
    thread = message.get("thread")
    read = message.get("read")
    attachments = message.get("attachments")
    return SourceItem(
        upstream_id=upstream_id,
        sender_key=sender_key,
        thread_key=thread if isinstance(thread, str) and thread else upstream_id,
        received=received,
        read_status=read_status_of(read),
        has_attachments=isinstance(attachments, list) and len(attachments) > 0,
        contact_key=mailbox_address_of(sender_key),
        text=text_of(message),
    )


def text_of(message: Mapping[str, object]) -> str:
    """The subject and body, those of them that are strings, cut to the classifier's limit."""
    parts = [
        part for part in (message.get("subject"), message.get("body")) if isinstance(part, str)
    ]
    return "\n\n".join(parts)[:MAX_TEXT_CHARS]


def read_status_of(read: object) -> ReadStatus:
    """Only a real boolean names a status; anything else the source put there is unknown."""
    if isinstance(read, bool):
        return "read" if read else "unread"
    return "unknown"


def sender_key_of(sender: object) -> str | None:
    """The address of a From value, lowercased, so one address is one sender."""
    if not isinstance(sender, str):
        return None
    address = parseaddr(sender)[1] or sender
    key = address.strip().lower()
    return key or None


def mailbox_address_of(sender_key: str) -> str | None:
    """The mailbox address the parser reads in a mail sender key, else None.

    `sender_key_of` falls back to the text of a From that holds no address, and the address
    parser takes a bare display name for one, so the key alone does not say whether the mail
    named a mailbox: a contact label may name only one that does. A mailbox is a local part
    and a domain; the local part is a quoted string (which may hold spaces, as in
    `"a b"@x.test`) or has no space or quote of its own.
    """
    address = parseaddr(sender_key)[1].strip()
    local, at, domain = address.rpartition("@")
    quoted_local = len(local) > 2 and local.startswith('"') and local.endswith('"')
    plain_local = bool(local) and not any(c.isspace() or c == '"' for c in local)
    has_domain = bool(at and domain) and not any(c.isspace() for c in domain)
    return address if has_domain and (quoted_local or plain_local) else None


def parse_received(value: object) -> datetime | None:
    """A timezone-aware ISO 8601 time as UTC at minute precision, else None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(UTC).replace(second=0, microsecond=0)
    except (ValueError, OverflowError):
        return None


FIXTURE_SOURCES: dict[str, type[FixtureSource]] = {
    "fixture_mail": FixtureMailSource,
    "fixture_messenger": FixtureMessengerSource,
    "imessage": IMessageSource,
    "signal": SignalSource,
    "whatsapp": WhatsAppSource,
}
# Kinds that send their credentials, as a bearer token, to the HTTP source they read.
BEARER_KINDS: frozenset[str] = frozenset({"imessage", "signal", "whatsapp"})


def arrival_files(kind: str, location: str) -> list[Path] | None:
    """The files that change when a message arrives in a messenger's own local store, or None
    where the source is not one (a bridge, a stand-in, a mail account).

    They are only looked at for their size and time, never opened (ADR 0003, 0004): the store
    itself, its write-ahead log (a commit reaches the log before the store, and a running
    Messages or wacli leaves it there for long), and, for WhatsApp, the marker of a revoked
    session, which turns the account `blocked` without a message.
    """
    if urlsplit(location).scheme in HTTP_SCHEMES:
        return None
    path = Path(location)
    if kind == "imessage":
        return [path, path.with_name(f"{path.name}-wal")]
    if kind == "whatsapp":
        histories = [layout.history_file for layout in (whatsappdb.WACLI, whatsappdb.WHATSAPP_MCP)]
        names = [name for history in histories for name in (history, f"{history}-wal")]
        if whatsappdb.WACLI.revoked_marker is not None:
            names.append(whatsappdb.WACLI.revoked_marker)
        return [path / name for name in names]
    return None


def open_source(
    kind: str,
    location: str,
    credentials: Path | None,
    imessage_max_silence: timedelta | None = None,
    mailbox_read_deadline: timedelta = imapmail.DEFAULT_READ_DEADLINE,
    whatsapp_max_silence: timedelta | None = None,
    known: imapmail.KnownKeys = imapmail.no_keys,
    with_outgoing: bool = True,
    settled: imapmail.KnownKeys | None = None,
) -> ItemSource:
    """The adapter for one account, once its credentials file has passed the mode check.

    `imessage_max_silence` is the setting of the iMessage source alone, `whatsapp_max_silence`
    that of the WhatsApp source, and `mailbox_read_deadline` and `known` (the IMAP messages the
    gate holds) those of the IMAP sources. A mail source reads the operator's messages (the Sent
    folder, Sent Items) unless `with_outgoing` is false, as it is for a caller that stores none,
    without their text. With `settled` (which of some Sent messages' keys have their commitment
    made) it reads the text of the others and nothing else, as the worker needs it to read them
    for a promise; no other kind looks at it.
    Raises CredentialsError, which carries no detail, if the file cannot be used.
    """
    secret = read_credentials(credentials) if credentials is not None else None
    if kind in IMAP_MAIL_KINDS:
        if secret is None:
            raise SourceBlocked
        return ImapMailSource(
            cast(SourceKind, kind),
            location,
            secret,
            mailbox_read_deadline,
            known,
            with_outgoing,
            settled,
        )
    if kind == "o365_mail":
        if secret is None or credentials is None:
            raise SourceBlocked
        # Imported late: MSAL and its HTTP library load only for an account that needs them. The
        # source reads the login itself, when it signs in: the read above was the mode check.
        from glovebox.o365 import O365MailSource

        return O365MailSource(location, credentials, with_outgoing, settled)
    adapter = FIXTURE_SOURCES.get(kind)
    if adapter is None:
        raise SourceError
    is_url = urlsplit(location).scheme in HTTP_SCHEMES
    where = location if is_url else Path(location)
    bearer = secret if is_url and kind in BEARER_KINDS else None
    if adapter is IMessageSource:
        return IMessageSource(where, bearer, imessage_max_silence)
    if adapter is WhatsAppSource:
        return WhatsAppSource(where, bearer, whatsapp_max_silence)
    return adapter(where, bearer)
