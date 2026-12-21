"""Mail events from Office 365 over Microsoft Graph: who the operator wrote to (Sent Items) and
who wrote back (Inbox), read as metadata only.

The sidecar signs in for itself: its login is a file of its own, made with `glovebox o365-login
--credentials FILE`, and it is never the file of one of the gate's accounts. The gate rewrites
its login at every token refresh, because Microsoft rotates refresh tokens, so a second process
that refreshed from the same file could end the gate's session. The sidecar refuses a file that
is any account's `credentials_file` in the gate's database (read through a connection that cannot
write) and writes refreshed tokens back only to its own. Token handling, including the refusal
of a token that could write, is `glovebox.o365`'s.

Only `toRecipients`, `ccRecipients`, `sentDateTime`, `from` and `receivedDateTime` are ever
selected; `body`, `bodyPreview` and `subject` are never requested. `from` and the recipients are
whole address objects, so Graph's answer can hold a display name (`emailAddress.name`) beside each
address: `_addresses_of` takes the `address` and nothing else, and the name is discarded. A `429`
or `503` is waited out as its `Retry-After` says. The events of a message are those of
`suggest.mail`.
"""

import http.client
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Collection, Iterator, Mapping
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from glovebox.credentials import CredentialsError, read_credentials
from glovebox.o365 import (
    GRAPH_URL,
    MAX_PAGE_BYTES,
    Login,
    LoginError,
    Session,
    next_page,
    remember,
    utc_text,
)
from glovebox.sources import (
    BLOCKED_HTTP_STATUSES,
    NoRedirects,
    SourceBlocked,
    SourceError,
    parse_received,
)
from glovebox.suggest.config import SourceConfig
from glovebox.suggest.events import SourceRead, SuggestError
from glovebox.suggest.mail import Mail, distinct, events_of

CHANNEL = "o365"
PAGE_SIZE = 1000
REQUEST_TIMEOUT_SECONDS = 60
# Always Microsoft's Graph: no config key moves it. Only a test replaces it, for its stand-in.
GRAPH_BASE = GRAPH_URL
# A throttled or unavailable Graph is asked again this many times, never before the `Retry-After`
# it names (a number of seconds), or `DEFAULT_PAUSE_SECONDS` after if it names none that can be
# read. A wait of more than `MAX_PAUSE_SECONDS` is not waited for: the source fails instead.
MAX_RETRIES = 3
DEFAULT_PAUSE_SECONDS = 5.0
MAX_PAUSE_SECONDS = 300.0
RETRY_STATUSES = frozenset({429, 503})
WHOLE_SECONDS = re.compile(r"\d+")
SENT_PATH = "/me/mailFolders/sentitems/messages"
INBOX_PATH = "/me/mailFolders/inbox/messages"


class WaitTooLong(SourceError):
    """Graph asked for a longer wait than `MAX_PAUSE_SECONDS`."""


def pause(seconds: float) -> None:
    time.sleep(seconds)


def check(source: SourceConfig) -> None:
    """Raises SuggestError if the source's entry in the config is not usable as written."""
    source.path("credentials")
    if "source" in source.options:
        # The login's token goes only to Microsoft's Graph, wherever a config might point.
        raise SuggestError("an o365 source reads Microsoft Graph only: remove its `source`")


def gate_login_files(gate_db: Path) -> list[Path]:
    """Every credentials file of the gate's accounts, from its database opened read-only."""
    try:
        with closing(sqlite3.connect(f"{gate_db.absolute().as_uri()}?mode=ro", uri=True)) as db:
            rows = db.execute(
                "select credentials_file from accounts where credentials_file is not null"
            ).fetchall()
    except sqlite3.Error:
        raise SuggestError("the gate database cannot be read: check `gate_db`") from None
    return [Path(os.path.expanduser(str(file))) for (file,) in rows]


def is_gate_login(path: Path, gate_files: Collection[Path]) -> bool:
    """Whether `path` is one of the gate's login files, by name (a symlink followed) or as the
    same file on disk."""
    return any(_same_file(path, gate) for gate in gate_files)


