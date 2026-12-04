"""A stand-in for Ollama's decision API, `POST /v1/systemone` (ticket GLB-1.46).

It answers each question with the option a test chose, whether or not that option was
listed, in the shape Ollama documents for the `choice` type, and records every request. It
says nothing about a real decision model's quality.
"""

import json
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PATH = "/v1/systemone"


def reply(answers: Mapping[str, object], model: str = "tev1:4b") -> bytes:
    """The documented success body: one `choice` answer per question key."""
    return json.dumps(
        {
            "model": model,
            "answers": {
                key: {
                    "type": "choice",
                    "choice": choice,
                    "probabilities": {str(choice): 0.979},
                    "confidence": 0.892,
                }
                for key, choice in answers.items()
            },
            "usage": {"input_tokens": 168, "output_tokens": len(answers)},
        }
    ).encode()


Answers = Mapping[str, object] | Callable[[str], Mapping[str, object]]


class DecisionStandin(ThreadingHTTPServer):
    """Answers every request with `answers` (or, for a function, with what it returns for the
    request's `state`), and keeps what it was sent in `seen`."""

    def __init__(self, answers: Answers) -> None:
        self.seen: list[dict[str, Any]] = []
        self.headers_seen: list[Mapping[str, str]] = []
        seen, headers_seen = self.seen, self.headers_seen

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                request = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                document = json.loads(request)
                seen.append({"path": self.path, "body": document})
                headers_seen.append(dict(self.headers.items()))
                body = reply(answers(document["state"]) if callable(answers) else answers)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        super().__init__(("127.0.0.1", 0), Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def states(self) -> list[str]:
        """The text of the item each request asked about."""
        return [request["body"]["state"] for request in self.seen]


@contextmanager
def deciding(answers: Answers) -> Iterator[DecisionStandin]:
    server = DecisionStandin(answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
