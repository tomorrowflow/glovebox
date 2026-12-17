"""The context Ollama serves the chat model with (GLB-1.93).

Ollama reserves memory for the whole context a model is loaded with, and a request to its
OpenAI-compatible endpoint cannot carry one, so the operator bounds it on the host (a tag with
`num_ctx`, or `OLLAMA_CONTEXT_LENGTH`). The gate cannot set it and checks it instead: it asks
`GET /api/ps` what the loaded chat model's context is, when it starts and, if the model was not
listed then, after a reply of the model, and warns when it is more than a chat request needs.
The tests run the check and the chat client against a small Ollama-like server that serves a
completion and `/api/ps`, and record what it was sent; two start the gate against it.
"""

import json
import logging
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest

from glovebox import inference
from glovebox.classification import ClassifierUnavailable
from glovebox.classifier_config import Endpoint
from glovebox.inference import MAX_SERVED_CONTEXT, ContextCheck, InferenceClassifier
from tests.client import agent_client
from tests.conftest import GateStarter
from tests.hostile import assert_no_corpus
from tests.test_classifier import list_items, list_now, served
from tests.test_inference import (
    BILLING,
    REFERENCE,
    TOPIC_LIST,
    Operator,
    closed_address,
    completion,
    hostile_text,
    serving,
    two_accounts,
)

MODEL = "inkling-2-mini"
UNBOUNDED = 262_144
WARNING = "the chat model is loaded with a context of"


def loaded(model: str, context: int) -> dict[str, Any]:
    """One entry of Ollama's `/api/ps`."""
    return {"name": model, "model": model, "size": 22 * 2**30, "context_length": context}


class Ollama:
    def __init__(self, url: str, requests: list[tuple[str, str, Mapping[str, str]]]) -> None:
        self.url = url
        self.requests = requests

    def paths(self) -> list[str]:
        return [path for _, path, _ in self.requests]

    def asked_for_context(self) -> int:
        return self.paths().count("/api/ps")


