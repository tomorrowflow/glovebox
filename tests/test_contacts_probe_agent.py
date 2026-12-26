"""The LaunchAgent part of the Contacts probe (GLB-4.01): the `agent` command, the file it writes
and the plist template that launchd starts it from. The agent reads containers and counts cards by
identifier and writes nothing to Contacts; the real framework is the operator's run on the mini.
"""

import io
import plistlib
import stat
from pathlib import Path

import pytest

from glovebox.contacts.probe_commands import AGENT_LABEL, main
from glovebox.contacts.probe_model import Context
from tests.contacts_fake import FakeBackend
from tests.test_contacts_probe import (
    CAST,
    CLOUD,
    TEST,
    TODAY,
    Result,
    assert_only_fixed_text,
    probe,
    world,
)

ROOT = Path(__file__).resolve().parent.parent
PLIST = ROOT / "deploy" / "launchd" / "glovebox.contacts-probe.plist"
MINUTE = 29_000_000


def agent(
    backend: FakeBackend,
    output: Path,
    *,
    label: str | None = AGENT_LABEL,
    interactive: bool = False,
    extra: tuple[str, ...] = (),
) -> Result:
    out = io.StringIO()
    context = Context(
        backend_factory=lambda: backend,
        out=out,
        interactive=interactive,
        ask=lambda prompt: "n",
        today=TODAY,
        session="local",
        macos_major=15,
        cast=CAST,
        clock=lambda: MINUTE * 60 + 17,
        launchd_label=label,
    )
    status = main(["agent", "--output", str(output), *extra], context)
    return Result(status, out.getvalue(), [])


def written(path: Path) -> dict[str, str]:
    return dict(line.split(": ", 1) for line in path.read_text().splitlines() if line)


def test_the_agent_writes_its_lines_to_a_file_and_nothing_to_the_terminal(tmp_path: Path) -> None:
    backend = world()
    backend.seed(TEST, "SENTINEL-GIVEN", "SENTINEL-FAMILY")
    output = tmp_path / "probe.log"

    result = agent(backend, output)

    assert result.status == 0
    assert result.text == "agent_output: written\n"
    assert written(output) == {
        "agent_run": "1",
        "agent_minute": str(MINUTE),
        "started_by": "launchd",
        "session": "local",
        "macos_major": "15",
        "framework_available": "yes",
        "status_before": "authorized",
        "access": "full",
        "containers": "2",
        "container_1_type": "carddav",
        "container_1_cards": "120",
        "container_1_groups": "0",
        "container_1_default": "yes",
        "container_2_type": "local",
        "container_2_cards": "1",
        "container_2_groups": "0",
        "container_2_default": "no",
        "container_local_present": "yes",
        "container_default_count": "1",
        "cards_total": "121",
        "agent_finished": "yes",
    }
    assert "SENTINEL" not in output.read_text()


def test_the_file_is_private_even_when_it_existed_with_wider_rights(tmp_path: Path) -> None:
    output = tmp_path / "probe.log"
    output.write_text("")
    output.chmod(0o644)

    agent(world(), output)

    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_a_new_file_is_private_from_its_first_byte(tmp_path: Path) -> None:
    output = tmp_path / "probe.log"

    agent(world(), output)

    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_each_start_appends_a_block_and_numbers_it(tmp_path: Path) -> None:
    output = tmp_path / "probe.log"

    agent(world(), output)
    agent(world(), output)

    runs = [line for line in output.read_text().splitlines() if line.startswith("agent_run")]
    assert runs == ["agent_run: 1", "agent_run: 2"]
    assert output.read_text().count("agent_finished: yes") == 2


def test_started_outside_launchd_it_says_so(tmp_path: Path) -> None:
    output = tmp_path / "probe.log"

    agent(world(), output, label="0")
    agent(world(), output, label=None)

    assert output.read_text().count("started_by: other") == 2


def test_without_access_the_agent_records_the_status_and_counts_nothing(tmp_path: Path) -> None:
    backend = world(status="denied")
    output = tmp_path / "probe.log"

    result = agent(backend, output)

    lines = written(output)
    assert result.status == 1
    assert lines["status_before"] == "denied"
    assert lines["access"] == "refused"
    assert "containers" not in lines
    assert lines["agent_finished"] == "yes"
    assert backend.card_reads == []
    assert backend.access_requests == 0


def test_a_dialog_nobody_answers_is_a_line_not_a_hang(tmp_path: Path) -> None:
    backend = world(status="not_determined", request_returns=False)
    output = tmp_path / "probe.log"

    agent(backend, output, extra=("--timeout", "5"))

    lines = written(output)
    assert lines["access_request_returned"] == "no"
    assert lines["status_after"] == "not_determined"
    assert lines["access"] == "refused"


def test_the_agent_counts_cards_by_identifier_and_reads_no_field_and_writes_nothing(
    tmp_path: Path,
) -> None:
    backend = world()
    backend.seed(TEST, "SENTINEL-GIVEN", "SENTINEL-FAMILY", "SENTINEL-NOTE")

    agent(backend, tmp_path / "probe.log")

    assert backend.card_reads == []
    assert backend.saves == []


def test_the_agent_prints_fixed_words_and_counts_only(tmp_path: Path) -> None:
    output = tmp_path / "probe.log"

    agent(world(), output)

    result = Result(0, output.read_text(), [])
    assert_only_fixed_text(result)


def test_an_output_that_cannot_be_opened_is_one_fixed_line_and_exit_one(tmp_path: Path) -> None:
    result = agent(world(), tmp_path / "missing" / "probe.log")

    assert result.status == 1
    assert result.text == "agent_output: unwritable\n"


def test_the_agent_needs_an_output_file() -> None:
    with pytest.raises(SystemExit):
        probe(world(), "agent")


def test_the_terminal_card_count_matches_the_agents(tmp_path: Path) -> None:
    backend = world()
    backend.seed(TEST, "SENTINEL-GIVEN", "SENTINEL-FAMILY")
    output = tmp_path / "probe.log"

    agent(backend, output)
    terminal = probe(backend, "read")

    assert terminal.lines["cards_total"] == written(output)["cards_total"] == "121"
    assert backend.card_count(CLOUD) + backend.card_count(TEST) == 121


def test_the_template_is_a_user_agent_that_runs_the_agent_command_every_fifteen_minutes() -> None:
    text = PLIST.read_text()
    plist = plistlib.loads(
        text.replace("@REPO@", "/Users/frogger/glovebox")
        .replace("@HOME@", "/Users/frogger")
        .replace("@OUTPUT@", "/Users/frogger/Library/Logs/glovebox/contacts-probe.log")
        .encode()
    )

    assert plist["Label"] == AGENT_LABEL
    assert plist["StartInterval"] == 900
    assert plist["RunAtLoad"] is True
    assert "KeepAlive" not in plist
    arguments = plist["ProgramArguments"]
    assert arguments[0] == "/Users/frogger/glovebox/.venv/bin/python"
    assert arguments[1] == "/Users/frogger/glovebox/scripts/contacts_probe.py"
    assert arguments[2] == "agent"
    assert arguments[arguments.index("--output") + 1].endswith("contacts-probe.log")
    # A user agent has no `UserName` key (launchd refuses one in a user's own domain), and the
    # lines go to the 0600 file the command opens, never to a log file launchd would create.
    assert "UserName" not in plist
    assert "StandardOutPath" not in plist
    assert "StandardErrorPath" not in plist
