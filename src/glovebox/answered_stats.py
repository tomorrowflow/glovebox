"""`glovebox answered stats`: why items read `answered: unknown` (GLB-1.83).

Counts only, per account and source: the stored items that read `yes`, `no`, or `unknown` for one
of two reasons (the source delivers none of the operator's own messages, or a span in which some
may be missing ends after the item), and how many messages and spans of the operator's the gate
holds. They are as of the account's last successful read, whose minute each row shows (GLB-1.84):
the command reads nothing from a source, so a number moves only when an agent's read selects the
account. The output holds the operator's own account names, and no handle, label or text, and no
time but that sync (ADR 0001 is unchanged: the command runs on the gate host outside MCP, and
the sync time is what `list_accounts` serves).
"""

from collections.abc import Iterable, Sequence
from typing import TextIO

from glovebox.access import Account
from glovebox.store import AnsweredCounts

COLUMNS = ("yes", "no", "unknown_not_delivered", "unknown_gap", "outgoing", "gaps")


def last_sync_cell(last_sync: str | None) -> str:
    """The minute of an account's last successful sync, or `never`."""
    return "never" if last_sync is None else last_sync


def render(accounts: Sequence[Account], counts: Iterable[AnsweredCounts], out: TextIO) -> None:
    """A tab-separated table, one row per account; an account with nothing stored is a row of
    zeros."""
    stored = {entry.account: entry for entry in counts}
    print("\t".join(("account", "source", "last_sync", *COLUMNS)), file=out)
    for account in accounts:
        entry = stored.get(account.handle, AnsweredCounts(account.handle))
        values = (getattr(entry, column) for column in COLUMNS)
        row = (account.name, account.kind, last_sync_cell(entry.last_sync), *map(str, values))
        print("\t".join(row), file=out)
