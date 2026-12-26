"""The live book: Contacts as the commands read it (GLB-3.05,
`docs/prd/contacts-source-of-truth.md`).

Everything that decides anything about a read is here, over the `Framework` protocol and so over a
fake in the tests: the permission states, the pin, the guard of a test container, the refusal of a
live gate database in a test config, and whether a read is the whole book. A read that is not the
whole book is a `BookRefused`, one fixed line that names no card, container or identifier, and
nothing it had read is kept. This module reads Contacts and writes nothing, in Contacts or
anywhere; the PyObjC implementation is `framework.py`, loaded here only when a read starts. The
one thing it names of the writes is the factories of their backends (`pyobjc_writer`, GLB-3.07,
loaded only when a card is to be made, and `contacts_app_updater`, GLB-4.03, only when a card is to
be changed); the pin check (`pinned_container`) is shared.
"""

import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path

from glovebox.contacts.book import BookRead, BookRefused, LiveBook, Refusal
from glovebox.contacts.config import ContactsConfig
from glovebox.contacts.framework_api import (
    AUTHORIZED,
    DENIED,
    LIMITED,
    NOT_DETERMINED,
    RESTRICTED,
    Framework,
    FrameworkFailed,
    NotInstalled,
)
from glovebox.contacts.guard import (
    MAX_TEST_CARDS,
    ContainerRecord,
    GuardRefused,
    check_test_container,
)
from glovebox.contacts.marker import DATE_FIELD
from glovebox.contacts.updater_api import CardUpdater
from glovebox.contacts.writer_api import CardWriter
from glovebox.readonly import authorizer, read_only
from glovebox.sources import SOURCE_KINDS

# How long the permission prompt may stay unanswered: somebody has to click it.
ACCESS_TIMEOUT_SECONDS = 120.0

# A gate database that holds an account of any other kind is the service's, with real labels.
FIXTURE_KINDS = frozenset(kind for kind in SOURCE_KINDS if kind.startswith("fixture_"))

type FrameworkFactory = Callable[[str], Framework]

_STATUS_REFUSALS = {
    NOT_DETERMINED: Refusal.PERMISSION_UNANSWERED,
    DENIED: Refusal.PERMISSION_DENIED,
    RESTRICTED: Refusal.PERMISSION_RESTRICTED,
    LIMITED: Refusal.PERMISSION_LIMITED,
}
# What the guard refuses once the pin names one container: the default, or more than 50 cards.
_GUARD_REFUSALS = {
    "container_is_default": Refusal.TEST_CONTAINER_DEFAULT,
    f"container_holds_more_than_{MAX_TEST_CARDS}_cards": Refusal.TEST_CONTAINER_LARGE,
}
KIND_WORDS = {"local": "local", "carddav": "CardDAV", "exchange": "Exchange"}


def open_live_book(config: ContactsConfig, factory: FrameworkFactory | None = None) -> LiveBook:
    """The reader of Contacts for `config`, or a refusal before the framework is touched: no pin,
    or a test config whose gate database could hold real labels. `factory` makes the framework
    for a marker form, for tests; by default it is the PyObjC one."""
    if not config.container:
        raise BookRefused(Refusal.NO_PIN)
    refuse_live_gate(config)
    return LiveReader(config, factory or pyobjc_framework)


def pyobjc_framework(marker: str) -> Framework:
    # Imported here and nowhere else: this is the only way the framework module is reached.
    from glovebox.contacts.framework import PyObjCFramework

    return PyObjCFramework(marker)


def pyobjc_writer() -> CardWriter:
    """The writer of new cards (GLB-3.07), loaded only when a card is to be made."""
    from glovebox.contacts.writer import PyObjCWriter

    return PyObjCWriter()


def contacts_app_updater() -> CardUpdater:
    """The updater that marks a card and adds it to a group (GLB-4.03) through the Contacts
    application, with the reader's framework to prove what it names; loaded only when a card is to
    be changed."""
    from glovebox.contacts.updater import ContactsAppUpdater

    return ContactsAppUpdater(pyobjc_framework(DATE_FIELD))


