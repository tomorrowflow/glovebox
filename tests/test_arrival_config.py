"""The setting of the arrival watch, `GLOVEBOX_ARRIVAL_POLL_SECONDS` (GLB-5.03)."""

from datetime import timedelta

import pytest

from glovebox.config import ARRIVAL_POLL_VAR, ConfigError, Settings, parse_arrival_poll


def test_unset_or_blank_is_the_default_of_two_minutes() -> None:
    assert parse_arrival_poll(None) == timedelta(seconds=120)
    assert parse_arrival_poll("  ") == timedelta(seconds=120)
    assert Settings.from_env({}).arrival_poll == timedelta(seconds=120)


def test_whole_seconds_are_taken_and_zero_turns_the_watching_off() -> None:
    assert parse_arrival_poll("1") == timedelta(seconds=1)
    assert parse_arrival_poll(" 3600 ") == timedelta(hours=1)
    assert parse_arrival_poll("0") is None
    assert Settings.from_env({ARRIVAL_POLL_VAR: "0"}).arrival_poll is None


@pytest.mark.parametrize("value", ["-1", "1.5", "two", "3601", "10000", "٣", "1e2", "0x10"])
def test_anything_else_stops_the_service_from_starting_and_says_which_setting(
    value: str,
) -> None:
    with pytest.raises(ConfigError, match=ARRIVAL_POLL_VAR) as refused:
        Settings.from_env({ARRIVAL_POLL_VAR: value})

    assert value not in str(refused.value)
