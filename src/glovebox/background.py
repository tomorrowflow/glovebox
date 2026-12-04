"""The background classifier: items are classified apart from any read.

A read answers from what is stored and never waits for a model (ADR 0002). An item with no
classification under the current configuration is stored as `pending`, and this worker, one
thread in the gate process, classifies it: newest first, one item at a time, each result
committed as soon as it is made, so that a restart loses at most the item in flight. The
text of an item is not kept (ADR 0004): the worker reads the account's source again, holds the
text of the items it still has to classify while it does, and drops each as it is done.
"""

import logging
import threading
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta

from glovebox.access import Access, Account
from glovebox.classification import QuarantinedClassifier
from glovebox.classifier_config import ClassifierConfig
from glovebox.credentials import CredentialsError
from glovebox.sources import CALENDAR_KINDS, SourceError, SourceMailbox
from glovebox.store import PreparedItem, Store

logger = logging.getLogger(__name__)


class BackgroundClassifier:
    def __init__(
        self,
        store: Store,
        access: Access,
        clock: Callable[[], datetime],
        classifier_for: Callable[[str], QuarantinedClassifier],
        config: ClassifierConfig,
        fetch: Callable[[Account, datetime], SourceMailbox],
        sync: threading.Lock,
        retry: timedelta,
    ) -> None:
        """`fetch` reads an account's source; it is called with `sync` held, the lock that
        also serializes the reads, which release it before the model is asked anything."""
        self._store = store
        self._access = access
        self._clock = clock
        self._classifier_for = classifier_for
        self._config = config
        self._fetch = fetch
        self._sync = sync
        self._retry = retry
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="classifier", daemon=True)

    def start(self) -> None:
        """Start working. The first pass takes up what an earlier run left pending."""
        self._thread.start()

    def stop(self) -> None:
        """Stop after the item in flight. The thread never keeps the process alive."""
        self._stopped.set()
        self._wake.set()

    def wake(self) -> None:
        """Items are waiting: start a pass now, or after the one that is running."""
        self._wake.set()

    def _run(self) -> None:
        while not self._stopped.is_set():
            self._wake.clear()
            try:
                retry = self._classify_waiting()
            except Exception as error:
                # The database could not be read: the thread must not die with it.
                logger.error("background classification failed: %s", type(error).__name__)
                retry = True
            # Idle until a read leaves items waiting, or, if some could not be answered, until
            # they are due another try.
            self._wake.wait(self._retry.total_seconds() if retry else None)

    def _classify_waiting(self) -> bool:
        """One pass over the accounts: classify what waits. True if something could not be
        answered and is worth another try later."""
        retry = False
        for account in self._access.accounts():
            if self._stopped.is_set():
                break
            if account.kind in CALENDAR_KINDS:
                continue
            try:
                retry |= self._classify_account(account)
            except Exception as error:
                # One account's trouble does not stop the others. Only the type is logged: an
                # exception message may hold an item's text.
                logger.error("background classification failed: %s", type(error).__name__)
                retry = True
        return retry

    def _classify_account(self, account: Account) -> bool:
        config_digest = self._config.digest(account.name)
        classifier = self._classifier_for(account.name)
        if not classifier.answers or not self._store.waiting_items(account.handle, config_digest):
            return False
        waiting = self._queue(account, config_digest)
        if waiting is None:
            return True
        queue, known = waiting
        retry = False
        while queue and not self._stopped.is_set():
            item = queue.popleft()
            classification = classifier.classify(item.item.text, self._clock())
            self._store.store_classification(item, config_digest, classification)
            retry |= classification.status == "unavailable"
            if self._wake.is_set() and not known.issuperset(
                self._store.waiting_items(account.handle, config_digest)
            ):
                # A read has left items this queue does not know: the newest go first.
                waiting = self._queue(account, config_digest)
                if waiting is None:
                    return True
                queue, known = waiting
        return retry

    def _queue(
        self, account: Account, config_digest: str
    ) -> tuple["deque[PreparedItem]", set[str]] | None:
        """The items of the account that wait, newest first, with their text as the source holds
        it now, and the handles of everything that waited; None if the source cannot be read.
        An item the source no longer holds, or that a read has not stored yet, is not in the
        queue."""
        with self._sync:
            now = self._clock()
            try:
                mailbox = self._fetch(account, now)
            except (CredentialsError, SourceError):
                logger.warning("account %s background fetch failed", account.name)
                return None
        prepared = {
            item.item_handle: item
            for item in self._store.prepare_mailbox(account.handle, mailbox, now).items
        }
        waiting = self._store.waiting_items(account.handle, config_digest)
        return deque(prepared[handle] for handle in waiting if handle in prepared), set(waiting)
