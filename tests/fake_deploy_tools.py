"""The fake macOS tools of `tests/test_deploy_prod.py` (GLB-4.08, `scripts/deploy-prod.sh`).

`tests/deploy_world.py` puts a tiny shell wrapper for each tool first on the PATH of the script;
the wrapper runs this file, `python -I tests/fake_deploy_tools.py TOOL ARGS...`. The fakes answer
only the forms the script uses and refuse any other (exit status 2, one line on stderr), so that a
new form in the script fails a test and never goes unnoticed. State is a directory (`FAKE_STATE`):

- `flags/NAME` (the text of the file is the flag's value) is how a test breaks something;
- `loaded/LABEL`, `running/LABEL`, `listening` and `busy` are what the fake launchd, `lsof` and
  `pgrep` report;
- `calls.log` is every call that matters, in order: no token value is ever written to it;
- `issued_tokens` is where the fake `glovebox` keeps the token values it printed, for the tests to
  look for them elsewhere and nowhere else.

Nothing here touches the real machine: the "database" is a SQLite file of three small tables.
"""

import hashlib
import os
import plistlib
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("FAKE_STATE", "/nonexistent"))
HOME = Path(os.environ.get("HOME", "/nonexistent"))
REPO = HOME / "glovebox"
SHORT = {"glovebox.prod.gate": "gate", "glovebox.prod.contacts-sync": "sync"}

SCHEMA = """
create table contact_labels (identity text primary key, label text not null);
create table accounts (name text primary key, handle text not null, kind text not null);
create table tokens (
    id integer primary key, digest text not null, label text not null,
    created text not null, revoked text
);
"""


def log(line: str) -> None:
    with (STATE / "calls.log").open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def flag(name: str) -> str | None:
    path = STATE / "flags" / name
    return path.read_text(encoding="utf-8").strip() if path.exists() else None


