"""The operator's command line: accounts and agent tokens (ADR 0004).

It runs on the gateway host and opens the database file directly. Nothing here is
reachable through MCP, and the operator needs the same file access as the service
itself. Output never holds a credential; a token value is printed once, by `token
issue`, and cannot be read back.
"""

import argparse
import os
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO
from urllib.parse import urlsplit

from glovebox import answered_stats, classification_stats, davcalendar, imapmail, label_diagnose
from glovebox.access import OPERATIONS, Access, AccessError, Reconciled
from glovebox.config import ConfigError, Settings
from glovebox.contacts.book import (
    FILE_REFUSED,
    SCHEDULED_WORDS,
    YES_REFUSED,
    BookRefused,
    LiveBook,
    Refusal,
)
from glovebox.contacts.check import check as check_contacts
from glovebox.contacts.config import ContactsConfig, load_contacts_config
from glovebox.contacts.duplicates_command import duplicates as contacts_duplicates
from glovebox.contacts.group_book import GroupBook
from glovebox.contacts.grouping import GroupMaker
from glovebox.contacts.handover_command import handover as contacts_handover
from glovebox.contacts.live import (
    FrameworkFactory,
    contacts_app_updater,
    open_live_book,
    pyobjc_framework,
    pyobjc_writer,
)
from glovebox.contacts.lock import container_lock
from glovebox.contacts.marker import NOTE
from glovebox.contacts.marking import CardMarker, UpdaterFactory
from glovebox.contacts.newcards import CardMaker, WriterFactory
from glovebox.contacts.outward import Outward
from glovebox.contacts.reconcile import reconcile
from glovebox.contacts.sources import Stores, read_stores, sync_sources
from glovebox.contacts.supervisor import (
    DIED,
    RUN_LIMIT_SECONDS,
    TIMED_OUT,
    WORKER_FLAG,
    supervise,
    worker_command,
)
from glovebox.contacts.sync import status, status_lines, sync
from glovebox.credentials import CredentialsError, Secret, read_credentials, write_credentials
from glovebox.formats import minute
from glovebox.sources import (
    BEARER_KINDS,
    CALDAV_KINDS,
    HTTP_SCHEMES,
    IMAP_MAIL_KINDS,
    IMAP_SCHEMES,
    SOURCE_KINDS,
    bridge_problem,
)
from glovebox.store import Store
from glovebox.suggest import command as suggest
from glovebox.suggest.command import DEFAULT_MORE, DEFAULT_TOP, MAX_MORE, MAX_TOP
from glovebox.suggest.events import SuggestError
from glovebox.sync_record import BLOCKED, SyncRun

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
CONFIG_REQUIRED = "label suggest needs --config: the sidecar's config file (mode 0600)"
FIXTURE_ACCOUNT = "fixture"
FIXTURE_TOKEN_VAR = "GLOVEBOX_FIXTURE_TOKEN"
FIXTURE_URL_VAR = "GLOVEBOX_STANDIN_MAILBOX_MAIL"
FIXTURE_FILE_VAR = "GLOVEBOX_MAIL_FIXTURE"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="glovebox",
        description="Run the gate, or set up its accounts and agent tokens on this host.",
    )
    commands = parser.add_subparsers(dest="command")

    serve = commands.add_parser("serve", help="run the service (the default)")
    serve.add_argument(
        "--bootstrap-fixture",
        action="store_true",
        help=(
            f"first make sure a fixture account and the token in ${FIXTURE_TOKEN_VAR} exist, "
            "for the throwaway and test stacks"
        ),
    )

    account = commands.add_parser("account", help="add, list or remove accounts")
    account_commands = account.add_subparsers(dest="action", required=True)
    add = account_commands.add_parser("add", help="add an account")
    add.add_argument("name", help="the operator's own label; agents never see it")
    add.add_argument("--kind", required=True, choices=SOURCE_KINDS)
    add.add_argument(
        "--source",
        required=True,
        help=(
            "a file path, an http(s) URL (https://dav.mailbox.org for a mailbox.org calendar, "
            "the server's CalDAV address for a caldav one), "
            "or imaps://HOST for a mailbox.org or generic IMAP mail account"
        ),
    )
    add.add_argument("--credentials", type=Path, help="file holding the upstream credentials")
    account_commands.add_parser("list", help="list accounts")
    remove = account_commands.add_parser("remove", help="remove an account and its stored items")
    remove.add_argument("name")
    label = account_commands.add_parser(
        "label", help="set or clear the label agents see for an account, such as 'Work mail'"
    )
    label.add_argument("name")
    label.add_argument("text", nargs="?", metavar="LABEL", help="1 to 40 letters, digits, ' .-_'")
    label.add_argument("--clear", action="store_true", help="take the label away")

    contacts = commands.add_parser(
        "contacts",
        help=(
            "read Apple's Contacts on this Mac; `duplicates` also makes and removes its own "
            "groups of cards to merge, and `handover` marks your adopted cards (it adds one "
            "date to a card and changes nothing else of it)"
        ),
    )
    contacts_commands = contacts.add_subparsers(dest="action", required=True)
    contacts_check = contacts_commands.add_parser(
        "check",
        help=(
            "the permission status and each container's type, cards and groups: counts and fixed "
            "words, no card"
        ),
    )
    contacts_check.add_argument(
        "--config",
        type=Path,
        help="the sidecar's config file (mode 0600): also checks the pinned container",
    )
    contacts_check.add_argument(
        "--ids",
        action="store_true",
        help="show each container's identifier, for the config's `container` (terminal only)",
    )
    contacts_sync_parser = contacts_commands.add_parser(
        "sync",
        help=(
            "apply the changes made in Contacts to the gate's labels, with nobody asked: renames, "
            "new identities and a few removals of adopted cards; holds the rest; prints counts "
            "and a state, never a name"
        ),
    )
    contacts_sync_parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="the sidecar's config file (mode 0600), with `gate_db` and a `contacts` section",
    )
    contacts_sync_parser.add_argument(
        "--scheduled",
        action="store_true",
        help="a run the scheduler started: only such runs make the sync look stopped",
    )
    contacts_sync_parser.add_argument(
        WORKER_FLAG,
        action="store_true",
        help=argparse.SUPPRESS,  # the run itself, under the supervisor that holds its time limit
    )
    contacts_status_parser = contacts_commands.add_parser(
        "status",
        help="the state of the last Contacts sync, as counts and fixed words",
    )
    contacts_status_parser.add_argument(
        "--config",
        type=Path,
        help="the sidecar's config file (mode 0600): read its `gate_db` instead of GLOVEBOX_DB",
    )
    contacts_status_parser.add_argument(
        "--unscheduled",
        action="store_true",
        help="forget the last scheduled run, and nothing else: the way back from a stopped sync",
    )
    contacts_duplicates_parser = contacts_commands.add_parser(
        "duplicates",
        help=(
            "group the cards that share a number, an address or a messenger identity as "
            "`Glovebox: duplicates N`, for you to merge in Contacts; asks before each write"
        ),
    )
    contacts_duplicates_parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="the sidecar's config file (mode 0600), whose `contacts` section pins a container",
    )
    contacts_duplicates_parser.add_argument(
        "--cleanup",
        action="store_true",
        help="remove the groups of earlier runs and make none",
    )
    contacts_handover_parser = contacts_commands.add_parser(
        "handover",
        help=(
            "hand your adopted cards over to Glovebox, on this terminal and by your answer: mark "
            "those of the pinned container as writable and group the duplicates among the marked "
            "ones; changes nothing of a card but that one date"
        ),
    )
    contacts_handover_parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="the sidecar's config file (mode 0600), with `gate_db` and a `contacts` section",
    )

    label_parser = commands.add_parser(
        "label", help="add, remove or list the labels agents see for contacts"
    )
    contact_commands = label_parser.add_subparsers(dest="action", required=True)
    contact_add = contact_commands.add_parser("add", help="label a contact, or relabel it")
    contact_remove = contact_commands.add_parser("remove", help="take a contact's label away")
    for contact_command in (contact_add, contact_remove):
        contact_command.add_argument(
            "--contact",
            required=True,
            help=(
                "an email address, a phone number, or the ID a messenger source uses for the "
                "sender (for WhatsApp the whole ID, such as 4915...@s.whatsapp.net)"
            ),
        )
    contact_add.add_argument(
        "--label", required=True, dest="text", help="1 to 40 letters, digits, ' .-_'"
    )
    contact_list = contact_commands.add_parser("list", help="list labeled contacts")
    contact_list.add_argument(
        "--origins",
        action="store_true",
        help="add each label's origin (gate or contacts) and the time of the last reconciliation",
    )
    contact_import = contact_commands.add_parser(
        "import",
        help=(
            "reconcile the labels with the cards of Contacts; shows the plan, writes on "
            "confirmation on a terminal"
        ),
    )
    contact_import.add_argument("file", type=Path, nargs="?", help="refused: Contacts is read")
    contact_import.add_argument(
        "--yes", action="store_true", help="refused: every change is confirmed on a terminal"
    )
    contact_import.add_argument(
        "--config",
        type=Path,
        help=(
            "the sidecar's config file (mode 0600), with `gate_db` and a `contacts` section "
            "that pins the container"
        ),
    )
    contact_import.add_argument(
        "--default-region",
        metavar="CC",
        help="read a number without a country code as dialed in this region",
    )
    contact_import.add_argument(
        "--fewer-cards",
        action="store_true",
        help="show removals even if the read has fewer cards than last time",
    )

    contact_commands.add_parser(
        "diagnose",
        help=(
            "count why labeled identities match no stored item, in the service's database "
            "named by GLOVEBOX_DB; read-only, counts only"
        ),
    )

    contact_suggest = contact_commands.add_parser(
        "suggest",
        help=(
            "propose the people of Contacts you talk to most, from your message sources; "
            "shows the plan, writes on confirmation"
        ),
    )
    contact_suggest.add_argument("file", type=Path, nargs="?", help="refused: Contacts is read")
    contact_suggest.add_argument(
        "--config",
        type=Path,
        help=(
            "required: the sidecar's config file (mode 0600), whose `contacts` section pins the "
            "container the people are read from (checked after `--yes` and a file are refused)"
        ),
    )
    contact_suggest.add_argument(
        "--top",
        type=int,
        default=DEFAULT_TOP,
        help=f"how many people to propose (default {DEFAULT_TOP}, at most {MAX_TOP})",
    )
    contact_suggest.add_argument(
        "--default-region",
        metavar="CC",
        help="read a number without a country code as dialed in this region, such as DE",
    )
    contact_suggest.add_argument(
        "--more",
        type=int,
        default=DEFAULT_MORE,
        metavar="N",
        help=(
            "how many lines to list, and ask about on a terminal, in each of the sections "
            "'on a card, not proposed' and 'not on a card' "
            f"(default {DEFAULT_MORE}, at most {MAX_MORE}, 0 leaves both out)"
        ),
    )
    contact_suggest.add_argument(
        "--find",
        metavar="TEXT",
        help=(
            "list only the lines of those two sections whose name, ID or number, or the name of "
            "a card that holds the number, has TEXT in it; it changes nothing that --top writes"
        ),
    )
    contact_suggest.add_argument(
        "--include-bulk",
        action="store_true",
        help=(
            "also list the mail senders on no card whose address looks like a newsletter or a "
            "no-reply address (hidden by default, and counted), so that a person with such an "
            "address can be found with --find and labeled; it changes nothing that --top writes"
        ),
    )
    contact_suggest.add_argument(
        "--yes", action="store_true", help="refused: every change is confirmed on a terminal"
    )

    classification = commands.add_parser("classification", help="how the classifier is doing")
    classification_commands = classification.add_subparsers(dest="action", required=True)
    classification_commands.add_parser(
        "stats",
        help=(
            "count the stored items by classification status, and the unknown values of each "
            "semantic field by cause, per account and source, as of each account's last_sync "
            "(an agent's read of the account moves it); counts only"
        ),
    )

    answered = commands.add_parser("answered", help="why items read answered: unknown")
    answered_commands = answered.add_subparsers(dest="action", required=True)
    answered_commands.add_parser(
        "stats",
        help=(
            "count the stored items that read yes, no, and unknown by cause (the source delivers "
            "no outgoing messages, or a gap in them ends after the item), per account and "
            "source, with the outgoing messages and gaps held, as of each account's last_sync "
            "(an agent's read of the account moves it); counts only"
        ),
    )

    login = commands.add_parser(
        "o365-login",
        help=(
            "sign in to Office 365 with read-only mail access, for an o365_mail account, or "
            "with --calendar read-only calendar access, for an o365_calendar account"
        ),
    )
    login.add_argument("--client-id", required=True, help="the app registration's client ID")
    login.add_argument(
        "--calendar",
        action="store_true",
        help="ask for read access to calendars (Calendars.Read) instead of to mail",
    )
    login.add_argument(
        "--timezone",
        help="with --calendar, the calendar's IANA time zone, for all-day events (default: UTC)",
    )
    login.add_argument(
        "--tenant",
        default="organizations",
        help="the employer's tenant ID or domain (default: organizations, any work account)",
    )
    login.add_argument(
        "--authority", help="the full authority URL, instead of the public cloud's with --tenant"
    )
    login.add_argument(
        "--credentials", type=Path, required=True, help="the file to write the login to (0600)"
    )

    token = commands.add_parser("token", help="issue, list or revoke agent tokens")
    token_commands = token.add_subparsers(dest="action", required=True)
    issue = token_commands.add_parser("issue", help="issue a token; its value is shown once")
    issue.add_argument("--account", action="append", required=True, dest="accounts", metavar="NAME")
    issue.add_argument(
        "--operation",
        action="append",
        dest="operations",
        choices=OPERATIONS,
        help="limit the token to this read operation; repeat for several (default: all)",
    )
    issue.add_argument("--label", default="", help="a note for yourself")
    token_commands.add_parser("list", help="list tokens, never their values")
    revoke = token_commands.add_parser("revoke", help="revoke a token by its id")
    revoke.add_argument("id")
    return parser


