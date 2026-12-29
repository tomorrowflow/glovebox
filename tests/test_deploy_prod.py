"""The production deploy script (GLB-4.08, `scripts/deploy-prod.sh`, `docs/environments.md`
"Production runbook").

The script runs here for real, under bash, over `tests/deploy_world.py`: a fake Mac mini with a
fake `launchctl`, a SQLite fixture for the gate's database, a fake GitHub API and the rest of
`tests/fake_deploy_tools.py` first on the PATH. Nothing touches production, a real launchd or the
network. The operator's one real deploy on the mini is not proved here.
"""

import os
import re
import signal
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from tests.deploy_world import GATE, GOOD, SCRIPT, SECRET, SYNC, URL, DeployWorld, Run

ROOT = Path(__file__).resolve().parent.parent
GREEN = [("completed", "success")]


@pytest.fixture
def world(tmp_path: Path) -> DeployWorld:
    result = DeployWorld(tmp_path)
    result.publish("new", {}, ci=GOOD)
    return result


def counts(world: DeployWorld) -> tuple[int, int, int]:
    rows = world.rows(
        "select (select count(*) from contact_labels), (select count(*) from accounts), "
        "(select count(*) from tokens)"
    )
    return rows[0]  # type: ignore[return-value]


def stopped_during_the_check(world: DeployWorld, sig: signal.Signals) -> str:
    """A deployment signalled (the whole process group) while its check holds a token it issued;
    SIGKILL runs no trap. Returns what it printed."""
    world.flag("check_hangs")
    process = world.start()
    started = world.state / "check_started"
    for _ in range(300):
        if started.exists():
            break
        time.sleep(0.1)
    assert started.exists()
    os.killpg(process.pid, sig)
    out, _ = process.communicate(timeout=60)
    world.unflag("check_hangs")
    return out


def everything_written(world: DeployWorld, run: Run) -> str:
    """Every place a secret could have gone: the output, the log, the calls and the checks."""
    parts = [run.out, run.log, "\n".join(run.calls), world.env_checks()]
    for path in (world.home / "glovebox-deploy").glob("*"):
        parts.append(path.read_text())
    return "\n".join(parts)


# --- the happy path ------------------------------------------------------------------------------


def test_a_deploy_with_nothing_special_goes_through_in_the_runbook_order(
    world: DeployWorld,
) -> None:
    run = world.run()

    assert run.code == 0, run.out
    assert world.head() == world.shas["new"]
    assert "CI: green" in run.out
    assert "gate stopped: yes; sync agent stopped: yes" in run.out
    assert "interpreter unchanged: yes" in run.out
    assert "database migrated by this release: no" in run.out
    assert "counts labels/accounts/tokens equal to before: yes" in run.out
    assert "check: pass" in run.out
    assert "check token revoked: yes" in run.out
    assert f"deployed {world.short('new')}" in run.out

    first_stop = run.called("launchctl bootout")[0]
    first_start = run.called("launchctl bootstrap")[0]
    assert run.calls[first_stop] == f"launchctl bootout gui/{os.getuid()}/{SYNC}"
    assert run.calls[first_stop + 1] == f"launchctl bootout gui/{os.getuid()}/{GATE}"
    assert first_stop < run.called("venv")[0] < run.called("pip")[0] < first_start
    assert [call for call in run.calls if call.startswith("launchctl bootstrap")] == [
        f"launchctl bootstrap gui/{os.getuid()} {world.launch_agents / (GATE + '.plist')}",
        f"launchctl bootstrap gui/{os.getuid()} {world.launch_agents / (SYNC + '.plist')}",
    ]


def test_the_default_target_is_origin_main_and_the_log_holds_commits_and_outcomes_only(
    world: DeployWorld,
) -> None:
    run = world.run()

    assert f"deployed: {world.short('old')} commit old" in run.out
    assert f"target:   {world.short('new')} commit new" in run.out
    assert "commits: 1" in run.out
    outcomes = [line.split(" ", 1)[1] for line in run.log.splitlines()]
    assert outcomes[0] == f"deploy start {world.short('old')} -> {world.short('new')}"
    assert re.fullmatch(
        r"backup gate-\d{8}T\d{6}-before-" + world.short("new") + r"\.db", outcomes[1]
    )
    assert outcomes[2:] == [
        "check pass",
        f"deploy done at {world.short('new')}; sync first run finished, state ok",
    ]


def test_a_commit_argument_is_deployed_instead_of_origin_main(world: DeployWorld) -> None:
    world.publish("newer", {}, ci=GOOD)

    run = world.run(world.shas["new"])

    assert run.code == 0, run.out
    assert world.head() == world.shas["new"]
    assert f"curl check-runs {world.short('new')}" in run.calls


def test_a_deploy_of_what_is_already_deployed_does_nothing(world: DeployWorld) -> None:
    run = world.run(world.shas["old"])

    assert run.code == 0
    assert "already deployed - nothing to do" in run.out
    assert not run.called("launchctl bootout")
    assert world.backups() == []


# --- refusals: nothing is stopped or touched -----------------------------------------------------


def refused(world: DeployWorld, run: Run, reason: str) -> None:
    assert run.code != 0, run.out
    assert reason in run.out
    assert not run.called("launchctl bootout")
    assert not run.called("launchctl bootstrap")
    assert world.backups() == []
    assert world.head() == world.shas["old"]


def test_no_production_url_is_a_usage_error_before_anything_happens(world: DeployWorld) -> None:
    run = world.run(url=None)

    assert run.code == 2
    assert "the production URL is missing" in run.out
    assert run.calls == []


def test_the_url_may_be_an_argument_and_reaches_the_check(world: DeployWorld) -> None:
    run = world.run("--url", "https://elsewhere.example.test:1", url=None)

    assert run.code == 0, run.out
    assert '"url": "https://elsewhere.example.test:1"' in world.env_checks()


def test_no_literal_url_and_no_bash_four_in_the_script() -> None:
    text = SCRIPT.read_text()

    assert "ts.net" not in text and "tailnet" not in text and "example.test" not in text
    for modern in ("declare -A", "mapfile", "readarray", "&>>", "|&", ",,}", "^^}"):
        assert modern not in text
    assert subprocess.run(["bash", "-n", str(SCRIPT)], check=False).returncode == 0
    assert text.startswith("#!/bin/bash\n")


def test_the_runbook_points_to_the_script_and_its_usage() -> None:
    runbook = (ROOT / "docs" / "environments.md").read_text().split("## Production runbook")[1]
    section = runbook.split("### Deploying a release: `scripts/deploy-prod.sh`")[1]
    section = section.split("### Deploying a release that migrates")[0]

    usage = "bash scripts/deploy-prod.sh --url <production MCP URL> [--skip-ci] [--resume] [COMMIT]"
    assert usage in section
    assert "GLOVEBOX_PROD_URL" in section
    for word in ("check-runs", "interpreter", "temporary token", "before-deploy", "Rollback"):
        assert word in section, word
    assert "ts.net" not in section
    assert runbook.count("scripts/deploy-prod.sh") >= 4  # the steps point to it too


def test_local_changes_are_refused(world: DeployWorld) -> None:
    (world.checkout / "constraints.txt").write_text("edited\n")

    refused(world, world.run(), "the checkout has local changes")


def test_an_unknown_commit_is_refused(world: DeployWorld) -> None:
    refused(world, world.run("0" * 40), "unknown commit")


def test_a_missing_database_is_refused(world: DeployWorld) -> None:
    world.db.unlink()

    refused(world, world.run(), "there is no production database to back up")


def test_no_gui_session_is_refused(world: DeployWorld) -> None:
    world.flag("no_gui")

    refused(world, world.run(), "no GUI session")


