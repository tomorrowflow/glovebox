"""A fake Mac mini for `scripts/deploy-prod.sh` (GLB-4.08).

`DeployWorld` makes, under a temporary directory, what the script finds as `frogger`: a home
directory with the checkout `~/glovebox` (cloned from a local bare `origin`, at the deployed
commit, with a virtualenv of the fakes of `tests/fake_deploy_tools.py`), the gate's plist and
optionally the sync agent's (the repository's own templates, filled in), `gate.env`, a SQLite
"database" of three tables with a few rows, and a `bin/` of fake `launchctl`, `plutil`, `lsof`,
`pgrep`, `sleep`, `curl` and `sqlite3` first on the PATH. Commits are made in a work clone and
pushed to `origin`, and each has the CI answer of a fake GitHub API beside it. A test breaks a
thing with `flag`, runs the script with `run` and reads what it printed, wrote and called.
"""

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tests import fake_deploy_tools as tools

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "deploy-prod.sh"
TOOLS = ROOT / "tests" / "fake_deploy_tools.py"
URL = "https://gate.example.test:9443"
SECRET = "SENTINEL-gate-env-secret-7c1f"
GATE = "glovebox.prod.gate"
SYNC = "glovebox.prod.contacts-sync"
CONFIG = "Documents/glovebox-sidecar/sidecar.json"
GOOD = [("completed", "success"), ("completed", "skipped")]

ENV_PY = """\
import hashlib, json, os, sqlite3, sys, time
from pathlib import Path

BROKEN = {broken}
STATE = Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]
token = os.environ.get(args[args.index("--token-env") + 1], "")
digest = hashlib.sha256(token.encode()).hexdigest()
row = sqlite3.connect(os.environ["GLOVEBOX_DB"]).execute(
    "select revoked from tokens where digest = ?", (digest,)
).fetchone()
seen = {{
    "token_in_environment": bool(token),
    "token_in_arguments": bool(token) and token in " ".join(sys.argv),
    "token_active": row is not None and row[0] is None,
    "url": args[args.index("--url") + 1],
    "listening": (STATE / "listening").exists(),
}}
with (STATE / "env_check.log").open("a") as handle:
    handle.write(json.dumps(seen) + "\\n")
if (STATE / "flags" / "check_hangs").exists():
    (STATE / "check_started").touch()
    time.sleep(60)
if BROKEN or (STATE / "flags" / "check_fails").exists() or not (
    seen["token_active"] and seen["listening"]
):
    print("gate: unhealthy")
    sys.exit(1)
print("gate: ok")
"""


@dataclass
class Run:
    code: int
    out: str
    log: str
    calls: list[str]

    def called(self, prefix: str) -> list[int]:
        return [index for index, line in enumerate(self.calls) if line.startswith(prefix)]