def git(*args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def head() -> str:
    return git("rev-parse", "--short", "HEAD")


def migrate() -> None:
    """What opening the database with a release that migrates it does."""
    script = REPO / "migrate.sql"
    if script.exists():
        connection = sqlite3.connect(os.environ["GLOVEBOX_DB"])
        connection.executescript(script.read_text(encoding="utf-8"))
        connection.commit()
        connection.close()


def write_wrapper(path: Path, tool: str, *leading: str) -> None:
    words = " ".join(f'"{word}"' for word in leading)
    path.write_text(
        f'#!/bin/sh\nexec "$FAKE_PY" -I "$FAKE_TOOLS" {tool} {words} "$@"\n', encoding="utf-8"
    )
    path.chmod(0o755)


def make_venv(directory: Path, interpreter: Path) -> None:
    """A virtualenv of the fakes: `python` is the interpreter it was made with."""
    shutil.rmtree(directory, ignore_errors=True)
    (directory / "bin").mkdir(parents=True)
    (directory / "bin" / "python").symlink_to(interpreter)
    write_wrapper(directory / "bin" / "pip", "pip")
    write_wrapper(directory / "bin" / "glovebox", "glovebox")


def refuse(tool: str, args: list[str]) -> int:
    print(f"fake {tool}: not a form the deploy script uses: {args}", file=sys.stderr)
    return 2


# --- launchd, lsof, pgrep, sleep -----------------------------------------------------------------


def launchctl(args: list[str]) -> int:
    log("launchctl " + " ".join(args))
    if args[0] == "print" and len(args) == 2:
        target = args[1]
        if re.fullmatch(r"gui/\d+", target):
            return 113 if flag("no_gui") is not None else 0
        label = target.split("/", 2)[2]
        if not (STATE / "loaded" / label).exists():
            print("Could not find service", file=sys.stderr)
            return 113
        running = (STATE / "running" / label).exists()
        print(f"\tstate = {'running' if running else 'waiting'}")
        return 0
    if args[0] == "bootout" and len(args) == 2:
        label = args[1].split("/", 2)[2]
        short = SHORT[label]
        if flag(f"stuck_{short}") is not None:
            return 0
        if (STATE / "running" / label).exists():
            log(f"killed a running {short}")
            (STATE / "running" / label).unlink()
        (STATE / "loaded" / label).unlink(missing_ok=True)
        if short == "gate":
            (STATE / "listening").unlink(missing_ok=True)
        return 0
    if args[0] == "bootstrap" and len(args) == 3:
        label = plistlib.loads(Path(args[2]).read_bytes())["Label"]
        short = SHORT[label]
        if flag(f"bootstrap_fails_{short}") is not None or (STATE / "loaded" / label).exists():
            print("Bootstrap failed: 5: Input/output error", file=sys.stderr)
            return 5
        if flag(f"bootstrap_hangs_{short}") is not None:
            (STATE / "bootstrap_started").touch()
            time.sleep(60)  # a signal ends it before the agent is loaded
            return 0
        if flag(f"bootstrap_unlisted_{short}") is not None:
            return 0  # launchctl said yes, and `print` never lists the agent
        (STATE / "loaded" / label).touch()
        log(f"started {short} at {head()}")
        if short == "gate":
            migrate()
            if flag("gate_never_listens") is None:
                (STATE / "listening").touch()
        else:
            first_run()
        return 0
    return refuse("launchctl", args)


def first_run() -> None:
    """The log of a scheduled run: it says when it began, first (the marker), and `state:` last.
    `sync_run` is `none` (no run begins), `unfinished` (the marker, and the run goes on for ever),
    `no_outcome` (the marker and a fixed line of a run the limit ended, never a state) or, by
    default, whole."""
    mode = flag("sync_run") or "whole"
    if mode == "none":
        return
    log_file = HOME / "Library" / "Logs" / "glovebox" / "contacts-sync.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as handle:
        handle.write("contacts sync: scheduled run at 2026-12-29T10:00\n")
        if mode == "no_outcome":
            handle.write("glovebox: the Contacts sync ran longer than 5 minutes and was stopped\n")
        elif mode == "whole":
            handle.write(f"state: {flag('sync_state') or 'ok'}\n")
    if mode == "unfinished":
        (STATE / "running" / "glovebox.prod.contacts-sync").write_text("forever", encoding="utf-8")


def lsof(args: list[str]) -> int:
    if args == ["-nP", "-iTCP:8765", "-sTCP:LISTEN"]:
        if (STATE / "listening").exists():
            print("glovebox 123 frogger TCP 127.0.0.1:8765 (LISTEN)")
            return 0
        return 1
    return refuse("lsof", args)


def pgrep(args: list[str]) -> int:
    """A process of the checkout is `busy`: of the venv (the gate, the supervisor) or a worker."""
    if (
        len(args) == 2
        and args[0] == "-f"
        and (".venv/bin/" in args[1] or "-m glovebox " in args[1])
    ):
        kind = flag("busy_kind") or "venv"
        asked = "venv" if ".venv/bin/" in args[1] else "worker"
        return 0 if (STATE / "busy").exists() and kind == asked else 1
    return refuse("pgrep", args)


def sleep(args: list[str]) -> int:
    """No waiting: the seconds are added up, and a second passes for what runs in the fake world."""
    if len(args) != 1 or not args[0].isdigit():
        return refuse("sleep", args)
    with (STATE / "slept").open("a", encoding="utf-8") as handle:
        handle.write(args[0] + "\n")
    for path in [*(STATE / "running").glob("*"), STATE / "busy"]:
        if not path.exists() or path.read_text(encoding="utf-8").strip() == "forever":
            continue
        left = int(path.read_text(encoding="utf-8")) - 1
        if left <= 0:
            path.unlink()
            log(f"{path.name} ended")
        else:
            path.write_text(str(left), encoding="utf-8")
    return 0


def plutil(args: list[str]) -> int:
    if len(args) == 2 and args[0] == "-lint":
        try:
            plistlib.loads(Path(args[1]).read_bytes())
        except Exception:
            return 1
        return 1 if flag("lint_fails") is not None else 0
    return refuse("plutil", args)


def curl(args: list[str]) -> int:
    url = args[-1]
    if args[:2] != ["-fsS", "--max-time"] or "Accept: application/vnd.github+json" not in args:
        return refuse("curl", args)
    match = re.fullmatch(r".*/commits/([0-9a-f]{40})/check-runs\?per_page=100", url)
    if match is None:
        return refuse("curl", args)
    log(f"curl check-runs {match.group(1)[:7]}")
    document = STATE / "ci" / f"{match.group(1)}.json"
    if not document.exists():
        return 22
    sys.stdout.write(document.read_text(encoding="utf-8"))
    return 0


# --- SQLite ---------------------------------------------------------------------------------------


def sqlite3_cli(args: list[str]) -> int:
    connection = sqlite3.connect(args[0])
    for command in args[1:]:
        if command.startswith(".timeout "):
            continue
        if command.startswith(".backup "):
            if flag("backup_fails") is not None:
                return 1
            target = command[len(".backup ") :].strip("'")
            copy = sqlite3.connect(target)
            connection.backup(copy)
            if flag("backup_drops_row") is not None:
                copy.execute("delete from contact_labels where identity = 'id-1'")
                copy.commit()
            copy.close()
        elif command == ".schema":
            for (text,) in connection.execute(
                "select sql from sqlite_master where sql is not null order by name"
            ):
                print(text + ";")
        elif command.startswith("."):
            return refuse("sqlite3", args)
        elif command == "pragma integrity_check":
            seen = STATE / "integrity_calls"
            count = int(seen.read_text(encoding="utf-8")) + 1 if seen.exists() else 1
            seen.write_text(str(count), encoding="utf-8")
            limit = flag("bad_integrity_from")
            bad = limit is not None and count >= int(limit)
            print("*** in database main ***" if bad else "ok")
        elif command.startswith("select (select count") and (
            flag("restore_counts_lie") is not None and Path(args[0] + ".migrated").exists()
        ):
            print("9 9 9")  # a restore that did not give the backup's rows back
        else:
            for row in connection.execute(command):
                print("|".join(str(value) for value in row))
    connection.close()
    if ".schema" in args and flag("journal_after_schema") is not None:
        Path(args[0] + "-journal").write_text("journal", encoding="utf-8")
    return 0


# --- the virtualenv: interpreter, pip, glovebox ---------------------------------------------------


def interpreter(args: list[str]) -> int:
    name, itself, rest = args[0], Path(args[1]), args[2:]
    if rest[:2] == ["-m", "venv"] and rest[2] == "--clear" and len(rest) == 4:
        log(f"venv {name} at {head()}")
        other = flag("other_interpreter_at")
        if other is not None and git("rev-parse", "HEAD").startswith(other):
            itself = HOME / "brew" / "python3.13"
        make_venv(Path(rest[3]), itself)
        return 0
    if rest == ["-c", "import Contacts"]:
        return 1 if flag("no_contacts_module") is not None else 0
    os.execv(sys.executable, [sys.executable, *rest])


def pip(args: list[str]) -> int:
    log(f"pip at {head()} " + " ".join(args))
    if flag("pip_fails_at") is not None and git("rev-parse", "HEAD").startswith(
        flag("pip_fails_at") or "-"
    ):
        print("\n[notice] A new release of pip is available\n")
        print("ERROR: no matching distribution found")
        return 1
    return 0


def glovebox(args: list[str]) -> int:
    migrate()
    log(f"glovebox {head()} " + " ".join(args))
    connection = sqlite3.connect(os.environ["GLOVEBOX_DB"])
    if args[:2] == ["account", "list"]:
        for name, handle, kind in connection.execute("select name, handle, kind from accounts"):
            print(f"{name}\t{handle}\t{kind}\tsource\t-\t-\t-")
    elif args[:2] == ["token", "issue"]:
        label = args[args.index("--label") + 1]
        value = "gbx_" + secrets.token_urlsafe(24)
        digest = hashlib.sha256(value.encode()).hexdigest()
        connection.execute(
            "insert into tokens (digest, label, created) values (?, ?, ?)", (digest, label, "now")
        )
        connection.commit()
        with (STATE / "issued_tokens").open("a", encoding="utf-8") as handle:
            handle.write(value + "\n")
        print(value)
        print("glovebox: the line above is the token.", file=sys.stderr)
    elif args[:2] == ["token", "list"]:
        if flag("token_list_fails") is not None:
            return 1
        failing = flag("token_list_fails_first")  # a transient failure: the first N listings
        if failing is not None:
            seen = STATE / "token_lists"
            count = int(seen.read_text(encoding="utf-8")) + 1 if seen.exists() else 1
            seen.write_text(str(count), encoding="utf-8")
            if count <= int(failing):
                return 1
        for ident, label, revoked in connection.execute("select id, label, revoked from tokens"):
            state = f"revoked {revoked}" if revoked else "active"
            print(f"{ident}\t{state}\tnow\tall\tlist_accounts\t{label}")
    elif args[:2] == ["token", "revoke"]:
        if flag("revoke_fails") is not None:
            return 1
        connection.execute("update tokens set revoked = 'now' where id = ?", (int(args[2]),))
        connection.commit()
        print(f"revoked token {args[2]}")
    elif args[:2] == ["contacts", "status"]:
        print(f"state: {flag('sync_state') or 'ok'}")
        print("last scheduled run: 2026-12-29T10:00")
    else:
        return refuse("glovebox", args)
    return 0


def main(argv: list[str]) -> int:
    tools = {
        "launchctl": launchctl,
        "lsof": lsof,
        "pgrep": pgrep,
        "sleep": sleep,
        "plutil": plutil,
        "curl": curl,
        "sqlite3": sqlite3_cli,
        "interpreter": interpreter,
        "pip": pip,
        "glovebox": glovebox,
    }
    return tools[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
