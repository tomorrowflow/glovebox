"""`glovebox label suggest` and the mail senders that are on no card (GLB-2.11).

Every test runs against both mail sources, the `imap` fake server of `tests/suggest_imap.py` and
the Microsoft stand-in of `tests/o365.py`, through one `Mailbox` that puts the same synthetic mail
into either. The command is run in this process, on a terminal or not. Every name and address is
fictional; subjects, bodies, display names and a `Date` header carry sentinels. A display name is
in the provider's answer by construction (it comes inside the address field of both sources), so
the sentinels prove non-use, not non-receipt: they must reach neither the plan, nor a search, nor
the gate's database, and the two parse tests below show a name in the input being discarded. The
clock is the pinned `tests.conftest.NOW`.
"""

import io
import re
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from glovebox.suggest import command, imap, o365
from tests.conftest import operator
from tests.suggest_fixtures import (
    NOW_AT,
    Messages,
    address_book,
    at_age,
    card,
    converse,
    sidecar_config,
)
from tests.suggest_imap import BODY_SENTINEL, Folder, Message, imap_serving, message
from tests.suggest_world import Terminal, section
from tests.test_suggest_mail import SENT, gate_db, imap_login, imap_source
from tests.test_suggest_o365 import (  # noqa: F401 (the fixtures `microsoft` needs)
    graph_queries,
    microsoft,
    o365_source,
    received_message,
    sent_message,
    sign_in,
    trusted_certificate,
)

ELLA = "ella@example.test"
PAT = "pat@sender.test"
QUIN = "quin@sender.test"
RITA = "rita@sender.test"
NAME = "SNAME-5821"  # a display name, which both sources send inside the address field
SUBJECT = "SUBJ-5821"
BODY = "BODY-5821"
OLD_DATE = "Mon, 01 Jan 1990 00:00:00 +0000"
# What the sidecar may ask a mail server for, lower-cased: the address fields and the server's date.
ALLOWED_FIELDS = {
    "from",
    "to",
    "cc",
    "internaldate",
    "torecipients",
    "ccrecipients",
    "sentdatetime",
    "receiveddatetime",
}
BULK_HIDDEN = "mail senders hidden as likely newsletters or no-reply"
BULK_LISTED = "mail senders listed as likely newsletters or no-reply"


@dataclass
class Mailbox:
    """The mail of one run: who the operator wrote to and who wrote, each `age` days before the
    clock, for whichever source `kind` is."""

    kind: str
    tmp_path: Path
    db: Path
    stack: ExitStack
    request: pytest.FixtureRequest
    written: list[tuple[int, tuple[str, ...]]] = field(default_factory=list)
    heard_from: list[tuple[int, str]] = field(default_factory=list)
    # Other sources of the config, entries as `sidecar_config` takes them, such as an iMessage one.
    others: list[dict[str, object]] = field(default_factory=list)
    _config: Path | None = None
    # What the source was asked for so far, as a set of lower-cased field names; set when served.
    _asked: Callable[[], set[str]] = set

    def wrote(self, age: int, *to: str) -> None:
        self.written.append((age, to))

    def heard(self, age: int, sender: str) -> None:
        self.heard_from.append((age, sender))

    def exchange(
        self, address: str, *, wrote: tuple[int, ...], heard: tuple[int, ...] = ()
    ) -> None:
        """`address` was written to on the days `wrote` and wrote on the days `heard`."""
        for age in wrote:
            self.wrote(age, address)
        for age in heard:
            self.heard(age, address)

    def config(self) -> Path:
        if self._config is None:
            self._config = self._serve()
        return self._config

    def _serve(self) -> Path:
        if self.kind == "imap":
            sent = [
                _decoyed(message(uid, at_age(age), to=to))
                for uid, (age, to) in enumerate(self.written, start=1)
            ]
            inbox = [
                _decoyed(message(uid, at_age(age), sender=f'"{NAME}" <{who}>'))
                for uid, (age, who) in enumerate(self.heard_from, start=1)
            ]
            fake = self.stack.enter_context(
                imap_serving([Folder("Sent", sent, special_use=SENT), Folder("INBOX", inbox)])
            )
            self._asked = lambda: _imap_fields(fake.fetch_items)
            source = imap_source(fake, imap_login(self.tmp_path))
            return sidecar_config(self.tmp_path, self.db, source, *self.others)
        stand_in = self.request.getfixturevalue("microsoft")
        stand_in.sent_messages = [
            _created_long_ago(sent_message(f"S{number}", age, list(to)))
            for number, (age, to) in enumerate(self.written)
        ]
        stand_in.messages = [
            _created_long_ago(received_message(f"R{number}", age, who))
            for number, (age, who) in enumerate(self.heard_from)
        ]
        login = sign_in(stand_in, self.tmp_path / "o365-sidecar.json")
        self._asked = lambda: _graph_fields(graph_queries(stand_in))
        return sidecar_config(self.tmp_path, self.db, o365_source(login), *self.others)

    def run(
        self,
        *cards: list[str],
        typed: str = "",
        terminal: bool = False,
        yes: bool = False,
        more: int = command.DEFAULT_MORE,
        find: str | None = None,
        include_bulk: bool = False,
    ) -> tuple[int, str]:
        """The command over this mail, with an address book of `cards` (Ella's, if none), on a
        terminal or not: its status and what it printed."""
        contacts = address_book(self.tmp_path, *(cards or (card("Ella Aaltonen", emails=(ELLA,)),)))
        out = Terminal() if terminal else io.StringIO()
        stdin = Terminal(typed) if terminal else io.StringIO(typed)
        status = command.run(
            contacts,
            self.config(),
            top=command.DEFAULT_TOP,
            region=None,
            yes=yes,
            now=NOW_AT,
            out=out,
            stdin=stdin,
            more=more,
            find=find,
            include_bulk=include_bulk,
        )
        return status, out.getvalue()

    def fields_asked(self) -> set[str]:
        """The fields of a message the source has been asked for, lower-cased."""
        return self._asked()

    def labels(self) -> list[str]:
        return operator(self.db, "label", "list").stdout.splitlines()