def _same_file(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return os.path.realpath(first) == os.path.realpath(second)


def read_events(
    source: SourceConfig,
    since: datetime,
    gate_files: Collection[Path],
) -> SourceRead:
    """The events of the source since `since`, of every address: which are on a card is decided
    when the events are ranked. `gate_files` are the login files of the gate's accounts, which
    the sidecar must not use. The entry has passed `check`."""
    started = time.monotonic()
    credentials = source.path("credentials")
    if is_gate_login(credentials, gate_files):
        raise SuggestError("that login file is the gate's: sign in again into a file of its own")
    try:
        login = Login.parse(read_credentials(credentials))
    except CredentialsError as error:
        raise SuggestError(str(error)) from None
    except LoginError:
        raise SuggestError(
            "that file is not a Microsoft login: make it with `glovebox o365-login`"
        ) from None
    try:
        session = Session(login)
        events = []
        try:
            fields = ("toRecipients", "ccRecipients")
            for mail in _mail(GRAPH_BASE, session, SENT_PATH, fields, "sentDateTime", since):
                events += events_of(mail, CHANNEL, "sent")
            inbox = _mail(GRAPH_BASE, session, INBOX_PATH, ("from",), "receivedDateTime", since)
            for mail in inbox:
                events += events_of(mail, CHANNEL, "received")
        finally:
            remember(credentials, session)  # the token may have been refreshed while reading
    except SourceBlocked:
        raise SuggestError(
            "Microsoft refused the login: sign in again with `glovebox o365-login`"
        ) from None
    except WaitTooLong:
        raise SuggestError(
            "Microsoft Graph asked for a longer wait than the sidecar waits for"
        ) from None
    except Exception:  # MSAL raises whatever its HTTP and parsing layers do
        raise SuggestError("Microsoft Graph could not be read") from None
    return SourceRead(CHANNEL, events, time.monotonic() - started)


def _mail(
    base: str,
    session: Session,
    path: str,
    people: tuple[str, ...],
    time_field: str,
    since: datetime,
) -> Iterator[Mail]:
    """The messages of one folder from `since` on, page after page, each with the session's
    current token (a long read outlasts one). `people` names the address fields to select:
    nothing but them and the time is ever asked for."""
    url = (
        f"{base}{path}?$select={','.join((*people, time_field))}"
        f"&$filter={quote(f'{time_field} ge {utc_text(since)}')}&$top={PAGE_SIZE}"
    )
    origin = urlsplit(base)[:2]
    page: str | None = url
    while page is not None:
        document = _get(page, session.access_token())
        messages = document.get("value")
        if not isinstance(messages, list):
            raise SourceError
        for message in messages:
            mail = _mail_of(message, people, time_field)
            if mail is not None:
                yield mail
        page = next_page(document, origin)


def _mail_of(message: object, fields: tuple[str, ...], time_field: str) -> Mail | None:
    if not isinstance(message, Mapping):
        return None
    when = parse_received(message.get(time_field))
    if when is None:
        return None
    addresses = [a for field in fields for a in _addresses_of(message.get(field))]
    return Mail(when, distinct(addresses))


def _addresses_of(value: object) -> list[str]:
    """The addresses of a recipient list (`[{"emailAddress": {"address": ...}}]`) or of one
    sender (`{"emailAddress": {...}}`). The `name` beside an address, which Graph may send, is
    never taken."""
    entries = value if isinstance(value, list) else [value]
    found = []
    for entry in entries:
        mailbox = entry.get("emailAddress") if isinstance(entry, Mapping) else None
        address = mailbox.get("address") if isinstance(mailbox, Mapping) else None
        if isinstance(address, str):
            found.append(address)
    return found


def _get(url: str, token: str) -> Mapping[str, object]:
    """One `GET` of a Graph URL: the JSON object it answers with. A `429` or `503` is asked
    again after the pause it names, up to `MAX_RETRIES` times.

    Raises SourceBlocked if Graph refuses the token and SourceError for any other failure.
    """
    request = urllib.request.Request(url, method="GET")
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects)
    for attempt in range(MAX_RETRIES + 1):
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                data = response.read(MAX_PAGE_BYTES + 1)
            document = json.loads(data) if len(data) <= MAX_PAGE_BYTES else None
        except urllib.error.HTTPError as error:
            retry_after = error.headers.get("Retry-After")
            error.close()
            if error.code in RETRY_STATUSES and attempt < MAX_RETRIES:
                pause(_pause_of(retry_after))
                continue
            if error.code in BLOCKED_HTTP_STATUSES:
                raise SourceBlocked from None
            raise SourceError from None
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            raise SourceError from None
        if not isinstance(document, Mapping):
            raise SourceError
        return document
    raise SourceError


def _pause_of(retry_after: str | None) -> float:
    """The seconds `Retry-After` asks for, or the default if it says none that can be read (a
    date is not read: Graph sends seconds).

    Raises WaitTooLong if it asks for more than `MAX_PAUSE_SECONDS`.
    """
    if retry_after is None or WHOLE_SECONDS.fullmatch(retry_after.strip()) is None:
        return DEFAULT_PAUSE_SECONDS
    seconds = float(retry_after)
    if seconds > MAX_PAUSE_SECONDS:
        raise WaitTooLong
    return seconds