class DeployWorld:
    def __init__(self, root: Path, *, sync: str = "loaded") -> None:
        """`sync` is `loaded`, `unloaded` (installed and not loaded) or `none` (not installed)."""
        self.root = root
        self.home = root / "home"
        self.state = root / "state"
        self.bin = root / "bin"
        self.origin = root / "origin.git"
        self.work = root / "work"
        self.checkout = self.home / "glovebox"
        self.db = self.home / ".local" / "share" / "glovebox" / "gate.db"
        self.launch_agents = self.home / "Library" / "LaunchAgents"
        self.shas: dict[str, str] = {}
        for sub in ("running", "loaded", "flags", "ci"):
            (self.state / sub).mkdir(parents=True)
        (self.state / "calls.log").touch()
        self._tools()
        self._repository()
        self._home(sync)

    # --- building the world ----------------------------------------------------------------------

    def _tools(self) -> None:
        self.bin.mkdir()
        for tool in ("launchctl", "lsof", "pgrep", "sleep", "plutil", "curl", "sqlite3"):
            tools.write_wrapper(self.bin / tool, tool)
        (self.home / "brew").mkdir(parents=True)
        for name in ("python3.12", "python3.13"):
            tools.write_wrapper(self.home / "brew" / name, "interpreter", name, "$0")

    def _git(self, cwd: Path, *args: str) -> str:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        done = subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-C", str(cwd), *args],
            capture_output=True, text=True, check=True, env=env,
        )  # fmt: skip
        return done.stdout.strip()

    def _repository(self) -> None:
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.work.mkdir()
        self._git(self.work, "init", "-q", "-b", "main")
        self._git(self.work, "remote", "add", "origin", str(self.origin))
        launchd = ROOT / "deploy" / "launchd"
        files = {
            ".gitignore": ".venv/\n",
            "constraints.txt": "pinned==1\n",
            "pyproject.toml": "[project]\nname = 'glovebox'\n",
            f"deploy/launchd/{GATE}.plist": (launchd / f"{GATE}.plist").read_text(),
            f"deploy/launchd/{SYNC}.plist": (launchd / f"{SYNC}.plist").read_text(),
        }
        self.shas["old"] = self.publish("old", files, broken=False, ci=GOOD)
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(self.checkout)],
            check=True, env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"},
        )  # fmt: skip
        self._git(self.checkout, "checkout", "-q", "--detach", self.shas["old"])

    def publish(
        self,
        name: str,
        files: dict[str, str],
        *,
        broken: bool = False,
        migrate: bool = False,
        ci: Sequence[tuple[str, str | None]] | None = None,
        total: int | None = None,
    ) -> str:
        """Commit `files` on `main` (with the fake `scripts/env.py`) and give it a CI answer."""
        files = {**files, "scripts/env.py": ENV_PY.format(broken=broken)}
        files[f"note-{name}.txt"] = name + "\n"
        if migrate:
            files["migrate.sql"] = "create table if not exists release_table (id integer);\n"
        for relative, text in files.items():
            path = self.work / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self._git(self.work, "add", "-A")
        self._git(self.work, "commit", "-q", "-m", f"commit {name}")
        self._git(self.work, "push", "-q", "origin", "main")
        sha = self._git(self.work, "rev-parse", "HEAD")
        self.shas[name] = sha
        if ci is not None:
            self.set_ci(sha, ci, total)
        return sha

    def set_ci(
        self, sha: str, runs: Sequence[tuple[str, str | None]], total: int | None = None
    ) -> None:
        document = {
            "total_count": len(runs) if total is None else total,
            "check_runs": [{"status": s, "conclusion": c} for s, c in runs],
        }
        (self.state / "ci" / f"{sha}.json").write_text(json.dumps(document), encoding="utf-8")

    def _home(self, sync: str) -> None:
        (self.home / ".config" / "glovebox").mkdir(parents=True)
        env_file = self.home / ".config" / "glovebox" / "gate.env"
        env_file.write_text(
            f"GLOVEBOX_DB=$HOME/.local/share/glovebox/gate.db\nGLOVEBOX_PORT=8765\n"
            f"GLOVEBOX_SECRET={SECRET}\n",
            encoding="utf-8",
        )
        env_file.chmod(0o600)
        self.db.parent.mkdir(parents=True)
        connection = sqlite3.connect(self.db)
        connection.executescript(tools.SCHEMA)
        connection.executemany(
            "insert into contact_labels values (?, ?)",
            [("id-1", "Ada"), ("id-2", "Bob"), ("id-3", "Cleo")],
        )
        connection.executemany(
            "insert into accounts values (?, ?, ?)",
            [("personal", "h-1", "fixture_mail"), ("work", "h-2", "fixture_mail")],
        )
        connection.execute("insert into tokens values (1, 'digest-main', 'main', 'then', null)")
        connection.commit()
        connection.close()
        self.db.chmod(0o600)
        tools.make_venv(self.checkout / ".venv", self.home / "brew" / "python3.12")
        self.launch_agents.mkdir(parents=True)
        self.install_plist(GATE)
        (self.state / "loaded" / GATE).touch()
        (self.state / "listening").touch()
        if sync != "none":
            self.install_plist(SYNC)
        if sync == "loaded":
            (self.state / "loaded" / SYNC).touch()

    def install_plist(self, label: str) -> Path:
        text = (self.checkout / "deploy" / "launchd" / f"{label}.plist").read_text()
        for key, value in {
            "@REPO@": str(self.checkout),
            "@HOME@": str(self.home),
            "@SECRETS@": str(self.home / ".config" / "glovebox" / "gate.env"),
            "@CONFIG@": str(self.home / CONFIG),
        }.items():
            text = text.replace(key, value)
        path = self.launch_agents / f"{label}.plist"
        path.write_text(text, encoding="utf-8")
        return path

    # --- the world's state -----------------------------------------------------------------------

    def flag(self, name: str, value: str = "yes") -> None:
        (self.state / "flags" / name).write_text(value, encoding="utf-8")

    def unflag(self, name: str) -> None:
        (self.state / "flags" / name).unlink()

    @property
    def unfinished(self) -> Path:
        """What a deployment that is interrupted leaves for the next run."""
        return self.home / "glovebox-deploy" / "unfinished"

    def sync_runs_for(self, sleeps: int | str) -> None:
        """A sync run in progress that ends after `sleeps` seconds (`forever`: never)."""
        (self.state / "running" / SYNC).write_text(str(sleeps), encoding="utf-8")

    def process_busy_for(self, sleeps: int | str) -> None:
        (self.state / "busy").write_text(str(sleeps), encoding="utf-8")

    def short(self, name: str) -> str:
        return self.shas[name][:7]

    def head(self) -> str:
        return self._git(self.checkout, "rev-parse", "HEAD")

    def slept(self) -> int:
        """The seconds the script asked to wait, in all."""
        path = self.state / "slept"
        return sum(int(line) for line in path.read_text().split()) if path.exists() else 0

    def rows(self, query: str) -> list[tuple[object, ...]]:
        connection = sqlite3.connect(self.db)
        try:
            return connection.execute(query).fetchall()
        finally:
            connection.close()

    def tables(self) -> set[str]:
        return {str(row[0]) for row in self.rows("select name from sqlite_master")}

    def tokens(self) -> list[tuple[str, bool]]:
        """(label, revoked) of every token."""
        return [
            (str(label), revoked is not None)
            for label, revoked in self.rows("select label, revoked from tokens")
        ]

    def active_check_tokens(self) -> list[str]:
        """The labels of the script's temporary tokens that are still active in the live file."""
        return [
            label
            for label, revoked in self.tokens()
            if label.startswith("deploy-check-") and not revoked
        ]

    def issued_tokens(self) -> list[str]:
        path = self.state / "issued_tokens"
        return path.read_text().split() if path.exists() else []

    def call_count(self) -> int:
        """How many calls were recorded so far: `run.calls[seen:]` is what a later run called."""
        return len((self.state / "calls.log").read_text().splitlines())

    def backups(self) -> list[Path]:
        folder = self.home / ".local" / "share" / "glovebox" / "backups"
        return sorted(folder.glob("gate-*.db")) if folder.exists() else []

    def env_checks(self) -> str:
        path = self.state / "env_check.log"
        return path.read_text() if path.exists() else ""

    # --- running the script ----------------------------------------------------------------------

    def environment(self, url: str | None = URL) -> dict[str, str]:
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "FAKE_STATE": str(self.state),
            "FAKE_PY": sys.executable,
            "FAKE_TOOLS": str(TOOLS),
            "LC_ALL": "C",
        }
        if url is not None:
            env["GLOVEBOX_PROD_URL"] = url
        return env

    def run(
        self,
        *args: str,
        answers: str = "y\n",
        url: str | None = URL,
        env: dict[str, str] | None = None,
        script: Path = SCRIPT,
    ) -> Run:
        done = subprocess.run(
            ["bash", str(script), *args],
            input=answers, capture_output=True, text=True, timeout=120,
            env={**self.environment(url), **(env or {})},
        )  # fmt: skip
        return self.result(done.returncode, done.stdout + done.stderr)

    def result(self, code: int, out: str) -> Run:
        log = self.home / "glovebox-deploy" / "deploy.log"
        calls = (self.state / "calls.log").read_text().splitlines()
        return Run(code, out, log.read_text() if log.exists() else "", calls)

    def start(self, *args: str, answers: str = "y\n") -> subprocess.Popen[str]:
        """The script in a process group of its own, for a test that signals it."""
        process = subprocess.Popen(
            ["bash", str(SCRIPT), *args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env=self.environment(), start_new_session=True,
        )  # fmt: skip
        assert process.stdin is not None
        process.stdin.write(answers)
        process.stdin.close()
        process.stdin = None
        return process