def run(
    argv: Sequence[str],
    env: Mapping[str, str],
    out: TextIO,
    err: TextIO,
    stdin: TextIO,
    *,
    book: LiveBook | None = None,
    framework: FrameworkFactory | None = None,
    writer: WriterFactory | None = None,
    updater: UpdaterFactory | None = None,
    now: datetime | None = None,
) -> int:
    """Run one operator command; the exit status. `serve` is not run here. `book` replaces the
    live reader of Contacts, `framework` the framework under it, `writer` the writer of new cards,
    `updater` the updater that marks a card and `now` the clock, for tests."""
    args = build_parser().parse_args(argv)
    try:
        if args.command == "o365-login":
            return _o365_login(args, out, err)
        if args.command == "contacts" and args.action == "duplicates":
            return _contacts_duplicates(args, env, out, stdin, framework)
        if args.command == "contacts" and args.action == "handover":
            return _contacts_handover(args, env, out, stdin, framework, updater, now)
        if args.command == "contacts" and args.action == "sync":
            return _contacts_sync(args, env, out, book, framework, writer, updater, now)
        if args.command == "contacts" and args.action == "status":
            return _contacts_status(args, env, out, now)
        if args.command == "contacts":
            # Opens no database: it reads Contacts and the config, and writes nothing.
            return check_contacts(
                None if args.config is None else load_contacts_config(args.config),
                framework or pyobjc_framework,
                ids=args.ids,
                terminal=stdin.isatty() and out.isatty(),
                out=out,
            )
        if args.command == "label" and args.action == "import":
            return _reconcile_contact_labels(args, env, out, stdin, book, framework, writer, now)
        if args.command == "label" and args.action == "suggest":
            # Not through `Access(GLOVEBOX_DB)`: the sidecar names the gate's database itself.
            live, region, cards = _live_suggest_book(args, book, framework, writer)
            return suggest.run(
                args.config,
                top=args.top,
                region=region,
                now=now or Settings.from_env(env).clock()(),
                out=out,
                stdin=stdin,
                more=args.more,
                find=args.find,
                include_bulk=args.include_bulk,
                live=live,
                card_maker=cards,
            )
        settings = Settings.from_env(env)
        if args.command in ("classification", "answered"):
            return _stats(args.command, env, settings.db_path, out)
        if args.command == "label" and args.action == "diagnose":
            try:
                _existing_database(env, settings.db_path, missing=label_diagnose.NO_DATABASE)
            except OSError:
                # `Path.is_file` raises on some Python versions where a parent directory is not
                # searchable, and the error names the path.
                raise AccessError(label_diagnose.UNREADABLE) from None
            return label_diagnose.run(settings.db_path, out)
        access = Access(settings.db_path)
        if args.command == "account":
            return _account(args, access, out)
        if args.command == "label":
            return _contact_labels(args, access, out)
        return _token(args, access, out, err)
    except (AccessError, CredentialsError, ConfigError, SuggestError, BookRefused) as error:
        print(f"glovebox: {error}", file=err)
        return 1


