"""The operator's classifier configuration: topic list, deadline range, time zone and inference
settings.

It is one JSON file named by `GLOVEBOX_CLASSIFIER_CONFIG`, read once at startup and never
reachable through MCP. Topic names and descriptions live here and brief the classifier;
only topic IDs are ever served. Error messages never contain a value from the file.

Inference is local unless the file lists an account under `inference.external.accounts`:
that is the one way an item's text leaves the host, it is per account, and there is no
fallback from one backend to the other (ADR 0002).
"""

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from glovebox.access import ACCOUNT_NAME
from glovebox.calendars import time_zone
from glovebox.classification import DEFAULT_ZONE, DeadlineRange, Topic
from glovebox.config import ConfigError
from glovebox.formats import MAX_TOPICS, MINUTE_FORMAT, RESERVED_TOPICS, TOPIC_ID_PATTERN, minute

BACKENDS = ("local", "stub")
DEFAULT_BACKEND = "local"
PROFILE_PATTERN = re.compile(r"[a-z0-9._-]{1,32}")
MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}")
TOPIC_ID = re.compile(TOPIC_ID_PATTERN)
MAX_NAME_CHARS = 100
MAX_DESCRIPTION_CHARS = 500
MAX_URL_CHARS = 200
MAX_FILE_BYTES = 256 * 1024

# What the local runtime is asked for when the file says nothing: Ollama's address on the
# gateway host and a small instruct model. The operator pulls the model (docs/inference.md).
DEFAULT_LOCAL_URL = "http://127.0.0.1:11434"
DEFAULT_LOCAL_MODEL = "llama3.1:8b"
# The decision model of `inference.decision` when the file names none: the one measured in
# docs/classification-quality.md, on the same Ollama.
DEFAULT_DECISION_MODEL = "tev1:4b"

# Bumped when what the gate does with a proposal changes, so old classifications go stale.
VALIDATION_VERSION = 5
# Bumped when the prompt or the request sent to a model changes, for the same reason. GLB-2.09
# changed only the deadline wording of the request that carries a thread's earlier messages, and
# left it at 6 so that no account's stored classifications are made again for it; GLB-2.12 did the
# same with the deadline and proposed-times wording of that request.
INFERENCE_VERSION = 6
# The same for the decision model's questions, for the chat model's narrower request after it and
# for which items that request is made.
DECISION_VERSION = 5
# The same for the questions and the request that read a message of the operator for a promise.
COMMITMENT_VERSION = 1


@dataclass(frozen=True)
class Endpoint:
    """A model server: its base URL and the model it is asked for. For the chat completions
    of an OpenAI-compatible server, `key_file` holds the bearer token, for a server that needs
    one: an external provider, or a local runtime such as oMLX that refuses unauthenticated
    inference. The decision API of Ollama takes none. `no_thinking` has the chat request carry
    `"reasoning_effort": "none"` (`inference.py`); the decision API has no such field."""

    url: str | None
    model: str
    key_file: Path | None = None
    no_thinking: bool = True


@dataclass(frozen=True)
class ClassifierConfig:
    topics: tuple[Topic, ...] = ()
    deadline_range: DeadlineRange = DeadlineRange()
    # The operator's time zone: the chat model reads a relative date ("tomorrow", "by Friday")
    # in it, counted from the moment the item was received (`Reference`).
    timezone: ZoneInfo = DEFAULT_ZONE
    # The default, with no configuration at all, is local inference. None, which only an
    # explicit `"backend": null` gives, turns the classifier off: every item's classification
    # is unavailable and no model is asked.
    backend: str | None = DEFAULT_BACKEND
    profile: str = ""
    # The `local` route has a chat model (`local`), a decision model (`decision`) or both. With
    # both, the decision model decides every item and the chat model only writes out values.
    local: Endpoint | None = Endpoint(DEFAULT_LOCAL_URL, DEFAULT_LOCAL_MODEL)
    decision: Endpoint | None = None
    external: Endpoint | None = None
    # The accounts whose text goes to `external`. Every other account stays on `local`.
    external_accounts: frozenset[str] = frozenset()

    def route(self, account: str) -> str | None:
        """Where an account's items are classified: `local`, `external`, `stub`, or None."""
        if self.backend == "local" and account in self.external_accounts:
            return "external"
        return self.backend

    def digest(self, account: str) -> str:
        """Identifies everything a stored classification of this account depends on besides
        the item's text: the topic list, the deadline range and the account's inference
        settings, and the time zone where a chat model reads it. Another account's settings
        are not part of it."""
        return _digest_of(
            {
                "version": VALIDATION_VERSION,
                "topics": [[topic.id, topic.name, topic.description] for topic in self.topics],
                "deadline_range": self._range_minutes(),
                "inference": self._inference(account),
            }
        )

    def commitment_digest(self, account: str) -> str:
        """The same for a stored commitment (`by_me`): what it depends on besides the message's
        text. The topic list is no part of it, so that changing one does not have the
        classifier read the operator's whole outgoing window again."""
        return _digest_of(
            {
                "version": VALIDATION_VERSION,
                "commitment_version": COMMITMENT_VERSION,
                "deadline_range": self._range_minutes(),
                "inference": self._inference(account),
            }
        )

    def _range_minutes(self) -> list[str | None]:
        range_ = self.deadline_range
        return [None if moment is None else minute(moment) for moment in (range_.start, range_.end)]

    def _inference(self, account: str) -> list[object]:
        route = self.route(account)
        endpoint = {"local": self.local, "external": self.external}.get(route or "")
        inference: list[object] = [route, self.profile]
        if endpoint is not None:
            # `key_file` is left out on purpose: the key only lets the gate in. The backend's
            # identity is its address and model, and a new key does not change either.
            inference += [
                INFERENCE_VERSION,
                endpoint.url,
                endpoint.model,
                endpoint.no_thinking,
                self.timezone.key,
            ]
        if route == "local" and self.decision is not None:
            inference += ["decision", DECISION_VERSION, self.decision.url, self.decision.model]
        return inference

    def resolved(self, local_url: str | None, external_url: str | None) -> "ClassifierConfig":
        """The configuration with the address of each inference stand-in applied, the way the
        throwaway and test stacks point the gate at them, checked as a whole.

        An address from the environment is the operator's own and is not held to the rules of
        one in the file (loopback for local, https or loopback for external). The local key
        file does not follow the replacement: the key was written for the address next to it
        in the file, and an address that is held to no rule must not receive it.
        """
        config = self
        if local_url and config.local is not None:
            config = replace(
                config, local=replace(config.local, url=_base(local_url), key_file=None)
            )
        if external_url and config.external is not None:
            config = replace(config, external=replace(config.external, url=_base(external_url)))
        if config.external_accounts and (config.external is None or config.external.url is None):
            raise ConfigError("inference.external needs a url for its accounts")
        return config


