"""An arrival is not lost to a notice that was down at the start, and an unrelated read does not
wait for a slow source (GLB-5.03).

Through a real gate, with no MCP call until the end where a test says so:

- The Signal bridge's notice, and an IMAP server's `IDLE`, fail once while the watch takes the
  point it compares with. A message then arrives after the refresh that catches up has read the
  source and before the watch is back: the watch must say so, and the message is classified.
- A source that answers slowly is being read, for an arrival's refresh and then by the worker
  that refresh wakes; a read of another account is answered at once.
"""

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anyio
import pytest

from tests.client import ACCOUNTS_TOOL, COUNT_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate
from tests.hostile import assert_no_corpus
from tests.imap_standin import ImapStandIn, imap_serving
from tests.test_arrival_gate import (
    PATIENCE,
    a_mail,
    assert_only_reads,
    classified,
    no_read_was_made,
    stored,
    until,
)
from tests.test_classifier import GOOD, Setup, call
from tests.test_gate import write_fixture
from tests.test_imap import ACCOUNT, add_account
from tests.test_signal import DAVE, SIGNAL
from tests.test_signal_bridge import TOKEN, running_bridge
from tests.test_signal_bridge import add_account as add_bridge_account
from tests.test_signal_bridge import message as signal_message

QUIET = {"GLOVEBOX_ARRIVAL_POLL_SECONDS": "3600"}  # only a watch can tell the gate


class FlakyFront:
    """A server in front of the real bridge that forwards everything but answers the first
    request for its notice with a failure and holds the second until the test lets it go: a
    notice that was down when the watch began, and that is back only after the gate has
    caught up."""

    def __init__(self, bridge_url: str) -> None:
        self.notices = 0
        self.held = threading.Event()
        self.release = threading.Event()
        front = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.startswith("/arrivals"):
                    front.notices += 1
                    if front.notices == 1:
                        self.send_response(503)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if front.notices == 2:
                        front.held.set()
                        front.release.wait(PATIENCE)
                request = urllib.request.Request(
                    bridge_url + self.path, headers={"Authorization": f"Bearer {TOKEN}"}
                )
                try:
                    with urllib.request.urlopen(request, timeout=PATIENCE) as response:
                        status, body = response.status, response.read()
                except urllib.error.HTTPError as error:
                    status, body = error.code, error.read()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass  # the gate stopped waiting for a held answer

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@contextmanager
def flaky_front(bridge_url: str) -> Iterator[FlakyFront]:
    front = FlakyFront(bridge_url)
    try:
        yield front
    finally:
        front.close()