@pytest.mark.parametrize(
    ("runs", "word"),
    [
        ([("completed", "success"), ("completed", "failure")], "red"),
        ([("completed", "success"), ("in_progress", None)], "pending"),
        ([("queued", None)], "pending"),
        ([], "none"),
    ],
)
def test_a_target_whose_check_runs_are_not_green_is_refused(
    world: DeployWorld, runs: list[tuple[str, str | None]], word: str
) -> None:
    world.set_ci(world.shas["new"], runs)

    refused(world, world.run(), f"CI of the target is {word}")


def test_more_check_runs_than_one_page_holds_is_refused(world: DeployWorld) -> None:
    world.set_ci(world.shas["new"], GREEN, total=101)

    refused(world, world.run(), "CI of the target is incomplete")


def test_ci_that_cannot_be_read_is_refused(world: DeployWorld) -> None:
    (world.state / "ci" / f"{world.shas['new']}.json").unlink()

    refused(world, world.run(), "could not read CI")


def test_ci_is_asked_about_the_exact_target_commit(world: DeployWorld) -> None:
    world.publish("newer", {}, ci=[("completed", "failure")])

    run = world.run(world.shas["new"])

    assert run.code == 0, run.out
    assert [call for call in run.calls if call.startswith("curl")] == [
        f"curl check-runs {world.short('new')}"
    ]


def test_skip_ci_deploys_a_red_target_and_asks_github_nothing(world: DeployWorld) -> None:
    world.set_ci(world.shas["new"], [("completed", "failure")])

    run = world.run("--skip-ci")

    assert run.code == 0, run.out
    assert "skipped (--skip-ci)" in run.out
    assert not run.called("curl")
    assert "CI skipped (--skip-ci)" in run.log


@pytest.mark.parametrize("answer", ["n\n", "\n", ""])
def test_nothing_happens_unless_the_operator_confirms(world: DeployWorld, answer: str) -> None:
    refused(world, world.run(answers=answer), "not confirmed")


# --- stopping the services -----------------------------------------------------------------------


def test_a_sync_run_in_progress_is_waited_for_and_not_killed(world: DeployWorld) -> None:
    world.sync_runs_for(4)

    run = world.run()

    assert run.code == 0, run.out
    assert "a sync run is in progress: waiting for it to end" in run.out
    assert run.calls.index(f"{SYNC} ended") < run.called("launchctl bootout")[0]
    assert not run.called("killed")


def test_a_sync_run_that_does_not_end_stops_nothing(world: DeployWorld) -> None:
    world.sync_runs_for("forever")

    run = world.run()

    assert run.code == 1
    assert "the sync run is still going after 6 minutes; nothing was stopped" in run.out
    assert not run.called("launchctl bootout")
    assert world.backups() == []
    assert world.slept() == 72 * 5


def test_an_uninstalled_sync_agent_is_never_asked_about_and_the_venv_has_no_extra(
    tmp_path: Path,
) -> None:
    world = DeployWorld(tmp_path, sync="none")
    world.publish("new", {}, ci=GOOD)

    run = world.run()

    assert run.code == 0, run.out
    assert "sync agent stopped: not installed" in run.out
    assert "not installed" in run.out.split("===== 7")[1]
    assert not [call for call in run.calls if SYNC in call]
    (pip_call,) = [call for call in run.calls if call.startswith("pip")]
    constraints = f"-c {world.checkout}/constraints.txt"
    assert pip_call.endswith(f"install {constraints} -e {world.checkout}")


def test_an_installed_sync_agent_gets_the_contacts_extra_and_is_loaded_again(
    world: DeployWorld,
) -> None:
    run = world.run()

    (pip_call,) = [call for call in run.calls if call.startswith("pip")]
    assert pip_call.endswith(f"-e {world.checkout}[contacts]")
    assert "contacts extra: yes" in run.out
    assert "first run: finished, state ok" in run.out
    assert "state: ok" in run.out
    sync_start = run.calls.index(f"started sync at {world.short('new')}")
    assert sync_start > run.calls.index(f"started gate at {world.short('new')}")
    assert sync_start > run.calls.index(f"glovebox {world.short('new')} token revoke 2")


def test_an_installed_sync_agent_that_was_not_loaded_stays_unloaded(tmp_path: Path) -> None:
    world = DeployWorld(tmp_path, sync="unloaded")
    world.publish("new", {}, ci=GOOD)

    run = world.run()

    assert run.code == 0, run.out
    assert "installed but was not loaded: left unloaded" in run.out
    assert not run.called("started sync")
    assert any(call.endswith("[contacts]") for call in run.calls if call.startswith("pip"))


def test_a_missing_contacts_extra_is_a_failure_that_offers_the_rollback(world: DeployWorld) -> None:
    world.flag("no_contacts_module")

    run = world.run(answers="y\nn\n")

    assert run.code == 1
    assert "the contacts extra is missing" in run.out
    assert "roll back to" in run.out


@pytest.mark.parametrize(
    ("what", "reason"),
    [
        ("stuck_gate", "the gate is still loaded"),
        ("stuck_sync", "the sync agent is still loaded"),
    ],
)
def test_a_service_that_does_not_stop_means_no_backup(
    world: DeployWorld, what: str, reason: str
) -> None:
    world.flag(what)

    run = world.run()

    assert run.code == 1
    assert reason in run.out
    assert "shutdown is not confirmed; no backup was taken" in run.out
    assert world.backups() == []
    assert world.head() == world.shas["old"]


def test_a_port_that_is_still_listened_on_means_no_backup(world: DeployWorld) -> None:
    world.flag("stuck_gate")
    (world.state / "loaded" / GATE).unlink()

    run = world.run()

    assert run.code == 1
    assert "something still listens on port 8765" in run.out
    assert world.backups() == []


def test_a_glovebox_process_that_ends_in_time_is_waited_for(world: DeployWorld) -> None:
    world.process_busy_for(5)

    run = world.run()

    assert run.code == 0, run.out
    assert "busy ended" in run.calls


@pytest.mark.parametrize("kind", ["venv", "worker"])
def test_a_glovebox_process_that_stays_means_no_backup(world: DeployWorld, kind: str) -> None:
    """The gate and the supervisor name the virtualenv; a sync worker is `python -m glovebox`."""
    world.flag("busy_kind", kind)
    world.process_busy_for("forever")
    (world.state / "listening").unlink()

    run = world.run()

    assert run.code == 1
    assert "a glovebox process of the checkout is still running" in run.out
    assert world.backups() == []


# --- the backup ----------------------------------------------------------------------------------


def test_the_backup_is_private_verified_and_names_the_deployed_commit(world: DeployWorld) -> None:
    before = counts(world)

    run = world.run()

    (backup,) = world.backups()
    assert oct(backup.stat().st_mode & 0o777) == "0o600"
    assert oct(backup.parent.stat().st_mode & 0o777) == "0o700"
    assert Path(f"{backup}.commit").read_text().strip() == world.shas["old"]
    assert oct(Path(f"{backup}.commit").stat().st_mode & 0o777) == "0o600"
    assert "backup: mode 600: yes, integrity ok, counts labels/accounts/tokens 3 2 1," in run.out
    assert "equal to the live ones: yes" in run.out
    assert before == (3, 2, 1)


@pytest.mark.parametrize(
    ("flag", "reason"),
    [
        ("backup_fails", "backup failed"),
        ("bad_integrity_from", "backup integrity check failed"),
        ("backup_drops_row", "backup counts differ from the live database"),
    ],
)
def test_a_backup_that_does_not_check_stops_the_deploy_before_the_checkout(
    world: DeployWorld, flag: str, reason: str
) -> None:
    world.flag(flag, "1")

    run = world.run()

    assert run.code == 1
    assert reason in run.out
    assert world.head() == world.shas["old"]
    assert not run.called("venv")
    assert not run.called("pip")
    assert "gate loaded: NO; sync agent loaded: no" in run.out


# --- building and rendering ----------------------------------------------------------------------


