"""Repeats everything that goes wrong in months of operation.

Set ``ENDURANCE_CYCLES`` for a longer run, see ``docs/testing.md``.
"""

import asyncio
import gc
import os
from typing import Any

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant.common import MockConfigEntry

from .conftest import wait_until
from .fake_controller import PROFILE_ALL, SWITCH_ID, FakeController, Fault
from .test_diagnostics import select
from .test_listener import connect
from .test_select import entity_state

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes", "addresses"
)

CYCLES = int(os.environ.get("ENDURANCE_CYCLES", "10"))


def open_sessions() -> int:
    """Return the number of sessions that were not released."""
    gc.collect()
    return sum(
        isinstance(item, aiohttp.ClientSession) and not item.closed
        for item in gc.get_objects()
    )


async def run_cycle(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Load, change, fail, recover and unload."""
    listener = await connect(hass, entry, controller)
    coordinator = entry.runtime_data

    await select(hass, "IoT")
    assert entity_state(hass).state == "IoT"
    controller.fail_next("GET", "/stat/device", Fault.MALFORMED)
    with pytest.raises(HomeAssistantError):
        await select(hass, "All")

    # The controller restarts: connection and session are lost
    await controller.restart()
    await wait_until(lambda: not listener.is_connected)
    controller.fail_next("GET", "/stat/device", *[Fault.UNAVAILABLE] * 5)
    for _ in range(5):
        await coordinator.async_refresh()
    assert not coordinator.last_update_success
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    await wait_until(lambda: controller.websockets)

    # Somebody changes the profile back in UniFi
    controller.switch["port_overrides"][0]["portconf_id"] = PROFILE_ALL
    controller.converge()
    await coordinator.async_refresh()
    assert entity_state(hass).state == "All"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await wait_until(lambda: not controller.websockets)
    await hass.async_block_till_done()
    # The simulator has one task per connection
    await wait_until(lambda: len(asyncio.all_tasks()) == 1)


async def test_endurance(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing remains of a cycle, and outages do not flood the log."""
    # Home Assistant keeps idle connections of all integrations for up to 30 seconds
    connector: Any = async_get_clientsession(hass).connector
    connector._keepalive_timeout = 0.1
    sessions = open_sessions()
    for _ in range(CYCLES):
        caplog.clear()
        controller.requests.clear()
        await run_cycle(hass, entry, controller)
        assert open_sessions() == sessions
        assert [w.path.rpartition("/")[2] for w in controller.writes] == [SWITCH_ID]
        problems = [
            record
            for record in caplog.records
            if record.levelname in {"WARNING", "ERROR", "CRITICAL"}
            # Slow test systems, and the notice about custom integrations
            and record.name not in {"asyncio", "homeassistant.loader"}
        ]
        assert len(problems) <= 1, problems
