"""Tests for the messages that announce changes made in UniFi."""

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.unifi_port_profile import listener as listener_module
from custom_components.unifi_port_profile.listener import SiteListener

from .conftest import state, wait_until
from .fake_controller import PASSWORD, PROFILE_IOT, SWITCH_MAC, FakeController
from .test_select import entity_state, load

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes"
)


async def connect(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> SiteListener:
    """Set up the entry and wait for the first message."""
    await load(hass, entry)
    await wait_until(lambda: controller.websockets)
    listener: SiteListener = entry.runtime_data.listener
    await controller.push("sta:sync", {})
    await wait_until(lambda: listener.is_connected)
    return listener


def reads(controller: FakeController) -> int:
    """Return how often the devices were read."""
    return sum(r.path.endswith("/stat/device") for r in controller.requests)


def assign(controller: FakeController) -> None:
    """Assign another profile in UniFi."""
    controller.switch["port_overrides"][0]["portconf_id"] = PROFILE_IOT


def rename(controller: FakeController) -> None:
    """Rename the current profile in UniFi."""
    controller.profiles[0]["name"] = "Office"


def disconnect(controller: FakeController) -> None:
    """Take the switch offline."""
    controller.switch["state"] = 0


def remove_port(controller: FakeController) -> None:
    """Let the controller no longer report ports."""
    controller.switch["port_table"] = []


@pytest.mark.parametrize(
    ("change", "message", "expected"),
    [
        (assign, "device:sync", "IoT"),
        (rename, "portconf:sync", "Office"),
        (disconnect, "device:sync", STATE_UNAVAILABLE),
        (remove_port, "device:sync", STATE_UNAVAILABLE),
    ],
)
async def test_change_appears(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    change: Callable[[FakeController], None],
    message: str,
    expected: str,
) -> None:
    """Changes appear without waiting for the next poll."""
    await connect(hass, entry, controller)
    change(controller)
    await controller.push(message, controller.switch)
    await wait_until(lambda: entity_state(hass).state == expected)
    assert controller.logins == 1
    assert controller.writes == []


async def test_new_switch(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """A switch that was missing at startup appears."""
    switch = controller.devices.pop()
    await connect(hass, entry, controller)
    controller.devices.append(switch)
    await controller.push("device:sync", switch)
    await wait_until(lambda: entity_state(hass).state == "All")


async def test_message_is_no_evidence(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """The entity shows what is read, not what a message claims."""
    await connect(hass, entry, controller)
    before = reads(controller)
    claimed = controller.switch | {
        "port_overrides": [{"port_idx": 2, "portconf_id": PROFILE_IOT}]
    }
    await controller.push("device:sync", claimed)
    await wait_until(lambda: reads(controller) > before)
    await hass.async_block_till_done()
    assert entity_state(hass).state == "All"


async def test_irrelevant_messages(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Statistics, partial, foreign and malformed messages cause no requests."""
    listener = await connect(hass, entry, controller)
    before = len(controller.requests)
    for text in ("{", "[]", "1", '{"meta": 1, "data": []}', '{"meta": {}, "data": 1}'):
        await controller.push_text(text)
    await controller.push("device:sync", controller.switch | {"uptime": 1})
    await controller.push("device:sync", *controller.devices, None, 1, {})
    await controller.push("device:sync", {"mac": SWITCH_MAC, "state": 0})
    await controller.push("unknown:message", {"a": 1})
    last = listener.last_message
    await controller.push("sta:sync")
    await wait_until(lambda: listener.last_message != last)
    # The connection survived everything, and messages arrive in order
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()
    assert len(controller.websockets) == 1
    assert len(controller.requests) == before


async def test_reconnect(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """After an outage the next successful update connects again."""
    listener = await connect(hass, entry, controller)
    await controller.restart()
    await wait_until(lambda: not listener.is_connected)
    # An expired session is renewed by the update, never by the listener
    assert controller.logins == 1
    await entry.runtime_data.async_refresh()
    await wait_until(lambda: controller.websockets)
    assert controller.logins == 2


async def test_unsupported(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without messages the polling still works, and attempts become rare."""
    controller.websockets_supported = False

    def attempts() -> int:
        return sum(r.path.endswith("/events") for r in controller.requests)

    now = 1000.0
    with patch.object(listener_module, "monotonic", lambda: now):
        await load(hass, entry)
        listener: Any = entry.runtime_data.listener
        for expected, pause in enumerate((60, 120, 240, 480, 960, 1920, 3600, 3600), 1):
            await wait_until(lambda: listener._task is None)
            assert attempts() == expected
            now += pause - 1
            await entry.runtime_data.async_refresh()
            assert attempts() == expected
            now += 1
            await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "All"
    assert not listener.is_connected
    assert controller.logins == 1
    assert PASSWORD not in caplog.text


async def test_unload_disconnects(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Unloading ends the connection, and nothing starts it again."""
    listener = await connect(hass, entry, controller)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await wait_until(lambda: not controller.websockets)
    listener.async_ensure_running()
    assert not listener.is_connected
    await listener.async_stop()


async def test_unload_without_goodbye(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """A controller that does not confirm the end cannot delay unloading."""
    cancelled = 0

    async def listen(_: Any) -> None:
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled += 1
        await asyncio.Event().wait()

    with (
        patch(
            "custom_components.unifi_port_profile.api.UnifiApi.async_listen",
            side_effect=listen,
        ),
        patch.object(listener_module, "CLOSE_TIMEOUT", 0.05),
    ):
        await load(hass, entry)
        await asyncio.sleep(0)
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert state(entry) is ConfigEntryState.NOT_LOADED
    assert cancelled == 1
