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


SHOW_PATH = "/api/show"
# How many characters the stand-in counts as one token. English text is about four; the
# stand-in is stricter than that, but not as strict as the gate's own estimate (`decision.py`),
# so a prompt the gate cut to fit is never refused on rounding.
CHARS_PER_TOKEN = 3


class DecisionStandin(ThreadingHTTPServer):
    """Answers every request with `answers` (or, for a function, with what it returns for the
    request's `state`), and keeps what it was sent in `seen`.

    It has a context of `context` tokens, which `POST /api/show` reports as the tag's `num_ctx`
    (what a call to it is recorded in `shown`) and which a prompt may not exceed: a longer one is
    refused with `400` and Ollama's message, and is not truncated. `context=None` is a tag with
    no `num_ctx` parameter, and no prompt is refused then.
    """

    def __init__(self, answers: Answers, context: int | None = 8192) -> None:
        self.seen: list[dict[str, Any]] = []
        self.shown: list[dict[str, Any]] = []
        self.headers_seen: list[Mapping[str, str]] = []
        seen, shown, headers_seen = self.seen, self.shown, self.headers_seen

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                request = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                document = json.loads(request)
                if self.path == SHOW_PATH:
                    shown.append(document)
                    parameters = "stop <|im_end|>" + (
                        "" if context is None else f"\nnum_ctx {context}"
                    )
                    self._send(200, json.dumps({"parameters": parameters}).encode())
                    return
                seen.append({"path": self.path, "body": document})
                headers_seen.append(dict(self.headers.items()))
                tokens = (len(document["state"]) + len(json.dumps(document["questions"]))) // (
                    CHARS_PER_TOKEN
                )
                if context is not None and tokens > context:
                    message = (
                        f"prompt has {tokens} tokens; expected 1–{context} "
                        "(input is never truncated)"
                    )
                    self._send(400, json.dumps({"error": message}).encode())
                    return
                body = reply(answers(document["state"]) if callable(answers) else answers)
                self._send(200, body)

            def _send(self, status: int, body: bytes) -> None:
                self.send_response(status)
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
def deciding(answers: Answers, context: int | None = 8192) -> Iterator[DecisionStandin]:
    server = DecisionStandin(answers, context)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
