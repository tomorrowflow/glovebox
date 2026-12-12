"""The background classifier: items are classified apart from any read.

A read answers from what is stored and never waits for a model (ADR 0002). An item with no
classification under the current configuration is stored as `pending`, and this worker, one
thread in the gate process, classifies it: the newest waiting item of all accounts first, one
item at a time, each result committed as soon as it is made, so that a restart loses at most
the item in flight. The text of an item is not kept (ADR 0004): the worker reads the account's
source again, holds the text of the items that wait while it does, and drops each as it is
done.
"""

import logging
import threading
from collections.abc import Callable, Collection
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta

from glovebox.access import Access, Account
from glovebox.classification import QuarantinedClassifier
from glovebox.classifier_config import ClassifierConfig
from glovebox.credentials import CredentialsError
from glovebox.sources import CALENDAR_KINDS, SourceError, SourceIncomplete, SourceMailbox
from glovebox.store import PreparedItem, Store, WaitingItem

logger = logging.getLogger(__name__)

# How long the worker waits before it asks again about items the classifier could not answer.
RETRY_AFTER = timedelta(seconds=60)
# How long an item the model refused as too long even after it was cut is left alone: asking
# again changes nothing until the model or the item does (a restart asks once more).
REFUSED_RETRY_AFTER = timedelta(days=1)


@dataclass(frozen=True)
class _Next:
    """The waiting item to classify next, and what classifies it."""

    account: Account
    config_digest: str
    classifier: QuarantinedClassifier
    waiting: WaitingItem


