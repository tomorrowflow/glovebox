#!/usr/bin/env python3
"""Make the synthetic stores and the scratch gate database of the `label suggest` run in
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

With `--for-sync` (GLB-4.04, `docs/environments.md`, "The gate to Contacts: the operator's run") it
makes three more cases for the Contacts sync: two people with a two-way WhatsApp chat who are on no
card, Dana (+4915550131, push name `Dana Sender`) and Erik (+4915550132, no name held),
who become candidate cards (so do Bob and Cara above, with no hint, where they are no cards: leave
them out of the container to see all four, three in the first run and one in the next), and Fay,
whose LID is tied in the gate to her card's number +4915550134 (the label and the tie are made by
`--for-sync` in the scratch gate: Fay Sample; make her marked card by hand) and which the LID map
now joins to the number +4915550135, which no card holds. The earlier counts are those of a run
without the flag.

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

from glovebox.access import Access, LabelTie  # noqa: E402

BOB_LID = "98765432101234@lid"
DANA_JID = "4915550131@s.whatsapp.net"
ERIK_JID = "4915550132@s.whatsapp.net"
FAY_NUMBER = "+4915550134"
FAY_LID = "98765432104444@lid"
FAY_NEW_DIGITS = "4915550135"
HIDDEN_LID = "98765432109999@lid"
BOB_NUMBER_DIGITS = "4915550101"
CARA = "+4915550102"


def make_scratch(folder: Path, container: str, *, for_sync: bool = False) -> Path:
    """The synthetic stores, the scratch gate database and the config, in the new `folder`; the
    path of the config. With `for_sync` the three cases of the Contacts sync as well."""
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
    access = Access(gate)  # made empty, private to the user
    if for_sync:
        for jid in (DANA_JID, ERIK_JID):
            for age in (1, 2, 3):
                wacli.message(jid, age=age, sent=True)
            wacli.message(jid, age=1, sent=False)
        wacli.contact(DANA_JID, push_name="Dana Sender")  # Erik's contact holds no name: no hint
        wacli.message(FAY_LID, age=1, sent=False)
        session.link(FAY_LID.removesuffix("@lid"), FAY_NEW_DIGITS)
        access.write_contact_labels_with_ties(
            [(FAY_NUMBER, "Fay Sample"), (FAY_LID, "Fay Sample")],
            [LabelTie(FAY_LID, FAY_NUMBER, "Fay Sample")],
        )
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
    parser.add_argument(
        "--for-sync", action="store_true", help="also the three cases of the Contacts sync"
    )
    args = parser.parse_args(argv)
    if args.folder.exists():
        print("the folder exists already: name a new one", file=sys.stderr)
        return 1
    config = make_scratch(args.folder, args.container, for_sync=args.for_sync)
    print(f"config: {config}")
    print(f"GLOVEBOX_FIXED_NOW={NOW}")
    print("3 chats made: 1 joined to a number by the LID map, 1 iMessage, 1 that is only an ID")
    if args.for_sync:
        print("for the sync: 2 candidates, 1 LID whose number changed (label and tie in the gate)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
