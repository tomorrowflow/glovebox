"""The Signal bridge tells the gate when `signal-cli` has delivered a message (GLB-5.03).

The real bridge over the `signal-cli` stand-in, asked over HTTP as the gate asks. What the gate
does with the notice is `tests/test_arrival.py` and, end to end, `tests/test_arrival_gate.py`.
"""

import json
import threading
import time
from pathlib import Path

from tests.test_signal import DAVE
from tests.test_signal_bridge import Running, envelope, message, running_bridge, wait_for


def arrivals(bridge: Running, after: int | None = None, wait: float = 0) -> int:
    query = "" if after is None else f"?after={after}&wait={wait}"
    status, body = bridge.get(path=f"/arrivals{query}")
    assert status == 200
    count = json.loads(body)["arrivals"]
    assert isinstance(count, int)
    return count


def test_the_count_moves_with_each_message_and_answers_at_once_without_after(
    tmp_path: Path,
) -> None:
    with running_bridge(tmp_path) as bridge:
        start = arrivals(bridge)
        bridge.receive(message(DAVE, 1, "first"))
        wait_for(lambda: bridge.count() == 1, "a message")
        bridge.receive(message(DAVE, 2, "second"))
        wait_for(lambda: bridge.count() == 2, "a second message")
        assert arrivals(bridge) == start + 2


def test_a_request_with_after_is_held_until_a_message_comes(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        start = arrivals(bridge)
        answers: list[int] = []
        asked = threading.Thread(
            target=lambda: answers.append(arrivals(bridge, after=start, wait=3)), daemon=True
        )
        began = time.monotonic()
        asked.start()
        time.sleep(0.3)
        assert answers == []  # held
        bridge.receive(message(DAVE, 1, "hello"))
        asked.join(timeout=5)

    assert answers == [start + 1]
    assert time.monotonic() - began < 3  # answered by the message, not by the wait running out


def test_a_request_with_after_is_answered_when_the_wait_runs_out(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        start = arrivals(bridge)
        began = time.monotonic()
        count = arrivals(bridge, after=start, wait=0.3)

    assert count == start
    assert 0.25 < time.monotonic() - began < 3


def test_a_count_that_is_not_the_one_asked_after_is_answered_at_once(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        began = time.monotonic()
        # A gate that saw a count of 57 and finds the bridge at 1: it restarted. Said at once.
        assert arrivals(bridge, after=57, wait=3) == arrivals(bridge)

    assert time.monotonic() - began < 1


def test_what_is_not_a_message_is_not_an_arrival(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        start = arrivals(bridge)
        bridge.receive(envelope(receiptMessage={"isRead": True}))
        bridge.receive(envelope(typingMessage={"action": "STARTED"}))
        bridge.receive(envelope(callMessage={"offerMessage": {}}))
        bridge.receive(message(DAVE, 9, "the one that is"))
        wait_for(lambda: bridge.count() == 1, "the message")

        assert arrivals(bridge) == start + 1


def test_a_message_the_history_could_not_keep_is_still_an_arrival(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        start = arrivals(bridge)

        def broken(*_: object) -> None:
            raise RuntimeError("a locked history")

        bridge.history.apply = broken  # type: ignore[assignment]
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: arrivals(bridge) == start + 1, "the arrival")


def test_the_notice_is_for_the_gate_alone_and_changes_nothing(tmp_path: Path) -> None:
    with running_bridge(tmp_path) as bridge:
        bridge.receive(message(DAVE, 1))
        wait_for(lambda: bridge.count() == 1, "a message")
        unauthenticated = [bridge.get(token, path="/arrivals") for token in (None, "wrong")]
        writes = [
            bridge.get(method=method, path="/arrivals") for method in ("POST", "PUT", "DELETE")
        ]
        malformed = [
            bridge.get(path="/arrivals?after=x&wait=1"),
            bridge.get(path="/arrivals?after=1&wait=soon"),
        ]
        before = arrivals(bridge)
        bridge.get(path="/arrivals?after=999&wait=0")
        after = arrivals(bridge)

    assert unauthenticated == [(401, b""), (401, b"")]
    assert writes == [(405, b"")] * 3
    assert malformed == [(400, b"")] * 2
    assert before == after and bridge.count() == 1