def _existing_database(
    env: Mapping[str, str], db_path: Path, *, missing: str | None = None
) -> None:
    """Refuse a database the command is not to read: one that `GLOVEBOX_DB` does not name or that
    is not there. The commands that read the service's own counts must not create the database,
    so the default file is not opened when `GLOVEBOX_DB` is unset. `missing` is the error for a
    file that is not there where it must not quote the path (counts-only output); by default the
    error names it."""
    if not env.get("GLOVEBOX_DB"):
        raise AccessError(
            "GLOVEBOX_DB is not set; set it to the service's database file, as the service has it"
        )
    if not db_path.is_file():
        raise AccessError(
            missing
            or f"the database {db_path} does not exist; GLOVEBOX_DB must name the service's file"
        )


def _stats(command: str, env: Mapping[str, str], db_path: Path, out: TextIO) -> int:
    """`classification stats` or `answered stats`. A database that is not there to read, or holds
    no account, is an error of one line and not an empty table: the counts are the service's, and
    a table of nothing looks like a service with nothing stored."""
    _existing_database(env, db_path)
    accounts = Access(db_path).accounts()
    if not accounts:
        raise AccessError(
            f"the database {db_path} has no accounts; is GLOVEBOX_DB the service's database file?"
        )
    store = Store(db_path)
    if command == "answered":
        answered_stats.render(accounts, store.answered_counts(), out)
    else:
        classification_stats.render(accounts, store.classification_snapshot(), out)
    return 0