def _digest_of(document: dict[str, object]) -> str:
    text = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def load_classifier_config(path: Path | None) -> ClassifierConfig:
    if path is None:
        return ClassifierConfig()
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ConfigError("the classifier configuration file is too large")
        document = json.loads(data)
    except (OSError, ValueError, RecursionError):
        raise ConfigError("the classifier configuration file cannot be read as JSON") from None
    return parse_classifier_config(document)


def parse_classifier_config(document: object) -> ClassifierConfig:
    section = _object(
        document, {"topics", "deadline_range", "timezone", "inference"}, "the configuration"
    )
    topics = _topics(section.get("topics", []))
    range_ = _deadline_range(section.get("deadline_range", {}))
    zone = time_zone(section["timezone"]) if "timezone" in section else DEFAULT_ZONE
    if zone is None:
        raise ConfigError("timezone must be an IANA time zone name such as Europe/Berlin")
    inference = _object(
        section.get("inference", {}),
        {"backend", "profile", "local", "decision", "external"},
        "inference",
    )
    # Left out means local inference; an explicit null has always meant no classifier.
    backend = inference.get("backend", DEFAULT_BACKEND)
    if backend is not None and backend not in BACKENDS:
        raise ConfigError("inference.backend is not a known backend")
    profile = inference.get("profile", "")
    if not isinstance(profile, str) or (profile and not PROFILE_PATTERN.fullmatch(profile)):
        raise ConfigError("inference.profile must be 1 to 32 of a-z, 0-9, dot, dash, underscore")
    decision = _decision(inference["decision"]) if "decision" in inference else None
    local = _chat(inference, decision)
    if local is None and decision is None:
        raise ConfigError("inference.local cannot be null without inference.decision")
    external, accounts = _external(inference.get("external"))
    if backend != "local" and (
        external is not None or decision is not None or "local" in inference
    ):
        raise ConfigError(
            "inference.local, inference.decision and inference.external need the local backend"
        )
    return ClassifierConfig(
        topics, range_, zone, backend, profile, local, decision, external, accounts
    )


def _chat(inference: dict[str, Any], decision: Endpoint | None) -> Endpoint | None:
    """The chat model of the `local` route, or None when the operator left it out: with a
    decision model and no `local` section, or with `"local": null`. With neither section it is
    the default local runtime."""
    if "local" not in inference:
        return None if decision is not None else _local({})
    return None if inference["local"] is None else _local(inference["local"])


def _decision(value: object) -> Endpoint:
    fields = _object(value, {"url", "model"}, "inference.decision")
    url = _url(fields.get("url", DEFAULT_LOCAL_URL), "inference.decision.url", external=False)
    model = _local_model(fields.get("model", DEFAULT_DECISION_MODEL), "inference.decision.model")
    return Endpoint(url, model)


def _local(value: object) -> Endpoint:
    fields = _object(value, {"url", "model", "api_key_file", "no_thinking"}, "inference.local")
    url = _url(fields.get("url", DEFAULT_LOCAL_URL), "inference.local.url", external=False)
    model = _local_model(fields.get("model", DEFAULT_LOCAL_MODEL), "inference.local.model")
    no_thinking = _flag(fields, "no_thinking", True, "inference.local")
    return Endpoint(url, model, _key_file(fields, "inference.local"), no_thinking)


