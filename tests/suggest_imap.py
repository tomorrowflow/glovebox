"""A fake IMAP server for the sidecar's `imap` source (GLB-1.55).

It keeps a list of folders, each with the messages a test gives it, and speaks only the part of
IMAP the sidecar is allowed to use: `LOGIN`, `CAPABILITY`, `LIST`, `EXAMINE`, `UID SEARCH SINCE`,
`UID FETCH` of `BODY.PEEK[HEADER.FIELDS (...)]` and `INTERNALDATE`, and `LOGOUT`. It records
every command it receives, whatever it is, and what a fetch asked for, so that "the sidecar
sends nothing else" is a fact about commands. A command it does not know, `SELECT` and `STORE`
included, is answered `NO` and still recorded; a fetch of anything but header fields and the
date is answered with the message's body, which holds a sentinel, so that a test can prove no
body was ever taken in.
"""

import re
import socketserver
import ssl
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from tests.imap_standin import MONTHS, tokens

USER = "operator@sidecar.test"
PASSWORD = "app-password-0123456789"
BODY_SENTINEL = "SENTINEL-BODY-TEXT-51c2"
HEADER_ITEM = re.compile(r"^BODY\.PEEK\[HEADER\.FIELDS \((?P<fields>[A-Za-z ]+)\)\]$", re.I)


@dataclass
class Message:
    uid: int
    received: datetime  # the INTERNALDATE
    headers: Mapping[str, str]  # `To`, `Cc`, `From` as the sender wrote them


@dataclass
class Folder:
    name: str
    messages: list[Message] = field(default_factory=list)
    special_use: str | None = None  # `\Sent`
    flags: str | None = None  # the flags as the server sends them, whatever they are
    quoted: bool = True  # whether the server puts the name in quotes


class FakeImap:
    """The server's state: its folders and what it was asked."""

    def __init__(self, folders: Sequence[Folder], user: str = USER, password: str = PASSWORD):
        self.folders = list(folders)
        self.user = user
        self.password = password
        self.port = 0
        self.scheme = "imap"
        # as `CAPABILITY` answers them; `None` for a server that answers it `BAD`
        self.capabilities: str | None = "IMAP4rev1 SPECIAL-USE"
        self.refuse_selection = False  # `BAD Parse Error` to `LIST (SPECIAL-USE)`, as iCloud does
        # Some servers answer the date after the header block of a fetch, not before it.
        self.date_last = False
        self.commands: list[str] = []  # the verb of every command, `UID FETCH` as one
        self.listed: list[str] = []  # the arguments of every `LIST`
        self.examined: list[str] = []
        self.fetches: list[tuple[str, int]] = []  # (folder, UIDs asked for) of every fetch
        self.fetch_items: list[str] = []  # the data items of every fetch

    @property
    def url(self) -> str:
        return f"{self.scheme}://127.0.0.1:{self.port}"

    def folder(self, name: str) -> Folder | None:
        return next((folder for folder in self.folders if folder.name == name), None)


def message(
    uid: int,
    received: datetime,
    *,
    to: Sequence[str] = (),
    cc: Sequence[str] = (),
    sender: str = "",
) -> Message:
    headers = {
        name: ", ".join(values)
        for name, values in (("To", to), ("Cc", cc), ("From", [sender] if sender else []))
        if values
    }
    return Message(uid, received, headers)


def internal_date(when: datetime) -> bytes:
    stamp = f"{when.day:02d}-{MONTHS[when.month - 1]}-{when.year} {when:%H:%M:%S} +0000"
    return b'INTERNALDATE "' + stamp.encode() + b'"'


def uids_of(text: str) -> set[int]:
    """The UIDs of a set such as `1,5:7`."""
    wanted: set[int] = set()
    for part in text.split(","):
        low, _, high = part.partition(":")
        wanted.update(range(int(low), int(high or low) + 1))
    return wanted


