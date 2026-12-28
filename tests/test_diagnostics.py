"""Tests for the diagnostics."""

import json
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.json import ExtendedJSONEncoder
from pytest_homeassistant.common import MockConfigEntry

from custom_components.unifi_port_profile.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import PORT_2, PORT_3, wait_until
from .fake_controller import (
    CONTROLLER_ID,
    PASSWORD,
    PROFILE_ALL,
    PROFILE_IOT,
    SWITCH_ID,
    SWITCH_MAC,
    USERNAME,
    FakeController,
    Fault,
)
from .test_select import entity_state, load, set_ports

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes", "addresses"
)


async def diagnose(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> dict[str, Any]:
    """Return the diagnostics as downloaded, and make sure they are safe."""
    before = len(controller.requests)
    text = json.dumps(
        await async_get_config_entry_diagnostics(hass, entry), cls=ExtendedJSONEncoder
    )
    assert len(controller.requests) == before
    secrets = [
        PASSWORD,
        USERNAME,
        CONTROLLER_ID,
        SWITCH_ID,
        SWITCH_MAC,
        PROFILE_ALL,
        PROFILE_IOT,
        entry.data["host"],
        str(entry.data["port"]),
        "192.0.2.",
        "BEGIN CERTIFICATE",
        "token-",
        # Names given by the user
        "Synthetic",
        "Desk",
        "IoT",
        "default",
    ]
    assert [secret for secret in secrets if secret in text] == []
    result: dict[str, Any] = json.loads(text)
    return result


async def select(hass: HomeAssistant, option: str) -> None:
    """Select a profile."""
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_state(hass).entity_id, "option": option},
        blocking=True,
    )


async def test_content(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """The diagnostics describe the state without naming anything."""
    set_ports(hass, entry, {PORT_2: [PROFILE_ALL, "deleted-id"], PORT_3: []})
    await load(hass, entry)
    await wait_until(lambda: controller.websockets)
    result = await diagnose(hass, entry, controller)
    assert result["controller"] == {
        "network_version_at_start": "0.0.1",
        "unifi_os": controller.unifi_os,
        "certificate_pinned": True,
    }
    assert result["updates"]["last_successful"]
    assert result["updates"]["available"]
    assert result["updates"]["error"] is None
    assert result["listener"] == {"connected": False, "last_message": None}
    assert result["last_change"] is None
    assert (result["devices"], result["profiles"]) == (2, 3)
    (switch,) = result["switches"]
    assert (switch["model"], switch["connected"]) == ("USL8LP", True)
    desk, disabled = switch["ports"]
    assert desk["index"] == 2
    assert desk["allowed_profiles"] == ["profile_1", "deleted"]
    assert desk["state"]["profile"] == "profile_1"
    assert disabled["state"]["profile"] is None
    assert disabled["state"]["has_direct_settings"]


async def test_outage_and_missing_switch(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Problems are named by category."""
    await load(hass, entry)
    controller.devices.pop()
    await entry.runtime_data.async_refresh()
    controller.fail_next("GET", "/stat/device", Fault.UNAVAILABLE)
    await entry.runtime_data.async_refresh()
    result = await diagnose(hass, entry, controller)
    assert not result["updates"]["available"]
    assert result["updates"]["error"] == "CannotConnectError"
    assert not result["switches"][0]["found"]
    assert result["switches"][0]["ports"][0]["state"] is None


async def test_last_change(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """The outcome of the last change is kept, whatever it was."""
    await load(hass, entry)
    await select(hass, "IoT")
    result = await diagnose(hass, entry, controller)
    assert result["last_change"]["outcome"] == "confirmed"

    controller.read_only = True
    with pytest.raises(HomeAssistantError):
        await select(hass, "All")
    result = await diagnose(hass, entry, controller)
    assert result["last_change"]["outcome"] == "no_permission"

    controller.switch["port_table"][1]["is_uplink"] = True
    with pytest.raises(HomeAssistantError):
        await select(hass, "All")
    result = await diagnose(hass, entry, controller)
    assert result["last_change"]["outcome"] == "protected_uplink"

    changer = entry.runtime_data.changer
    with (
        patch.object(changer, "_async_change", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        await select(hass, "All")
    result = await diagnose(hass, entry, controller)
    assert result["last_change"]["outcome"] == "aborted"