def test_the_venv_is_rebuilt_with_the_interpreter_it_had(world: DeployWorld) -> None:
    interpreter = os.path.realpath(world.checkout / ".venv" / "bin" / "python")

    run = world.run()

    assert run.code == 0, run.out
    assert os.path.realpath(world.checkout / ".venv" / "bin" / "python") == interpreter
    assert run.calls[run.called("venv")[0]] == f"venv python3.12 at {world.short('new')}"


def test_another_interpreter_after_the_rebuild_fails_the_build_and_offers_the_rollback(
    world: DeployWorld,
) -> None:
    world.flag("other_interpreter_at", world.shas["new"])

    run = world.run(answers="y\nn\n")

    assert run.code == 1
    assert "the virtualenv now points at another interpreter" in run.out
    assert "build failed or the interpreter changed" in run.out
    assert "roll back to" in run.out
    assert not run.called("launchctl bootstrap")


def test_a_failed_install_fails_the_build(world: DeployWorld) -> None:
    world.flag("pip_fails_at", world.shas["new"])

    run = world.run(answers="y\nn\n")

    assert run.code == 1
    assert "no matching distribution found" in run.out
    assert "build failed or the interpreter changed" in run.out


def test_pip_prints_nothing_on_success_and_only_its_error_on_failure(world: DeployWorld) -> None:
    run = world.run()

    assert "\n===== 5 check out and build" in run.out
    assert "\n\ninterpreter unchanged" not in run.out

    failing = DeployWorld(world.root / "second")
    failing.publish("new", {}, ci=GOOD)
    failing.flag("pip_fails_at", failing.shas["new"])
    failed = failing.run(answers="y\nn\n")

    assert "no matching distribution found" in failed.out
    assert "notice" not in failed.out


def plist_files(world: DeployWorld) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(world.launch_agents.glob("*"))}


def test_plists_are_left_alone_when_no_template_changed(world: DeployWorld) -> None:
    before = plist_files(world)
    world.publish("other", {"deploy/launchd/glovebox.test.gate.plist": "unrelated\n"}, ci=GOOD)

    run = world.run()

    assert run.code == 0, run.out
    assert plist_files(world) == before
    assert "plists re-rendered: no (templates unchanged)" in run.out


def test_a_changed_gate_template_is_rendered_alone_and_the_old_plist_is_kept(
    world: DeployWorld,
) -> None:
    before = plist_files(world)
    template = (world.checkout / "deploy" / "launchd" / f"{GATE}.plist").read_text()
    world.publish(
        "gate-template",
        {
            f"deploy/launchd/{GATE}.plist": template.replace(
                "<integer>10</integer>", "<integer>20</integer>"
            )
        },
        ci=GOOD,
    )

    run = world.run()

    after = plist_files(world)
    assert run.code == 0, run.out
    assert b"<integer>20</integer>" in after[f"{GATE}.plist"]
    assert b"@" not in after[f"{GATE}.plist"]
    assert str(world.checkout).encode() in after[f"{GATE}.plist"]
    assert after[f"{GATE}.plist.before-deploy"] == before[f"{GATE}.plist"]
    assert after[f"{SYNC}.plist"] == before[f"{SYNC}.plist"]
    assert f"{SYNC}.plist.before-deploy" not in after
    assert "plists re-rendered: yes" in run.out


def test_a_changed_sync_template_is_rendered_alone_with_the_config_it_had(
    world: DeployWorld,
) -> None:
    config = world.home / "elsewhere" / "own-config.json"
    plist = world.launch_agents / f"{SYNC}.plist"
    plist.write_text(
        plist.read_text().replace(
            str(world.home / "Documents/glovebox-sidecar/sidecar.json"), str(config)
        )
    )
    before = plist_files(world)
    template = (world.checkout / "deploy" / "launchd" / f"{SYNC}.plist").read_text()
    world.publish(
        "sync-template",
        {
            f"deploy/launchd/{SYNC}.plist": template.replace(
                "<integer>900</integer>", "<integer>600</integer>"
            )
        },
        ci=GOOD,
    )

    run = world.run()

    after = plist_files(world)
    assert run.code == 0, run.out
    assert b"<integer>600</integer>" in after[f"{SYNC}.plist"]
    assert str(config).encode() in after[f"{SYNC}.plist"]
    assert after[f"{SYNC}.plist.before-deploy"] == before[f"{SYNC}.plist"]
    assert after[f"{GATE}.plist"] == before[f"{GATE}.plist"]


def test_a_changed_sync_template_with_no_sync_agent_installed_installs_nothing(
    tmp_path: Path,
) -> None:
    world = DeployWorld(tmp_path, sync="none")
    template = (world.checkout / "deploy" / "launchd" / f"{SYNC}.plist").read_text()
    world.publish(
        "sync-template", {f"deploy/launchd/{SYNC}.plist": template + "<!-- x -->\n"}, ci=GOOD
    )
    before = plist_files(world)

    run = world.run()

    assert run.code == 0, run.out
    assert plist_files(world) == before
    assert "plists re-rendered: no" in run.out


def test_a_plist_that_does_not_lint_offers_the_rollback_and_the_old_plist_comes_back(
    world: DeployWorld,
) -> None:
    before = plist_files(world)
    template = (world.checkout / "deploy" / "launchd" / f"{GATE}.plist").read_text()
    world.publish(
        "gate-template",
        {
            f"deploy/launchd/{GATE}.plist": template.replace(
                "<integer>10</integer>", "<integer>20</integer>"
            )
        },
        ci=GOOD,
    )
    world.flag("lint_fails")

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "plist render failed" in run.out
    assert world.head() == world.shas["old"]
    assert plist_files(world)[f"{GATE}.plist"] == before[f"{GATE}.plist"]


# --- the check, and the temporary token ----------------------------------------------------------


def test_the_check_token_is_issued_used_revoked_and_never_shown(world: DeployWorld) -> None:
    run = world.run()

    (token,) = world.issued_tokens()
    labels = dict(world.tokens())
    assert [label for label in labels if label.startswith("deploy-check-")]
    assert all(revoked for label, revoked in labels.items() if label.startswith("deploy-check-"))
    assert labels["main"] is False
    assert '"token_in_environment": true' in world.env_checks()
    assert '"token_in_arguments": false' in world.env_checks()
    assert '"token_active": true' in world.env_checks()
    assert token not in everything_written(world, run)
    assert SECRET not in everything_written(world, run)
    assert URL not in run.log


def test_the_token_is_revoked_when_the_check_fails(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, ci=GOOD)

    run = world.run(answers="y\nn\n")

    (token,) = world.issued_tokens()
    assert run.code == 1
    assert "gate: unhealthy" in run.out
    assert "check token revoked: yes" in run.out
    assert [revoked for label, revoked in world.tokens() if label.startswith("deploy-check-")] == [
        True
    ]
    assert token not in everything_written(world, run)


def test_the_token_is_revoked_when_the_script_is_terminated_during_the_check(
    world: DeployWorld,
) -> None:
    out = stopped_during_the_check(world, signal.SIGTERM)

    (token,) = world.issued_tokens()
    assert [revoked for label, revoked in world.tokens() if label.startswith("deploy-check-")] == [
        True
    ]
    assert token not in out


def test_a_token_that_cannot_be_revoked_is_said_loudly(world: DeployWorld) -> None:
    world.flag("revoke_fails")

    run = world.run(answers="y\nn\n")

    assert "CHECK TOKEN NOT REVOKED" in run.out
    assert run.code == 1
    assert world.issued_tokens()[0] not in everything_written(world, run)


def test_no_account_means_no_check_and_a_failed_check(world: DeployWorld) -> None:
    connection = sqlite3.connect(world.db)
    connection.execute("delete from accounts")
    connection.commit()
    connection.close()

    run = world.run(answers="y\nn\n")

    assert run.code == 1
    assert "no account to issue a check token for" in run.out


# --- schema changes -------------------------------------------------------------------------------


