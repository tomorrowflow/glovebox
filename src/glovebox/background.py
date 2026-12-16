"""The background classifier: items are classified apart from any read.

A read answers from what is stored and never waits for a model (ADR 0002). An item with no
classification under the current configuration is stored as `pending`, and this worker, one
thread in the gate process, classifies it: the newest waiting item of all accounts first, one
item at a time, each result committed as soon as it is made, so that a restart loses at most
the item in flight. The text of an item is not kept (ADR 0004): the worker reads the account's
source again, holds the text of the items that wait while it does, and drops each as it is
done. For an item of a messenger account it holds, from the same read, the earlier messages of
its thread (`thread_context.py`), and drops them with it.

The operator's own messages wait the same way, as commitments, and are read only when no item
waits: before every message the worker looks for waiting items again, so that an item a read
has left meanwhile is classified before the next message. The first pass over the 30-day window
of messages is therefore one run of the same loop, in the background and at the newest first,
and every message is read once: a stored commitment stays for its message and configuration
(`Store.commit_mailbox`).
"""

import logging
import threading
import time
from collections.abc import Callable, Collection
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta

from glovebox.access import Access, Account
from glovebox.classification import COMMITMENT_INVALID, Commitment, QuarantinedClassifier
from glovebox.classifier_config import ClassifierConfig
from glovebox.credentials import CredentialsError
from glovebox.sources import (
    CALENDAR_KINDS,
    MESSENGER_KINDS,
    SourceError,
    SourceIncomplete,
    SourceMailbox,
)
from glovebox.store import (
    PreparedItem,
    PreparedMailbox,
    PreparedMessage,
    Store,
    WaitingItem,
    WaitingMessage,
)
from glovebox.thread_context import EarlierMessage, earlier_messages

logger = logging.getLogger(__name__)

# How long the worker waits before it asks again about items the classifier could not answer.
RETRY_AFTER = timedelta(seconds=60)
# How long an item the model refused as too long even after it was cut is left alone: asking
# again changes nothing until the model or the item does (a restart asks once more).
REFUSED_RETRY_AFTER = timedelta(days=1)
# How many messages of the operator are read between two lines of the log that count them.
PROGRESS_EVERY = 100


@dataclass(frozen=True)
class _Next:
    """The waiting item to classify next, and what classifies it."""

    account: Account
    config_digest: str
    classifier: QuarantinedClassifier
    waiting: WaitingItem


@dataclass(frozen=True)
class _Held:
    """A waiting item with its text as the source holds it now, and the earlier messages of its
    thread picked from the same read where its classifier takes them. Both are held until the
    item is done and then dropped together; neither is stored."""

    prepared: PreparedItem
    earlier: tuple[EarlierMessage, ...] = ()


