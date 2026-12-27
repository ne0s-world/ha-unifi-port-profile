"""Tests for the select entities and the updates behind them."""

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.unifi_port_profile.const import DOMAIN
from custom_components.unifi_port_profile.coordinator import UPDATE_INTERVAL

from .conftest import PORT_2, PORT_3, PORT_4, state
from .fake_controller import (
    PROFILE_ALL,
    PROFILE_GUEST,
    PROFILE_IOT,
    SWITCH_MAC,
    FakeController,
    Fault,
)
from .flows import TRANSLATIONS

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes"
)

CONNECTIONS = {(dr.CONNECTION_NETWORK_MAC, SWITCH_MAC)}


async def load(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the entry."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def entity_state(hass: HomeAssistant, port: str = PORT_2) -> State:
    """Return the state of the entity of a port."""
    entity_id = er.async_get(hass).async_get_entity_id("select", DOMAIN, port)
    assert entity_id is not None
    result = hass.states.get(entity_id)
    assert result is not None
    return result


def set_ports(
    hass: HomeAssistant, entry: MockConfigEntry, ports: dict[str, list[str]]
) -> None:
    """Change the selected ports."""
    hass.config_entries.async_update_entry(
        entry, options=entry.options | {"ports": ports}
    )


async def test_entity(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """The entity shows the profile and offers only what is allowed."""
    await load(hass, entry)
    result = entity_state(hass)
    assert result.entity_id == "select.synthetic_switch_port_2_desk_profile"
    assert result.name == "Synthetic Switch Port 2 (Desk) profile"
    assert result.state == "All"
    assert result.attributes["options"] == ["All", "IoT"]
    assert controller.logins == 1
    assert controller.writes == []

    device = dr.async_get(hass).async_get_devices(connections=CONNECTIONS)[0]
    assert (device.name, device.model) == ("Synthetic Switch", "USL8LP")
    for language in TRANSLATIONS.values():
        assert "{port}" in language["entity"]["select"]["port_profile"]["name"]


async def test_external_changes(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Changes made in UniFi appear with the next poll."""
    await load(hass, entry)
    override = controller.switch["port_overrides"][0]

    override["portconf_id"] = PROFILE_IOT
    freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entity_state(hass).state == "IoT"

    # Not allowed, but shown as long as it is the current one
    override["portconf_id"] = PROFILE_GUEST
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "Guest"
    assert entity_state(hass).attributes["options"] == ["All", "Guest", "IoT"]
    override["portconf_id"] = PROFILE_ALL
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).attributes["options"] == ["All", "IoT"]


async def test_profile_changes(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Renamed, repeated and deleted profiles keep their identity."""
    await load(hass, entry)
    controller.profiles[0]["name"] = "Office"
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "Office"

    controller.profiles[1]["name"] = "Office"
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "Office (00b001)"
    assert entity_state(hass).attributes["options"] == [
        "Office (00b001)",
        "Office (00b002)",
    ]

    del controller.profiles[0]
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == STATE_UNKNOWN
    assert entity_state(hass).attributes["options"] == ["Office"]


async def test_port_without_profile(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """A port configured directly has no profile to show."""
    set_ports(hass, entry, {PORT_3: [PROFILE_ALL]})
    await load(hass, entry)
    assert entity_state(hass, PORT_3).state == STATE_UNKNOWN
    assert entity_state(hass, PORT_3).attributes["options"] == ["All"]


@pytest.mark.parametrize("problem", ["offline", "removed", "port", "type"])
async def test_unavailable(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    problem: str,
) -> None:
    """A missing switch or port makes only its entities unavailable."""
    await load(hass, entry)
    before = [dict(device) for device in controller.devices]
    if problem == "offline":
        controller.switch["state"] = 0
    elif problem == "removed":
        controller.devices.pop()
    elif problem == "port":
        controller.switch["port_table"] = []
    else:
        controller.switch["type"] = "udm"
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == STATE_UNAVAILABLE
    assert entry.runtime_data.last_update_success

    controller.devices = before
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "All"


@pytest.mark.parametrize("value", [4, 5, 6])
async def test_busy_switch_stays_available(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    value: int,
) -> None:
    """The configuration is known while a switch applies it or updates."""
    controller.switch["state"] = value
    await load(hass, entry)
    assert entity_state(hass).state == "All"


async def test_missing_at_startup(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Entities exist before their switch does, and recover."""
    switch = controller.devices.pop()
    await load(hass, entry)
    assert entity_state(hass).state == STATE_UNAVAILABLE
    controller.devices.append(switch)
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "All"


async def test_outage(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An outage is logged once, also its end, and needs no reload."""
    await load(hass, entry)
    caplog.clear()
    controller.fail_next("GET", "/stat/device", *[Fault.UNAVAILABLE] * 5)
    for _ in range(5):
        await entry.runtime_data.async_refresh()
        assert entity_state(hass).state == STATE_UNAVAILABLE
    controller.expire_sessions()
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "All"
    assert controller.logins == 2

    own = [r for r in caplog.records if r.name.endswith("unifi_port_profile")]
    assert len([r for r in own if r.levelname != "DEBUG"]) == 2


async def test_rate_limit_pauses_polling(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """During a login lock no further logins are made."""
    await load(hass, entry)
    controller.expire_sessions()
    controller.rate_limited = True
    await entry.runtime_data.async_refresh()
    error = entry.runtime_data.last_exception
    assert error.retry_after == 900
    assert controller.logins == 2


async def test_revoked_access(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A permission that stays missing leads to a new login by the user."""
    await load(hass, entry)
    monkeypatch.setattr(controller, "denied", True)
    for expected in (0, 0, 1):
        await entry.runtime_data.async_refresh()
        flows = list(entry.async_get_active_flows(hass, {"reauth"}))
        assert len(flows) == expected
    assert state(entry) is ConfigEntryState.LOADED


async def test_select_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Nothing is changed yet, and the user is told so."""
    await load(hass, entry)
    data: dict[str, Any] = {
        "entity_id": entity_state(hass).entity_id,
        "option": "IoT",
    }
    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call("select", "select_option", data, blocking=True)
    assert error.value.translation_key == "changing_not_available"
    for language in TRANSLATIONS.values():
        assert language["exceptions"]["changing_not_available"]["message"]
    assert entity_state(hass).state == "All"
    assert controller.writes == []


async def test_deselected_port(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Entities follow the selection, and unused devices disappear."""
    set_ports(hass, entry, {PORT_2: [PROFILE_ALL], PORT_4: [PROFILE_ALL]})
    await load(hass, entry)
    registry = er.async_get(hass)
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 2

    set_ports(hass, entry, {PORT_4: [PROFILE_ALL]})
    await hass.config_entries.async_reload(entry.entry_id)
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert [entity.unique_id for entity in entities] == [PORT_4]

    set_ports(hass, entry, {})
    await hass.config_entries.async_reload(entry.entry_id)
    assert not dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)


async def test_official_device(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Entities join the official device and keep what the user changed."""
    await load(hass, entry)
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    registry.async_update_entity(entity_state(hass).entity_id, name="My port")

    # A device of an unrelated integration with the same address is no match
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    devices.async_get_or_create(config_entry_id=other.entry_id, connections=CONNECTIONS)
    official = MockConfigEntry(domain="unifi")
    official.add_to_hass(hass)
    device = devices.async_get_or_create(
        config_entry_id=official.entry_id, connections=CONNECTIONS, name="Official"
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    entity = registry.async_get(entity_state(hass).entity_id)
    assert entity is not None
    assert (entity.device_id, entity.name) == (device.id, "My port")
    assert not dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert entity_state(hass).state == "All"

    # Without the official integration an own device is created again
    await hass.config_entries.async_remove(official.entry_id)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    entity = registry.async_get(entity_state(hass).entity_id)
    assert entity is not None
    assert entity.name == "My port"
    own = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert [item.id for item in own] == [entity.device_id]