def refuse_live_gate(config: ContactsConfig) -> None:
    """A test config may name only a scratch gate database: against the service's, every real
    label would be on no card, and the plan would propose to remove it. The database is opened
    read-only and only its accounts' kinds are read; one that does not exist is a scratch
    database to be made, and one that cannot be read is refused."""
    if not config.test or config.gate_db is None:
        return
    try:
        kinds = _account_kinds(config.gate_db)
    except (OSError, sqlite3.Error):
        raise BookRefused(Refusal.TEST_GATE_UNREADABLE) from None
    if kinds - FIXTURE_KINDS:
        raise BookRefused(Refusal.TEST_GATE_LIVE)


def _account_kinds(gate_db: Path) -> set[str]:
    if not gate_db.exists() or gate_db.stat().st_size == 0:
        return set()  # not made yet, or made empty: a scratch database
    with read_only(gate_db, authorizer({("accounts", "source_kind")})) as database:
        return {kind for (kind,) in database.execute("select source_kind from accounts")}


def connect(factory: FrameworkFactory, marker: str) -> Framework:
    """A fresh framework, or the refusal for a Mac that has none."""
    try:
        return factory(marker)
    except NotInstalled:
        raise BookRefused(Refusal.NO_READER) from None


def access_status(framework: Framework) -> str:
    """The status of the permission, after asking macOS once if it was never asked."""
    status = framework.authorization_status()
    if status == NOT_DETERMINED:
        framework.request_access(ACCESS_TIMEOUT_SECONDS)
        status = framework.authorization_status()
    return status


def refuse_status(status: str) -> None:
    """Any status but full access is a refusal: a part of the book is never read."""
    if status != AUTHORIZED:
        raise BookRefused(_STATUS_REFUSALS.get(status, Refusal.PERMISSION_UNKNOWN))


def open_access(framework: Framework) -> None:
    """Full access to Contacts, asking macOS once if it was never asked, or the refusal."""
    refuse_status(access_status(framework))


def pinned_container(
    containers: Sequence[ContainerRecord], config: ContactsConfig
) -> ContainerRecord:
    """The container the config pins, or the refusal: none or more than one that matches, and for
    a test container the guard (not the system's default, at most 50 cards). The callers have
    refused an empty pin before."""
    matches = [each for each in containers if each.identifier == config.container]
    if not matches:
        raise BookRefused(Refusal.CONTAINER_MISSING)
    if len(matches) > 1:
        raise BookRefused(Refusal.CONTAINER_AMBIGUOUS)
    if config.test:
        try:
            check_test_container(containers, config.container)
        except GuardRefused as refused:
            raise BookRefused(_GUARD_REFUSALS[refused.reason]) from None
    return matches[0]


def describe(container: ContainerRecord, *, test: bool) -> str:
    """The container in fixed words, never its name or identifier: it is in the plan's first line,
    which a pipe gets too."""
    kind = KIND_WORDS.get(container.kind, "unassigned")
    if test:
        return f"the test container ({kind})"
    return f"the {'default ' if container.is_default else ''}{kind} container"


class LiveReader:
    """Every card, read now, from the pinned container (a test container) or from the whole
    book. Nothing is cached, and each read connects again."""

    def __init__(self, config: ContactsConfig, factory: FrameworkFactory) -> None:
        self._config = config
        self._factory = factory

    def read(self) -> BookRead:
        framework = connect(self._factory, self._config.marker)
        try:
            open_access(framework)
            containers = framework.containers()
            pinned = pinned_container(containers, self._config)
            if self._config.test:
                # A test container is the only thing read: no card of the book is fetched.
                cards = framework.container_cards(pinned.identifier)
                read_containers = 1
            else:
                cards = framework.all_cards()
                read_containers = len(containers)
        except FrameworkFailed:
            raise BookRefused(Refusal.ENUMERATION) from None
        return BookRead(tuple(cards), read_containers, describe(pinned, test=self._config.test))