def _decoyed(item: Message) -> Message:
    """The message with a subject and a `Date` the server could serve and the sidecar never asks
    for."""
    item.headers = {**item.headers, "Subject": SUBJECT, "Date": OLD_DATE}
    return item


def _created_long_ago(item: dict[str, Any]) -> dict[str, Any]:
    """The Graph message with another date it could serve and the sidecar never asks for."""
    item["createdDateTime"] = "1990-01-01T00:00:00Z"
    return item


def _imap_fields(items: list[str]) -> set[str]:
    return {
        field.lower()
        for item in items
        for field in re.findall(r"[A-Za-z]+", item.replace("BODY.PEEK[HEADER.FIELDS", ""))
    }


def _graph_fields(queries: list[tuple[str, dict[str, list[str]]]]) -> set[str]:
    return {
        field.lower()
        for _, query in queries
        for value in query.get("$select", [])
        for field in value.split(",")
    }


@pytest.fixture(params=["imap", "o365"])
def mailbox(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Mailbox]:
    with ExitStack() as stack:
        yield Mailbox(request.param, tmp_path, gate_db(tmp_path), stack, request)


def lines_of(output: str) -> list[str]:
    """The lines that open a candidate of "not on a card", such as ` u1  imap pat@sender.test`."""
    return [line for line in output.splitlines() if re.match(r" u\d+  ", line)]


def test_a_sender_on_no_card_is_listed_by_its_address_and_the_servers_dates(
    mailbox: Mailbox,
) -> None:
    mailbox.exchange(PAT, wrote=(1, 2, 3), heard=(4,))
    mailbox.heard(5, RITA.upper())  # never written to: counted, not listed

    status, output = mailbox.run()

    lines = section(output)
    assert lines[0] == "not on a card (1 shown of 1):"
    assert lines[1] == f" u1  {mailbox.kind} {PAT}"
    assert lines[2].startswith("     3 contact days, last 2026-01-09, received: yes, score ")
    assert "not eligible" not in lines[2]
    assert "unmatched mail senders: 2" in output
    assert "unmatched messenger IDs: 0" in output
    assert status == 0