def _account(args: argparse.Namespace, access: Access, out: TextIO) -> int:
    if args.action == "add":
        source = _checked_source(args.source)
        secret = None
        if args.credentials is not None:
            # Refuse a file that is open to others now, not at the first request.
            secret = read_credentials(args.credentials)
            if args.kind in ("o365_mail", "o365_calendar"):
                _checked_login(source, secret, args.kind == "o365_calendar")
        if args.kind == "signal" and urlsplit(source).scheme not in HTTP_SCHEMES:
            raise AccessError("the Signal source is the http(s) address of the Signal bridge")
        if args.kind in BEARER_KINDS and urlsplit(source).scheme in HTTP_SCHEMES:
            problem = bridge_problem(source, args.credentials is not None)
            if problem is not None:
                raise AccessError(problem)
        if args.kind in IMAP_MAIL_KINDS:
            problem = imapmail.location_problem(source)
            if problem is None and secret is not None and imapmail.login_of(secret) is None:
                problem = (
                    "the credentials file holds the IMAP user name on its first line "
                    "and the password on its second, and nothing else"
                )
            if problem is not None:
                raise AccessError(problem)
        elif urlsplit(source).scheme in IMAP_SCHEMES:
            raise AccessError(f"an IMAP source is for the {' and '.join(IMAP_MAIL_KINDS)} kinds")
        if args.kind in CALDAV_KINDS:
            problem = davcalendar.location_problem(source)
            if problem is None and secret is not None:
                problem = davcalendar.login_problem(imapmail.login_of(secret))
            if problem is not None:
                raise AccessError(problem)
        account = access.add_account(args.name, args.kind, source, args.credentials)
        print(f"added account {account.name} with handle {account.handle}", file=out)
    elif args.action == "list":
        for account in access.accounts():
            status = "-"
            if account.credentials is not None:
                try:
                    read_credentials(account.credentials)
                    status = "ok"
                except CredentialsError as error:
                    status = str(error)
            fields = (
                account.name,
                account.handle,
                account.kind,
                account.source,
                str(account.credentials or "-"),
                status,
                account.label or "-",
            )
            print("\t".join(fields), file=out)
    elif args.action == "label":
        if (args.text is None) != args.clear:
            raise AccessError("give the label to set, or --clear to take it away")
        access.set_account_label(args.name, None if args.clear else args.text)
        print(f"{'cleared' if args.clear else 'set'} the label of account {args.name}", file=out)
    else:
        access.remove_account(args.name)
        print(f"removed account {args.name}", file=out)
    return 0