def test_a_release_that_migrates_is_reported_as_such(world: DeployWorld) -> None:
    world.publish("migrating", {}, migrate=True, ci=GOOD)

    run = world.run()

    assert run.code == 0, run.out
    assert "database migrated by this release: yes" in run.out
    assert "release_table" in world.tables()


# --- rollback ------------------------------------------------------------------------------------


def test_a_failed_check_is_rolled_back_without_touching_data_when_the_schema_did_not_change(
    world: DeployWorld,
) -> None:
    world.publish("broken", {}, broken=True, ci=GOOD)
    plain = plist_files(world)

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert world.head() == world.shas["old"]
    assert "the database was not migrated: it stays as it is" in run.out
    assert "old release answers: yes" in run.out
    assert "sync agent loaded again" in run.out
    assert not list(world.db.parent.glob("*.migrated*"))
    # the live file stays, with both check tokens (the new release's and the old one's) in it
    assert counts(world) == (3, 2, 3)
    assert [revoked for label, revoked in world.tokens() if label.startswith("deploy-check-")] == [
        True,
        True,
    ]
    assert plist_files(world) == plain
    stop = [i for i in run.called("launchctl bootout")]
    assert len(stop) == 4
    assert stop[2] > run.called("pip")[0]
    assert run.called("venv")[1] > stop[2]
    assert run.calls[run.called("venv")[1]] == f"venv python3.12 at {world.short('old')}"
    assert run.calls[run.called("pip")[1]].startswith(f"pip at {world.short('old')}")
    assert run.calls.index(f"started gate at {world.short('old')}") > run.called("pip")[1]
    assert "rolled back to " + world.short("old") + ", check pass" in run.log


def test_a_failed_check_after_a_migration_restores_the_backup_and_keeps_the_migrated_file(
    world: DeployWorld,
) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "the database was migrated: restoring the backup" in run.out
    assert "restored counts equal to the backup's: yes" in run.out
    assert "old release answers: yes" in run.out
    assert world.head() == world.shas["old"]
    assert "release_table" not in world.tables()
    assert (world.db.parent / "gate.db.migrated").exists()
    assert oct(world.db.stat().st_mode & 0o777) == "0o600"
    # the backup's data plus the old release's own check token; the new one's is in the kept file
    assert counts(world) == (3, 2, 2)
    assert [label for label, _ in world.tokens()].count("main") == 1
    assert "delete gate.db.migrated by hand" in run.out
    assert run.calls.index(f"started gate at {world.short('old')}") > run.called("pip")[1]
    # the order of "Rolling back": stop, old commit and venv, then the file, then start and check
    order = [
        "===== ROLLBACK",
        "services stopped: yes",
        "old commit checked out and virtualenv rebuilt: yes",
        "restoring the backup",
        "restored counts equal to the backup's: yes",
        "old release answers: yes",
    ]
    assert [run.out.index(line) for line in order] == sorted(run.out.index(line) for line in order)
    # no command of the new release runs once the rollback has begun
    after_stop = run.called("launchctl bootout")[2]
    assert not [
        call
        for call in run.calls[after_stop:]
        if call.startswith(f"glovebox {world.short('broken')}")
    ]
    assert all(
        call.startswith(f"glovebox {world.short('old')}")
        for call in run.calls[run.calls.index(f"started gate at {world.short('old')}") :]
        if call.startswith("glovebox")
    )


def test_a_gate_that_does_not_start_is_rolled_back_too(world: DeployWorld) -> None:
    world.publish("migrating", {}, migrate=True, ci=GOOD)
    world.flag("bootstrap_fails_gate")  # the old release's start fails as well

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "the gate did not start" in run.out
    assert world.head() == world.shas["old"]
    assert "the database was not migrated: it stays as it is" in run.out
    assert f"rolled back to {world.short('old')}, check FAILED" in run.log


def test_a_journal_beside_the_migrated_file_is_put_aside_with_it(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)
    world.flag("journal_after_schema")

    world.run(answers="y\ny\n")

    assert (world.db.parent / "gate.db.migrated-journal").read_text() == "journal"
    assert not (world.db.parent / "gate.db-journal").exists()


def test_a_backup_that_no_longer_verifies_is_not_restored(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)
    world.flag("bad_integrity_from", "2")

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "the backup no longer verifies; nothing was restored" in run.out
    assert "release_table" in world.tables()
    assert not (world.db.parent / "gate.db.migrated").exists()
    assert not [call for call in run.calls if call == f"started gate at {world.short('old')}"]


def test_the_old_release_is_not_brought_back_when_it_does_not_build(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)
    world.flag("pip_fails_at", world.shas["old"])

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "the old release did not build; the database is untouched" in run.out
    assert "release_table" in world.tables()
    assert not (world.db.parent / "gate.db.migrated").exists()


def test_a_rollback_whose_old_check_fails_says_so_and_leaves_the_sync_agent_unloaded(
    world: DeployWorld,
) -> None:
    world.flag("check_fails")

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "OLD RELEASE CHECK FAILED" in run.out
    assert "old release answers: yes" not in run.out
    assert "sync agent loaded again" not in run.out
    assert f"rolled back to {world.short('old')}, check FAILED" in run.log
    assert [revoked for label, revoked in world.tokens() if label.startswith("deploy-check-")] == [
        True,
        True,
    ]


def test_a_declined_rollback_leaves_the_new_release_where_it_is(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)

    run = world.run(answers="y\nn\n")

    assert run.code == 1
    assert "check failed; the new release is checked out" in run.out
    assert world.head() == world.shas["broken"]
    assert "release_table" in world.tables()
    assert "gate loaded: yes; sync agent loaded: no" in run.out


def test_counts_that_differ_with_the_same_schema_stop_and_replace_nothing(
    world: DeployWorld,
) -> None:
    """The backup goes back only after a schema change: this is neither a rollback nor a restore."""
    world.publish("deleting", {"migrate.sql": "delete from contact_labels;\n"}, ci=GOOD)

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "counts labels/accounts/tokens equal to before: NO" in run.out
    assert "the schema is the same, so nothing is restored" in run.out
    assert "roll back to" not in run.out
    assert len(run.called("launchctl bootout")) == 2  # the first stop only: no rollback began
    assert world.head() == world.shas["deleting"]
    assert not list(world.db.parent.glob("*.migrated*"))
    assert counts(world)[0] == 0  # the live file is as the release left it
    (backup,) = world.backups()
    assert sqlite3.connect(backup).execute("select count(*) from contact_labels").fetchone() == (3,)
    assert not world.active_check_tokens()


def test_counts_that_differ_after_a_migration_are_a_failed_check_that_restores_the_backup(
    world: DeployWorld,
) -> None:
    world.publish(
        "migrating-deleting",
        {
            "migrate.sql": (
                "create table if not exists release_table (id integer);\n"
                "delete from contact_labels;\n"
            )
        },
        ci=GOOD,
    )

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "the counts are not what they were before the release" in run.out
    assert "the database was migrated: restoring the backup" in run.out
    assert (world.db.parent / "gate.db.migrated").exists()
    assert counts(world) == (3, 2, 2)
    assert world.head() == world.shas["old"]


def test_restored_counts_that_are_not_the_backups_stop_before_the_gate_is_started(
    world: DeployWorld,
) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)
    world.flag("restore_counts_lie")

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "the restored counts are not the backup's: the gate is not started" in run.out
    assert f"started gate at {world.short('old')}" not in run.calls


def test_an_untracked_file_in_the_checkout_is_refused(world: DeployWorld) -> None:
    (world.checkout / "stray.txt").write_text("not the repository's\n")

    refused(world, world.run(), "the checkout has local changes or files of its own")


# --- the sync agent after the check ---------------------------------------------------------------


def test_a_first_run_that_is_not_seen_is_said_so(world: DeployWorld) -> None:
    world.flag("sync_run", "none")

    run = world.run()

    assert run.code == 3, run.out
    assert "first run: NOT SEEN" in run.out
    assert "scheduled run at" not in run.out.split("===== 7")[1]
    assert "BUT the sync agent's first run is not known to have finished" in run.out
    assert "deploy done" not in run.log
    assert f"deployed {world.short('new')}; sync first run NOT SEEN" in run.log