def _local_model(value: object, what: str) -> str:
    """A model name for a runtime on this host."""
    model = _model(value, what)
    if model.lower().endswith("cloud"):
        # A loopback address is not proof of local execution: Ollama forwards a cloud-tagged
        # model (`name:cloud`, `name-cloud`) to its own servers.
        raise ConfigError(f"{what} names a cloud model, which does not run here")
    return model


def _external(value: object) -> tuple[Endpoint | None, frozenset[str]]:
    if value is None:
        return None, frozenset()
    allowed = {"url", "model", "api_key_file", "accounts", "no_thinking"}
    fields = _object(value, allowed, "inference.external")
    url = fields.get("url")
    if url is not None:
        url = _url(url, "inference.external.url", external=True)
    if "model" not in fields:
        raise ConfigError("inference.external.model is required")
    names = fields.get("accounts", [])
    if not isinstance(names, list) or not all(
        isinstance(name, str) and ACCOUNT_NAME.fullmatch(name) for name in names
    ):
        raise ConfigError("inference.external.accounts must be a list of account names")
    model = _model(fields["model"], "inference.external.model")
    # A provider that does not know the field may refuse the whole request, so it is sent to an
    # external one only when the operator asks.
    no_thinking = _flag(fields, "no_thinking", False, "inference.external")
    endpoint = Endpoint(url, model, _key_file(fields, "inference.external"), no_thinking)
    return endpoint, frozenset(names)


def _flag(fields: dict[str, Any], key: str, default: bool, what: str) -> bool:
    value = fields.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{what}.{key} must be true or false")
    return value


def _key_file(fields: dict[str, Any], what: str) -> Path | None:
    """The optional `api_key_file` of an endpoint's section: a path, read when a call is made."""
    key_file = fields.get("api_key_file")
    if key_file is None:
        return None
    if not isinstance(key_file, str) or not key_file:
        raise ConfigError(f"{what}.api_key_file must be a file path")
    return Path(key_file)


def _model(value: object, what: str) -> str:
    if not isinstance(value, str) or MODEL_PATTERN.fullmatch(value) is None:
        raise ConfigError(f"{what} must be a model name such as llama3.1:8b")
    return value


def _url(value: object, what: str, *, external: bool) -> str:
    """A server's base URL. Local inference must be on this host; external may go elsewhere
    only over https."""
    try:
        if not isinstance(value, str) or len(value) > MAX_URL_CHARS:
            raise ValueError
        parts = urlsplit(value)
        port = parts.port
        problem = (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
            or port == 0
        )
        if problem:
            raise ValueError
    except ValueError:
        raise ConfigError(f"{what} must be an http(s) URL without credentials") from None
    if not _is_loopback(parts.hostname or ""):
        if not external:
            raise ConfigError(f"{what} must be on this host: localhost or a loopback address")
        if parts.scheme != "https":
            raise ConfigError(f"{what} must use https unless it is on this host")
    return _base(value)


def _base(url: str) -> str:
    """A server's base URL as the gate appends the API path to it."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("an inference stand-in address must be an http(s) URL")
    return url.rstrip("/")


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _object(value: object, keys: set[str], what: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not set(value) <= keys:
        raise ConfigError(f"{what} must be an object with only the documented keys")
    return value


def _topics(value: object) -> tuple[Topic, ...]:
    if not isinstance(value, list) or len(value) > MAX_TOPICS:
        raise ConfigError(f"topics must be a list of at most {MAX_TOPICS} topics")
    topics: list[Topic] = []
    for entry in value:
        fields = _object(entry, {"id", "name", "description"}, "a topic")
        topic_id, name, description = (fields.get(key) for key in ("id", "name", "description"))
        if not isinstance(topic_id, str) or TOPIC_ID.fullmatch(topic_id) is None:
            raise ConfigError("a topic ID must match " + TOPIC_ID_PATTERN)
        if topic_id in RESERVED_TOPICS:
            raise ConfigError("a topic ID cannot be one of: " + ", ".join(RESERVED_TOPICS))
        if any(topic.id == topic_id for topic in topics):
            raise ConfigError("topic IDs must be unique")
        if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME_CHARS:
            raise ConfigError(f"a topic name must be 1 to {MAX_NAME_CHARS} characters")
        description = "" if description is None else description
        if not isinstance(description, str) or len(description) > MAX_DESCRIPTION_CHARS:
            raise ConfigError(f"a topic description must be at most {MAX_DESCRIPTION_CHARS}")
        topics.append(Topic(topic_id, name, description))
    return tuple(topics)


def _deadline_range(value: object) -> DeadlineRange:
    fields = _object(value, {"from", "to"}, "deadline_range")
    start, end = (_minute(fields.get(key)) for key in ("from", "to"))
    if start is not None and end is not None and start > end:
        raise ConfigError("deadline_range.from must not be after deadline_range.to")
    return DeadlineRange(start, end)


def _minute(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        if not isinstance(value, str):
            raise ValueError
        return datetime.strptime(value, MINUTE_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        raise ConfigError(
            "deadline_range values must be minute timestamps like 2026-01-31T09:00Z"
        ) from None
