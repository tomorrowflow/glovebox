"""`glovebox classification stats`: where the `unknown` values come from (GLB-1.64).

Counts only, per account and source: the stored items by classification status, and for each
semantic field how many are `unknown` and why. The output holds the operator's own account
names and numbers, and no handle, label, text or time (ADR 0001 is unchanged: the command
runs on the gate host outside MCP, and what it prints could cross the gate).
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from typing import TextIO, get_args

from glovebox.access import Account
from glovebox.classification import SEMANTIC_FIELDS
from glovebox.fields import ClassificationStatus
from glovebox.store import ClassificationOutcome

STATUSES = get_args(ClassificationStatus)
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


def render(
    accounts: Sequence[Account], outcomes: Iterable[ClassificationOutcome], out: TextIO
) -> None:
    """Two tab-separated tables, one row per account, then one per account and field."""
    by_status: Counter[tuple[str, str]] = Counter()
    by_cause: Counter[tuple[str, str, str]] = Counter()
    names = {account.handle: account.name for account in accounts}
    for outcome in outcomes:
        if outcome.account not in names:
            continue
        by_status[outcome.account, outcome.status] += 1
        for field in outcome.unknown:
            by_cause[outcome.account, field, unknown_cause(outcome, field)] += 1
    print("\t".join(("account", "source", *STATUSES)), file=out)
    for account in accounts:
        counts = (by_status[account.handle, status] for status in STATUSES)
        print("\t".join((account.name, account.kind, *map(str, counts))), file=out)
    print(file=out)
    print("\t".join(("account", "source", "field", *CAUSES)), file=out)
    for account in accounts:
        for field in SEMANTIC_FIELDS:
            counts = (by_cause[account.handle, field, cause] for cause in CAUSES)
            print("\t".join((account.name, account.kind, field, *map(str, counts))), file=out)
