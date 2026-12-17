"""A stand-in for Ollama's decision API, `POST /v1/systemone` (ticket GLB-1.46).

It answers each question with the option a test chose, whether or not that option was
listed, in the shape Ollama documents for the `choice` type, and records every request. It
says nothing about a real decision model's quality.
"""

import json
import math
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
# What to refuse a request with, as its status and body, for the `state` it carries; None answers it.
Refusal = Callable[[str], tuple[int, bytes] | None]


SHOW_PATH = "/api/show"
# How many ASCII characters the stand-in counts as one token by default. English text is about
# four; this is stricter, but not as strict as the gate's own estimate (`decision.py`), so a
# prompt the gate cut to fit is never refused on rounding. A test passes 2 to make it as strict.
CHARS_PER_TOKEN = 3


def prompt_tokens(state: str, questions: object, chars_per_token: float) -> int:
    """The tokens of a prompt as the stand-in counts them: an ASCII character is a fraction of
    one, any other character (a CJK ideograph, an emoji) a whole one, the way a tokenizer takes
    text that is not in its common vocabulary."""
    # Its own rule for what is ASCII, not the gate's, so that the two cannot drift together.
    text = state + json.dumps(questions, ensure_ascii=False)
    return math.ceil(sum(1 if ord(char) > 127 else 1 / chars_per_token for char in text))


class DecisionStandin(ThreadingHTTPServer):
    """Answers every request with `answers` (or, for a function, with what it returns for the
    request's `state`), and keeps what it was sent in `seen`.

    It has a context of `context` tokens, which `POST /api/show` reports as the tag's `num_ctx`
    (what a call to it is recorded in `shown`) and which a prompt may not exceed: a longer one is
    refused with `400` and Ollama's message, and is not truncated. `context=None` is a tag with
    no `num_ctx` parameter, and no prompt is refused then. `refuse` makes it answer a request with
    an error of a test's choosing instead (it is still recorded).
    """

    def __init__(
        self,
        answers: Answers,
        context: int | None = 8192,
        chars_per_token: float = CHARS_PER_TOKEN,
        refuse: Refusal | None = None,
    ) -> None:
        self.seen: list[dict[str, Any]] = []
        self.shown: list[dict[str, Any]] = []
        self.headers_seen: list[Mapping[str, str]] = []
        self.raw_bodies: list[bytes] = []  # each decision request's body, byte for byte
        seen, shown, headers_seen = self.seen, self.shown, self.headers_seen
        raw_bodies = self.raw_bodies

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
                raw_bodies.append(request)
                headers_seen.append(dict(self.headers.items()))
                if refuse is not None and (refusal := refuse(document["state"])) is not None:
                    self._send(*refusal)
                    return
                tokens = prompt_tokens(document["state"], document["questions"], chars_per_token)
                if context is not None and tokens > context:
                    message = (
                        f"prompt 0 has {tokens} tokens; expected 1–{context} "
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
def deciding(
    answers: Answers,
    context: int | None = 8192,
    chars_per_token: float = CHARS_PER_TOKEN,
    refuse: Refusal | None = None,
) -> Iterator[DecisionStandin]:
    server = DecisionStandin(answers, context, chars_per_token, refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