@dataclass(frozen=True)
class _NextMessage:
    """The waiting message of the operator to read for a promise next, and what reads it."""

    account: Account
    commitment_digest: str
    classifier: QuarantinedClassifier
    waiting: WaitingMessage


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
        fetch_outgoing: Callable[[Account, datetime], SourceMailbox] | None = None,
    ) -> None:
        """`sync` is the lock that serializes the reads, each of which stores all its accounts
        under it. The worker holds it to read a source and to choose its next item, never
        while the model answers. `fetch` reads an account's source and is called with it held;
        `fetch_outgoing` reads it for the text of the messages of the operator that wait, where
        that is another read than the items' (a mailbox's Sent folder), and is `fetch` if none
        is given. It is called with no lock held, for a source that is slow must not hold up a
        read, so it may run beside one: what it reads is used only if the account still has the
        source and the configuration it was read for."""
        self._store = store
        self._access = access
        self._clock = clock
        self._classifier_for = classifier_for
        self._config = config
        self._fetch = fetch
        self._fetch_outgoing = fetch_outgoing or fetch
        self._sync = sync
        self._retry = retry
        self._refused_retry = refused_retry
        # When each refused item (handle, text digest, configuration digest) is due another try;
        # a message of the operator is the account handle, message digest and configuration
        # digest.
        self._refused_until: dict[tuple[str, str, str], datetime] = {}
        # How many messages of the operator the classifier has read since the start, how long it
        # took over them, and how many of them the log has counted.
        self._messages_read = 0
        self._message_seconds = 0.0
        self._messages_logged = 0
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
        texts: dict[str, dict[str, _Held]] = {}  # by account handle, then item handle
        tried: set[tuple[str, str]] = set()  # item handle and text digest asked about
        # The same for the messages of the operator: by account handle, then message digest.
        messages: dict[str, dict[str, PreparedMessage]] = {}
        tried_messages: set[tuple[str, str]] = set()  # account handle and message digest
        unreadable: set[str] = set()  # accounts whose source could not be read in this pass
        unread: set[str] = set()  # accounts whose read gave no message of the operator's
        retry = False
        while not self._stopped.is_set():
            # A read stores all its accounts while it holds `sync`, so between reads what waits
            # is what the read left whole. The lock is not held while the model answers.
            with self._sync:
                chosen = self._newest_waiting(accounts, tried, unreadable)
                # A message of the operator is read only when no item waits anywhere.
                message = (
                    None
                    if chosen
                    else self._newest_waiting_message(accounts, tried_messages, unreadable | unread)
                )
            try:
                if chosen is not None:
                    tried.add((chosen.waiting.item_handle, chosen.waiting.content_digest))
                    retry |= self._classify(chosen, texts, unreadable)
                elif message is not None:
                    tried_messages.add((message.account.handle, message.waiting.message_digest))
                    retry |= self._classify_message(message, messages, unreadable, unread)
                else:
                    break
            except Exception as error:
                # One item's trouble does not stop the others. Only the type is logged: an
                # exception message may hold an item's text.
                logger.error("background classification failed: %s", type(error).__name__)
                retry = True
        self._log_messages_read()
        return retry

    def _log_messages_read(self) -> None:
        """Count the messages of the operator read so far, and the seconds the classifier took
        over them, in the log: counts and seconds only, which are what the operator measures on
        the first pass over the window and records (docs/inference.md). A warning, because the
        service logs nothing below that level."""
        if self._messages_read != self._messages_logged:
            self._messages_logged = self._messages_read
            logger.warning(
                "outgoing messages read: %d in %.1f seconds",
                self._messages_read,
                self._message_seconds,
            )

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
        self, chosen: _Next, texts: dict[str, dict[str, _Held]], unreadable: set[str]
    ) -> bool:
        """Classify one item and store the result. True if the classifier could not answer or
        the source could not be read."""
        account, waiting = chosen.account, chosen.waiting
        held = texts.get(account.handle, {}).get(waiting.item_handle)
        if held is None or held.prepared.content_digest != waiting.content_digest:
            # Not read yet, or a read has stored another text since: read the source again.
            snapshot = self._snapshot(account, chosen.config_digest, chosen.classifier)
            if snapshot is None:
                unreadable.add(account.handle)
                return True
            texts[account.handle] = snapshot
            held = snapshot.get(waiting.item_handle)
            if held is None or held.prepared.content_digest != waiting.content_digest:
                return False  # gone from the source, or changed again since the read
        del texts[account.handle][waiting.item_handle]
        now = self._clock()
        item = held.prepared.item
        classification = chosen.classifier.classify(
            item.text, received=item.received, earlier=held.earlier
        )
        self._store.store_classification(held.prepared, chosen.config_digest, classification)
        if classification.refused:
            key = (waiting.item_handle, waiting.content_digest, chosen.config_digest)
            self._refused_until[key] = now + self._refused_retry
            return False
        return classification.status == "unavailable"

    def _newest_waiting_message(
        self,
        accounts: Collection[Account],
        tried: Collection[tuple[str, str]],
        unreadable: set[str],
    ) -> _NextMessage | None:
        """The newest message of the operator that waits in any account whose classifier
        answers and whose source was readable, and that this pass has not asked about."""
        newest: _NextMessage | None = None
        for account in accounts:
            classifier = self._classifier_for(account.name)
            if account.handle in unreadable or not classifier.answers:
                continue
            digest = self._config.commitment_digest(account.name)
            # The account's messages come newest first: its candidate is the first one not tried
            # or refused, which is among that many and one: no more are read from the store.
            held_back = sum(handle == account.handle for handle, _ in tried) + sum(
                key[0] == account.handle for key in self._refused_until
            )
            candidate = next(
                (
                    waiting
                    for waiting in self._store.waiting_commitments(
                        account.handle, digest, held_back + 1
                    )
                    if (account.handle, waiting.message_digest) not in tried
                    and (account.handle, waiting.message_digest, digest) not in self._refused_until
                ),
                None,
            )
            if candidate and (newest is None or candidate.sent > newest.waiting.sent):
                newest = _NextMessage(account, digest, classifier, candidate)
        return newest

    def _classify_message(
        self,
        chosen: _NextMessage,
        held: dict[str, dict[str, PreparedMessage]],
        unreadable: set[str],
        unread: set[str],
    ) -> bool:
        """Read one message of the operator for a promise and store the commitment. True if
        the classifier could not answer or the source could not be read, or the account changed
        since it was read. `unread` collects the accounts whose read gave no message at all, or
        that changed, which are left alone for the rest of the pass."""
        account, waiting = chosen.account, chosen.waiting
        message = held.get(account.handle, {}).get(waiting.message_digest)
        if message is None:
            if held.get(account.handle):
                # The read that holds the others has not got it: it is gone from the source
                # since the read stored it, or the source could not hand it over. Reading again
                # would only say the same.
                return False
            snapshot = self._snapshot_messages(account, chosen.commitment_digest)
            if snapshot is None:
                unreadable.add(account.handle)
                return True
            held[account.handle] = snapshot
            message = snapshot.get(waiting.message_digest)
            if message is None:
                if not snapshot:
                    unread.add(account.handle)  # nothing to be had: not once for each message
                return False
        del held[account.handle][waiting.message_digest]
        if message.message.text is None:
            # The source has the message and no text of it: nothing to ask the model, and the
            # answer is `unknown`, as for a model's answer that cannot be used.
            if not self._store_commitment(chosen, waiting.message_digest, COMMITMENT_INVALID):
                unread.add(account.handle)
                return True
            return False
        now = self._clock()
        began = time.monotonic()
        result = chosen.classifier.classify_outgoing(
            message.message.text, sent=message.message.sent
        )
        self._message_seconds += time.monotonic() - began
        self._messages_read += 1
        if self._messages_read % PROGRESS_EVERY == 0:
            self._log_messages_read()
        if not self._store_commitment(chosen, waiting.message_digest, result):
            unread.add(account.handle)  # what is read of it was for another source: not again
            return True
        if result.refused:
            key = (account.handle, waiting.message_digest, chosen.commitment_digest)
            self._refused_until[key] = now + self._refused_retry
            return False
        return result.status == "unavailable"

    def _snapshot(
        self, account: Account, config_digest: str, classifier: QuarantinedClassifier
    ) -> dict[str, _Held] | None:
        """The items of the account that wait, by handle, with their text as the source holds
        it now; None if the source cannot be read. An item of a messenger account whose
        classifier takes context is held with the earlier messages of its thread, from the same
        read (`thread_context.py`)."""
        prepared = self._prepared(account, self._fetch)
        if prepared is None:
            return None
        waiting = {w.item_handle for w in self._store.waiting_items(account.handle, config_digest)}
        wanted = [item for item in prepared.items if item.item_handle in waiting]
        earlier = (
            earlier_messages(
                (item.item for item in wanted),
                (item.item for item in prepared.items),
                prepared.outgoing,
            )
            if account.kind in MESSENGER_KINDS and classifier.takes_context
            else {}
        )
        return {
            item.item_handle: _Held(item, earlier.get(item.item.upstream_id, ())) for item in wanted
        }

    def _snapshot_messages(
        self, account: Account, commitment_digest: str
    ) -> dict[str, PreparedMessage] | None:
        """The messages of the operator that wait, by digest, with their text as the source
        holds it now; None if the source cannot be read, or the account or its configuration
        changed while it was.

        The source is read with no lock held: a mailbox's Sent folder can be slow and large, and
        no read of an incoming item may wait for it. The lock is taken to choose from what was
        read, once the account is seen to be what it was."""
        now = self._clock()
        mailbox = self._fetched(account, self._fetch_outgoing, now)
        if mailbox is None:
            return None
        with self._sync:
            if not self._current(account, commitment_digest):
                return None
            prepared = self._store.prepare_mailbox(account.handle, mailbox, now)
            waiting = {
                w.message_digest
                for w in self._store.waiting_commitments(account.handle, commitment_digest)
            }
        return {
            message.message_digest: message
            for message in prepared.commitments
            if message.message_digest in waiting
        }

    def _current(self, account: Account, commitment_digest: str) -> bool:
        """Whether the account still has the source and the classifier configuration a read of
        it was made for. Call it with `sync` held, so that no read is changing them."""
        latest = next((a for a in self._access.accounts() if a.handle == account.handle), None)
        return (
            latest is not None
            and (latest.kind, latest.source, latest.credentials)
            == (account.kind, account.source, account.credentials)
            and self._config.commitment_digest(account.name) == commitment_digest
        )

    def _store_commitment(
        self, chosen: _NextMessage, message_digest: str, result: Commitment
    ) -> bool:
        """Store one message's commitment, if the account is still what the message was read
        from. False if it is not: a source or configuration that changed while the model
        answered leaves the commitment to be made again, from what the account has now."""
        account = chosen.account
        with self._sync:
            if not self._current(account, chosen.commitment_digest):
                return False
            self._store.store_commitment(
                account.handle, message_digest, chosen.commitment_digest, result
            )
            return True

    def _prepared(
        self, account: Account, fetch: Callable[[Account, datetime], SourceMailbox]
    ) -> PreparedMailbox | None:
        """One read of the account's source by `fetch`, ready for the store; None if it cannot
        be read. The lock is held while the source is read, so that no read stores under it."""
        with self._sync:
            now = self._clock()
            mailbox = self._fetched(account, fetch, now)
        if mailbox is None:
            return None
        return self._store.prepare_mailbox(account.handle, mailbox, now)

    def _fetched(
        self, account: Account, fetch: Callable[[Account, datetime], SourceMailbox], now: datetime
    ) -> SourceMailbox | None:
        """One read of the account's source by `fetch`; None if it cannot be read."""
        try:
            return fetch(account, now)
        except SourceIncomplete as incomplete:
            # A source too large to read in one go still hands over the newest messages'
            # text: the pass classifies those, and the next one fetches the rest.
            return incomplete.mailbox
        except (CredentialsError, SourceError):
            logger.warning("account %s background fetch failed", account.name)
            return None