def _contact_labels(args: argparse.Namespace, access: Access, out: TextIO) -> int:
    if args.action == "add":
        access.set_contact_label(args.contact, args.text)
        print("labeled it", file=out)
    elif args.action == "remove":
        removed = access.remove_contact_label(args.contact)
        print("took its label away" if removed else "it had no label", file=out)
    elif args.origins:
        for identity, text, origin in access.contact_label_origins():
            print(f"{identity}\t{text}\t{origin}", file=out)
        print(_last_reconciled(access.last_reconciliation()), file=out)
        record = access.sync_record()
        if record is not None and record.last_complete_run is not None:
            print(f"last complete contacts sync: {minute(record.last_complete_run)}", file=out)
    else:
        for identity, text in access.contact_labels():
            print(f"{identity}\t{text}", file=out)
    return 0


def _last_reconciled(last: Reconciled | None) -> str:
    if last is None:
        return "last reconciled: never"
    return (
        f"last reconciled: {minute(last.at)} with {last.containers} containers"
        f" and {last.cards} cards"
    )


def _reconcile_contact_labels(
    args: argparse.Namespace,
    env: Mapping[str, str],
    out: TextIO,
    stdin: TextIO,
    book: LiveBook | None,
    framework: FrameworkFactory | None,
    writer: WriterFactory | None,
    now: datetime | None,
) -> int:
    """The reconciliation with Contacts (GLB-3.04, GLB-3.05). `--yes` is refused before anything
    is read: a live source that a flag could confirm would be a sync job. With `--config` the
    sidecar names the gate's database itself, as `label suggest` does, and the live reader is
    opened first: a test config over a live gate database is refused before that database is
    opened, so that nothing of it is touched. A config is also what lets a confirmed `new card`
    line make its card (GLB-3.07): it names the container, the test mark and the form of the mark
    `added by Glovebox`."""
    _refuse_yes_and_file(args)
    settings = Settings.from_env(env)
    config = None if args.config is None else load_contacts_config(args.config)
    if config is not None and config.gate_db is None:
        raise AccessError("the config file needs `gate_db`, the path of the gate's database")
    if book is None:
        if config is None:
            raise BookRefused(Refusal.NO_PIN)
        book = open_live_book(config, framework)
    region = args.default_region or (config.default_region if config is not None else None)
    return reconcile(
        Access(config.gate_db if config is not None and config.gate_db else settings.db_path),
        book,
        now=now or settings.clock()(),
        region=region,
        fewer_cards=args.fewer_cards,
        out=out,
        stdin=stdin,
        cards=None if config is None else CardMaker(config, book, writer or pyobjc_writer),
    )


