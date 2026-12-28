"""Tests for loading and unloading config entries."""

from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from pytest_homeassistant.common import MockConfigEntry

from custom_components.unifi_port_profile import connection

from .conftest import Identity, state
from .fake_controller import PASSWORD, FakeController, Fault
from .flows import TRANSLATIONS

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes"
)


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
        ("unavailable_later", ConfigEntryState.SETUP_RETRY, "cannot_connect"),
        ("malformed", ConfigEntryState.SETUP_RETRY, "invalid_response"),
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
    if problem == "unavailable_later":
        controller.fail_next("GET", "/stat/device", Fault.UNAVAILABLE)
    if problem == "malformed":
        controller.fail_next("GET", "/rest/portconf", Fault.MALFORMED)
    controller.rate_limited = problem == "rate_limit"

    sessions: list[aiohttp.ClientSession] = []

    def create(*args: Any, **kwargs: Any) -> aiohttp.ClientSession:
        sessions.append(async_create_clientsession(*args, **kwargs))
        return sessions[-1]

    with patch.object(connection, "async_create_clientsession", create):
        await hass.config_entries.async_setup(entry.entry_id)
    assert state(entry) is expected
    assert all(session.closed for session in sessions)
    assert entry.error_reason_translation_key == key
    for language in TRANSLATIONS.values():
        assert language["exceptions"][key]["message"]
    assert len(list(entry.async_get_active_flows(hass, {"reauth"}))) == (
        problem == "password"
    )
    assert PASSWORD not in caplog.text
    assert "outdated" not in caplog.text
