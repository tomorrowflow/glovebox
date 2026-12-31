"""The foreground refresh of mailbox accounts: the one place a read stores what a source gave.

A read refreshes the accounts it selects from their sources before it answers. A source that
is read to the end is a complete fetch; one that fails part way hands over what it got
(`SourceIncomplete`), and that is stored as a partial fetch so that the next read continues
from there. Both are prepared and committed here with the same classifier policy, and the
background classifier is woken once there is work for it. The background worker only reads
text and never writes through this path. `read_accounts`, the rule that turns a source failure
into an account's sync status, is shared with the calendar read.
"""

import logging
import math
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import Any

from glovebox.access import Account
from glovebox.classification import PENDING, UNAVAILABLE, QuarantinedClassifier
from glovebox.classifier_config import ClassifierConfig
from glovebox.credentials import CredentialsError
from glovebox.sources import SourceBlocked, SourceError, SourceIncomplete, SourceMailbox, SyncStatus
from glovebox.store import Store

logger = logging.getLogger(__name__)


def read_accounts[T](
    accounts: Sequence[Account], read: Callable[[Account], T]
) -> tuple[list[tuple[Account, T]], list[tuple[Account, SyncStatus]]]:
    """Read each account's source, and tell which could not be read and how it stands.

    Every account is tried, so the result tells how each one stands.
    """
    fetched: list[tuple[Account, T]] = []
    failed: list[tuple[Account, SyncStatus]] = []
    for account in accounts:
        try:
            fetched.append((account, read(account)))
        except CredentialsError as error:
            # The message is fixed text; the account name is the operator's own label.
            # A credentials file that cannot be used is access that is not granted.
            logger.warning("account %s sync failed: blocked: %s", account.name, error)
            failed.append((account, "blocked"))
        except SourceBlocked:
            logger.warning("account %s sync failed: blocked", account.name)
            failed.append((account, "blocked"))
        except SourceError:
            logger.warning("account %s sync failed: stale", account.name)
            failed.append((account, "stale"))
    return fetched, failed


class MailboxRefresh:
    """Stores what the sources of a read's mailbox accounts gave, complete or partial.

    A read calls `refresh` with the gate's lock (`sync`) held, for the whole of it. An arrival
    calls `refresh_arrived` with no lock held: the source is read without one, so that a slow
    source holds up nobody, and only what it gave is stored, under `sync`."""

    def __init__(
        self,
        store: Store,
        config: ClassifierConfig,
        classifier_for: Callable[[str], QuarantinedClassifier],
        fetch: Callable[[Account, datetime], SourceMailbox],
        wake: Callable[[], None],
        sync: AbstractContextManager[Any],
        unchanged: Callable[[Account], bool],
    ) -> None:
        """`unchanged` says whether the account still has the source and credentials it was read
        with, for what an arrival read with no lock held and is about to store."""
        self._store = store
        self._config = config
        self._classifier_for = classifier_for
        self._fetch = fetch
        self._wake = wake
        self._sync = sync
        self._unchanged = unchanged
        # When the last complete read of each account began, by handle (`time.monotonic()`);
        # written and read with `sync` held.
        self._complete_since: dict[str, float] = {}

    def refresh(self, accounts: Sequence[Account], now: datetime) -> bool:
        """Read the accounts' sources and store what they gave, with `sync` held by the caller.
        True if any could not be read.

        A source that failed part way has its partial fetch stored as it fails. The complete
        fetches are stored once every account has been tried, and the worker is woken after
        them, so that the newest item of all the accounts is the first one it classifies. The
        failed accounts are recorded as unsynced.
        """
        began: dict[str, float] = {}

        def read(account: Account) -> SourceMailbox:
            began[account.handle] = time.monotonic()
            return self._read(account, now, nullcontext(), lambda _: True)

        fetched, failed = read_accounts(accounts, read)
        return self._commit(fetched, failed, began, now)

    def refresh_arrived(self, account: Account, now: datetime, signalled_at: float) -> bool:
        """The refresh of one account that a signal of arrival asks for (`glovebox.arrival`;
        `signalled_at` is `time.monotonic()` when it was noticed), made with `sync` not held.
        True if the source could not be read.

        It is the read's refresh, with the source read before the lock is taken. It is not made
        if a read has made a complete one that began since the signal, which has what the signal
        came for, and what it read is not stored if such a read began while it was reading
        (that one's is newer, and a complete read replaces the window), or if the account has
        another source meanwhile."""
        with self._sync:
            if self._complete_since.get(account.handle, -math.inf) >= signalled_at:
                return False
        began = {account.handle: time.monotonic()}

        def newest(read: Account) -> bool:
            """Whether what this arrival read is still the latest word on the account (called
            with `sync` held): no read of it began since, and it has the same source."""
            return self._complete_since.get(read.handle, -math.inf) <= began[
                read.handle
            ] and self._unchanged(read)

        fetched, failed = read_accounts([account], lambda a: self._read(a, now, self._sync, newest))
        with self._sync:
            if not newest(account):
                return False
            return self._commit(fetched, failed, began, now)

    def _commit(
        self,
        fetched: Sequence[tuple[Account, SourceMailbox]],
        failed: Sequence[tuple[Account, SyncStatus]],
        began: dict[str, float],
        now: datetime,
    ) -> bool:
        """Store the complete fetches, wake the worker if items wait, record the failures."""
        waiting = sum(
            self._store_mailbox(account, mailbox, now, complete=True)
            for account, mailbox in fetched
        )
        for account, _ in fetched:
            self._complete_since[account.handle] = began[account.handle]
        if waiting:
            self._wake()
        for account, status in failed:
            self._store.mark_unsynced(account.handle, account.kind, status)
        return bool(failed)

    def _read(
        self,
        account: Account,
        now: datetime,
        sync: AbstractContextManager[Any],
        current: Callable[[Account], bool],
    ) -> SourceMailbox:
        """One fetch of the account; what a source that failed part way gave is stored under
        `sync` (already held by a read, so a no-op there) if `current` still says what was read
        is the latest word on the account."""
        try:
            return self._fetch(account, now)
        except SourceIncomplete as incomplete:
            with sync:
                if current(account) and self._store_mailbox(
                    account, incomplete.mailbox, now, complete=False
                ):
                    self._wake()
            raise

    def _store_mailbox(
        self, account: Account, mailbox: SourceMailbox, now: datetime, complete: bool
    ) -> int:
        """Store one fetch of the account; how many items and commitments now wait for the
        classifier.

        A read never classifies: an item keeps what is stored for its text and the account's
        classifier configuration (its own inference settings are part of it), and any other is
        `pending` until the background classifier has been to it. The messages of the operator
        are kept the same way, as commitments. Without a classifier to ask, the answer is
        known: `unavailable`.
        """
        prepared = self._store.prepare_mailbox(account.handle, mailbox, now)
        answers = self._classifier_for(account.name).answers
        return self._store.commit_mailbox(
            account.kind,
            prepared,
            self._config.digest(account.name),
            now,
            PENDING if answers else UNAVAILABLE,
            complete=complete,
            commitment_digest=self._config.commitment_digest(account.name),
        )
