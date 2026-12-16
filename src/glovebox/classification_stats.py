"""`glovebox classification stats`: where the `unknown` values come from (GLB-1.64).

Counts only, per account and source: the stored items by classification status, and for each
semantic field how many are `unknown` and why. They are as of each account's last successful
read, whose minute every row shows (GLB-1.84); the command reads nothing from a source.
The output holds the operator's own account names and numbers, and no handle, label or text, and
no time but that sync (ADR 0001 is unchanged: the command runs on the gate host outside MCP, and
what it prints could cross the gate).
"""

from collections import Counter
from collections.abc import Sequence
from typing import TextIO

from glovebox.access import Account
from glovebox.answered_stats import last_sync_cell
from glovebox.classification import SEMANTIC_FIELDS
from glovebox.store import STATUSES, ClassificationOutcome, ClassificationSnapshot

# Why a field is `unknown`: nobody has asked yet (`pending`), the classifier could not answer
# (`failed`: the item is `unavailable`), the model's answer was `unknown`, which is valid
# (`chat_unknown`, and for a value nobody was asked to write out), the proposal failed
# validation (`validation_failure`), or the classification is older than the record of it
# (`unrecorded`).
CAUSES = ("pending", "failed", "chat_unknown", "validation_failure", "unrecorded")


def unknown_cause(outcome: ClassificationOutcome, field: str) -> str:
    """Why `field` of an item is `unknown`."""
    if outcome.status == "pending":
        return "pending"
    if outcome.status == "unavailable":
        return "failed"
    if outcome.invalid is None and outcome.status != "classified":
        return "unrecorded"  # a classified item has no validation failure to have missed
    return "validation_failure" if field in (outcome.invalid or ()) else "chat_unknown"


def render(accounts: Sequence[Account], snapshot: ClassificationSnapshot, out: TextIO) -> None:
    """Two tab-separated tables, one row per account, then one per account and field. Every row
    carries the minute of the account's last successful sync, which the counts are as of."""
    by_status: Counter[tuple[str, str]] = Counter()
    by_cause: Counter[tuple[str, str, str]] = Counter()
    names = {account.handle: account.name for account in accounts}
    for outcome in snapshot.outcomes:
        if outcome.account not in names:
            continue
        by_status[outcome.account, outcome.status] += 1
        for field in outcome.unknown:
            by_cause[outcome.account, field, unknown_cause(outcome, field)] += 1
    synced = {
        account.handle: last_sync_cell(snapshot.last_syncs.get(account.handle))
        for account in accounts
    }
    print("\t".join(("account", "source", "last_sync", *STATUSES)), file=out)
    for account in accounts:
        counts = (by_status[account.handle, status] for status in STATUSES)
        row = (account.name, account.kind, synced[account.handle], *map(str, counts))
        print("\t".join(row), file=out)
    print(file=out)
    print("\t".join(("account", "source", "last_sync", "field", *CAUSES)), file=out)
    for account in accounts:
        for field in SEMANTIC_FIELDS:
            counts = (by_cause[account.handle, field, cause] for cause in CAUSES)
            row = (account.name, account.kind, synced[account.handle], field, *map(str, counts))
            print("\t".join(row), file=out)
