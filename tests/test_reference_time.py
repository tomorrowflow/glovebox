"""The reference time of the chat model (ticket GLB-1.66, docs/prd/answered-and-commitments.md).

The chat model's request carries the moment the item was received and the operator's time
zone, so that "tomorrow" and "by Friday" have something to count from. Through MCP tool calls
from a real client, against the recording inference stand-in of `test_inference.py` and a
small server that resolves a relative date from the reference it was sent, the way a model
would. Nothing here says anything about a real model's quality.
"""

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from glovebox.classifier_config import parse_classifier_config
from glovebox.config import ConfigError
from tests.client import agent_client
from tests.conftest import GateStarter
from tests.decision_standin import deciding
from tests.test_classifier import GOOD, list_items, mailbox, served
from tests.test_gate import write_fixture
from tests.test_hybrid import ASKING
from tests.test_inference import Operator, Seen, completion, seed_state, standin

# Received at 23:30 UTC, which is already the next day in Berlin and still the same day in
# New York: "tomorrow" is a different date in each.
WINTER = "2026-01-05T23:30:00Z"
SUMMER = "2026-07-05T22:30:00Z"
ASK = "Please pay by tomorrow at 09:00."


def message_at(received: str, body: str = ASK) -> dict[str, object]:
    return {
        "id": "m1",
        "from": "bob@example.test",
        "received": received,
        "subject": "Subject m1",
        "body": body,
    }


def system_of(request: Seen) -> str:
    return str(request.json["messages"][0]["content"])


async def serve_one(
    start_gate: GateStarter, tmp_path: Path, operator: Operator, received: str, now: str
) -> dict[str, object]:
    fixture = write_fixture(tmp_path / "mail.json", mailbox(message_at(received)))
    with start_gate(mail_fixture=fixture, extra_env=operator.env(), now=now) as gate:
        async with agent_client(gate) as client:
            [item] = await list_items(client)
    return served(item)


# --- what the chat model is sent ------------------------------------------------------------


@pytest.mark.parametrize(
    ("zone", "local_time", "zone_name"),
    [
        (None, "2026-01-06T00:30:00+01:00", "Europe/Berlin"),
        ("America/New_York", "2026-01-05T18:30:00-05:00", "America/New_York"),
    ],
)
@pytest.mark.anyio
async def test_the_chat_request_carries_the_received_time_and_the_operators_zone(
    zone: str | None,
    local_time: str,
    zone_name: str,
    start_gate: GateStarter,
    tmp_path: Path,
) -> None:
    state = seed_state(tmp_path / "state", json.dumps(GOOD), json.dumps(GOOD))
    with standin("inference-local", state) as chat:
        operator = Operator(tmp_path)
        operator.local, operator.timezone = chat.url, zone

        await serve_one(start_gate, tmp_path, operator, WINTER, "2026-01-10T12:00:00Z")

    [request] = chat.seen
    assert f"received at {local_time} in the time zone {zone_name}." in system_of(request)
    # The item's text is still the whole of the user message: nothing is added to it.
    assert chat.texts() == [f"Subject m1\n\n{ASK}"]


