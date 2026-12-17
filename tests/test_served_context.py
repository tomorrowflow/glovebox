"""The context Ollama serves the chat model with (GLB-1.93).

Ollama reserves memory for the whole context a model is loaded with, and a request to its
OpenAI-compatible endpoint cannot carry one, so the operator bounds it on the host (a tag with
`num_ctx`, or `OLLAMA_CONTEXT_LENGTH`). The gate cannot set it and checks it instead: after the
first reply of the local chat model it asks `GET /api/ps` what the loaded model's context is, and
warns when it is more than a chat request needs. The tests run the chat client against a small
Ollama-like server that serves a completion and `/api/ps`, and record what it was sent.
"""

import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest

from glovebox import inference
from glovebox.classification import ClassifierUnavailable
from glovebox.classifier_config import Endpoint
from glovebox.inference import MAX_SERVED_CONTEXT, InferenceClassifier
from tests.hostile import assert_no_corpus
from tests.test_inference import (
    BILLING,
    REFERENCE,
    TOPIC_LIST,
    completion,
    hostile_text,
    serving,
)

MODEL = "inkling-2-mini"
UNBOUNDED = 262_144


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
    ps: object = None,
    ps_status: int = 200,
    ps_body: bytes | None = None,
    chat_status: int = 200,
) -> Iterator[Ollama]:
    """A server with Ollama's two paths: the chat completion (answered with `chat_status`), and
    `/api/ps` with the models `ps` lists (`ps_body` replaces what it says, `ps_status` the status
    it says it with; `ps=None` is a server that has no such path)."""
    requests: list[tuple[str, str, Mapping[str, str]]] = []
    body = json.dumps({"models": ps}).encode() if ps_body is None else ps_body

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, content: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:
            requests.append((self.command, self.path, dict(self.headers.items())))
            if self.path == "/api/ps" and ps is not None:
                self._send(ps_status, body)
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


def chat(url: str, label: str = "local", key_file: Path | None = None) -> InferenceClassifier:
    return InferenceClassifier(Endpoint(url, MODEL, key_file), label)


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


def test_a_context_far_over_what_a_request_needs_is_warned_about_with_the_number_and_the_bound(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        reply = chat(server.url).classify("t", TOPIC_LIST, REFERENCE)

    assert reply == BILLING
    [warning] = warnings_of(caplog)
    assert str(UNBOUNDED) in warning
    assert str(MAX_SERVED_CONTEXT) in warning
    assert "docs/inference.md" in warning


def test_a_context_at_the_bound_is_not_warned_about(caplog: pytest.LogCaptureFixture) -> None:
    with ollama([loaded(MODEL, MAX_SERVED_CONTEXT)]) as server:
        chat(server.url).classify("t", TOPIC_LIST, REFERENCE)

    assert warnings_of(caplog) == []


def test_the_context_is_asked_once_after_the_first_reply_and_not_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        backend = chat(server.url)
        backend.classify("t", TOPIC_LIST, REFERENCE)
        backend.extract("t", ["deadline"], REFERENCE)
        backend.commitment("t", REFERENCE)

    assert server.paths() == [
        "/v1/chat/completions",
        "/api/ps",
        "/v1/chat/completions",
        "/v1/chat/completions",
    ]
    assert len(warnings_of(caplog)) == 1


def test_the_model_is_found_under_its_latest_tag(caplog: pytest.LogCaptureFixture) -> None:
    with ollama([loaded("other:7b", 4096), loaded(f"{MODEL}:latest", UNBOUNDED)]) as server:
        chat(server.url).classify("t", TOPIC_LIST, REFERENCE)

    assert len(warnings_of(caplog)) == 1


@pytest.mark.parametrize(
    "ps",
    [[], [loaded("other:7b", UNBOUNDED)]],
    ids=["nothing loaded", "only another model loaded"],
)
def test_a_model_that_is_not_listed_is_not_warned_about(
    ps: list[dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    with ollama(ps) as server:
        chat(server.url).classify("t", TOPIC_LIST, REFERENCE)

    assert warnings_of(caplog) == []


UNREADABLE: dict[str, dict[str, Any]] = {
    "no such path": {"ps": None},
    "an error status": {"ps": [loaded(MODEL, UNBOUNDED)], "ps_status": 500},
    "not json": {"ps": [], "ps_body": b"not json"},
    "no models": {"ps": [], "ps_body": b"{}"},
    "models not a list": {"ps": [], "ps_body": b'{"models": 7}'},
    "an entry that is not an object": {"ps": [], "ps_body": b'{"models": [7]}'},
    "a context that is not a number": {
        "ps": [],
        "ps_body": json.dumps({"models": [{"name": MODEL, "context_length": "big"}]}).encode(),
    },
}


@pytest.mark.parametrize("answer", UNREADABLE)
def test_a_server_that_cannot_say_leaves_the_classification_alone_and_warns_of_nothing(
    answer: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Any other OpenAI-compatible server has no `/api/ps`; the chat call does not depend on it.
    caplog.set_level(logging.DEBUG)
    with ollama(**UNREADABLE[answer]) as server:
        backend = chat(server.url)
        reply = backend.classify(hostile_text(), TOPIC_LIST, REFERENCE)
        backend.classify("t", TOPIC_LIST, REFERENCE)

    assert reply == BILLING
    assert server.asked_for_context() == 1
    assert warnings_of(caplog) == []


def test_a_context_check_that_times_out_leaves_the_classification_alone(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Hangs(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.connection.recv(1)  # says nothing until the test is over

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            content = completion(BILLING)
            self.send_response(200)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: object) -> None:
            pass

    monkeypatch.setattr(inference, "TIMEOUT_SECONDS", 0.3)
    with serving(Hangs) as url:
        assert chat(url).classify("t", TOPIC_LIST, REFERENCE) == BILLING

    assert warnings_of(caplog) == []


def test_the_external_provider_is_never_asked_for_a_context() -> None:
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        chat(server.url, label="external").classify("t", TOPIC_LIST, REFERENCE)

    assert server.paths() == ["/v1/chat/completions"]


def test_a_chat_call_that_fails_asks_for_no_context() -> None:
    with ollama([loaded(MODEL, UNBOUNDED)], chat_status=500) as server:
        with pytest.raises(ClassifierUnavailable):
            chat(server.url).classify("t", TOPIC_LIST, REFERENCE)

    assert server.asked_for_context() == 0


def test_the_context_check_carries_the_key_of_the_server_and_no_text(tmp_path: Path) -> None:
    key_file = tmp_path / "key"
    key_file.write_text("sk-local-secret\n")
    key_file.chmod(0o600)
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        chat(server.url, key_file=key_file).classify(hostile_text(), TOPIC_LIST, REFERENCE)

    [(method, path, headers)] = [r for r in server.requests if r[1] == "/api/ps"]
    assert (method, path) == ("GET", "/api/ps")
    assert headers["Authorization"] == "Bearer sk-local-secret"


def test_the_warning_quotes_nothing_of_the_request(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    hostile = json.dumps({"models": [{"name": hostile_text(), "context_length": UNBOUNDED}]})
    with ollama([loaded(MODEL, UNBOUNDED)]) as server:
        chat(server.url).classify(hostile_text(), TOPIC_LIST, REFERENCE)
    with ollama([], ps_body=hostile.encode()) as server:
        chat(server.url).classify(hostile_text(), TOPIC_LIST, REFERENCE)

    assert_no_corpus({"log": caplog.text})
