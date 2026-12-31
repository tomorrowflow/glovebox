"""Service configuration, read once from the environment at startup."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from glovebox.imapmail import DEFAULT_READ_DEADLINE

DEFAULT_DB = "glovebox.db"
MAX_SILENCE_VAR = "GLOVEBOX_IMESSAGE_MAX_SILENCE_HOURS"
WHATSAPP_MAX_SILENCE_VAR = "GLOVEBOX_WHATSAPP_MAX_SILENCE_HOURS"
MAX_SILENCE_DIGITS = 6  # up to 999999 hours, far beyond any window
DEFAULT_MAX_SILENCE = timedelta(hours=72)
READ_DEADLINE_VAR = "GLOVEBOX_MAILBOX_READ_DEADLINE_SECONDS"
MAX_READ_DEADLINE_SECONDS = 3600
ARRIVAL_POLL_VAR = "GLOVEBOX_ARRIVAL_POLL_SECONDS"
MAX_ARRIVAL_POLL_SECONDS = 3600
DEFAULT_ARRIVAL_POLL = timedelta(seconds=120)
# One Host header value, spelled out: a DNS name or an IPv4 address, or a bracketed IPv6
# address, then optionally a port. No wildcard is expressible.
HOST_PATTERN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:]+\])(?::(?P<port>[0-9]{1,5}))?"
)


class ConfigError(Exception):
    """A setting is missing or unusable. The message never contains a setting's value."""


@dataclass(frozen=True)
class Settings:
    db_path: Path
    # The operator's topic list, deadline range and inference settings; read by the service
    # at startup. Unset means the defaults: an empty topic list and local inference.
    classifier_config: Path | None = None
    # Test-only controls of the stub classifier: its script, and a record of its calls.
    stub_script: Path | None = None
    stub_probe: Path | None = None
    # The addresses of the inference stand-ins, which the throwaway and test stacks set; they
    # replace the address in the classifier configuration. Unset on a real deployment.
    standin_inference_local: str | None = None
    standin_inference_external: str | None = None
    # Pins the clock the 30-day window is measured from. For tests and fixture stacks only:
    # real time is used when this is unset.
    fixed_now: datetime | None = None
    # Host header values served besides loopback, each listed in full. Empty by default.
    allowed_hosts: tuple[str, ...] = ()
    # How long the Mac's Messages database may show no activity at all before the iMessage
    # account is `stale`; None turns the check off. A database stays readable when Messages
    # stops syncing, so silence is the only sign of it the gate can see.
    imessage_max_silence: timedelta | None = DEFAULT_MAX_SILENCE
    # The same for a WhatsApp bridge's local store: a bridge that lost its connection leaves
    # its history readable.
    whatsapp_max_silence: timedelta | None = DEFAULT_MAX_SILENCE
    # How long one read of the mailbox.org inbox may take, from start to logout: a read that
    # is not done by then is an outage that keeps what it fetched: a large inbox is read over
    # several calls.
    mailbox_read_deadline: timedelta = DEFAULT_READ_DEADLINE
    # How often an account whose source cannot say when a message arrives (a mail server
    # without IDLE, an Office 365 inbox, a bridge or stand-in without a notice) is refreshed
    # with no agent read, so that what arrives is classified at once (GLB-5.03). None turns the
    # watching of every source off: accounts are then refreshed only by a read.
    arrival_poll: timedelta | None = DEFAULT_ARRIVAL_POLL

    def clock(self) -> Callable[[], datetime]:
        fixed = self.fixed_now
        return (lambda: datetime.now(UTC)) if fixed is None else (lambda: fixed)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        return cls(
            db_path=Path(env.get("GLOVEBOX_DB") or DEFAULT_DB),
            classifier_config=_path(env.get("GLOVEBOX_CLASSIFIER_CONFIG")),
            stub_script=_path(env.get("GLOVEBOX_STUB_CLASSIFIER_SCRIPT")),
            stub_probe=_path(env.get("GLOVEBOX_STUB_CLASSIFIER_PROBE")),
            standin_inference_local=env.get("GLOVEBOX_STANDIN_INFERENCE_LOCAL") or None,
            standin_inference_external=env.get("GLOVEBOX_STANDIN_INFERENCE_EXTERNAL") or None,
            fixed_now=parse_fixed_now(env.get("GLOVEBOX_FIXED_NOW")),
            allowed_hosts=parse_allowed_hosts(env.get("GLOVEBOX_ALLOWED_HOSTS")),
            imessage_max_silence=parse_max_silence(env.get(MAX_SILENCE_VAR), MAX_SILENCE_VAR),
            whatsapp_max_silence=parse_max_silence(
                env.get(WHATSAPP_MAX_SILENCE_VAR), WHATSAPP_MAX_SILENCE_VAR
            ),
            mailbox_read_deadline=parse_read_deadline(env.get(READ_DEADLINE_VAR)),
            arrival_poll=parse_arrival_poll(env.get(ARRIVAL_POLL_VAR)),
        )