def _contacts_sync(
    args: argparse.Namespace,
    env: Mapping[str, str],
    out: TextIO,
    book: LiveBook | None,
    framework: FrameworkFactory | None,
    writer: WriterFactory | None,
    updater: UpdaterFactory | None,
    now: datetime | None,
) -> int:
    """`contacts sync` (GLB-4.02, GLB-4.04): one run, under the lock of the container, which sits
    beside the gate's database. As with `label import`, the sidecar names the gate's database
    itself and the live reader is opened first, so that a test config over a live gate database is
    refused before that database is opened; a container that is not pinned is the one refusal that
    is recorded before there is a book. A run that finds the lock held writes nothing at all."""
    config = load_contacts_config(args.config)
    if config.gate_db is None:
        raise AccessError("the config file needs `gate_db`, the path of the gate's database")
    reader: LiveBook | BookRefused
    try:
        reader = book if book is not None else open_live_book(config, framework)
    except BookRefused as refused:
        if refused.reason is not Refusal.NO_PIN:
            raise
        reader = refused
    when = now or Settings.from_env(env).clock()()
    with container_lock(config.gate_db.parent, config.container):
        if args.scheduled:
            # The log of the LaunchAgent has no times of its own: each run says when it began,
            # first, so that a run that then fails is told apart from the one before it.
            print(f"contacts sync: scheduled run at {minute(when)}", file=out)
        # Opened under the lock: opening makes and migrates the database, which a run that
        # finds the lock held must not do.
        access = Access(config.gate_db)
        if isinstance(reader, BookRefused):
            access.record_failed_sync(SyncRun(when, args.scheduled, BLOCKED))
            raise reader
        try:
            return sync(
                access,
                reader,
                now=when,
                region=config.default_region,
                scheduled=args.scheduled,
                out=out,
                outward=_outward(args.config, config, framework, writer, updater, when),
            )
        except BookRefused as refused:
            # The run has recorded the refusal itself; only the words differ: a LaunchAgent's
            # grant is its interpreter's, and Terminal is not what the operator is to enable.
            if args.scheduled and refused.reason in SCHEDULED_WORDS:
                raise BookRefused(SCHEDULED_WORDS[refused.reason]) from None
            raise


def supervised_sync(
    argv: Sequence[str],
    env: Mapping[str, str],
    err: TextIO,
    *,
    command: Sequence[str] | None = None,
    limit: float = RUN_LIMIT_SECONDS,
    now: datetime | None = None,
) -> int:
    """`contacts sync` as the operator or launchd starts it (GLB-4.05): the run is done by a worker
    process (`contacts/supervisor.py`) that this one waits for, so that a run that stalls where no
    timer of its own could stop it is ended at `limit` seconds from here. Its output is the
    worker's, on the same streams. A worker killed at the limit, or that a signal ended, leaves the
    lock to the operating system and no record, so the state `blocked` is recorded here, under the
    lock again (a command that holds it meanwhile has the say: nothing is written) and in one
    fixed line. `command` replaces the worker, for tests."""
    args = build_parser().parse_args(argv)
    try:
        when = now or Settings.from_env(env).clock()()
    except ConfigError as error:  # the worker would refuse the same environment
        print(f"glovebox: {error}", file=err)
        return 1
    outcome = supervise(command or worker_command(argv), limit=limit, env=env)
    if not (outcome.timed_out or outcome.died):
        return outcome.status
    print(f"glovebox: {TIMED_OUT if outcome.timed_out else DIED}", file=err)
    try:
        config = load_contacts_config(args.config)
        if config.gate_db is None:
            raise AccessError("the config file needs `gate_db`, the path of the gate's database")
        with container_lock(config.gate_db.parent, config.container):
            Access(config.gate_db).record_failed_sync(SyncRun(when, args.scheduled, BLOCKED))
    except (AccessError, ConfigError, SuggestError, BookRefused, sqlite3.Error) as error:
        # The worker would have refused the same config, or another command holds the lock.
        print(f"glovebox: nothing was recorded: {error}", file=err)
    return outcome.status


def _outward(
    path: Path,
    config: ContactsConfig,
    framework: FrameworkFactory | None,
    writer: WriterFactory | None,
    updater: UpdaterFactory | None,
    now: datetime,
) -> Outward:
    """Steps 4 and 5 of the sync (GLB-4.04) for this config: the book as stored, the writers (made
    only when a card is to be written) and the message stores (read only when a card might be
    written, and only `imessage` and `whatsapp`)."""

    def read() -> Stores | None:
        sources, window = sync_sources(path)
        return read_stores(sources, window, now) if sources else None

    return Outward(
        config,
        GroupBook(config, framework, config.gate_db.parent if config.gate_db else None),
        writer or pyobjc_writer,
        updater or contacts_app_updater,
        read,
    )


