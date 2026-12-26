#!/usr/bin/env python3
"""Probe Apple's Contacts framework on this Mac, for the operator's acceptance run (GLB-3.01).

Run it in Terminal.app in your own login on the Mac mini (a session with no window cannot show
the permission prompt; what happens over SSH is one of the things the probe is asked, and
`docs/environments.md` says when to try it). It prints one `key: value` line each: fixed words,
yes or no, and counts, never a name, a number or an error message. It writes only to a container
you name that passes the guard (not the system's default, at most 50 cards), and removes what it
made.

    pip install -c constraints.txt -e ".[contacts]"        # once, on the Mac
    .venv/bin/python scripts/contacts_probe.py read --ids  # status and containers
    .venv/bin/python scripts/contacts_probe.py run --container ID
    .venv/bin/python scripts/contacts_probe.py merge-setup --container ID
    # merge the two cards by hand in Contacts: Card > Merge Selected Cards
    .venv/bin/python scripts/contacts_probe.py merge-check --container ID
    .venv/bin/python scripts/contacts_probe.py cleanup --container ID

`docs/environments.md`, "The Contacts probe", has the whole run and the table to fill in.

Exit status: 0 when the command ran, 1 when it was refused (no access, the guard, no terminal for
a confirmation, the framework missing).
"""

import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path

from glovebox.contacts.probe_commands import main
from glovebox.contacts.probe_framework import FrameworkBackend
from glovebox.contacts.probe_model import Context

CAST = Path(__file__).resolve().parent.parent / "fixtures" / "cast.json"


def macos_major() -> int:
    try:
        return int(platform.mac_ver()[0].split(".")[0])
    except ValueError:
        return 0


if __name__ == "__main__":
    sys.exit(
        main(
            sys.argv[1:],
            Context(
                backend_factory=FrameworkBackend,
                out=sys.stdout,
                interactive=sys.stdin.isatty() and sys.stdout.isatty(),
                ask=input,
                today=datetime.now(UTC).date(),
                session="ssh" if os.environ.get("SSH_CONNECTION") else "local",
                macos_major=macos_major(),
                cast=CAST,
                launchd_label=os.environ.get("XPC_SERVICE_NAME"),
            ),
        )
    )