@pytest.mark.anyio
async def test_the_zone_is_the_one_of_the_received_date_in_summer(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    state = seed_state(tmp_path / "state", json.dumps(GOOD), json.dumps(GOOD))
    with standin("inference-local", state) as chat:
        operator = Operator(tmp_path)
        operator.local = chat.url

        await serve_one(start_gate, tmp_path, operator, SUMMER, "2026-07-10T12:00:00Z")

    [request] = chat.seen
    assert "received at 2026-07-06T00:30:00+02:00 in the time zone Europe/Berlin." in system_of(
        request
    )


@pytest.mark.anyio
async def test_the_chat_model_after_the_decision_model_is_sent_it_too(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    state = seed_state(tmp_path / "state", json.dumps(GOOD), json.dumps(GOOD))
    with deciding(ASKING) as decision, standin("inference-local", state) as chat:
        operator = Operator(tmp_path)
        operator.inference = {"decision": {"url": decision.url, "model": "tev1:4b"}, "local": {}}
        operator.local = chat.url

        await serve_one(start_gate, tmp_path, operator, WINTER, "2026-01-10T12:00:00Z")

    [request] = chat.seen
    assert "received at 2026-01-06T00:30:00+01:00 in the time zone Europe/Berlin." in system_of(
        request
    )
    assert decision.states() == [f"Subject m1\n\n{ASK}"]  # the decision request has no reference


# --- a relative date resolves to the expected minute -----------------------------------------

REFERENCE = re.compile(r"received at (\S+) in the time zone ([A-Za-z0-9_/+-]+)\.")


class Resolving(ThreadingHTTPServer):
    """A chat server that answers "tomorrow at 09:00" the way a careful model would: the day
    after the received date in the zone it was told, at nine o'clock there, as the deadline and
    as the one time proposed."""

    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                found = REFERENCE.search(body["messages"][0]["content"])
                deadline = "unknown"
                if found is not None:
                    zone = ZoneInfo(found[2])
                    received = datetime.fromisoformat(found[1])
                    day = received.astimezone(zone).date() + timedelta(days=1)
                    deadline = datetime(day.year, day.month, day.day, 9, tzinfo=zone).isoformat()
                answer = {
                    **GOOD,
                    "deadline": deadline,
                    "item_kind": "appointment_request",
                    "proposed_times": [deadline],
                }
                reply = completion(json.dumps(answer))
                self.send_response(200)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, format: str, *args: object) -> None:
                pass

        super().__init__(("127.0.0.1", 0), Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


@contextmanager
def resolving() -> Iterator[Resolving]:
    server = Resolving()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("zone", "received", "now", "deadline"),
    [
        # 00:30 on the 6th in Berlin: tomorrow is the 7th, 09:00 CET.
        (None, WINTER, "2026-01-06T12:00:00Z", "2026-01-07T08:00Z"),
        # 18:30 on the 5th in New York: tomorrow is the 6th, 09:00 EST.
        ("America/New_York", WINTER, "2026-01-06T12:00:00Z", "2026-01-06T14:00Z"),
        # The same in summer, when Berlin is two hours ahead of UTC: 09:00 CEST on the 7th.
        (None, SUMMER, "2026-07-06T12:00:00Z", "2026-07-07T07:00Z"),
    ],
)
@pytest.mark.anyio
async def test_a_relative_date_resolves_to_the_expected_utc_minute(
    zone: str | None,
    received: str,
    now: str,
    deadline: str,
    start_gate: GateStarter,
    tmp_path: Path,
) -> None:
    with resolving() as chat:
        operator = Operator(tmp_path)
        operator.local, operator.timezone = chat.url, zone

        fields = await serve_one(start_gate, tmp_path, operator, received, now)

    assert fields["deadline"] == deadline
    assert fields["proposed_times"] == [deadline]
    assert fields["status"] == "classified"


@pytest.mark.anyio
async def test_an_unknown_deadline_and_unknown_proposed_times_stay_valid_with_a_reference_time(
    start_gate: GateStarter, tmp_path: Path
) -> None:
    unknown = json.dumps(
        {
            **GOOD,
            "deadline": "unknown",
            "item_kind": "appointment_request",
            "proposed_times": "unknown",
        }
    )
    state = seed_state(tmp_path / "state", unknown, unknown)
    with standin("inference-local", state) as chat:
        operator = Operator(tmp_path)
        operator.local = chat.url

        fields = await serve_one(start_gate, tmp_path, operator, WINTER, "2026-01-10T12:00:00Z")

    assert fields["deadline"] == "unknown"
    assert fields["proposed_times"] == "unknown"
    assert fields["status"] == "classified"


# --- the setting ------------------------------------------------------------------------------


def test_the_zone_defaults_to_europe_berlin() -> None:
    assert parse_classifier_config({}).timezone == ZoneInfo("Europe/Berlin")


def test_the_zone_is_read_from_the_configuration() -> None:
    assert parse_classifier_config({"timezone": "America/New_York"}).timezone == ZoneInfo(
        "America/New_York"
    )


@pytest.mark.parametrize("value", ["Mars/Olympus", "", 3, None, "../Europe/Berlin", "UTC+1"])
def test_a_zone_that_is_not_an_iana_name_stops_the_start(value: object) -> None:
    with pytest.raises(ConfigError):
        parse_classifier_config({"timezone": value})


def test_changing_the_zone_makes_stored_classifications_stale() -> None:
    berlin = parse_classifier_config({})
    new_york = parse_classifier_config({"timezone": "America/New_York"})

    assert berlin.digest("home") != new_york.digest("home")


def test_the_zone_does_not_touch_the_digest_of_a_decision_model_alone() -> None:
    """The decision model is never sent a reference time, so a new zone changes nothing for it."""
    decision = {"inference": {"decision": {"url": "http://127.0.0.1:11434"}, "local": None}}
    berlin = parse_classifier_config(decision)
    new_york = parse_classifier_config({**decision, "timezone": "America/New_York"})

    assert berlin.local is None
    assert berlin.digest("home") == new_york.digest("home")
