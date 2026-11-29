"""`scripts/env.py check` against a gate URL (ADR 0007)."""

import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests.client import LIST_TOOL, agent_client
from tests.conftest import GateStarter, RunningGate
from tests.hostile import CORPUS, hostile_mail_fixture
from tests.test_env_file import ROOT, load_env_module

ENV_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "env.py"
UNHEALTHY = "gate: unhealthy\ncheck: unhealthy\n"


def run_env(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ENV_SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def assert_status(result: subprocess.CompletedProcess[str], code: int, stdout: str) -> None:
    """Exit code and fixed status text only; nothing on stderr."""
    assert (result.returncode, result.stdout, result.stderr) == (code, stdout, "")


@contextmanager
def answering_with(body: bytes) -> Iterator[str]:
    """A local HTTP server whose every POST gets status 200 and this body."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/mcp"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def speaks_garbage() -> Iterator[str]:
    """A listener that answers every connection with bytes that are not HTTP."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def answer() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                connection.recv(65536)
                connection.sendall(b"this is not http\r\n\r\n")

    threading.Thread(target=answer, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
    finally:
        listener.close()


def test_check_passes_against_a_running_gate(gate: RunningGate) -> None:
    env = {**os.environ, "GLOVEBOX_TEST_TOKEN": gate.token}

    assert_status(run_env("check", "--url", gate.url, env=env), 0, "gate: ok\ncheck: healthy\n")


@pytest.mark.parametrize("path", ["", "/"])
def test_check_adds_the_mcp_path_to_an_origin_only_url(gate: RunningGate, path: str) -> None:
    env = {**os.environ, "GLOVEBOX_TEST_TOKEN": gate.token}
    origin = gate.url.removesuffix("/mcp")

    assert_status(
        run_env("check", "--url", origin + path, env=env), 0, "gate: ok\ncheck: healthy\n"
    )


def test_check_keeps_an_explicit_path_and_does_not_fall_back_to_mcp(gate: RunningGate) -> None:
    env = {**os.environ, "GLOVEBOX_TEST_TOKEN": gate.token}
    origin = gate.url.removesuffix("/mcp")

    # The token is valid, so /elsewhere is unhealthy only because the gate has no MCP
    # endpoint there: the path was probed as given, not replaced by /mcp.
    assert_status(run_env("check", "--url", f"{origin}/elsewhere", env=env), 1, UNHEALTHY)
    assert_status(run_env("check", "--url", gate.url, env=env), 0, "gate: ok\ncheck: healthy\n")


@pytest.mark.parametrize(
    ("given", "probed"),
    [
        ("https://h.ts.net:8765", "https://h.ts.net:8765/mcp"),
        ("https://h.ts.net:8765/", "https://h.ts.net:8765/mcp"),
        ("https://h.ts.net", "https://h.ts.net/mcp"),
        ("http://[::1]:8765", "http://[::1]:8765/mcp"),
        ("https://h.ts.net:8765/mcp", "https://h.ts.net:8765/mcp"),
        ("https://h.ts.net:8765/mcp/", "https://h.ts.net:8765/mcp/"),
        ("https://h.ts.net:8765/v1/mcp", "https://h.ts.net:8765/v1/mcp"),
        ("https://h.ts.net:8765/other", "https://h.ts.net:8765/other"),
        ("https://h.ts.net:8765?x=1", "https://h.ts.net:8765/mcp?x=1"),
        ("https://h.ts.net:8765/mcp?x=1", "https://h.ts.net:8765/mcp?x=1"),
        ("not a url", "not a url"),
        ("ftp://h.ts.net", "ftp://h.ts.net"),
    ],
)
def test_the_url_check_probes_is_the_given_one_plus_mcp_only_for_an_origin(
    given: str, probed: str
) -> None:
    assert load_env_module().gate_url(given) == probed


def test_check_is_unhealthy_against_a_gate_that_refuses_its_token(gate: RunningGate) -> None:
    env = {**os.environ, "GLOVEBOX_TEST_TOKEN": "not-the-gates-token-0123456789"}

    assert_status(run_env("check", "--url", gate.url, env=env), 1, UNHEALTHY)


def cast_mail(tmp_path: Path) -> Path:
    """The mail stand-in's document, as the fixture stacks serve it."""
    cast = json.loads((ROOT / "fixtures" / "cast.json").read_text())
    path = tmp_path / "mail.json"
    path.write_text(json.dumps(cast["services"]["mailbox-mail"]))
    return path


def test_the_fixture_account_serves_the_cast_on_the_pinned_clock(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    env = load_env_module()
    with start_gate(mail_fixture=cast_mail(tmp_path), now=env.FIXTURE_NOW) as gate:
        assert env.probe_fixture_items(gate.url, gate.token) == "ok"


@pytest.mark.anyio
async def test_corpus_bodies_on_the_pinned_clock_still_give_items_with_their_fields(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """The text of a body is never served, but the item it belongs to is, with its fields."""
    env = load_env_module()
    mail = hostile_mail_fixture()
    # The messages with a corpus string for a date are skipped and make the account
    # `incomplete`; keep the others, dated inside the pinned clock's window.
    dated = [m for m in mail["messages"] if m["received"].startswith("2026-01-08")]  # type: ignore[attr-defined]
    for message in dated:
        message["received"] = "2026-01-06T10:00:00Z"
    mail["messages"] = dated
    path = tmp_path / "hostile.json"
    path.write_text(json.dumps(mail))

    with start_gate(mail_fixture=path, now=env.FIXTURE_NOW) as gate:
        assert env.probe_fixture_items(gate.url, gate.token) == "ok"
        async with agent_client(gate) as client:
            result = await client.call_tool(LIST_TOOL)

    structured = result.structured_content
    assert structured is not None
    assert structured["accounts"][0]["status"] == "current"
    assert len(structured["items"]) == len(CORPUS)
    for item in structured["items"]:
        assert item["received"] == "2026-01-06T10:00Z"
        assert item["item_handle"] and item["sender_handle"] and item["thread_handle"]


def test_the_fixture_account_serves_nothing_on_a_real_clock(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    """The cast is dated January 2026, so a gate that runs on today's clock has no items."""
    env = load_env_module()
    with start_gate(mail_fixture=cast_mail(tmp_path), now="2026-11-28T08:29:00Z") as gate:
        assert env.probe_fixture_items(gate.url, gate.token) == "empty"


def chat_with_message_sent(path: Path, sent: str) -> Path:
    """A messenger document with one message: a second account that may serve items."""
    conversation = {
        "id": "c1",
        "participants": ["+15550100", "+15550102"],
        "messages": [{"from": "+15550102", "sent": sent, "text": "Fixture message."}],
    }
    path.write_text(json.dumps({"account": "+15550100", "conversations": [conversation]}))
    return path


@pytest.mark.parametrize(
    ("now", "chat_sent", "expected"),
    [
        # Another account's item must not stand for the fixture account's.
        ("2026-11-28T08:29:00Z", "2026-11-27T10:00:00Z", "empty"),
        # The fixture account serves items; the other account's emptiness is not its fault.
        ("FIXTURE_NOW", "2025-01-01T10:00:00Z", "ok"),
        ("FIXTURE_NOW", "2026-01-06T10:00:00Z", "ok"),
    ],
)
def test_the_probe_asks_for_the_fixture_mail_account_and_no_other(
    start_gate: GateStarter, tmp_path: Path, now: str, chat_sent: str, expected: str
) -> None:
    env = load_env_module()
    accounts = {
        "fixture": cast_mail(tmp_path),
        "chat": chat_with_message_sent(tmp_path / "chat.json", chat_sent),
    }
    with start_gate(
        accounts=accounts,
        kinds={"chat": "fixture_messenger"},
        now=env.FIXTURE_NOW if now == "FIXTURE_NOW" else now,
    ) as gate:
        assert env.probe_fixture_items(gate.url, gate.token) == expected


def test_the_probe_is_unhealthy_when_the_token_covers_no_fixture_mail_account(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    env = load_env_module()
    chat = chat_with_message_sent(tmp_path / "chat.json", "2026-01-06T10:00:00Z")
    with start_gate(
        accounts={"chat": chat}, kinds={"chat": "fixture_messenger"}, now=env.FIXTURE_NOW
    ) as gate:
        assert env.probe_fixture_items(gate.url, gate.token) == "unhealthy"


def test_the_fixture_items_probe_is_unhealthy_when_it_cannot_ask(
    gate: RunningGate, speaks_garbage: str
) -> None:
    env = load_env_module()

    assert env.probe_fixture_items(gate.url, "not-the-gates-token-0123456789") == "unhealthy"
    assert env.probe_fixture_items(speaks_garbage, gate.token) == "unhealthy"
    with answering_with(b"{}") as url:
        assert env.probe_fixture_items(url, gate.token) == "unhealthy"


def test_check_fails_when_the_gate_is_unreachable() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]

    result = run_env("check", "--url", f"http://127.0.0.1:{closed_port}/mcp")

    assert_status(result, 1, "gate: unreachable\ncheck: unhealthy\n")


def with_changes(
    base: dict[str, object], drop: tuple[str, ...], changes: dict[str, object]
) -> dict[str, object]:
    """A copy of `base` with `changes` applied, then the keys in `drop` removed."""
    changed = {**base, **changes}
    for key in drop:
        del changed[key]
    return changed


def server_info(*, drop: tuple[str, ...] = (), **changes: object) -> dict[str, object]:
    """A valid `serverInfo` (an MCP Implementation: name and version), with changes applied."""
    return with_changes({"name": "glovebox", "version": "0"}, drop, changes)


def initialize_result(*, drop: tuple[str, ...] = (), **changes: object) -> dict[str, object]:
    """A valid MCP InitializeResult, with changes applied."""
    valid: dict[str, object] = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "serverInfo": server_info(),
    }
    return with_changes(valid, drop, changes)


def initialize_reply(**changes: object) -> bytes:
    """A well-formed reply to the initialize request `check` sends, with changes applied."""
    reply: dict[str, object] = {"jsonrpc": "2.0", "id": 1, "result": initialize_result()}
    reply.update(changes)
    return json.dumps(reply).encode()


@pytest.mark.parametrize(
    "body",
    [
        initialize_reply(),
        initialize_reply() + b"\n",
        json.dumps(json.loads(initialize_reply()), indent=2).encode(),
        b"event: message\ndata: " + initialize_reply() + b"\n\n",
        b": comment\n\nevent: message\r\ndata: " + initialize_reply() + b"\r\n\r\n",
        b"id: 7\nevent: message\ndata: " + initialize_reply() + b"\n\n",
        b'event: message\ndata: {"jsonrpc": "2.0", "method": "notifications/message"}\n\n'
        b"event: message\ndata: " + initialize_reply() + b"\n\n",
    ],
    ids=[
        "json",
        "json-newline",
        "json-indented",
        "sse",
        "sse-comment-crlf",
        "sse-id",
        "sse-notification-first",
    ],
)
def test_check_accepts_a_well_formed_initialize_reply(body: bytes) -> None:
    with answering_with(body) as url:
        result = run_env("check", "--url", url)

    assert_status(result, 0, "gate: ok\ncheck: healthy\n")


@pytest.mark.parametrize(
    "body",
    [
        b"a web page that is not an MCP server",
        b'{"result": {"serverInfo": {"name": "something-else"}}}',
        b'{"result": {"serverInfo": 5}}',
        b"[" * 60000,  # nested deeply enough to exhaust the JSON parser's recursion limit
        b"\xff\xfe not text",
        # Names glovebox but is not a reply to our initialize request:
        b'{"result": {"serverInfo": {"name": "glovebox"}}}',
        initialize_reply(jsonrpc="1.0"),
        initialize_reply(id=2),
        initialize_reply(id="1"),
        initialize_reply(id=True),
        initialize_reply(result=initialize_result(drop=("protocolVersion",))),
        initialize_reply(result=initialize_result(protocolVersion=1)),
        initialize_reply(result=initialize_result(drop=("capabilities",))),
        initialize_reply(result=initialize_result(capabilities=[])),
        initialize_reply(result=initialize_result(drop=("serverInfo",))),
        initialize_reply(result=initialize_result(serverInfo="glovebox")),
        initialize_reply(result=initialize_result(serverInfo=server_info(drop=("name",)))),
        initialize_reply(result=initialize_result(serverInfo=server_info(name="other"))),
        initialize_reply(result=initialize_result(serverInfo=server_info(drop=("version",)))),
        initialize_reply(result=initialize_result(serverInfo=server_info(version=1))),
        initialize_reply(error={"code": -32600, "message": "glovebox says no"}),
        b'{"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "glovebox"}}',
        b"[" + initialize_reply() + b"]",  # a batch is not a reply to a single request
        b'{"method": "notifications/message", "params": {"serverInfo": {"name": "glovebox"}}}',
    ],
    ids=[
        "web-page",
        "other-server",
        "wrong-shape",
        "deeply-nested",
        "not-utf8",
        "name-only",
        "wrong-jsonrpc-version",
        "wrong-id",
        "string-id",
        "bool-id",
        "no-protocol-version",
        "non-string-protocol-version",
        "no-capabilities",
        "non-dict-capabilities",
        "no-server-info",
        "non-dict-server-info",
        "no-server-name",
        "other-server-name",
        "no-server-version",
        "non-string-server-version",
        "result-and-error",
        "error-only",
        "batch",
        "notification",
    ],
)
def test_check_fails_when_the_endpoint_is_not_the_gate(body: bytes) -> None:
    with answering_with(body) as url:
        result = run_env("check", "--url", url)

    assert_status(result, 1, UNHEALTHY)


def test_check_reports_unhealthy_when_the_reply_is_not_http(speaks_garbage: str) -> None:
    assert_status(run_env("check", "--url", speaks_garbage), 1, UNHEALTHY)


@pytest.mark.parametrize("url", ["not a url", "ftp://127.0.0.1/mcp", "http://[::1"])
def test_check_reports_unhealthy_for_a_malformed_url(url: str) -> None:
    assert_status(run_env("check", "--url", url), 1, UNHEALTHY)


def test_check_prints_only_fixed_text_when_docker_is_missing(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(ENV_SCRIPT), "check", "--tier", "throwaway"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PATH": str(tmp_path)},
    )

    assert_status(result, 1, "standins: missing\ngate: missing\ncheck: unhealthy\n")