def parse_arrival_poll(value: str | None) -> timedelta | None:
    """The interval of the refresh of a source that cannot say when something arrives, in whole
    seconds; unset is the default and 0 turns the watching of arrivals off."""
    if value is None or not value.strip():
        return DEFAULT_ARRIVAL_POLL
    text = value.strip()
    digits = len(str(MAX_ARRIVAL_POLL_SECONDS))
    if not (text.isascii() and text.isdigit() and len(text) <= digits):
        seconds = -1
    else:
        seconds = int(text)
    if not 0 <= seconds <= MAX_ARRIVAL_POLL_SECONDS:
        raise ConfigError(
            f"{ARRIVAL_POLL_VAR} must be a whole number of seconds, "
            f"1 to {MAX_ARRIVAL_POLL_SECONDS}, or 0 to turn the watching of arrivals off"
        )
    return timedelta(seconds=seconds) if seconds else None


def parse_read_deadline(value: str | None) -> timedelta:
    """The time limit of one mailbox read in whole seconds; unset is the default."""
    if value is None or not value.strip():
        return DEFAULT_READ_DEADLINE
    text = value.strip()
    digits = len(str(MAX_READ_DEADLINE_SECONDS))
    seconds = int(text) if text.isascii() and text.isdigit() and len(text) <= digits else 0
    if not 1 <= seconds <= MAX_READ_DEADLINE_SECONDS:
        raise ConfigError(
            f"{READ_DEADLINE_VAR} must be a whole number of seconds, "
            f"1 to {MAX_READ_DEADLINE_SECONDS}"
        )
    return timedelta(seconds=seconds)


def parse_max_silence(value: str | None, var: str) -> timedelta | None:
    """The silence limit in whole hours: unset is the default, 0 turns the check off. `var`
    names the setting in the error."""
    if value is None or not value.strip():
        return DEFAULT_MAX_SILENCE
    text = value.strip()
    if not (text.isascii() and text.isdigit()) or len(text) > MAX_SILENCE_DIGITS:
        raise ConfigError(f"{var} must be a whole number of hours, 0 to turn it off")
    hours = int(text)
    return timedelta(hours=hours) if hours else None


def parse_allowed_hosts(value: str | None) -> tuple[str, ...]:
    """The extra Host header values to serve: comma-separated `host` or `host:port`, no wildcard."""
    if value is None or not value.strip():
        return ()
    hosts = tuple(entry.strip().lower() for entry in value.split(","))
    for host in hosts:
        match = HOST_PATTERN.fullmatch(host)
        if match is None or int(match["port"] or 0) > 65535:
            raise ConfigError(
                "GLOVEBOX_ALLOWED_HOSTS must list exact host names or host:port values,"
                " separated by commas, without wildcards"
            )
    return hosts


def _path(value: str | None) -> Path | None:
    return Path(value) if value else None


def parse_fixed_now(value: str | None) -> datetime | None:
    """The pinned clock, if one is set: a timezone-aware ISO 8601 time."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise ConfigError("GLOVEBOX_FIXED_NOW must be an ISO 8601 time with a UTC offset")
    return parsed.astimezone(UTC)