@contextmanager
def ollama(
    ps: list[dict[str, Any]] | None = None,
    ps_status: int = 200,
    ps_body: bytes | None = None,
    chat_status: int = 200,
) -> Iterator[Ollama]:
    """A server with Ollama's two paths: the chat completion (answered with `chat_status`), and
    `/api/ps` with the models `ps` lists when it is asked (a test may change the list between
    two questions; `ps_body` replaces what it says, `ps_status` the status it says it with;
    `ps=None` is a server that has no such path)."""
    requests: list[tuple[str, str, Mapping[str, str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, content: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:
            requests.append((self.command, self.path, dict(self.headers.items())))
            if self.path == "/api/ps" and ps is not None:
                content = json.dumps({"models": ps}).encode() if ps_body is None else ps_body
                self._send(ps_status, content)
            else:
                self._send(404, b'{"error": "not found"}')

        def do_POST(self) -> None:
            requests.append((self.command, self.path, dict(self.headers.items())))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self._send(chat_status, completion(BILLING))

        def log_message(self, format: str, *args: object) -> None:
            pass

    with serving(Handler) as url:
        yield Ollama(url, requests)


class Completing(BaseHTTPRequestHandler):
    """A server that answers every chat completion with `BILLING`; a test says what `GET` does."""

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        content = completion(BILLING)
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(autouse=True)
def asked_at_every_chance(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check asks again as soon as it is run, unless a test sets the interval itself."""
    monkeypatch.setattr(inference, "RECHECK_SECONDS", 0)


def endpoint(url: str, key_file: Path | None = None) -> Endpoint:
    return Endpoint(url, MODEL, key_file)


def chat(url: str, key_file: Path | None = None) -> tuple[InferenceClassifier, ContextCheck]:
    """The local chat client and the check it shares with the gate's start."""
    check = ContextCheck(endpoint(url, key_file))
    return InferenceClassifier(endpoint(url, key_file), "local", check), check


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


# --- the check at start ---------------------------------------------------------------------


def test_a_model_loaded_over_the_bound_is_warned_about_with_the_number_and_the_bound(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        ContextCheck(endpoint(server.url)).run()

    [warning] = warnings_of(caplog)
    assert str(UNBOUNDED) in warning
    assert str(MAX_SERVED_CONTEXT) in warning
    assert "docs/inference.md" in warning


def test_the_warning_comes_though_every_chat_call_is_refused_and_is_not_repeated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The memory failure that the warning explains is also the one that fails the chat calls.
    with ollama([loaded(MODEL, UNBOUNDED)], chat_status=500) as server:
        backend, check = chat(server.url)
        check.run()
        for _ in range(2):
            with pytest.raises(ClassifierUnavailable):
                backend.classify("t", TOPIC_LIST, REFERENCE)

    assert sum(WARNING in message for message in warnings_of(caplog)) == 1
    assert server.asked_for_context() == 1


def test_a_context_at_the_bound_is_not_warned_about(caplog: pytest.LogCaptureFixture) -> None:
    with ollama([loaded(MODEL, MAX_SERVED_CONTEXT)]) as server:
        ContextCheck(endpoint(server.url)).run()

    assert warnings_of(caplog) == []


def test_the_model_is_found_under_its_latest_tag(caplog: pytest.LogCaptureFixture) -> None:
    with ollama([loaded("other:7b", 4096), loaded(f"{MODEL}:latest", UNBOUNDED)]) as server:
        ContextCheck(endpoint(server.url)).run()

    assert len(warnings_of(caplog)) == 1


def test_the_check_warns_once_however_often_it_is_run(caplog: pytest.LogCaptureFixture) -> None:
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        check = ContextCheck(endpoint(server.url))
        for _ in range(3):
            check.run()

    assert len(warnings_of(caplog)) == 1
    assert server.asked_for_context() == 1


# --- a model that is not listed yet is asked about again ------------------------------------


@pytest.mark.parametrize(
    "ps",
    [[], [loaded("other:7b", UNBOUNDED)]],
    ids=["nothing loaded", "only another model loaded"],
)
def test_a_model_that_is_not_listed_is_not_taken_for_bounded_and_is_asked_again_after_a_reply(
    ps: list[dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    with ollama(ps) as server:
        backend, check = chat(server.url)
        check.run()
        assert warnings_of(caplog) == []

        ps.append(loaded(MODEL, UNBOUNDED))
        backend.classify("t", TOPIC_LIST, REFERENCE)
        backend.extract("t", ["deadline"], REFERENCE)

    assert len(warnings_of(caplog)) == 1
    assert server.asked_for_context() == 2  # at start, and after the first reply; then settled


def test_a_server_that_was_down_at_start_is_asked_after_its_first_reply(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        ContextCheck(endpoint(closed_address())).run()  # a check that found nobody
        assert warnings_of(caplog) == []
        backend, check = chat(server.url)
        backend.classify("t", TOPIC_LIST, REFERENCE)

    assert len(warnings_of(caplog)) == 1


# --- a server that cannot say is left alone -------------------------------------------------

NOT_OLLAMA: dict[str, dict[str, Any]] = {
    "no such path": {"ps": None},
    "not json": {"ps": [], "ps_body": b"not json"},
    "no models": {"ps": [], "ps_body": b"{}"},
    "models not a list": {"ps": [], "ps_body": b'{"models": 7}'},
}


@pytest.mark.parametrize("answer", NOT_OLLAMA)
def test_a_server_that_is_not_ollama_is_asked_once_and_warned_about_nothing(
    answer: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Any other OpenAI-compatible server has no `/api/ps`; the chat call does not depend on it.
    caplog.set_level(logging.DEBUG)
    with ollama(**NOT_OLLAMA[answer]) as server:
        backend, check = chat(server.url)
        check.run()
        reply = backend.classify(hostile_text(), TOPIC_LIST, REFERENCE)
        backend.classify("t", TOPIC_LIST, REFERENCE)

    assert reply == BILLING
    assert server.asked_for_context() == 1
    assert warnings_of(caplog) == []


UNREADABLE: dict[str, dict[str, Any]] = {
    "an error status": {"ps": [loaded(MODEL, UNBOUNDED)], "ps_status": 500},
    "an entry that is not an object": {"ps": [], "ps_body": b'{"models": [7]}'},
    "a context that is not a number": {
        "ps": [],
        "ps_body": json.dumps({"models": [{"name": MODEL, "context_length": "big"}]}).encode(),
    },
    "nothing loaded, said as null": {"ps": [], "ps_body": b'{"models": null}'},
    "a list over the size the gate reads": {
        "ps": [],
        "ps_body": b'{"models": [], "pad": "' + b"x" * inference.MAX_REPLY_BYTES + b'"}',
    },
}


@pytest.mark.parametrize("answer", UNREADABLE)
def test_an_answer_that_does_not_say_what_the_model_has_leaves_the_classification_alone(
    answer: str, caplog: pytest.LogCaptureFixture
) -> None:
    with ollama(**UNREADABLE[answer]) as server:
        backend, check = chat(server.url)
        check.run()
        reply = backend.classify("t", TOPIC_LIST, REFERENCE)

    assert reply == BILLING
    assert warnings_of(caplog) == []
    assert server.asked_for_context() == 2  # an answer that says nothing of the model settles none


def test_a_check_that_settled_nothing_is_not_asked_again_within_the_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "RECHECK_SECONDS", 3600)
    with ollama([]) as server:
        backend, check = chat(server.url)
        check.run()
        for _ in range(3):
            backend.classify("t", TOPIC_LIST, REFERENCE)

    assert server.asked_for_context() == 1


def test_a_key_file_that_cannot_be_used_is_logged_once_and_settles_the_check(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key_file = tmp_path / "key"
    key_file.write_text("sk-local-secret\n")
    key_file.chmod(0o644)  # open to others: the gate does not use it
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        check = ContextCheck(endpoint(server.url, key_file))
        for _ in range(3):
            check.run()

    assert [m for m in warnings_of(caplog) if "key file" in m] != []
    assert len(warnings_of(caplog)) == 1
    assert server.requests == []


def test_a_context_check_that_times_out_leaves_the_classification_alone(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = threading.Event()

    class Hangs(Completing):
        def do_GET(self) -> None:
            asked.set()
            self.connection.recv(1)  # says nothing until the test is over

    monkeypatch.setattr(inference, "TIMEOUT_SECONDS", 1)
    with serving(Hangs) as url:
        backend, check = chat(url)
        check.run()  # gives up at the deadline, and settles nothing
        assert backend.classify("t", TOPIC_LIST, REFERENCE) == BILLING

    assert asked.is_set()
    assert warnings_of(caplog) == []


def test_a_classification_does_not_wait_for_a_check_that_is_running() -> None:
    release = threading.Event()
    asked = threading.Event()

    class Slow(Completing):
        def do_GET(self) -> None:
            asked.set()
            release.wait(10)
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    with serving(Slow) as url:
        backend, check = chat(url)
        starting = threading.Thread(target=check.run, daemon=True)
        starting.start()
        assert asked.wait(5)
        began = time.monotonic()
        try:
            assert backend.classify("t", TOPIC_LIST, REFERENCE) == BILLING
            assert time.monotonic() - began < 5
        finally:
            release.set()
            starting.join(5)


def test_the_context_check_carries_the_key_of_the_server_and_no_text(tmp_path: Path) -> None:
    key_file = tmp_path / "key"
    key_file.write_text("sk-local-secret\n")
    key_file.chmod(0o600)
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        ContextCheck(endpoint(server.url, key_file)).run()

    [(method, path, headers)] = server.requests
    assert (method, path) == ("GET", "/api/ps")
    assert headers["Authorization"] == "Bearer sk-local-secret"


def test_a_client_without_a_check_never_asks_for_a_context() -> None:
    # The external provider's client is built without one.
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        InferenceClassifier(endpoint(server.url), "external").classify("t", TOPIC_LIST, REFERENCE)

    assert server.paths() == ["/v1/chat/completions"]


def test_the_warning_quotes_nothing_of_the_request(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    hostile = json.dumps({"models": [{"name": hostile_text(), "context_length": UNBOUNDED}]})
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        backend, check = chat(server.url)
        check.run()
        backend.classify(hostile_text(), TOPIC_LIST, REFERENCE)
    with ollama([], ps_body=hostile.encode()) as server:
        backend, check = chat(server.url)
        check.run()
        backend.classify(hostile_text(), TOPIC_LIST, REFERENCE)

    assert_no_corpus({"log": caplog.text})


# --- the gate ---------------------------------------------------------------------------------


def log_has(gate_log: Path, text: str, seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if text in gate_log.read_text():
            return True
        time.sleep(0.1)
    return False


@pytest.mark.anyio
async def test_the_gate_warns_at_start_about_a_model_loaded_over_the_bound_with_every_chat_refused(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    with ollama([loaded(MODEL, UNBOUNDED)], chat_status=500) as server:
        operator = Operator(tmp_path)
        operator.local = server.url
        operator.inference = {"local": {"model": MODEL}}
        accounts = two_accounts(tmp_path)
        with start_gate(
            accounts=accounts, tokens={"home": ["home"]}, extra_env=operator.env()
        ) as gate:
            # A read leaves the item pending, the background classifier asks the model for it
            # and is refused: no reply of the chat model ever comes to run the check.
            async with agent_client(gate, gate.tokens["home"]) as client:
                await list_now(client)
            assert log_has(gate.log, "local inference failed: HTTP 500"), gate.log.read_text()
            assert log_has(gate.log, WARNING), gate.log.read_text()

    assert str(UNBOUNDED) in gate.log.read_text()
    assert "/v1/chat/completions" in server.paths()
    assert server.asked_for_context() == 1


@pytest.mark.anyio
async def test_a_server_that_never_answers_the_context_question_holds_up_neither_start_nor_reads(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    asked = threading.Event()

    class Silent(Completing):
        def do_GET(self) -> None:
            asked.set()
            self.connection.recv(1)

    with serving(Silent) as url:
        operator = Operator(tmp_path)
        operator.local = url
        accounts = two_accounts(tmp_path)
        with start_gate(
            accounts=accounts, tokens={"home": ["home"]}, extra_env=operator.env()
        ) as gate:
            async with agent_client(gate, gate.tokens["home"]) as client:
                [item] = await list_items(client)
            assert asked.wait(10)

    assert served(item)["status"] == "classified"