def header_block(item: Message, fields: Sequence[str]) -> bytes:
    lines = [f"{name}: {item.headers[name]}" for name in fields if name in item.headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


class Handler(socketserver.StreamRequestHandler):
    server: Any

    def send(self, *lines: bytes) -> None:
        self.wfile.write(b"".join(line + b"\r\n" for line in lines))
        self.wfile.flush()

    def handle(self) -> None:
        fake: FakeImap = self.server.fake
        self.send(b"* OK ready")
        authenticated = False
        examined: Folder | None = None
        while True:
            raw = self.rfile.readline(65536)
            if not raw:
                return
            tag, _, rest = raw.decode("utf-8", "replace").rstrip("\r\n").partition(" ")
            verb, _, arguments = rest.partition(" ")
            verb = verb.upper()
            if verb == "UID":
                sub, _, arguments = arguments.partition(" ")
                verb = f"UID {sub.upper()}"
            fake.commands.append(verb)
            reply = tag.encode()
            if verb == "LOGOUT":
                self.send(b"* BYE bye", reply + b" OK done")
                return
            if verb == "LOGIN":
                if tokens(arguments) != [fake.user, fake.password]:
                    self.send(reply + b" NO [AUTHENTICATIONFAILED] refused")
                else:
                    authenticated = True
                    self.send(reply + b" OK logged in")
            elif not authenticated:
                self.send(reply + b" BAD login first")
            elif verb == "CAPABILITY" and fake.capabilities is None:
                self.send(reply + b" BAD not understood")
            elif verb == "CAPABILITY" and fake.capabilities is not None:
                self.send(b"* CAPABILITY " + fake.capabilities.encode(), reply + b" OK done")
            elif verb == "LIST":
                fake.listed.append(arguments)
                self.list_folders(tag, arguments)
            elif verb == "EXAMINE":
                examined = fake.folder(tokens(arguments)[0])
                if examined is None:
                    self.send(reply + b" NO no such folder")
                else:
                    fake.examined.append(examined.name)
                    self.send(
                        b"* %d EXISTS" % len(examined.messages),
                        b"* OK [UIDVALIDITY 7001] ok",
                        reply + b" OK [READ-ONLY] done",
                    )
            elif verb == "UID SEARCH" and examined is not None:
                self.search(tag, arguments, examined)
            elif verb == "UID FETCH" and examined is not None:
                self.fetch(tag, arguments, examined)
            else:
                self.send(reply + b" NO not allowed")

    def list_folders(self, tag: str, arguments: str) -> None:
        fake: FakeImap = self.server.fake
        special_only = arguments.upper().startswith("(SPECIAL-USE)")
        if special_only and fake.refuse_selection:
            self.send(tag.encode() + b" BAD Parse Error")
            return
        lines = []
        for folder in fake.folders:
            if special_only and folder.special_use is None:
                continue  # RFC 6154: the selection option lists only the folders with a use
            attributes = folder.flags
            if attributes is None:
                attributes = f"\\HasNoChildren {folder.special_use or ''}".strip()
            name = f'"{folder.name}"' if folder.quoted else folder.name
            lines.append(f'* LIST ({attributes}) "/" {name}'.encode())
        self.send(*lines, tag.encode() + b" OK done")

    def search(self, tag: str, arguments: str, folder: Folder) -> None:
        since = re.fullmatch(r"SINCE (\d{1,2})-(\w{3})-(\d{4})", arguments.strip(), re.IGNORECASE)
        if since is None:
            self.send(tag.encode() + b" BAD only SINCE is understood")
            return
        day, month, year = since.groups()
        limit = datetime(int(year), MONTHS.index(month.title()) + 1, int(day), tzinfo=UTC)
        found = sorted(m.uid for m in folder.messages if m.received >= limit)
        numbers = b" ".join(b"%d" % uid for uid in found)
        self.send(b"* SEARCH " + numbers, tag.encode() + b" OK done")

    def fetch(self, tag: str, arguments: str, folder: Folder) -> None:
        fake: FakeImap = self.server.fake
        numbers, _, wanted = arguments.partition(" ")
        items = re.findall(r"BODY\.PEEK\[[^\]]*\]|[A-Za-z0-9.]+", wanted.strip("()"))
        fake.fetch_items.extend(items)
        wanted_uids = uids_of(numbers)
        chosen = [m for m in folder.messages if m.uid in wanted_uids]
        fake.fetches.append((folder.name, len(chosen)))
        for position, item in enumerate(chosen, start=1):
            parts = [b"UID %d" % item.uid]
            for requested in items:
                header = HEADER_ITEM.match(requested)
                if requested.upper() == "INTERNALDATE":
                    parts.append(internal_date(item.received))
                elif header is not None:
                    fields = header.group("fields")
                    block = header_block(item, [name.title() for name in fields.split()])
                    parts.append(
                        b"BODY[HEADER.FIELDS (%s)] {%d}\r\n%s"
                        % (fields.encode(), len(block), block)
                    )
                elif requested.upper() != "UID":  # a body, or what a sidecar may not ask for
                    body = BODY_SENTINEL.encode()
                    parts.append(b"BODY[] {%d}\r\n%s" % (len(body), body))
            if fake.date_last:
                parts.sort(key=lambda part: part.startswith(b"INTERNALDATE"))
            self.wfile.write(b"* %d FETCH (" % position + b" ".join(parts) + b")\r\n")
        self.wfile.flush()
        self.send(tag.encode() + b" OK done")


@contextmanager
def imap_serving(
    folders: Sequence[Folder],
    certificate: tuple[Path, Path] | None = None,
    **credentials: str,
) -> Iterator[FakeImap]:
    """The fake on a free loopback port; with a `certificate` (certificate file, key file) it
    speaks TLS from the first byte, as an `imaps` server does."""
    fake = FakeImap(folders, **credentials)
    context = None
    if certificate is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*certificate)
        fake.scheme = "imaps"

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

        def get_request(self) -> tuple[Any, Any]:
            connection, address = super().get_request()
            if context is not None:
                # The handshake happens in the handler's thread, at its first read or write.
                connection = context.wrap_socket(
                    connection, server_side=True, do_handshake_on_connect=False
                )
            return connection, address

    server = Server(("127.0.0.1", 0), Handler)
    cast(Any, server).fake = fake
    fake.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
