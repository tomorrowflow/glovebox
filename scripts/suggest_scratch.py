#!/usr/bin/env python3
"""Make the synthetic stores and the scratch gate database of the `label suggest --contacts` run in
the test container (GLB-3.06, `docs/environments.md`, "Suggesting from Contacts").

Everything it writes is fictional: a Messages database and a wacli store with the cast below, a
`session.db` whose LID map joins one LID to a cast number, a scratch gate database made empty, and
the sidecar's config (mode `0600`) that pins the test container you name. It reads no real store,
touches no Contacts and prints no name: only where the files are and the clock to pin.

    .venv/bin/python scripts/suggest_scratch.py ~/Documents/glovebox-sidecar/scratch --container ID

The cast: Bob Sample, +4915550101 (a WhatsApp chat under a LID joined to that number), and Cara
Stone, +4915550102 (an iMessage chat). A third chat, under a LID nothing joins, is a person who is
only an ID. For the run of GLB-3.06 add Bob and Cara to the test container as cards; for the run
of GLB-3.07 (`docs/environments.md`, "Adding cards to Contacts") leave them out, so that they are
the two people to confirm on no card and the command makes their cards.

It needs the `dev` extra too (`pip install -c constraints.txt -e ".[contacts,dev]"`): the stores are
built by the test fixtures. The folder must not exist yet.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.conftest import NOW  # noqa: E402
from tests.suggest_fixtures import Messages, Session, Wacli, converse  # noqa: E402

from glovebox.access import Access  # noqa: E402

BOB_LID = "98765432101234@lid"
HIDDEN_LID = "98765432109999@lid"
BOB_NUMBER_DIGITS = "4915550101"
CARA = "+4915550102"


def make_scratch(folder: Path, container: str) -> Path:
    """The synthetic stores, the scratch gate database and the config, in the new `folder`; the
    path of the config."""
    folder.mkdir(mode=0o700, parents=True)
    messages = Messages(folder / "chat.db")
    wacli = Wacli(folder / "wacli.db")
    session = Session(folder / "session.db")
    session.link(BOB_LID.removesuffix("@lid"), BOB_NUMBER_DIGITS)
    for lid in (BOB_LID, HIDDEN_LID):
        for age in (0, 1, 2):
            wacli.message(lid, age=age, sent=True)
        wacli.message(lid, age=3, sent=False)
    converse(messages, CARA, sent=[0, 1, 2], received=[3])
    gate = folder / "gate.db"
    Access(gate)  # made empty, private to the user
    config = folder / "sidecar.json"
    config.write_text(
        json.dumps(
            {
                "gate_db": str(gate),
                "sources": [
                    {"kind": "imessage", "path": str(messages.path)},
                    {"kind": "whatsapp", "path": str(wacli.path)},
                ],
                "contacts": {"container": container, "test": True, "default_region": "DE"},
            }
        ),
        encoding="utf-8",
    )
    config.chmod(0o600)
    return config


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("folder", type=Path, help="a new folder for the scratch files")
    parser.add_argument("--container", required=True, help="the identifier of the test container")
    args = parser.parse_args(argv)
    if args.folder.exists():
        print("the folder exists already: name a new one", file=sys.stderr)
        return 1
    config = make_scratch(args.folder, args.container)
    print(f"config: {config}")
    print(f"GLOVEBOX_FIXED_NOW={NOW}")
    print("3 chats made: 1 joined to a number by the LID map, 1 iMessage, 1 that is only an ID")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
