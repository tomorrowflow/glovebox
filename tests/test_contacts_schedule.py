"""The scheduled Contacts sync (GLB-4.05, `docs/prd/contacts-sync.md`, "Runtime and permission"):
the LaunchAgent's template, the 5-minute limit of a run and a second run against a held lock.

Everything runs over the `FakeBook` and the fictional cast, with a child process that only sleeps;
nothing touches Contacts and nothing starts or reads a launchd job.
"""

import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from glovebox import cli
from glovebox.contacts import sync as sync_module
from glovebox.contacts.book import BookRead, Refusal
from glovebox.contacts.limit import RunTimedOut, run_limit
from glovebox.contacts.lock import container_lock
from tests.fake_book import FakeBook
from tests.fake_writer import PIN
from tests.reconcile_world import BOB, NOW, Result
from tests.sync_world import BOB_CARD, Scene, at, make_scene

ROOT = Path(__file__).resolve().parent.parent
PLIST = ROOT / "deploy" / "launchd" / "glovebox.prod.contacts-sync.plist"
PLACEHOLDERS = {"@REPO@", "@CONFIG@", "@HOME@"}
HOME = "/Users/frogger"
FILLED = {
    "@REPO@": f"{HOME}/glovebox",
    "@CONFIG@": f"{HOME}/Documents/glovebox-sidecar/sidecar.json",
    "@HOME@": HOME,
}


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    return make_scene(tmp_path)


def filled() -> bytes:
    text = PLIST.read_text(encoding="utf-8")
    for placeholder, value in FILLED.items():
        text = text.replace(placeholder, value)
    return text.encode()


# --- the template --------------------------------------------------------------------------------


def test_the_template_is_well_formed_with_its_placeholders_and_once_they_are_filled() -> None:
    template = plistlib.loads(PLIST.read_bytes())
    assert template["Label"] == "glovebox.prod.contacts-sync"
    assert set(re.findall(r"@[A-Z]+@", PLIST.read_text(encoding="utf-8"))) == PLACEHOLDERS

    agent = plistlib.loads(filled())
    assert not re.search(r"@[A-Z]+@", filled().decode())
    assert agent["WorkingDirectory"] == f"{HOME}/glovebox"
    assert agent["StandardOutPath"] == agent["StandardErrorPath"]
    assert agent["StandardOutPath"] == f"{HOME}/Library/Logs/glovebox/contacts-sync.log"


def test_the_template_starts_the_sync_every_15_minutes_and_at_load_without_keepalive() -> None:
    agent = plistlib.loads(filled())

    assert agent["StartInterval"] == 900
    assert agent["RunAtLoad"] is True
    assert "KeepAlive" not in agent  # launchd starts no second run of a job that is still running
    assert agent["LimitLoadToSessionType"] == "Aqua"  # a login session, so an address book
    assert "UserName" not in agent  # a daemon has neither
    assert agent["Umask"] == 0o077  # the log is mode 0600


def test_the_template_runs_the_sync_command_with_scheduled_and_the_real_parser_agrees() -> None:
    agent = plistlib.loads(filled())
    program, *arguments = agent["ProgramArguments"]

    assert program == f"{HOME}/glovebox/.venv/bin/glovebox"
    assert arguments == [
        "contacts",
        "sync",
        "--config",
        f"{HOME}/Documents/glovebox-sidecar/sidecar.json",
        "--scheduled",
    ]
    parsed = cli.build_parser().parse_args(arguments)
    assert (parsed.command, parsed.action, parsed.scheduled) == ("contacts", "sync", True)
    assert str(parsed.config) == f"{HOME}/Documents/glovebox-sidecar/sidecar.json"


def strings_of(value: object) -> list[str]:
    """Every key and every string of a parsed plist: what launchd is told, not the comment."""
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in [key, *strings_of(item)]]
    if isinstance(value, list):
        return [text for item in value for text in strings_of(item)]
    return [value] if isinstance(value, str) else []


def test_the_template_names_no_secret_and_no_shell() -> None:
    agent = plistlib.loads(PLIST.read_bytes())
    told = strings_of(agent)

    assert "EnvironmentVariables" not in agent
    for text in told:
        assert not re.search(r"password|secret|token|api[_-]?key|credential|gate\.env", text, re.I)
        assert "GLOVEBOX_" not in text  # no setting of the gate, the clock included
        assert not re.search(r"[A-Za-z0-9+/=]{32,}", text.replace("/", " "))  # no key-like value
    assert agent["ProgramArguments"][0] == "@REPO@/.venv/bin/glovebox"
    assert "/bin/sh" not in told and "-c" not in agent["ProgramArguments"]
    # The comment promises none either: it carries no value that looks like one.
    assert not re.search(r"[A-Za-z0-9+/=]{40,}", PLIST.read_text(encoding="utf-8"))


# --- the limit of a run --------------------------------------------------------------------------


