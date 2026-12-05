"""The operator's `inference.decision` section (ADR 0002, ticket GLB-1.46).

The decision model is a second local backend next to `inference.local`: either may be left
out, so the gate runs the decision model alone, the chat model alone, or both.
"""

import pytest

from glovebox.classifier_config import (
    DEFAULT_DECISION_MODEL,
    DEFAULT_LOCAL_URL,
    Endpoint,
    parse_classifier_config,
)
from glovebox.config import ConfigError
from tests.hostile import CORPUS

DECISION = {"url": "http://127.0.0.1:11434", "model": "tev1:4b"}
EXTERNAL = {"url": "https://a.example.test", "model": "m", "accounts": ["work"]}


def test_a_decision_section_without_a_local_one_means_the_decision_model_alone() -> None:
    config = parse_classifier_config({"inference": {"decision": DECISION}})

    assert config.backend == "local"
    assert config.decision == Endpoint("http://127.0.0.1:11434", "tev1:4b")
    assert config.local is None
    assert config.route("home") == "local"


def test_both_sections_mean_the_hybrid() -> None:
    config = parse_classifier_config(
        {"inference": {"decision": DECISION, "local": {"model": "chat:8b"}}}
    )

    assert config.decision == Endpoint("http://127.0.0.1:11434", "tev1:4b")
    assert config.local == Endpoint(DEFAULT_LOCAL_URL, "chat:8b")


def test_a_configuration_without_a_decision_section_has_no_decision_model() -> None:
    assert parse_classifier_config({}).decision is None
    assert parse_classifier_config({"inference": {"local": {}}}).decision is None


def test_the_decision_section_has_defaults_for_ollama_and_the_measured_model() -> None:
    assert parse_classifier_config({"inference": {"decision": {}}}).decision == Endpoint(
        DEFAULT_LOCAL_URL, DEFAULT_DECISION_MODEL
    )
    assert DEFAULT_DECISION_MODEL == "tev1:4b"


def test_a_null_local_section_turns_the_chat_model_off() -> None:
    config = parse_classifier_config({"inference": {"decision": DECISION, "local": None}})

    assert config.local is None
    assert config.decision is not None


@pytest.mark.parametrize(
    "inference",
    [
        {"local": None},  # no model at all
        {"decision": {"url": "https://inference.example.test"}},  # on this host only
        {"decision": {"url": "http://192.0.2.1:11434"}},
        {"decision": {"url": "http://user:pass@127.0.0.1:11434"}},
        {"decision": {"url": "http://127.0.0.1:11434/?q=1"}},
        {"decision": {"url": "ftp://127.0.0.1"}},
        {"decision": {"model": "bad model"}},
        {"decision": {"model": "tev1:cloud"}},  # a cloud tag runs off the host
        {"decision": {"model": "tev1-cloud"}},
        {"decision": {"model": CORPUS["injection"]}},
        {"decision": {"api_key_file": "/some/key"}},  # a local decision model needs none
        {"decision": {"unknown": 1}},
        {"decision": "tev1:4b"},
        {"decision": None},
        {"backend": "stub", "decision": DECISION},
        {"backend": None, "decision": DECISION},
    ],
)
def test_an_unusable_decision_setting_is_refused_without_echoing_it(inference: object) -> None:
    with pytest.raises(ConfigError) as raised:
        parse_classifier_config({"inference": inference})

    assert CORPUS["injection"] not in str(raised.value)


def test_a_stand_in_address_for_the_chat_model_leaves_a_decision_only_setup_alone() -> None:
    config = parse_classifier_config({"inference": {"decision": DECISION}})

    resolved = config.resolved("http://standins:9108", None)

    assert resolved.local is None
    assert resolved.decision == config.decision


def test_the_decision_model_is_part_of_what_makes_a_classification_stale() -> None:
    def digest(**inference: object) -> str:
        return parse_classifier_config({"inference": inference}).digest("home")

    plain = digest()
    hybrid = digest(decision=DECISION, local={})
    assert hybrid != plain
    assert digest(decision={**DECISION, "model": "tev1:8b"}, local={}) != hybrid
    assert digest(decision={**DECISION, "url": "http://localhost:11434"}, local={}) != hybrid
    assert digest(decision=DECISION) != hybrid  # the decision model alone
    assert digest(decision=DECISION, local={}) == hybrid  # and the same again


def test_a_configuration_with_no_decision_model_adds_nothing_to_its_digest() -> None:
    """With no decision model, a default `local` section is the same configuration as none (the
    digest changes with the code's versions, not with this)."""
    assert parse_classifier_config({}).digest("home") == parse_classifier_config(
        {"inference": {"local": {}}}
    ).digest("home")


def test_an_external_account_is_classified_by_its_external_model_alone() -> None:
    config = parse_classifier_config({"inference": {"decision": DECISION, "external": EXTERNAL}})
    plain = parse_classifier_config({"inference": {"external": EXTERNAL}})

    assert config.route("work") == "external"
    assert config.digest("work") == plain.digest("work")
    assert config.route("home") == "local"
    assert config.digest("home") != plain.digest("home")