def _contacts_status(
    args: argparse.Namespace, env: Mapping[str, str], out: TextIO, now: datetime | None
) -> int:
    """`contacts status` (GLB-4.02): the record of the last run, from the database the config
    names, or the service's (`GLOVEBOX_DB`, which must exist: nothing here creates it)."""
    settings = Settings.from_env(env)
    if args.config is None:
        _existing_database(env, settings.db_path)
        path = settings.db_path
    else:
        config = load_contacts_config(args.config)
        if config.gate_db is None:
            raise AccessError("the config file needs `gate_db`, the path of the gate's database")
        path = config.gate_db
    when = now or settings.clock()()
    if not path.is_file():
        # A scratch database that no run has made yet: there is no record, and none is made.
        for line in status_lines(None, when, 0):
            print(line, file=out)
        return 0
    return status(Access(path), when, unscheduled=args.unscheduled, out=out)


def _refuse_yes_and_file(args: argparse.Namespace) -> None:
    """The commands that read Contacts take no `--yes` and no file: one fixed line each, before
    anything is read."""
    if args.yes:
        raise AccessError(YES_REFUSED)
    if args.file is not None:
        raise AccessError(FILE_REFUSED)


def _contacts_duplicates(
    args: argparse.Namespace,
    env: Mapping[str, str],
    out: TextIO,
    stdin: TextIO,
    framework: FrameworkFactory | None,
) -> int:
    """`contacts duplicates` (GLB-3.08). The pin and the guard of a test config come first: a
    test config over a live gate database is refused before that database is opened. As with
    `label import`, the sidecar names the gate's database itself (never `GLOVEBOX_DB`,
    so that a test config cannot fall to the service's). It is opened read-only, for the ties and
    labels, and `--cleanup` opens none. The lock that lets one run at a time change the groups of
    a container is a file in the temporary directory (`TMPDIR`, as the system names it)."""
    config: ContactsConfig = load_contacts_config(args.config)
    temporary = Path(env.get("TMPDIR", ""))  # empty or relative: the system's own choice
    # The lock is beside the gate's database, where the Contacts sync takes it too (GLB-4.02);
    # a config with no `gate_db` (a `--cleanup` run) falls back to the temporary directory.
    lock_dir = config.gate_db.parent if config.gate_db else None
    if lock_dir is None and temporary.is_absolute():
        lock_dir = temporary
    book = GroupBook(config, framework, lock_dir)
    if config.gate_db is None and not args.cleanup:
        raise AccessError("the config file needs `gate_db`, the path of the gate's database")
    return contacts_duplicates(
        book,
        None if args.cleanup else config.gate_db,
        region=config.default_region,
        cleanup=args.cleanup,
        out=out,
        stdin=stdin,
    )


def _contacts_handover(
    args: argparse.Namespace,
    env: Mapping[str, str],
    out: TextIO,
    stdin: TextIO,
    framework: FrameworkFactory | None,
    updater: UpdaterFactory | None,
    now: datetime | None,
) -> int:
    """`contacts handover` (GLB-4.03). As with `contacts duplicates`, the pin and the guard of a
    test config come first (`GroupBook` refuses a test config over a live gate database before
    that database is opened) and the sidecar names the gate's database itself, never
    `GLOVEBOX_DB`. It is opened read-only, for the labels and ties. The lock that lets one command
    at a time change the container is beside it, where the sync takes it too. The mark is a date
    field: a config that reads it as a note is refused, since a date would never be seen."""
    config = load_contacts_config(args.config)
    if config.gate_db is None:
        raise AccessError("the config file needs `gate_db`, the path of the gate's database")
    book = GroupBook(config, framework, config.gate_db.parent)
    if config.marker == NOTE:
        raise BookRefused(Refusal.MARK_FORM)
    when = now or Settings.from_env(env).clock()()
    return contacts_handover(
        book,
        CardMarker(config, book, updater or contacts_app_updater),
        GroupMaker(config, book, updater or contacts_app_updater),
        config.gate_db,
        region=config.default_region,
        day=when.astimezone(UTC).date(),
        out=out,
        stdin=stdin,
    )


def _live_suggest_book(
    args: argparse.Namespace,
    book: LiveBook | None,
    framework: FrameworkFactory | None,
    writer: WriterFactory | None,
) -> tuple[LiveBook, str | None, CardMaker]:
    """The live reader of `label suggest`, the default region (GLB-3.06) and the maker of the
    cards of people confirmed on no card (GLB-3.07). `--yes` and a file are refused before
    anything is read, and the reader is opened first, so that a test config over a live gate
    database is refused before the sources or that database are touched."""
    _refuse_yes_and_file(args)
    if args.config is None:
        raise AccessError(CONFIG_REQUIRED)
    config = load_contacts_config(args.config)
    if book is None:
        book = open_live_book(config, framework)
    cards = CardMaker(config, book, writer or pyobjc_writer)
    return book, args.default_region or config.default_region, cards