def test_a_first_run_that_began_and_has_not_finished_is_not_an_outcome(world: DeployWorld) -> None:
    """The log's first line says the run began (before the book is read); only `state:` ends it."""
    world.flag("sync_run", "unfinished")

    run = world.run()

    assert run.code == 3, run.out
    assert "first run: UNFINISHED: the run began and is still running" in run.out
    assert "first run: finished" not in run.out
    assert world.slept() >= 36 * 5
    assert "deploy done" not in run.log
    assert "sync first run UNFINISHED" in run.log


def test_a_first_run_that_ended_with_no_state_is_unknown(world: DeployWorld) -> None:
    world.flag("sync_run", "no_outcome")

    run = world.run()

    assert run.code == 3, run.out
    assert "first run: UNKNOWN: the run began and ended without a state" in run.out
    assert "longer than 5 minutes" in run.out.split("===== 7")[1]
    assert "deploy done" not in run.log


def test_only_the_first_fresh_run_counts_not_an_older_state_in_the_log(world: DeployWorld) -> None:
    """An earlier run's `state: ok` is in the log; a new run that began and stopped is not ok."""
    log_file = world.home / "Library" / "Logs" / "glovebox" / "contacts-sync.log"
    log_file.parent.mkdir(parents=True)
    log_file.write_text("contacts sync: scheduled run at 2026-12-28T09:00\nstate: ok\n")
    world.flag("sync_run", "no_outcome")

    run = world.run()

    assert run.code == 3, run.out
    assert "first run: UNKNOWN" in run.out


def test_the_state_of_the_first_run_is_shown_whatever_it_is(world: DeployWorld) -> None:
    world.flag("sync_state", "held")

    run = world.run()

    assert run.code == 0, run.out
    assert "first run: finished, state held" in run.out
    assert run.out.split("===== 7")[1].count("state: held") == 2  # the log's and `contacts status`
    assert f"deploy done at {world.short('new')}; sync first run finished, state held" in run.log


def test_a_sync_agent_that_does_not_load_after_a_good_check_leaves_the_gate_alone(
    world: DeployWorld,
) -> None:
    world.flag("bootstrap_fails_sync")

    run = world.run()

    assert run.code == 1
    assert "the sync agent is not confirmed loaded again (the gate is fine)" in run.out
    assert "gate loaded: yes; sync agent loaded: no" in run.out
    assert "check: pass" in run.out
    assert world.head() == world.shas["new"]
    assert world.unfinished.exists()  # a failed reload is not a finished deployment (GLB-4.09)


def test_a_gate_that_never_listens_is_a_failed_start(world: DeployWorld) -> None:
    world.flag("gate_never_listens")

    run = world.run(answers="y\nn\n")

    assert run.code == 1
    assert "nothing listens on port 8765 after 60 seconds" in run.out
    assert "the gate did not start" in run.out
    assert world.slept() >= 60


def test_a_token_that_cannot_be_looked_up_is_not_taken_for_revoked(world: DeployWorld) -> None:
    world.flag("token_list_fails")

    run = world.run(answers="y\nn\n")

    assert "CHECK TOKEN NOT REVOKED" in run.out
    assert "check token revoked: yes" not in run.out
    (label,) = world.active_check_tokens()
    assert f"labels: {label}" in run.out  # said at the check, and again at exit
    assert run.out.count("CHECK TOKEN NOT REVOKED") >= 2


# --- a cleanup that fails once is not forgotten by the rollback -----------------------------------


@pytest.mark.parametrize("failures", [1, 2])
def test_a_transient_token_failure_followed_by_a_rollback_leaves_no_active_token(
    world: DeployWorld, failures: int
) -> None:
    """The first listing fails after the new release's check; with 2, the one before the rollback
    fails too, so the rollback's own check is the first to succeed and takes both tokens."""
    world.publish("broken", {}, broken=True, ci=GOOD)
    world.flag("token_list_fails_first", str(failures))

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "CHECK TOKEN NOT REVOKED" in run.out
    assert "old release answers: yes" in run.out
    assert len(world.issued_tokens()) == 2
    assert world.active_check_tokens() == []
    assert len([call for call in run.calls if " token revoke " in call]) == 2


def test_a_token_in_a_migrated_file_that_cannot_be_revoked_is_said_and_the_live_file_has_none(
    world: DeployWorld,
) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)
    world.flag("token_list_fails_first", "2")

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "WARNING: a check token is still active in gate.db.migrated" in run.out
    assert world.active_check_tokens() == []
    kept = sqlite3.connect(world.db.parent / "gate.db.migrated")
    active = kept.execute(
        "select label from tokens where revoked is null and label like 'deploy-check-%'"
    )
    assert len(active.fetchall()) == 1


def test_tokens_still_pending_at_exit_are_tried_once_more(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, ci=GOOD)
    world.flag("token_list_fails_first", "1")

    run = world.run(answers="y\nn\n")  # no rollback: only the exit can take it

    assert run.code == 1
    assert world.active_check_tokens() == []


# --- a token issued by a run that was killed is revoked by the next one ------------------------


def killed_during_the_check(world: DeployWorld) -> str:
    return stopped_during_the_check(world, signal.SIGKILL)


def everything_kept(world: DeployWorld) -> str:
    """What is on disk for the next run or the operator: the script's own directory and the record
    of the calls made (the fakes' list of the values they printed is left out)."""
    paths = [*(world.home / "glovebox-deploy").glob("*"), world.state / "calls.log"]
    return "\n".join(path.read_text() for path in paths if path.is_file())


def test_a_killed_run_leaves_the_label_of_its_token_on_disk_and_never_the_value(
    world: DeployWorld,
) -> None:
    out = killed_during_the_check(world)

    (token,) = world.issued_tokens()
    (label,) = world.active_check_tokens()
    pending = world.home / "glovebox-deploy" / "pending-tokens"
    assert pending.read_text() == label + "\n"
    assert oct(pending.stat().st_mode & 0o777) == "0o600"
    assert token not in out + everything_kept(world) + world.env_checks()


def test_resume_revokes_the_token_of_the_killed_run_before_it_reports_success(
    world: DeployWorld,
) -> None:
    killed_during_the_check(world)

    run = world.run("--resume")

    assert run.code == 0, run.out
    assert world.active_check_tokens() == []
    assert len(world.issued_tokens()) == 2  # the killed run's and this run's own
    assert not (world.home / "glovebox-deploy" / "pending-tokens").exists()
    assert "an earlier run left a temporary check token to revoke" in run.out
    assert run.out.index("an earlier run left") < run.out.index("===== 1")
    assert run.out.count("check token revoked: yes") == 2
    assert all(
        token not in everything_written(world, run) + everything_kept(world)
        for token in world.issued_tokens()
    )


def test_a_run_that_is_refused_still_revokes_what_the_killed_one_issued(world: DeployWorld) -> None:
    killed_during_the_check(world)

    run = world.run()  # no --resume: refused

    assert run.code == 1
    assert "did not finish" in run.out
    assert world.active_check_tokens() == []
    assert not (world.home / "glovebox-deploy" / "pending-tokens").exists()
    # revoked before the run looked at anything else, not by the exit trap after the refusal
    assert run.out.index("check token revoked: yes") < run.out.index("did not finish")


def plant_a_token_to_revoke(world: DeployWorld) -> str:
    """What a killed run leaves: an active check token and its label in the pending file."""
    label = "deploy-check-120000-1-1"
    connection = sqlite3.connect(world.db)
    connection.execute(
        "insert into tokens (digest, label, created) values ('d', ?, 'now')", (label,)
    )
    connection.commit()
    connection.close()
    pending = world.home / "glovebox-deploy" / "pending-tokens"
    pending.parent.mkdir(mode=0o700, exist_ok=True)
    pending.write_text(label + "\n")
    return label


