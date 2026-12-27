"""Tests for loading and unloading config entries."""

from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.unifi_port_profile.const import DOMAIN

from .conftest import Identity, state
from .fake_controller import CONTROLLER_ID, PASSWORD, USERNAME, FakeController, Fault
from .flows import TRANSLATIONS

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes"
)


@pytest.fixture
def entry(
    hass: HomeAssistant, address: tuple[str, int], identity: Identity
) -> MockConfigEntry:
    """Return an entry for the simulated controller."""
    host, port = address
    data: dict[str, Any] = {
        "host": host,
        "port": port,
        "username": USERNAME,
        "password": PASSWORD,
        "site": "default",
        "certificate": identity.pem,
    }
    result = MockConfigEntry(
        domain=DOMAIN, unique_id=f"{CONTROLLER_ID}_default", data=data
    )
    result.add_to_hass(hass)
    return result


async def test_setup_and_unload(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Each cycle logs in once and releases its session."""
    for cycle in range(1, 4):
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert state(entry) is ConfigEntryState.LOADED
        session = entry.runtime_data.api._controller.connectivity.config.session
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert state(entry) is ConfigEntryState.NOT_LOADED
        assert session.closed
        assert controller.logins == cycle
    assert controller.writes == []


@pytest.mark.parametrize(
    ("problem", "expected", "key"),
    [
        ("password", ConfigEntryState.SETUP_ERROR, "invalid_auth"),
        ("certificate", ConfigEntryState.SETUP_ERROR, "certificate_changed"),
        ("malformed_certificate", ConfigEntryState.SETUP_ERROR, "certificate_changed"),
        ("controller", ConfigEntryState.SETUP_ERROR, "different_controller"),
        ("unavailable", ConfigEntryState.SETUP_RETRY, "cannot_connect"),
        ("rate_limit", ConfigEntryState.SETUP_RETRY, "rate_limited"),
    ],
)
async def test_setup_problems(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    other_identity: Identity,
    caplog: pytest.LogCaptureFixture,
    problem: str,
    expected: ConfigEntryState,
    key: str,
) -> None:
    """Only problems that can pass on their own are retried."""
    changes = {
        "password": {"password": "outdated"},
        "certificate": {"certificate": other_identity.pem},
        "malformed_certificate": {"certificate": "broken"},
    }
    hass.config_entries.async_update_entry(
        entry, data=entry.data | changes.get(problem, {})
    )
    if problem == "controller":
        controller.controller_id = "other"
    if problem == "unavailable":
        controller.fail_next("GET", "/stat/sysinfo", Fault.UNAVAILABLE)
    controller.rate_limited = problem == "rate_limit"

    await hass.config_entries.async_setup(entry.entry_id)
    assert state(entry) is expected
    assert entry.error_reason_translation_key == key
    for language in TRANSLATIONS.values():
        assert language["exceptions"][key]["message"]
    assert len(list(entry.async_get_active_flows(hass, {"reauth"}))) == (
        problem == "password"
    )
    assert PASSWORD not in caplog.text
    assert "outdated" not in caplog.text