class Hanging(FakeBook):
    """A book whose read does not come back: the application that never answers."""

    def read(self) -> BookRead:
        time.sleep(30)
        return super().read()


def test_a_run_that_outlasts_the_limit_ends_as_blocked(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync_module, "RUN_LIMIT_SECONDS", 0.2)
    scene.world.label(BOB, "Bob Old", "contacts")
    started = time.monotonic()

    result = scene.sync(Hanging(BOB_CARD), scheduled=True)

    assert time.monotonic() - started < 10
    assert result.status == 1
    assert result.err == f"glovebox: {sync_module.TIMED_OUT}\n"
    assert result.out == "contacts sync: scheduled run at 2026-12-21T09:30Z\n"
    record = scene.world.access.sync_record()
    assert record is not None and record.last_scheduled_run == NOW
    status = scene.status().out
    assert status.startswith("contacts sync: blocked"), status
    assert scene.world.labels() == {BOB: ("Bob Old", "contacts")}  # nothing was applied


def test_the_run_after_a_timed_out_one_starts_again_and_the_lock_is_free(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync_module, "RUN_LIMIT_SECONDS", 0.2)
    scene.world.label(BOB, "Bob Old", "contacts")
    scene.sync(Hanging(BOB_CARD))
    monkeypatch.undo()

    result = scene.sync(FakeBook(BOB_CARD), now=at(15), scheduled=True)

    assert result.status == 0 and "state: ok" in result.out
    assert scene.world.labels() == {BOB: ("Robert Sample", "contacts")}
    assert scene.status(now=at(15)).out.startswith("contacts sync: ok")


def test_the_limit_ends_a_child_process_the_run_is_waiting_for() -> None:
    started = time.monotonic()
    with pytest.raises(RunTimedOut), run_limit(0.2):
        subprocess.run(  # noqa: S603 - this interpreter and a fixed program, to be cut off
            [sys.executable, "-c", "import time; time.sleep(60)"], check=False
        )

    assert time.monotonic() - started < 10


def test_a_broad_except_exception_cannot_swallow_the_timeout() -> None:
    swallowed = False
    with pytest.raises(RunTimedOut), run_limit(0.2):
        try:
            time.sleep(30)
        except Exception:
            swallowed = True

    assert not swallowed


def test_the_limit_leaves_no_timer_and_the_earlier_handler_behind() -> None:
    earlier = signal.getsignal(signal.SIGALRM)

    with run_limit(60):
        assert signal.getitimer(signal.ITIMER_REAL)[0] > 0
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert signal.getsignal(signal.SIGALRM) is earlier

    with pytest.raises(ValueError, match="boom"), run_limit(60):
        raise ValueError("boom")
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert signal.getsignal(signal.SIGALRM) is earlier


def test_a_run_inside_the_limit_is_not_touched(scene: Scene) -> None:
    result = scene.sync(FakeBook(BOB_CARD), scheduled=True)

    assert result.status == 0 and "state: ok" in result.out
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_off_the_main_thread_there_is_no_limit_and_no_error() -> None:
    seen: list[str] = []

    def work() -> None:
        with run_limit(0.01):
            time.sleep(0.1)
            seen.append("done")

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()

    assert seen == ["done"]


# --- a second run against a held lock ------------------------------------------------------------


def test_a_second_scheduled_run_against_a_held_lock_ends_without_a_write(scene: Scene) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    book = FakeBook(BOB_CARD)
    before = scene.record_dump()

    with container_lock(scene.world.db.parent, PIN):
        result = scene.sync(book, scheduled=True)

    assert result.status == 1 and result.out == ""  # not even the line of the run's time
    assert result.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert book.reads == 0
    assert scene.world.access.sync_record() is None
    assert scene.record_dump() == before
    assert scene.world.labels() == {BOB: ("Bob Old", "contacts")}


def test_a_run_that_starts_in_the_middle_of_another_ends_without_a_write_and_the_first_is_whole(
    scene: Scene,
) -> None:
    scene.world.label(BOB, "Bob Old", "contacts")
    book = FakeBook(BOB_CARD)
    second: list[Result] = []

    def start_the_next_run() -> None:
        second.append(scene.sync(FakeBook(BOB_CARD), now=at(1), scheduled=True))

    book.before_read(1, start_the_next_run)

    first = scene.sync(book, scheduled=True)

    [late] = second
    assert late.status == 1 and late.out == ""
    assert late.err == f"glovebox: {Refusal.GROUPS_BUSY.value}\n"
    assert first.status == 0 and "state: ok" in first.out
    record = scene.world.access.sync_record()
    assert record is not None and record.last_scheduled_run == NOW  # the first run's, not the late
    assert scene.world.labels() == {BOB: ("Robert Sample", "contacts")}


# --- the documents -------------------------------------------------------------------------------

DOCS = ROOT / "docs"


