"""Unit tests for the org-prefixed key convention."""

import pytest

from envoy_pyauth.cloning import base_key, is_org_key, key_owner, org_key, org_prefix


def test_org_prefix_and_key_operations():
    assert org_prefix(3) == "nc3_"
    assert org_key("fire_alarm_systems", 3) == "nc3_fire_alarm_systems"
    # Idempotent and re-homes rather than nesting prefixes.
    assert org_key("nc3_fire_alarm_systems", 3) == "nc3_fire_alarm_systems"
    assert org_key("nc3_fire_alarm_systems", 5) == "nc5_fire_alarm_systems"
    # Underscores and newlines in base keys survive.
    assert org_key("chilled_water_pump_01", 7) == "nc7_chilled_water_pump_01"
    assert base_key("nc7_chilled_water_pump_01") == "chilled_water_pump_01"
    assert base_key("nc3_line1\nline2") == "line1\nline2"


@pytest.mark.parametrize(
    ("key", "expected_base", "expected_owner"),
    [
        ("nc12_pumps", "pumps", 12),
        ("pumps", "pumps", None),
        ("ncpumps", "ncpumps", None),
        ("", "", None),
    ],
)
def test_base_key_and_owner(key, expected_base, expected_owner):
    assert base_key(key) == expected_base
    assert key_owner(key) == expected_owner
    assert is_org_key("nc9999_pumps", 9999) is True
    assert is_org_key("nc9999_pumps", 3) is False
    assert is_org_key("pumps", 3) is False