def test_nothing_to_deploy_is_said_only_once_the_pending_token_is_revoked(
    world: DeployWorld,
) -> None:
    assert world.run().code == 0
    plant_a_token_to_revoke(world)

    run = world.run(world.shas["new"])

    assert run.code == 0, run.out
    assert "already deployed - nothing to do" in run.out
    assert run.out.index("check token revoked: yes") < run.out.index("already deployed")
    assert world.active_check_tokens() == []


def test_nothing_to_deploy_is_not_success_while_a_token_is_not_confirmed_revoked(
    world: DeployWorld,
) -> None:
    assert world.run().code == 0
    label = plant_a_token_to_revoke(world)
    world.flag("token_list_fails")

    run = world.run(world.shas["new"])

    assert run.code == 1
    assert "already deployed" not in run.out
    assert f"labels: {label}" in run.out
    assert (world.home / "glovebox-deploy" / "pending-tokens").read_text() == label + "\n"


def test_a_run_that_stops_before_the_database_is_known_forgets_nothing(world: DeployWorld) -> None:
    """The exit trap must not take a listing of whatever database the CLI falls back on for proof
    that a token is gone."""
    label = plant_a_token_to_revoke(world)
    (world.home / ".config" / "glovebox" / "gate.env").write_text("GLOVEBOX_PORT=8765\n")

    run = world.run()

    assert run.code == 1
    assert "GLOVEBOX_DB is not set" in run.out
    assert "the production database is not known yet" in run.out
    assert (world.home / "glovebox-deploy" / "pending-tokens").read_text() == label + "\n"
    assert not list(world.root.rglob("glovebox.db"))  # and no database was made by a fallback


def test_a_revocation_that_cannot_be_confirmed_keeps_the_label_and_a_later_run_revokes_it(
    world: DeployWorld,
) -> None:
    killed_during_the_check(world)
    (label,) = world.active_check_tokens()
    world.flag("token_list_fails")

    run = world.run("--resume", answers="y\nn\n")

    assert run.code == 1
    assert "deploy done" not in run.log
    assert "CHECK TOKEN NOT REVOKED" in run.out
    kept = (world.home / "glovebox-deploy" / "pending-tokens").read_text().split()
    assert label in kept
    assert world.unfinished.exists()
    world.unflag("token_list_fails")

    again = world.run("--resume")

    assert again.code == 0, again.out
    assert world.active_check_tokens() == []
    assert not (world.home / "glovebox-deploy" / "pending-tokens").exists()


def test_a_label_with_no_token_is_dropped_after_a_listing_that_does_not_have_it(
    world: DeployWorld,
) -> None:
    """A kill between writing the label and issuing the token leaves a label nothing holds."""
    pending = world.home / "glovebox-deploy" / "pending-tokens"
    pending.parent.mkdir(mode=0o700)
    pending.write_text("deploy-check-120000-1-1\n")

    run = world.run()

    assert run.code == 0, run.out
    assert "an earlier run left a temporary check token to revoke" in run.out
    assert not pending.exists()


def test_a_line_of_the_pending_file_that_is_no_label_is_never_used(world: DeployWorld) -> None:
    pending = world.home / "glovebox-deploy" / "pending-tokens"
    pending.parent.mkdir(mode=0o700)
    pending.write_text("deploy-check-120000-1-1\nrm -rf /tmp/x; echo\n")
    world.flag("token_list_fails")  # the labels that were taken are then in the message

    run = world.run(answers="n\n")  # declined: the exit trap and the early attempt only

    assert "(labels: deploy-check-120000-1-1)" in run.out
    assert "rm -rf" not in run.out
    assert pending.read_text() == "deploy-check-120000-1-1\nrm -rf /tmp/x; echo\n"  # not rewritten


# --- an interrupted deployment is not a completed one ------------------------------------------


def failed_install(world: DeployWorld) -> Run:
    """A deployment whose install fails after the target is checked out, and no rollback."""
    world.flag("pip_fails_at", world.shas["new"])
    run = world.run(answers="y\nn\n")
    world.unflag("pip_fails_at")
    return run


def test_retrying_the_same_target_after_a_failed_install_is_not_reported_as_deployed(
    world: DeployWorld,
) -> None:
    first = failed_install(world)
    assert first.code == 1
    assert world.head() == world.shas["new"]  # the target is checked out, the venv is not whole
    assert not (world.state / "loaded" / GATE).exists()  # and the gate is stopped

    retry = world.run()

    assert retry.code == 1
    assert "already deployed" not in retry.out
    assert "an earlier deployment of" in retry.out and "did not finish" in retry.out
    assert "--resume" in retry.out
    assert len(retry.called("launchctl bootstrap")) == 0
    assert not (world.state / "loaded" / GATE).exists()
    assert world.unfinished.exists()


def test_resume_finishes_the_deployment_from_the_backup_it_took(world: DeployWorld) -> None:
    failed_install(world)
    (backup,) = world.backups()

    run = world.run("--resume")

    assert run.code == 0, run.out
    assert "resuming the unfinished deployment of" in run.out
    assert world.backups() == [backup]  # no second backup
    assert "check: pass" in run.out
    assert (world.state / "loaded" / GATE).exists()
    assert not world.unfinished.exists()
    assert world.run().out.count("already deployed - nothing to do") == 1  # now it is


def test_resume_after_a_migration_keeps_the_schema_of_the_backup_as_the_old_one(
    world: DeployWorld,
) -> None:
    world.publish("migrating", {}, migrate=True, ci=GOOD)
    world.flag("gate_never_listens")
    first = world.run(answers="y\nn\n")  # the gate does not start: migrated, no rollback
    assert first.code == 1
    world.unflag("gate_never_listens")

    run = world.run("--resume")

    assert run.code == 0, run.out
    assert "database migrated by this release: yes" in run.out


def test_resume_without_an_unfinished_deployment_is_refused(world: DeployWorld) -> None:
    refused(world, world.run("--resume"), "nothing to resume")


def test_resume_takes_no_other_target(world: DeployWorld) -> None:
    failed_install(world)
    world.publish("newer", {}, ci=GOOD)

    run = world.run("--resume", world.shas["newer"])

    assert run.code == 1
    assert "resume it without another target" in run.out
    assert world.head() == world.shas["new"]


def test_a_resumed_deployment_keeps_the_plist_it_replaced(world: DeployWorld) -> None:
    template = (world.checkout / "deploy" / "launchd" / f"{GATE}.plist").read_text()
    world.publish(
        "gate-template",
        {
            f"deploy/launchd/{GATE}.plist": template.replace(
                "<integer>10</integer>", "<integer>20</integer>"
            )
        },
        ci=GOOD,
    )
    original = plist_files(world)[f"{GATE}.plist"]
    world.flag("bootstrap_fails_gate")
    assert world.run(answers="y\nn\n").code == 1
    world.unflag("bootstrap_fails_gate")

    run = world.run("--resume")

    assert run.code == 0, run.out
    assert plist_files(world)[f"{GATE}.plist.before-deploy"] == original
    assert b"<integer>20</integer>" in plist_files(world)[f"{GATE}.plist"]


def test_an_attempt_that_stopped_only_the_services_starts_again_without_a_flag(
    world: DeployWorld,
) -> None:
    """A backup that does not check leaves the old release checked out: nothing to resume."""
    world.flag("backup_drops_row")
    first = world.run()
    world.unflag("backup_drops_row")
    assert first.code == 1
    assert world.head() == world.shas["old"]

    run = world.run()

    assert run.code == 0, run.out
    assert "starting again" in run.out
    assert "sync agent loaded: no" in first.out
    assert (
        f"started sync at {world.short('new')}" in run.calls
    )  # it was loaded before the first try
    assert not world.unfinished.exists()