def runbook_section(title: str) -> str:
    """The text of the `## title` section of `docs/environments.md`, up to the next `## `."""
    text = (DOCS / "environments.md").read_text(encoding="utf-8")
    start = text.index(f"\n## {title}\n")
    end = text.find("\n## ", start + 1)
    return text[start : None if end == -1 else end]


def test_the_runbook_covers_install_the_grant_the_upgrade_the_way_back_and_the_automation() -> None:
    section = runbook_section("The Contacts sync: the LaunchAgent (GLB-4.05)")

    for needed in (
        "glovebox.prod.contacts-sync.plist",
        "plutil -lint",
        "launchctl bootstrap",
        "launchctl bootout",
        "readlink -f",  # which interpreter holds the grant
        "A Homebrew upgrade",
        "After a deployment",
        "contacts status --config ~/Documents/glovebox-sidecar/sidecar.json --unscheduled",
        "get_contacts_sync",
        "--operation get_contacts_sync",
        "5 minutes",
        "`blocked`",
        "`stopped`",
        "Once for each change, not at each poll",
        "never a name",
        "/bin/sh",  # the GLB-4.04 probe proved only that parent
        "the real interpreter",
    ):
        assert needed.lower() in section.lower(), needed
    for state in ("held", "incomplete_read", "permission_lost", "blocked", "stopped"):
        assert f"- `{state}`:" in section, state


def test_the_runbook_says_how_the_agents_one_config_is_made_and_keeps_writing_off() -> None:
    section = runbook_section("The Contacts sync: the LaunchAgent (GLB-4.05)")
    start = section.index("### The agent's one config")
    config = section[start : section.index("### Install")]

    for needed in (
        '"contacts": {"container"',
        '"kind": "imessage"',
        '"kind": "whatsapp"',
        "The other kinds may stay",
        "mode `0600`",
        '"write_contacts": false',
        "no `contacts` section",
        "no `sources`",
    ):
        assert needed in config, needed
    assert '"write_contacts": true' not in config  # on only as the operator's step 5 of the run
    assert "Switch writing on, as a step of its own" in section


def test_the_runbook_stops_the_sync_agent_where_it_stops_the_gate() -> None:
    steps = runbook_section("Production runbook")

    assert "launchctl bootout gui/$(id -u)/glovebox.prod.contacts-sync" in steps
    assert "get_contacts_sync" in steps  # the operation a token can be limited to


def test_the_contacts_sync_runbook_of_the_scratch_gate_says_what_six_deleted_cards_do() -> None:
    section = runbook_section("The Contacts sync: the operator's run (GLB-4.02)")

    assert "at least 6 labeled fictional cards" in section
    assert "GLB-3.06 setup" in section and "Bob and Cara" in section
    assert "`incomplete_read`, not `held`" in section
    assert "--fewer-cards" in section and "remove 6 labels? [y/N/p]" in section


def test_the_guide_explains_the_card_counts_and_releases_a_hold_on_the_terminal() -> None:
    guide = (DOCS / "contact-labels.md").read_text(encoding="utf-8")

    assert "What counts the cards" in guide
    assert "every container the reader listed" in guide
    assert "glovebox label import --config" in guide and "### The scheduled sync" in guide
    assert "Planned, not built" not in guide


def test_the_context_and_the_adr_say_the_sync_is_started_by_launchd_and_shipped() -> None:
    context = (ROOT / "CONTEXT.md").read_text(encoding="utf-8")
    adr = (DOCS / "adr" / "0001-guarantee-and-non-claims.md").read_text(encoding="utf-8")

    assert "started by launchd" in context and "Started by hand until" not in context
    assert "shipped: GLB-4.02 to GLB-4.05" in adr and "partly built" not in adr


def test_the_flow_report_is_a_report_with_no_image_script_or_embedded_data() -> None:
    report = (DOCS / "flows" / "contacts-scheduled-sync.html").read_text(encoding="utf-8")

    assert "<h2>Flow: " in report and "GLB-4.05" in report and "flow-errors" in report
    assert not re.search(r"<img|<script|data:", report)
    assert "{{" not in report  # no placeholder of the template is left
    assert report.count('class="fail"') == 0


# --- the log of the agent ------------------------------------------------------------------------


def test_a_scheduled_run_says_when_it_began_and_one_by_hand_does_not(scene: Scene) -> None:
    scheduled = scene.sync(FakeBook(BOB_CARD), now=at(15), scheduled=True)
    by_hand = scene.sync(FakeBook(BOB_CARD), now=at(30))

    assert scheduled.out.splitlines()[0] == "contacts sync: scheduled run at 2026-12-21T09:45Z"
    assert "scheduled run" not in by_hand.out


def test_a_scheduled_run_that_fails_has_already_said_when_it_began(scene: Scene) -> None:
    result = scene.sync(FakeBook(BOB_CARD, refuses=Refusal.PERMISSION_DENIED), scheduled=True)

    assert result.status == 1
    assert result.out == "contacts sync: scheduled run at 2026-12-21T09:30Z\n"
    assert scene.status().out.startswith("contacts sync: permission_lost")