@pytest.mark.anyio
async def test_a_signal_arrival_after_the_catch_up_is_classified_if_the_notice_was_down_at_first(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("message", GOOD)
    with running_bridge(tmp_path) as bridge, flaky_front(bridge.url) as front:
        add_bridge_account(tmp_path, front.url)
        bridge.receive(signal_message(DAVE, 1, "a message from before the start"))
        until(lambda: bridge.count() == 1, "the first message")
        with start_gate(
            accounts={"chat": front.url},
            kinds={"chat": SIGNAL},
            extra_env={**setup.env(), **QUIET},
        ) as gate:
            # The notice failed when the watch began; the catch-up reads the one message; the
            # watch then asks again for where to start, and the front holds that answer.
            until(lambda: classified(gate.db) == 1, "the catch-up to classify the first message")
            assert front.held.wait(PATIENCE), "the watch never asked again"
            bridge.receive(signal_message(DAVE, 2, "a message after the catch-up"))
            until(lambda: bridge.count() == 2, "the second message")
            front.release.set()  # the notice is back, and its count already holds the message
            until(lambda: classified(gate.db) == 2, "the message after the catch-up")
            no_read_was_made(gate)


@pytest.mark.anyio
async def test_a_mail_arrival_after_the_catch_up_is_classified_if_idle_was_refused_at_first(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD)
    with imap_serving([a_mail(1, "the first body")]) as standin:
        standin.idle = True
        standin.idle_refusals = 1  # the session that takes the baseline is refused
        standin.fetch_delay = 1.5  # the catch-up takes long enough to arrive in the middle of
        added = add_account(tmp_path, "imap", standin.url)
        assert added.returncode == 0, added.stderr
        with start_gate(
            accounts={ACCOUNT: standin.url},
            kinds={ACCOUNT: "imap"},
            extra_env={**setup.env(), **QUIET},
        ) as gate:
            # The catch-up has listed the inbox (its first fetch has begun): the next message is
            # not in what it reads, and the watch has no baseline to find it from.
            until(lambda: bool(standin.requests), "the catch-up to begin reading")
            standin.deliver(a_mail(2, "the second body"))
            until(lambda: classified(gate.db) == 2, "the message after the catch-up")
            no_read_was_made(gate)
            # The server's refusal carries attacker-writable text: none of it reaches the log.
            assert_no_corpus({"log": gate.log.read_text(errors="replace")})
        standin.released.set()
    assert_only_reads(standin)


# --- an unrelated read does not wait for a slow arrival -------------------------------------------


def no_classifier(tmp_path: Path) -> dict[str, str]:
    """A gate that classifies nothing, so that the only thing slow is the source."""
    config = tmp_path / "classifier.json"
    config.write_text(json.dumps({"topics": [], "inference": {"backend": None}}))
    return {"GLOVEBOX_CLASSIFIER_CONFIG": str(config)}


async def read_of_the_quick_account_while_the_other_is_slow(
    start_gate: GateStarter,
    tmp_path: Path,
    env: dict[str, str],
    slow_part_is_under_way: Callable[[ImapStandIn, RunningGate], bool],
) -> tuple[dict[str, object], float]:
    """A gate with a slow IMAP account (every fetch takes six seconds) and a quick one, started
    with no read. Once `slow_part_is_under_way` says the gate is in the slow source's fetch, the
    quick account is read: what it answered, and how many seconds that took."""
    quick = write_fixture(
        tmp_path / "quick.json",
        {
            "account": "alice@example.test",
            "messages": [
                {
                    "id": "q1",
                    "from": "bob@example.test",
                    "received": "2026-01-05T09:00:00Z",
                    "subject": "Quick",
                    "body": "text",
                }
            ],
        },
    )
    with imap_serving([a_mail(1, "the slow body")]) as standin:
        standin.fetch_delay = 6.0  # every fetch of the slow account takes this long
        added = add_account(tmp_path, "imap", standin.url)
        assert added.returncode == 0, added.stderr
        with start_gate(
            accounts={ACCOUNT: standin.url, "quick": quick},
            kinds={ACCOUNT: "imap"},
            extra_env={**env, "GLOVEBOX_ARRIVAL_POLL_SECONDS": "1"},
        ) as gate:
            async with agent_client(gate) as client:
                accounts = (await call(client, ACCOUNTS_TOOL))["accounts"]
                handle = next(a["account_handle"] for a in accounts if a["source_kind"] != "imap")
                until(lambda: slow_part_is_under_way(standin, gate), "the slow fetch to begin")
                began = anyio.current_time()
                counted = await call(client, COUNT_TOOL, account_handle=handle)
                elapsed = anyio.current_time() - began
            standin.released.set()
    return counted, elapsed


@pytest.mark.anyio
async def test_a_read_of_another_account_does_not_wait_for_a_slow_source_an_arrival_refreshes(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    counted, elapsed = await read_of_the_quick_account_while_the_other_is_slow(
        start_gate,
        tmp_path,
        no_classifier(tmp_path),
        # The arrival's refresh of the slow account is under way: it is in its first fetch.
        lambda standin, gate: bool(standin.requests),
    )

    assert counted["error"] == "none" and counted["count"] == "1"
    assert elapsed < 3.0, f"the read waited {elapsed:.1f} s for another account's source"


@pytest.mark.anyio
async def test_a_read_of_another_account_does_not_wait_for_the_worker_an_arrival_woke(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    setup = Setup(tmp_path)
    setup.rule("body", GOOD)

    def worker_is_fetching_the_text(standin: ImapStandIn, gate: RunningGate) -> bool:
        # The refresh stored the slow account's item beside the quick account's (it made two
        # fetches); the worker, woken by it, makes more.
        return stored(gate.db) == 2 and len(standin.requests) > 2

    counted, elapsed = await read_of_the_quick_account_while_the_other_is_slow(
        start_gate, tmp_path, setup.env(), worker_is_fetching_the_text
    )

    assert counted["error"] == "none" and counted["count"] == "1"
    assert elapsed < 3.0, f"the read waited {elapsed:.1f} s for the worker's read of a source"
