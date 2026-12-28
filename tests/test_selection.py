"""Tests for the stored selection."""

import json

from custom_components.unifi_port_profile.models import PortRef
from custom_components.unifi_port_profile.policy import Endpoint
from custom_components.unifi_port_profile.selection import Selection

PORT = PortRef("02:00:00:00:00:01", 2)


def test_round_trip() -> None:
    """Stored options can be read back, also after being saved as JSON."""
    selection = Selection(
        profiles={PORT: ("b", "a")},
        management={Endpoint.HOME_ASSISTANT: PORT, Endpoint.CONTROLLER: None},
        released=frozenset({PORT}),
    )
    stored = json.loads(json.dumps(selection.to_options()))
    assert Selection.from_options(stored) == selection
    assert Selection.from_options({}) == Selection()


def test_malformed_options() -> None:
    """A malformed answer must not count as an answer."""
    selection = Selection.from_options(
        {
            "ports": {"broken": ["a"]},
            "management": {"home_assistant": "broken", "controller": ""},
            "released": ["broken"],
        }
    )
    assert selection == Selection()