def test_a_finished_rollback_leaves_nothing_unfinished(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, ci=GOOD)

    world.run(answers="y\ny\n")

    assert not world.unfinished.exists()
    assert world.run(world.shas["old"]).out.count("already deployed - nothing to do") == 1


def test_a_rollback_that_does_not_finish_is_not_resumable(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, ci=GOOD)
    world.flag("check_fails")  # the old release does not answer either
    assert world.run(answers="y\ny\n").code == 1
    world.unflag("check_fails")

    run = world.run("--resume")

    assert run.code == 1
    assert "an earlier rollback did not finish" in run.out
    assert world.unfinished.exists()


def test_a_rollback_that_does_not_finish_keeps_the_sync_agent_obligation_and_names_it(
    world: DeployWorld,
) -> None:
    world.publish("broken", {}, broken=True, ci=GOOD)
    world.flag("check_fails")  # the old release does not answer: the sync agent stays unloaded
    world.run(answers="y\ny\n")
    world.unflag("check_fails")
    assert "sync_was_loaded=1\n" in world.unfinished.read_text()

    for args in ((), ("--resume",)):
        run = world.run(*args)

        assert run.code == 1
        assert "loading the sync agent again" in run.out
        assert "already deployed" not in run.out and "deploy done" not in run.log
        assert "sync_was_loaded=1\n" in world.unfinished.read_text()
        assert not (world.state / "loaded" / SYNC).exists()


def test_a_deployment_that_is_complete_leaves_nothing_unfinished_even_if_the_sync_is_unsettled(
    world: DeployWorld,
) -> None:
    world.flag("sync_run", "unfinished")

    run = world.run()

    assert run.code == 3
    assert not world.unfinished.exists()  # the gate is deployed and checked; the retry says so
    assert world.run().out.count("already deployed - nothing to do") == 1


# --- the documented bootstrap on an existing installation --------------------------------------


def test_the_documented_first_use_works_without_the_deploy_directory(world: DeployWorld) -> None:
    """The deployed commit has no script yet: the runbook's lines take it from the target."""
    world.publish("with-script", {"scripts/deploy-prod.sh": SCRIPT.read_text()}, ci=GOOD)
    section = (ROOT / "docs" / "environments.md").read_text()
    block = re.search(
        r"```sh\n((?:[^`]*\n)?[^`]*git -C ~/glovebox show origin/main:[^`]*)```", section
    )
    assert block is not None
    lines = [line for line in block.group(1).splitlines() if line.strip()]
    assert not (world.home / "glovebox-deploy").exists()

    fetch = subprocess.run(
        ["sh", "-eu", "-c", "\n".join(line for line in lines if not line.startswith("bash "))],
        env={**os.environ, "HOME": str(world.home), "GIT_CONFIG_GLOBAL": "/dev/null"},
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert fetch.returncode == 0, fetch.stderr
    copy = world.home / "glovebox-deploy" / "deploy-prod.sh"
    assert copy.read_text() == SCRIPT.read_text()
    (command,) = [line for line in lines if line.startswith("bash ")]
    assert command == "bash ~/glovebox-deploy/deploy-prod.sh --url <production MCP URL>"

    run = world.run(script=copy)

    assert run.code == 0, run.out
    assert world.head() == world.shas["with-script"]


# --- the unfinished mark: what a stale one must not do --------------------------------------------


def test_a_stopped_attempt_is_not_hidden_by_a_run_that_finds_the_target_already_there(
    world: DeployWorld,
) -> None:
    """The services were stopped and the backup did not check: the old release is checked out, the
    gate is down, and 'deploy HEAD' must not answer 'already deployed'."""
    world.flag("backup_drops_row")
    assert world.run().code == 1
    world.unflag("backup_drops_row")

    run = world.run(world.shas["old"])

    assert run.code == 1
    assert "already deployed" not in run.out
    assert "an earlier attempt stopped the services and did not finish" in run.out
    assert world.unfinished.exists()


def test_a_stop_that_was_not_confirmed_leaves_a_mark_that_the_next_run_starts_over_from(
    world: DeployWorld,
) -> None:
    world.flag("stuck_gate")
    assert world.run().code == 1
    assert world.unfinished.read_text().startswith("phase=stopped\n")
    world.unflag("stuck_gate")

    run = world.run()

    assert run.code == 0, run.out
    assert "starting again" in run.out


def test_a_sync_agent_loaded_by_hand_after_a_stopped_attempt_is_still_loaded_again(
    world: DeployWorld,
) -> None:
    world.flag("backup_drops_row")
    assert world.run().code == 1
    world.unflag("backup_drops_row")
    (world.state / "loaded" / SYNC).touch()  # the operator loaded it again meanwhile

    run = world.run()

    assert run.code == 0, run.out
    assert f"started sync at {world.short('new')}" in run.calls


# --- a resumed deployment ------------------------------------------------------------------------


def test_resume_loads_the_sync_agent_again_that_the_stopped_deployment_had_stopped(
    world: DeployWorld,
) -> None:
    failed_install(world)
    assert not (world.state / "loaded" / SYNC).exists()

    run = world.run("--resume")

    assert run.code == 0, run.out
    assert f"started sync at {world.short('new')}" in run.calls
    assert "first run: finished, state ok" in run.out


def test_resume_compares_the_start_with_the_file_as_it_is_not_with_the_backup(
    world: DeployWorld,
) -> None:
    """Between the stop and the resume the file was written to (a label, say): that is not the
    release's doing and no reason for a rollback that would restore the older backup."""
    failed_install(world)
    connection = sqlite3.connect(world.db)
    connection.execute("insert into contact_labels values ('id-9', 'Zed')")
    connection.commit()
    connection.close()

    run = world.run("--resume")

    assert run.code == 0, run.out
    assert "(resumed: the live file is not compared with it)" in run.out
    assert "counts labels/accounts/tokens equal to before: yes" in run.out
    assert counts(world)[0] == 4


def test_a_rollback_after_a_resume_restores_the_backup_the_first_run_took(
    world: DeployWorld,
) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)
    world.flag("gate_never_listens")
    assert world.run(answers="y\nn\n").code == 1  # migrated, and the gate did not start
    world.unflag("gate_never_listens")

    run = world.run("--resume", answers="y\ny\n")  # the check fails, and the rollback is wanted

    assert run.code == 1
    assert "the database was migrated: restoring the backup" in run.out
    assert (world.db.parent / "gate.db.migrated").exists()
    assert "release_table" not in world.tables()
    assert world.head() == world.shas["old"]
    assert not world.unfinished.exists()


def test_a_migrated_file_of_an_earlier_rollback_is_not_overwritten(world: DeployWorld) -> None:
    world.publish("broken", {}, broken=True, migrate=True, ci=GOOD)
    kept = world.db.parent / "gate.db.migrated"
    kept.write_text("an earlier rollback's file")

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert "of an earlier rollback is still there" in run.out
    assert kept.read_text() == "an earlier rollback's file"
    assert "release_table" in world.tables()  # nothing was restored


# --- the sync agent's reload is part of a finished deploy or rollback (GLB-4.09) ----------------
#
# If the sync agent was loaded when the deployment began, `unfinished` stays until launchd lists it
# again, on a deploy and on a rollback, and neither a retry nor `--resume` reports success before.

SYNC_LOG = Path("Library") / "Logs" / "glovebox" / "contacts-sync.log"
KINDS = pytest.mark.parametrize("kind", ["deploy", "rollback"])
SIGNALS = pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL])
# per kind: the phase the mark names, and the release that is checked out when the run stops
PHASE = {"deploy": "reload", "rollback": "rollback-reload"}
CHECKED_OUT = {"deploy": "new", "rollback": "old"}


def prepare(world: DeployWorld, kind: str) -> str:
    """What `kind` needs: a rollback is of a release whose check fails. Returns the answers."""
    if kind == "deploy":
        return "y\n"
    world.publish("broken", {}, broken=True, ci=GOOD)
    return "y\ny\n"