def _checked_login(source: str, secret: Secret, calendar: bool) -> None:
    """Refuse an Office 365 account whose Graph endpoint or credentials file cannot work."""
    # Imported late, like `sources.open_source` does: MSAL loads only when it is needed.
    from glovebox.o365 import Login, LoginError, graph_problem, time_zone_of

    problem = graph_problem(source)
    if problem is not None:
        raise AccessError(problem)
    try:
        login = Login.parse(secret)
        if calendar:
            time_zone_of(login)
    except LoginError as error:
        raise AccessError(f"{error}; make it with `glovebox o365-login`") from None


def _o365_login(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    """Sign the operator in at Microsoft, asking for read access to mail, or with --calendar to
    calendars, and nothing else (docs/o365.md, docs/office365-calendar.md)."""
    from glovebox.o365 import (
        AUTHORITY_URL,
        CALENDAR_SCOPES,
        SCOPES,
        SignInFailed,
        sign_in,
    )

    if args.timezone is not None and not args.calendar:
        raise AccessError("--timezone is for a calendar login: add --calendar")
    authority = args.authority or f"{AUTHORITY_URL}/{args.tenant}"
    try:
        login = sign_in(
            args.client_id,
            authority,
            lambda message: print(message, file=err),
            CALENDAR_SCOPES if args.calendar else SCOPES,
            (args.timezone or "UTC") if args.calendar else None,
        )
    except SignInFailed as error:
        print(f"glovebox: the sign-in failed: {error}", file=err)
        return 1
    write_credentials(args.credentials, login.text())
    print(f"wrote the login to {args.credentials}", file=out)
    return 0


def _token(args: argparse.Namespace, access: Access, out: TextIO, err: TextIO) -> int:
    if args.action == "issue":
        operations = args.operations or OPERATIONS
        value = access.issue_token(args.accounts, operations, args.label)
        print(value, file=out)
        print(
            "glovebox: the line above is the token. It is shown once and cannot be recovered; "
            "revoke it and issue another if it is lost.",
            file=err,
        )
    elif args.action == "list":
        for record in access.tokens():
            fields = (
                record.id,
                f"revoked {record.revoked}" if record.revoked else "active",
                record.created,
                ",".join(record.accounts) or "-",
                ",".join(record.operations) or "-",
                record.label or "-",
            )
            print("\t".join(fields), file=out)
    else:
        if access.revoke_token(args.id):
            print(f"revoked token {args.id}", file=out)
        else:
            print(f"token {args.id} was already revoked", file=out)
    return 0


def _checked_source(source: str) -> str:
    """A URL without anything that could be a credential, or an absolute file path."""
    parts = urlsplit(source)
    if parts.scheme in (*HTTP_SCHEMES, *IMAP_SCHEMES):
        if parts.username or parts.password or parts.query or parts.fragment:
            raise AccessError("keep credentials out of the source URL; use --credentials")
        return source
    return os.path.abspath(source)


def bootstrap_fixture(env: Mapping[str, str]) -> None:
    """Register the fixture stack's account and token before the service starts.

    The throwaway and test stacks hold only fictional data. Their tooling hands the gate
    a token in the environment; only its digest is stored. Safe to repeat on every start,
    and a token the operator revoked stays revoked.
    """
    token = env.get(FIXTURE_TOKEN_VAR, "")
    url, file = env.get(FIXTURE_URL_VAR), env.get(FIXTURE_FILE_VAR)
    if (url is None) == (file is None):
        raise ConfigError(f"set exactly one of {FIXTURE_URL_VAR} and {FIXTURE_FILE_VAR}")
    source = url if url is not None else str(file)
    Access(Settings.from_env(env).db_path).ensure_fixture(
        FIXTURE_ACCOUNT, "fixture_mail", _checked_source(source), token
    )


def serve(argv: Sequence[str], env: Mapping[str, str]) -> int:
    """Run the service. Imported late: the operator's commands do not need the web stack."""
    args = build_parser().parse_args(argv)
    try:
        if args.bootstrap_fixture:
            bootstrap_fixture(env)
        import uvicorn

        from glovebox.server import create_app

        settings = Settings.from_env(env)
        app = create_app(settings)
        refused = unusable_accounts(Access(settings.db_path))
    except (AccessError, ConfigError) as error:
        print(f"glovebox: {error}", file=sys.stderr)
        return 1
    for name, reason in refused:
        print(f"glovebox: account {name} is not served: {reason}", file=sys.stderr)
    uvicorn.run(
        app,
        host=env.get("GLOVEBOX_HOST", DEFAULT_HOST),
        port=int(env.get("GLOVEBOX_PORT", DEFAULT_PORT)),
    )
    return 0


def unusable_accounts(access: Access) -> list[tuple[str, str]]:
    """The accounts whose credentials file the gate refuses to use, with the reason.

    They are refused on every request too; this tells the operator at start.
    """
    refused = []
    for account in access.accounts():
        if account.credentials is None:
            continue
        try:
            read_credentials(account.credentials)
        except CredentialsError as error:
            refused.append((account.name, str(error)))
    return refused