def test_a_sender_is_listed_with_a_contact_day_and_a_received_message_and_marked_when_not_eligible(
    mailbox: Mailbox,
) -> None:
    three, one_day, never_heard, never_wrote = (f"{n}@sender.test" for n in "abcd")
    mailbox.exchange(three, wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange(one_day, wrote=(2,), heard=(3,))
    mailbox.exchange(never_heard, wrote=(1, 2, 3, 4))
    mailbox.exchange(never_wrote, wrote=(), heard=(5,))

    _, output = mailbox.run()

    lines = section(output)
    assert lines[0] == "not on a card (2 shown of 2):"
    assert lines_of(output) == [f" u1  {mailbox.kind} {three}", f" u2  {mailbox.kind} {one_day}"]
    assert "not eligible" not in lines[2]
    assert lines[4].endswith("not eligible: 1 of 3 contact days")
    assert "unmatched mail senders: 3" in output  # never_heard has no message received


def test_an_address_on_a_card_keeps_its_person_and_a_label_or_a_skipped_card_decides_the_rest(
    mailbox: Mailbox,
) -> None:
    lena, sam = "lena@sender.test", "sam@sender.test"
    mailbox.exchange(ELLA, wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange(lena, wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange(sam, wrote=(1, 2, 3), heard=(4,))
    mailbox.heard(5, ELLA.upper())
    assert (
        operator(mailbox.db, "label", "add", "--contact", lena, "--label", "Lena Lund").returncode
        == 0
    )
    before = mailbox.labels()
    ella = card("Ella Aaltonen", emails=("Ella@Example.test",))

    _, output = mailbox.run(
        ella, card("Sam \U0001f642", emails=(sam,)), card("Lena", emails=(lena,))
    )

    assert [row for row in output.splitlines() if row.startswith("1\t")][0].split("\t")[1] == (
        "Ella Aaltonen"
    )
    assert lines_of(output) == [f" u1  {mailbox.kind} {sam}"]  # a skipped card is no person
    assert lena not in output.split("not on a card")[-1]
    assert mailbox.labels() == before  # a dry run writes nothing, and no label is touched


def test_a_display_name_in_an_address_field_is_discarded_by_both_sources() -> None:
    header = f'From: "{NAME}" <{PAT.upper()}>, "{NAME} Two" <{QUIN}>\r\n\r\n'.encode()

    assert imap._addresses(header, ("From",)) == (PAT, QUIN)
    assert o365._addresses_of({"emailAddress": {"name": NAME, "address": PAT}}) == [PAT]
    assert o365._addresses_of([{"emailAddress": {"name": NAME}}]) == []  # an address-less entry


def test_only_the_address_and_the_servers_date_are_asked_for_and_used(mailbox: Mailbox) -> None:
    mailbox.exchange(PAT, wrote=(1, 2, 3), heard=(4,))

    _, output = mailbox.run(terminal=True, typed="Pat Doe\n")

    asked = mailbox.fields_asked()
    assert "from" in asked
    assert asked <= ALLOWED_FIELDS
    assert ": 4 events dated 2026-01-06 to 2026-01-09," in output  # the server's dates
    assert "last 2026-01-09" in output  # never the `Date` the sender wrote
    stored = "\n".join(mailbox.labels())
    for sentinel in (NAME, SUBJECT, BODY, BODY_SENTINEL, "1990"):
        assert sentinel not in output
        assert sentinel not in stored
    assert [line for line in mailbox.labels() if PAT in line] == [f"{PAT}\tPat Doe"]
    _, searched = mailbox.run(find=NAME)  # a display name is not searched either
    assert lines_of(searched) == []


def test_likely_bulk_senders_are_hidden_and_the_count_is_apart_from_the_pages(
    mailbox: Mailbox,
) -> None:
    mailbox.exchange(PAT, wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange(QUIN, wrote=(1, 2, 3), heard=(4,))
    hidden = ("noreply@shop.test", "newsletter@club.test", "bounce+9@mail.mcsv.net")
    for address in hidden:
        mailbox.exchange(address, wrote=(2,), heard=(3,))
    mailbox.heard(6, "alerts@never-written.test")  # bulk, but with no contact day: not hidden

    _, output = mailbox.run(more=1)

    lines = section(output)
    assert lines[0] == "not on a card (1 shown of 2):"
    assert any(line.startswith("  1 more not shown") for line in lines)
    assert f"{BULK_HIDDEN}: 3" in output
    assert "unmatched mail senders: 6" in output
    assert not any(address in output for address in hidden)


def test_include_bulk_lists_the_hidden_senders_and_finds_a_person_among_them(
    mailbox: Mailbox,
) -> None:
    family = "news@family.test"  # a person, whose address looks like a list's
    mailbox.exchange(PAT, wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange(family, wrote=(2, 3), heard=(4,))
    mailbox.exchange("noreply@shop.test", wrote=(2,), heard=(3,))

    _, hidden = mailbox.run(find="family")
    _, listed = mailbox.run(include_bulk=True, more=2)
    _, found = mailbox.run(include_bulk=True, find="family", terminal=True, typed="Nina News\n")

    assert lines_of(hidden) == []
    assert 'hidden mail senders matching "family": 1 (--include-bulk lists them)' in hidden
    assert f"{BULK_HIDDEN}: 2" in hidden
    assert lines_of(listed) == [
        f" u1  {mailbox.kind} {PAT}",
        f" u2  {mailbox.kind} {family}",
    ]
    assert f"{BULK_LISTED}: 2" in listed and BULK_HIDDEN not in listed
    assert "     likely newsletter or no-reply (system or list address)" in listed
    assert "  1 more not shown" in listed
    assert section(found)[0] == 'not on a card, matching "family" (1 shown of 1):'
    assert lines_of(found) == [f" u1  {mailbox.kind} {family}"]
    assert mailbox.labels() == [f"{family}\tNina News"]


def test_an_address_a_messenger_recorded_too_is_no_mail_sender_and_is_never_hidden(
    mailbox: Mailbox,
) -> None:
    both = "noreply@shop.test"  # an Apple ID that looks like a no-reply address
    messages = Messages(mailbox.tmp_path / "chat.db")
    converse(messages, both, sent=[1, 2, 3], received=[4])
    mailbox.others.append({"kind": "imessage", "path": str(messages.path)})
    mailbox.exchange(both, wrote=(1,), heard=(2,))

    _, output = mailbox.run()

    assert [both in line for line in lines_of(output)] == [True]
    assert "     4 contact days, last 2026-01-09," in output  # three iMessage days and one mail day
    assert "unmatched messenger IDs: 1" in output
    assert "unmatched mail senders: 0" in output
    assert f"{BULK_HIDDEN}: 0" in output


def test_a_sender_is_named_one_line_at_a_time_and_never_in_bulk(mailbox: Mailbox) -> None:
    mailbox.exchange(PAT, wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange(ELLA, wrote=(1, 2, 3), heard=(4,))

    status, output = mailbox.run(terminal=True, typed="y\n\n")  # the bulk yes, then Enter

    assert status == 0
    assert "wrote 1 label(s)" in output  # Ella's, proposed from her card
    assert mailbox.labels() == [f"{ELLA}\tElla Aaltonen"]

    _, output = mailbox.run(terminal=True, typed="Pat Doe\n")  # Ella has her label now: no bulk
    assert "u1 pat@sender.test: label? [type a label / Enter = skip / q = stop asking]" in output
    assert "wrote 1 label(s)" in output
    assert mailbox.labels() == [f"{ELLA}\tElla Aaltonen", f"{PAT}\tPat Doe"]


def test_a_sender_is_asked_about_on_a_terminal_only_and_never_under_yes(mailbox: Mailbox) -> None:
    mailbox.exchange(PAT, wrote=(1, 2, 3), heard=(4,))

    status, piped = mailbox.run(typed="Pat Doe\n")
    _, yes = mailbox.run(terminal=True, yes=True, typed="Pat Doe\n")

    assert status == 0
    assert "no question is asked: one is asked on a terminal, and not with --yes" in piped
    assert "no question is asked" in yes
    assert not any(PAT in line for line in mailbox.labels())


def test_a_label_the_operator_gave_meanwhile_is_not_overwritten(mailbox: Mailbox) -> None:
    mailbox.exchange(PAT, wrote=(1, 2, 3), heard=(4,))

    class Meanwhile(Terminal):
        """A terminal whose operator labels the address from another shell while the run asks."""

        def readline(self, size: int = -1, /) -> str:  # type: ignore[override]
            line = super().readline(size)
            if line.startswith("Pat Doe"):
                operator(mailbox.db, "label", "add", "--contact", PAT, "--label", "Pat First")
            return line

    out = Terminal()
    status = command.run(
        address_book(mailbox.tmp_path, card("Ella Aaltonen", emails=(ELLA,))),
        mailbox.config(),
        top=command.DEFAULT_TOP,
        region=None,
        yes=False,
        now=NOW_AT,
        out=out,
        stdin=Meanwhile("Pat Doe\n"),
    )

    assert status == 0
    assert "1 already labeled meanwhile, left as they are" in out.getvalue()
    assert mailbox.labels() == [f"{PAT}\tPat First"]


def test_search_and_pages_act_on_the_listed_senders_and_leave_the_hidden_count_alone(
    mailbox: Mailbox,
) -> None:
    for name in ("alba", "bruno", "carla"):
        mailbox.exchange(f"{name}@sender.test", wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange("dora@other.test", wrote=(1, 2, 3), heard=(4,))
    mailbox.exchange("noreply@shop.test", wrote=(1,), heard=(2,))

    _, paged = mailbox.run(more=2)
    _, searched = mailbox.run(find="sender.test", more=2)
    _, narrow = mailbox.run(find="BRUNO")
    _, none = mailbox.run(more=0)

    assert section(paged)[0] == "not on a card (2 shown of 4):"
    assert section(searched)[0] == 'not on a card, matching "sender.test" (2 shown of 3):'
    assert any(line.startswith("  1 more not shown") for line in section(searched))
    assert lines_of(narrow) == [f" u1  {mailbox.kind} bruno@sender.test"]
    assert "not on a card" not in none
    for output in (paged, searched, narrow, none):
        assert f"{BULK_HIDDEN}: 1" in output