def reload_that_fails(world: DeployWorld, kind: str, fault: str) -> Run:
    """A deploy or rollback whose sync agent reload goes wrong the way `fault` says."""
    answers = prepare(world, kind)
    world.flag(fault)
    run = world.run(answers=answers)
    world.unflag(fault)
    return run


def interrupted_reload(world: DeployWorld, kind: str, sig: signal.Signals) -> str:
    """A deploy or rollback signalled (the process group) while `launchctl bootstrap` of the sync
    agent has not answered; returns what it printed."""
    answers = prepare(world, kind)
    world.flag("bootstrap_hangs_sync")
    process = world.start(answers=answers)
    started = world.state / "bootstrap_started"
    for _ in range(300):
        if started.exists():
            break
        time.sleep(0.1)
    assert started.exists()
    os.killpg(process.pid, sig)
    out, _ = process.communicate(timeout=60)
    world.unflag("bootstrap_hangs_sync")
    return out


def assert_still_unfinished(world: DeployWorld, kind: str, run: Run) -> None:
    """The obligation is on disk and nothing the run said or logged reads as a finished one."""
    assert f"phase={PHASE[kind]}\n" in world.unfinished.read_text()
    assert "sync_was_loaded=1\n" in world.unfinished.read_text()
    assert not (world.state / "loaded" / SYNC).exists()
    assert world.head() == world.shas[CHECKED_OUT[kind]]
    assert "deploy done" not in run.log
    assert "already deployed" not in run.out
    assert "sync agent loaded again" not in run.out
    assert "first run" not in run.out


@KINDS
@pytest.mark.parametrize("fault", ["bootstrap_fails_sync", "bootstrap_unlisted_sync"])
def test_a_reload_that_fails_or_is_not_listed_leaves_the_deployment_unfinished(
    world: DeployWorld, kind: str, fault: str
) -> None:
    run = reload_that_fails(world, kind, fault)

    assert run.code == 1
    assert_still_unfinished(world, kind, run)
    assert "not confirmed loaded" in run.out.lower()


@KINDS
@SIGNALS
def test_an_interrupted_reload_leaves_the_deployment_unfinished(
    world: DeployWorld, kind: str, sig: signal.Signals
) -> None:
    out = interrupted_reload(world, kind, sig)

    assert_still_unfinished(world, kind, world.result(1, out))


@KINDS
@pytest.mark.parametrize("how", ["fails", "interrupted"])
def test_a_retry_without_resume_is_refused_and_touches_no_service(
    world: DeployWorld, kind: str, how: str
) -> None:
    if how == "fails":
        reload_that_fails(world, kind, "bootstrap_fails_sync")
    else:
        interrupted_reload(world, kind, signal.SIGKILL)
    before = world.unfinished.read_text()
    seen = world.call_count()

    retry = world.run()

    assert retry.code == 1
    assert "--resume" in retry.out and "sync agent" in retry.out
    assert "nothing to do" not in retry.out
    assert not [call for call in retry.calls[seen:] if "bootstrap" in call or "bootout" in call]
    assert world.unfinished.read_text() == before
    assert not (world.state / "loaded" / SYNC).exists()


@KINDS
def test_resume_while_the_reload_still_fails_reports_no_success_and_keeps_the_obligation(
    world: DeployWorld, kind: str
) -> None:
    reload_that_fails(world, kind, "bootstrap_fails_sync")
    world.flag("bootstrap_fails_sync")

    for _ in range(2):
        run = world.run("--resume")
        assert run.code == 1
        assert_still_unfinished(world, kind, run)
    world.unflag("bootstrap_fails_sync")

    last = world.run("--resume")  # the obligation survived both: this one meets it

    assert f"started sync at {world.short(CHECKED_OUT[kind])}" in last.calls
    assert (world.state / "loaded" / SYNC).exists()
    assert not world.unfinished.exists()


@KINDS
@pytest.mark.parametrize("how", ["fails", "interrupted"])
def test_resume_loads_the_agent_and_only_then_finishes(
    world: DeployWorld, kind: str, how: str
) -> None:
    if how == "fails":
        reload_that_fails(world, kind, "bootstrap_fails_sync")
    else:
        interrupted_reload(world, kind, signal.SIGTERM)

    run = world.run("--resume")

    assert (world.state / "loaded" / SYNC).exists()
    assert not world.unfinished.exists()
    assert world.active_check_tokens() == []
    if kind == "deploy":
        assert run.code == 0, run.out
        assert "first run: finished, state ok" in run.out
        assert f"deploy done at {world.short('new')}" in run.log
        assert world.run().out.count("already deployed - nothing to do") == 1
    else:
        assert run.code == 1, run.out  # a rolled-back release is never a deployed one
        assert "sync agent loaded again" in run.out
        assert "NOT deployed" in run.out
        assert f"rolled back to {world.short('old')}, check pass" in run.log
        assert world.head() == world.shas["old"]


@KINDS
def test_an_agent_that_is_loaded_by_the_time_of_the_resume_is_confirmed_not_bootstrapped_again(
    world: DeployWorld, kind: str
) -> None:
    log_file = world.home / SYNC_LOG
    log_file.parent.mkdir(parents=True)
    log_file.write_text("contacts sync: scheduled run at 2026-12-28T09:00\nstate: ok\n")
    interrupted_reload(world, kind, signal.SIGKILL)
    (world.state / "loaded" / SYNC).touch()  # it loaded, and ran, before the kill landed
    with log_file.open("a") as handle:
        handle.write("contacts sync: scheduled run at 2026-12-29T10:00\nstate: held\n")
    seen = world.call_count()

    run = world.run("--resume")

    assert not [call for call in run.calls[seen:] if "bootstrap" in call]
    assert not world.unfinished.exists()
    if kind == "deploy":
        assert run.code == 0, run.out
        assert "first run: finished, state held" in run.out  # the first run after the bootstrap


@KINDS
def test_resume_does_not_finish_while_the_gate_is_not_listening(
    world: DeployWorld, kind: str
) -> None:
    reload_that_fails(world, kind, "bootstrap_fails_sync")
    (world.state / "listening").unlink()

    run = world.run("--resume")

    assert run.code == 1
    assert "not listening" in run.out
    assert world.unfinished.exists()
    assert not (world.state / "loaded" / SYNC).exists()


@KINDS
def test_resume_does_not_finish_while_a_check_token_is_not_confirmed_revoked(
    world: DeployWorld, kind: str
) -> None:
    reload_that_fails(world, kind, "bootstrap_fails_sync")
    label = plant_a_token_to_revoke(world)
    world.flag("token_list_fails")

    run = world.run("--resume")

    assert run.code == 1
    assert f"labels: {label}" in run.out
    assert world.unfinished.exists()
    assert not (world.state / "loaded" / SYNC).exists()


@KINDS
def test_resume_of_a_reload_takes_no_other_target(world: DeployWorld, kind: str) -> None:
    reload_that_fails(world, kind, "bootstrap_fails_sync")

    run = world.run("--resume", world.shas["old"])

    assert run.code == 1
    assert "no other target" in run.out
    assert world.unfinished.exists()
    assert not (world.state / "loaded" / SYNC).exists()


@KINDS
def test_a_normal_run_confirms_the_reload_and_leaves_nothing_behind(
    world: DeployWorld, kind: str
) -> None:
    run = world.run(answers=prepare(world, kind))

    assert run.code == (0 if kind == "deploy" else 1), run.out
    assert (world.state / "loaded" / SYNC).exists()
    assert not world.unfinished.exists()


def test_an_agent_that_was_not_loaded_leaves_no_obligation_after_a_rollback(
    tmp_path: Path,
) -> None:
    world = DeployWorld(tmp_path, sync="unloaded")
    world.publish("broken", {}, broken=True, ci=GOOD)

    run = world.run(answers="y\ny\n")

    assert run.code == 1
    assert not world.unfinished.exists()
    assert not (world.state / "loaded" / SYNC).exists()
    assert not run.called("started sync")