class BackgroundClassifier:
    def __init__(
        self,
        store: Store,
        access: Access,
        clock: Callable[[], datetime],
        classifier_for: Callable[[str], QuarantinedClassifier],
        config: ClassifierConfig,
        fetch: Callable[[Account, datetime], SourceMailbox],
        sync: AbstractContextManager[bool],
        retry: timedelta = RETRY_AFTER,
        refused_retry: timedelta = REFUSED_RETRY_AFTER,
    ) -> None:
        """`sync` is the lock that serializes the reads, each of which stores all its accounts
        under it. The worker holds it to read a source and to choose its next item, never
        while the model answers. `fetch` reads an account's source and is called with it held."""
        self._store = store
        self._access = access
        self._clock = clock
        self._classifier_for = classifier_for
        self._config = config
        self._fetch = fetch
        self._sync = sync
        self._retry = retry
        self._refused_retry = refused_retry
        # When each refused item (handle, text digest, configuration digest) is due another try.
        self._refused_until: dict[tuple[str, str, str], datetime] = {}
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
                refused_due = self._refused_due_in()
            except Exception as error:
                # The database could not be read: the thread must not die with it. A refused
                # item's backoff may be over by now, and the next pass must not follow at once.
                logger.error("background classification failed: %s", type(error).__name__)
                retry, refused_due = True, None
            # Idle until a read leaves items waiting, or, if some could not be answered, until
            # they are due another try; items the model refused are due when their backoff ends.
            waits = [self._retry.total_seconds()] if retry else []
            if refused_due is not None:
                waits.append(refused_due)
            self._wake.wait(min(waits, default=None))

    def _refused_due_in(self) -> float | None:
        """Seconds until the first refused item is due another try (0 if it already is), or
        None if no item is held back."""
        if not self._refused_until:
            return None
        return max(0.0, (min(self._refused_until.values()) - self._clock()).total_seconds())

    def _classify_waiting(self) -> bool:
        """One pass: classify what waits, always the newest item of all the accounts, until
        nothing is left that this pass has not asked about. What is waiting is looked up again
        after every item, so an item a read has left meanwhile, new or with a new text, is
        taken in its turn. True if something could not be answered or read and is worth another
        try later."""
        accounts = [a for a in self._access.accounts() if a.kind not in CALENDAR_KINDS]
        texts: dict[str, dict[str, PreparedItem]] = {}  # by account handle, then item handle
        tried: set[tuple[str, str]] = set()  # item handle and text digest asked about
        unreadable: set[str] = set()  # accounts whose source could not be read in this pass
        retry = False
        while not self._stopped.is_set():
            # A read stores all its accounts while it holds `sync`, so between reads what waits
            # is what the read left whole. The lock is not held while the model answers.
            with self._sync:
                chosen = self._newest_waiting(accounts, tried, unreadable)
            if chosen is None:
                break
            tried.add((chosen.waiting.item_handle, chosen.waiting.content_digest))
            try:
                retry |= self._classify(chosen, texts, unreadable)
            except Exception as error:
                # One item's trouble does not stop the others. Only the type is logged: an
                # exception message may hold an item's text.
                logger.error("background classification failed: %s", type(error).__name__)
                retry = True
        return retry

    def _newest_waiting(
        self,
        accounts: Collection[Account],
        tried: Collection[tuple[str, str]],
        unreadable: set[str],
    ) -> _Next | None:
        """The newest item that waits in any account whose classifier answers and whose source
        was readable, and that this pass has not asked about."""
        newest: _Next | None = None
        now = self._clock()
        self._refused_until = {k: due for k, due in self._refused_until.items() if due > now}
        for account in accounts:
            classifier = self._classifier_for(account.name)
            if account.handle in unreadable or not classifier.answers:
                continue
            config_digest = self._config.digest(account.name)
            # The account's items come newest first: its candidate is the first one not tried.
            candidate = next(
                (
                    waiting
                    for waiting in self._store.waiting_items(account.handle, config_digest)
                    if (waiting.item_handle, waiting.content_digest) not in tried
                    and (waiting.item_handle, waiting.content_digest, config_digest)
                    not in self._refused_until
                ),
                None,
            )
            if candidate and (newest is None or candidate.received > newest.waiting.received):
                newest = _Next(account, config_digest, classifier, candidate)
        return newest

    def _classify(
        self, chosen: _Next, texts: dict[str, dict[str, PreparedItem]], unreadable: set[str]
    ) -> bool:
        """Classify one item and store the result. True if the classifier could not answer or
        the source could not be read."""
        account, waiting = chosen.account, chosen.waiting
        held = texts.get(account.handle, {}).get(waiting.item_handle)
        if held is None or held.content_digest != waiting.content_digest:
            # Not read yet, or a read has stored another text since: read the source again.
            snapshot = self._snapshot(account, chosen.config_digest)
            if snapshot is None:
                unreadable.add(account.handle)
                return True
            texts[account.handle] = snapshot
            held = snapshot.get(waiting.item_handle)
            if held is None or held.content_digest != waiting.content_digest:
                return False  # gone from the source, or changed again since the read
        del texts[account.handle][waiting.item_handle]
        now = self._clock()
        classification = chosen.classifier.classify(
            held.item.text, now, received=held.item.received
        )
        self._store.store_classification(held, chosen.config_digest, classification)
        if classification.refused:
            key = (waiting.item_handle, waiting.content_digest, chosen.config_digest)
            self._refused_until[key] = now + self._refused_retry
            return False
        return classification.status == "unavailable"

    def _snapshot(self, account: Account, config_digest: str) -> dict[str, PreparedItem] | None:
        """The items of the account that wait, by handle, with their text as the source holds
        it now; None if the source cannot be read."""
        with self._sync:
            now = self._clock()
            try:
                mailbox = self._fetch(account, now)
            except SourceIncomplete as incomplete:
                # A source too large to read in one go still hands over the newest items'
                # text: the pass classifies those, and the next one fetches the rest.
                mailbox = incomplete.mailbox
            except (CredentialsError, SourceError):
                logger.warning("account %s background fetch failed", account.name)
                return None
        waiting = {w.item_handle for w in self._store.waiting_items(account.handle, config_digest)}
        prepared = self._store.prepare_mailbox(account.handle, mailbox, now)
        return {item.item_handle: item for item in prepared.items if item.item_handle in waiting}
