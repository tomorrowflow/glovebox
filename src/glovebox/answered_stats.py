"""`glovebox answered stats`: why items read `answered: unknown` (GLB-1.83).

Counts only, per account and source: the stored items that read `yes`, `no`, or `unknown` for one
of two reasons (the source delivers none of the operator's own messages, or a span in which some
may be missing ends after the item), and how many messages and spans of the operator's the gate
holds. The output holds the operator's own account names, and no handle, label, text or time
(ADR 0001 is unchanged: the command runs on the gate host outside MCP).
"""

from collections.abc import Iterable, Sequence
from typing import TextIO

from glovebox.access import Account
from glovebox.store import AnsweredCounts

COLUMNS = ("yes", "no", "unknown_not_delivered", "unknown_gap", "outgoing", "gaps")


def render(accounts: Sequence[Account], counts: Iterable[AnsweredCounts], out: TextIO) -> None:
    """A tab-separated table, one row per account; an account with nothing stored is a row of
    zeros."""
    stored = {entry.account: entry for entry in counts}
    print("\t".join(("account", "source", *COLUMNS)), file=out)
    for account in accounts:
        entry = stored.get(account.handle, AnsweredCounts(account.handle))
        values = (getattr(entry, column) for column in COLUMNS)
        print("\t".join((account.name, account.kind, *map(str, values))), file=out)
