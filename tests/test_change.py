"""Tests for changing profiles, above all for what must not happen."""

import asyncio
import contextlib
import gc
import logging
from collections.abc import Callable
from copy import deepcopy
from time import monotonic
from typing import Any

import aiounifi
import pytest
from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.unifi_port_profile import api as api_module
from custom_components.unifi_port_profile import change
from custom_components.unifi_port_profile.change import (
    ChangeError,
    Failure,
    unexpected_changes,
    with_profile,
)
from custom_components.unifi_port_profile.const import DOMAIN
from custom_components.unifi_port_profile.models import PortRef
from custom_components.unifi_port_profile.policy import Endpoint, Protection

from .conftest import PORT_2, PORT_3, PORT_4, state
from .fake_controller import (
    CONTROLLER_ID,
    PROFILE_ALL,
    PROFILE_GUEST,
    PROFILE_IOT,
    SWITCH_ID,
    SWITCH_MAC,
    FakeController,
    Fault,
)
from .flows import TRANSLATIONS
from .test_select import entity_state, load, set_ports

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes", "addresses"
)

ALLOWED = [PROFILE_ALL, PROFILE_IOT]
REF_2 = PortRef(SWITCH_MAC, 2)


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll without pauses, and give up soon."""
    monkeypatch.setattr(change, "POLL_INTERVAL", 0)
    monkeypatch.setattr(change, "VERIFY_TIMEOUT", 0.3)
    monkeypatch.setattr(change, "READY_TIMEOUT", 0.3)


async def select(hass: HomeAssistant, option: str, port: str = PORT_2) -> None:
    """Select a profile like a user."""
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_state(hass, port).entity_id, "option": option},
        blocking=True,
    )


async def refuse(
    hass: HomeAssistant, key: str, option: str = "IoT", port: str = PORT_2
) -> HomeAssistantError:
    """Select a profile and expect a translated error."""
    with pytest.raises(HomeAssistantError) as error:
        await select(hass, option, port)
    assert error.value.translation_key == key
    return error.value


async def until(condition: Callable[[], bool]) -> None:
    """Let other tasks run until something happened."""
    async with asyncio.timeout(10):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0)


async def test_change(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Only the profile of the port differs in the only request."""
    await load(hass, entry)
    before = deepcopy(controller.switch["port_overrides"])
    await select(hass, "IoT")

    expected = deepcopy(before)
    expected[0]["portconf_id"] = PROFILE_IOT
    assert len(controller.writes) == 1
    write = controller.writes[0]
    assert write.method == "PUT"
    assert write.path.endswith(f"/api/s/default/rest/device/{SWITCH_ID}")
    assert write.body == {"port_overrides": expected}
    assert controller.switch["port_overrides"] == expected
    assert entity_state(hass).state == "IoT"
    assert controller.logins == 1


async def test_port_without_override(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    addresses: dict[Endpoint, frozenset[str]],
) -> None:
    """A port without settings gets a new entry, all others are kept."""
    controller.clients[0]["sw_port"] = 1
    set_ports(hass, entry, {PORT_4: ALLOWED})
    await load(hass, entry)
    before = deepcopy(controller.switch["port_overrides"])
    await select(hass, "IoT", PORT_4)
    assert controller.writes[0].body["port_overrides"] == [
        *before,
        {"port_idx": 4, "portconf_id": PROFILE_IOT},
    ]


async def test_profile_already_assigned(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Nothing is written if there is nothing to change."""
    await load(hass, entry)
    await select(hass, "All")
    # Changed elsewhere to what is requested now
    controller.switch["port_overrides"][0]["portconf_id"] = PROFILE_IOT
    await select(hass, "IoT")
    assert controller.writes == []
    assert entity_state(hass).state == "IoT"


def _uplink(controller: FakeController) -> None:
    controller.switch["port_table"][1]["is_uplink"] = True


def _unknown_role(controller: FakeController) -> None:
    del controller.switch["port_table"][1]["is_uplink"]


def _aggregated(controller: FakeController) -> None:
    controller.switch["port_table"][1]["aggregated_by"] = 1


def _mirror(controller: FakeController) -> None:
    controller.switch["port_table"][1]["op_mode"] = "mirror"


def _device_behind(controller: FakeController) -> None:
    controller.switch["downlink_table"] = [{"mac": "02:00:00:00:00:50", "port_idx": 2}]


def _device_without_port(controller: FakeController) -> None:
    controller.switch["downlink_table"] = [{"mac": "02:00:00:00:00:50"}]


def _management(controller: FakeController) -> None:
    controller.clients[0]["sw_port"] = 2


def _unknown_management(controller: FakeController) -> None:
    controller.clients.clear()


def _neighbor(controller: FakeController) -> None:
    controller.switch["lldp_table"] = [
        {"chassis_id": "02:00:00:00:00:50", "local_port_idx": 2}
    ]


def _direct_settings(controller: FakeController) -> None:
    controller.switch["port_overrides"][0]["native_networkconf_id"] = "x"


@pytest.mark.parametrize(
    ("prepare", "protection"),
    [
        (_uplink, Protection.UPLINK),
        (_unknown_role, Protection.UNKNOWN_ROLE),
        (_aggregated, Protection.AGGREGATED),
        (_mirror, Protection.OPERATION_MODE),
        (_device_behind, Protection.UNIFI_DEVICE),
        (_device_without_port, Protection.UNKNOWN_TOPOLOGY),
        (_management, Protection.MANAGEMENT),
        (_unknown_management, Protection.UNKNOWN_MANAGEMENT),
        (_neighbor, Protection.FOREIGN_NEIGHBOR),
        (_direct_settings, Protection.DIRECT_SETTINGS),
    ],
)
async def test_protected_after_the_last_poll(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    prepare: Callable[[FakeController], None],
    protection: Protection,
) -> None:
    """The rules apply to the state right before the change."""
    await load(hass, entry)
    prepare(controller)
    await refuse(hass, f"protected_{protection}")
    assert controller.writes == []


def _deleted_profile(controller: FakeController) -> None:
    del controller.profiles[1]


def _repeated_profile(controller: FakeController) -> None:
    controller.profiles.append(controller.profiles[1])


def _offline(controller: FakeController) -> None:
    controller.switch["state"] = 0


def _busy(controller: FakeController) -> None:
    controller.switch["state"] = 5


def _other_controller(controller: FakeController) -> None:
    controller.controller_id = "other"


def _changed_elsewhere(controller: FakeController) -> None:
    controller.switch["port_overrides"][0]["portconf_id"] = PROFILE_GUEST


def _switch_gone(controller: FakeController) -> None:
    controller.devices.pop()


def _switch_twice(controller: FakeController) -> None:
    controller.devices.append(controller.switch | {"_id": "other"})


def _no_switch(controller: FakeController) -> None:
    controller.switch["type"] = "udm"


def _port_gone(controller: FakeController) -> None:
    del controller.switch["port_table"][1]


def _port_twice(controller: FakeController) -> None:
    controller.switch["port_overrides"].append({"port_idx": 2})


def _no_overrides(controller: FakeController) -> None:
    controller.switch["port_overrides"] = None


def _unknown_entry(controller: FakeController) -> None:
    controller.switch["port_overrides"].append({"name": "x"})


def _malformed_entry(controller: FakeController) -> None:
    controller.switch["port_overrides"].append("x")


def _boolean_index(controller: FakeController) -> None:
    controller.switch["port_overrides"].append({"port_idx": True})


@pytest.mark.parametrize(
    ("prepare", "failure"),
    [
        (_deleted_profile, Failure.PROFILE_MISSING),
        (_repeated_profile, Failure.PROFILE_MISSING),
        (_offline, Failure.SWITCH_OFFLINE),
        (_busy, Failure.BUSY),
        (_other_controller, Failure.DIFFERENT_CONTROLLER),
        (_changed_elsewhere, Failure.CONFLICT),
        (_switch_gone, Failure.PORT_MISSING),
        (_switch_twice, Failure.PORT_MISSING),
        (_no_switch, Failure.PORT_MISSING),
        (_port_gone, Failure.PORT_MISSING),
        (_port_twice, Failure.PORT_MISSING),
        (_no_overrides, Failure.PORT_MISSING),
        (_unknown_entry, Failure.PORT_MISSING),
        (_malformed_entry, Failure.PORT_MISSING),
        (_boolean_index, Failure.PORT_MISSING),
    ],
)
async def test_refused_before_writing(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    prepare: Callable[[FakeController], None],
    failure: Failure,
) -> None:
    """Whatever is not clear leads to no change."""
    await load(hass, entry)
    prepare(controller)
    await refuse(hass, f"change_{failure}")
    assert controller.writes == []


@pytest.mark.parametrize(
    "path", ["/stat/sysinfo", "/rest/portconf", "/stat/sta", "/stat/device"]
)
async def test_failed_read(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController, path: str
) -> None:
    """Old data never replaces a failed read."""
    await load(hass, entry)
    controller.fail_next("GET", path, Fault.UNAVAILABLE)
    await refuse(hass, "change_cannot_read")
    assert controller.writes == []


async def test_not_allowed_profile(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """A profile that is only shown because it is current cannot be assigned."""
    await load(hass, entry)
    changer = entry.runtime_data.changer
    with pytest.raises(ChangeError) as error:
        await changer.async_set_profile(REF_2, PROFILE_GUEST)
    assert error.value.failure is Failure.NOT_ALLOWED
    assert controller.writes == []


async def test_busy_switch_gets_ready(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A change waits until the switch finished the previous one."""
    monkeypatch.setattr(change, "READY_TIMEOUT", 20)
    await load(hass, entry)
    controller.switch["state"] = 5
    reads = 0
    original = entry.runtime_data.api.async_get_raw_devices

    async def read() -> list[dict[str, Any]]:
        nonlocal reads
        reads += 1
        if reads == 3:
            controller.switch["state"] = 1
        result: list[dict[str, Any]] = await original()
        return result

    monkeypatch.setattr(entry.runtime_data.api, "async_get_raw_devices", read)
    await select(hass, "IoT")
    assert len(controller.writes) == 1


@pytest.mark.parametrize("fault", [Fault.DROP_AFTER])
async def test_lost_answer_of_a_successful_write(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    fault: Fault,
) -> None:
    """Reading back clarifies the outcome, nothing is repeated."""
    await load(hass, entry)
    controller.fail_next("PUT", SWITCH_ID, fault)
    await select(hass, "IoT")
    assert len(controller.writes) == 1
    assert entity_state(hass).state == "IoT"


@pytest.mark.parametrize(
    ("fault", "failure"),
    [
        (Fault.DROP_BEFORE, Failure.UNCONFIRMED),
        (Fault.UNAVAILABLE, Failure.UNCONFIRMED),
        (Fault.INVALID_JSON, Failure.UNCONFIRMED),
    ],
)
async def test_lost_write(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    fault: Fault,
    failure: Failure,
) -> None:
    """A write without effect is neither repeated nor shown as successful."""
    await load(hass, entry)
    controller.fail_next("PUT", SWITCH_ID, fault)
    await refuse(hass, f"change_{failure}")
    assert len(controller.writes) == 1
    assert entity_state(hass).state == "All"


async def test_expired_session_does_not_repeat_the_write(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The library logs in again, but its second attempt is stopped."""
    await load(hass, entry)
    api = entry.runtime_data.api
    original = api.async_set_port_overrides

    async def write(*args: Any) -> None:
        controller.expire_sessions()
        await original(*args)

    monkeypatch.setattr(api, "async_set_port_overrides", write)
    await refuse(hass, "change_unconfirmed")
    assert len(controller.writes) == 1
    assert controller.logins == 2
    assert entity_state(hass).state == "All"


async def test_no_permission(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """A read-only account is told so."""
    controller.read_only = True
    await load(hass, entry)
    await refuse(hass, "change_no_permission")
    assert len(controller.writes) == 1
    assert entity_state(hass).state == "All"


async def test_rejected(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An error of the controller is told apart from a missing answer."""
    await load(hass, entry)
    original = controller._write_device
    monkeypatch.setattr(
        controller, "_write_device", lambda _, body: original("unknown", body)
    )
    await refuse(hass, "change_rejected")
    assert len(controller.writes) == 1


async def test_not_sent(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the request never left, the outcome is certain."""
    await load(hass, entry)
    api = entry.runtime_data.api

    async def fail(request: Any) -> None:
        raise TimeoutError

    original = api._controller.request
    monkeypatch.setattr(
        api._controller,
        "request",
        lambda request: (fail if request.method == "put" else original)(request),
    )
    await refuse(hass, "change_not_sent")
    assert controller.writes == []


async def test_outage_after_the_write(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Without a way to check, the outcome is reported as unknown."""
    await load(hass, entry)

    def outage(controller: FakeController) -> None:
        controller.fail_next("GET", "/stat/device", *[Fault.UNAVAILABLE] * 10000)

    controller.before_write = outage
    await refuse(hass, "change_unconfirmed")
    assert len(controller.writes) == 1
    assert entity_state(hass).state == "unavailable"


async def test_recovery_while_verifying(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A short outage does not turn a success into a failure."""
    monkeypatch.setattr(change, "VERIFY_TIMEOUT", 20)
    await load(hass, entry)

    def outage(controller: FakeController) -> None:
        controller.fail_next("GET", "/stat/device", *[Fault.UNAVAILABLE] * 3)

    controller.before_write = outage
    await select(hass, "IoT")
    assert entity_state(hass).state == "IoT"


async def test_port_table_that_lags_behind(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """The configuration counts, the port table follows later."""
    await load(hass, entry)
    controller.auto_converge = False
    await select(hass, "IoT")
    assert controller.switch["port_table"][1]["portconf_id"] == PROFILE_ALL
    assert entity_state(hass).state == "IoT"


async def test_overwritten_by_another_writer(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If somebody else was later, their profile stays and is shown."""
    await load(hass, entry)
    original = controller._write_device

    def write(device_id: str, body: Any) -> Any:
        result = original(device_id, body)
        _changed_elsewhere(controller)
        return result

    monkeypatch.setattr(controller, "_write_device", write)
    await refuse(hass, "change_overwritten")
    assert len(controller.writes) == 1
    assert entity_state(hass).state == "Guest"


async def test_unexpected_changes_are_reported(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Changes to other ports are neither hidden nor reverted."""
    await load(hass, entry)
    original = controller._write_device

    def write(device_id: str, body: Any) -> Any:
        result = original(device_id, body)
        del controller.switch["port_overrides"][1]["native_networkconf_id"]
        return result

    monkeypatch.setattr(controller, "_write_device", write)
    error = await refuse(hass, "change_unexpected_changes")
    assert error.translation_placeholders == {"ports": "3"}
    assert len(controller.writes) == 1
    assert entity_state(hass).state == "IoT"
    assert "same time: 3" in caplog.text


async def test_change_between_read_and_write_is_lost(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Document the remaining race: the controller offers no way to prevent it."""
    await load(hass, entry)

    def rename(controller: FakeController) -> None:
        controller.switch["port_overrides"][1]["name"] = "New name"

    controller.before_write = rename
    await select(hass, "IoT")
    assert "name" not in controller.switch["port_overrides"][1]


async def test_concurrent_changes(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Changes to one switch wait for each other, so none is lost."""
    controller.clients[0]["sw_port"] = 1
    set_ports(hass, entry, {PORT_2: ALLOWED, PORT_4: ALLOWED})
    await load(hass, entry)
    await asyncio.gather(select(hass, "IoT"), select(hass, "IoT", PORT_4))
    profiles = {
        item["port_idx"]: item.get("portconf_id")
        for item in controller.switch["port_overrides"]
    }
    assert profiles == {2: PROFILE_IOT, 3: None, 4: PROFILE_IOT}
    assert len(controller.writes) == 2


async def test_lock_is_per_switch(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Waiting is limited, other switches are not affected, locks disappear."""
    await load(hass, entry)
    monkeypatch.setattr(change, "LOCK_TIMEOUT", 0.01)
    lock = change._async_get_lock(hass, SWITCH_MAC)
    assert change._async_get_lock(hass, SWITCH_MAC) is lock
    async with lock:
        await refuse(hass, "change_busy")
        assert not change._async_get_lock(hass, "02:00:00:00:00:77").locked()
    assert controller.writes == []
    await select(hass, "IoT")
    del lock
    # The traceback of the refused change still refers to it
    gc.collect()
    assert len(hass.data[change._LOCKS]) == 0


async def test_cancelled_caller(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """A change that was sent is verified even if nobody waits for it."""
    await load(hass, entry)
    sent = asyncio.Event()
    controller.before_write = lambda _: sent.set()
    task = asyncio.create_task(select(hass, "IoT"))
    await sent.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done()
    assert len(controller.writes) == 1
    assert entity_state(hass).state == "IoT"


async def test_cancelled_change(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """When Home Assistant stops, the lock is released and nothing is repeated."""
    await load(hass, entry)
    changer = entry.runtime_data.changer
    sent = asyncio.Event()
    controller.before_write = lambda _: sent.set()
    task = asyncio.create_task(changer.async_set_profile(REF_2, PROFILE_IOT))
    await sent.wait()
    next(iter(changer._tasks)).cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not changer._tasks
    assert not change._async_get_lock(hass, SWITCH_MAC).locked()
    assert len(controller.writes) == 1


async def test_unload_waits_for_a_change(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The session lives until the outcome is known."""
    await load(hass, entry)
    sent = asyncio.Event()
    controller.before_write = lambda _: sent.set()
    task = asyncio.create_task(
        entry.runtime_data.changer.async_set_profile(REF_2, PROFILE_IOT)
    )
    await sent.wait()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert state(entry) is ConfigEntryState.NOT_LOADED
    assert task.done()
    await task
    assert controller.switch["port_overrides"][0]["portconf_id"] == PROFILE_IOT
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_failed_unload(
    hass: HomeAssistant, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If entities stay, so does everything they need."""
    await load(hass, entry)

    async def fail(*args: Any) -> bool:
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", fail)
    assert not await hass.config_entries.async_unload(entry.entry_id)
    monkeypatch.undo()


async def test_direct_settings_stay_untouched(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """A port that is only displayed cannot be changed."""
    set_ports(hass, entry, {PORT_3: ALLOWED})
    await load(hass, entry)
    await refuse(hass, "protected_direct_settings", port=PORT_3)
    assert controller.writes == []


async def test_removed_profile_in_the_port_table(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """An outdated port table does not count as success."""
    controller.auto_converge = False
    await load(hass, entry)
    del controller.switch["port_overrides"][0]
    await select(hass, "All")
    assert len(controller.writes) == 1
    assert {"port_idx": 2, "portconf_id": PROFILE_ALL} in controller.switch[
        "port_overrides"
    ]


@pytest.mark.parametrize("problem", ["options", "unload", "stopping", "stopped"])
async def test_waiting_change_is_dropped(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    problem: str,
) -> None:
    """Changes that were not sent do not survive new options or a shutdown."""
    await load(hass, entry)
    changer = entry.runtime_data.changer
    async with change._async_get_lock(hass, SWITCH_MAC):
        task = asyncio.create_task(changer.async_set_profile(REF_2, PROFILE_IOT))
        await until(lambda: bool(changer._tasks))
        if problem == "options":
            set_ports(hass, entry, {PORT_2: [PROFILE_ALL]})
        elif problem == "unload":
            unload = asyncio.create_task(changer.async_close())
            await asyncio.sleep(0)
        else:
            hass.set_state(CoreState[problem])
    with pytest.raises(ChangeError) as error:
        await task
    hass.set_state(CoreState.running)
    expected = Failure.NOT_ALLOWED if problem == "options" else Failure.CLOSING
    assert error.value.failure is expected
    assert controller.writes == []
    if problem == "unload":
        await unload


async def test_options_changed_while_reading(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last check is made right before sending."""
    await load(hass, entry)
    original = entry.runtime_data.api.async_get_raw_devices

    async def read() -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = await original()
        set_ports(hass, entry, {PORT_2: [PROFILE_ALL]})
        return result

    monkeypatch.setattr(entry.runtime_data.api, "async_get_raw_devices", read)
    await refuse(hass, "change_closing")
    assert controller.writes == []


async def test_external_change_while_waiting(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """A poll in between does not hide a conflict."""
    await load(hass, entry)
    changer = entry.runtime_data.changer
    async with change._async_get_lock(hass, SWITCH_MAC):
        task = asyncio.create_task(changer.async_set_profile(REF_2, PROFILE_IOT))
        await until(lambda: bool(changer._tasks))
        _changed_elsewhere(controller)
        await entry.runtime_data.async_refresh()
        assert entity_state(hass).state == "Guest"
    with pytest.raises(ChangeError) as error:
        await task
    assert error.value.failure is Failure.CONFLICT
    assert controller.writes == []


async def test_own_changes_are_no_conflict(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Several requests for one port are carried out in order."""
    set_ports(hass, entry, {PORT_2: [*ALLOWED, PROFILE_GUEST]})
    await load(hass, entry)
    await asyncio.gather(select(hass, "IoT"), select(hass, "Guest"))
    assert len(controller.writes) == 2
    assert entity_state(hass).state == "Guest"


async def test_request_during_the_final_refresh(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A change that is confirmed but not shown yet is no conflict either."""
    set_ports(hass, entry, {PORT_2: [*ALLOWED, PROFILE_GUEST]})
    await load(hass, entry)
    coordinator = entry.runtime_data
    original = coordinator.async_refresh
    refreshing, proceed = asyncio.Event(), asyncio.Event()

    async def refresh() -> None:
        refreshing.set()
        await proceed.wait()
        await original()

    monkeypatch.setattr(coordinator, "async_refresh", refresh)
    first = asyncio.create_task(select(hass, "IoT"))
    await refreshing.wait()
    assert entity_state(hass).state == "All"
    second = asyncio.create_task(select(hass, "Guest"))
    await until(lambda: len(coordinator.changer._tasks) == 2)
    proceed.set()
    await asyncio.gather(first, second)
    assert entity_state(hass).state == "Guest"
    assert not coordinator.changer._confirmed


async def test_lock_is_shared_between_entries(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Two entries that reach the same switch do not overwrite each other."""
    controller.sites["abc"] = "Other"
    controller.clients[0]["sw_port"] = 1
    other = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{CONTROLLER_ID}_abc",
        data=entry.data | {"site": "abc"},
        options=entry.options | {"ports": {PORT_4: ALLOWED}},
    )
    other.add_to_hass(hass)
    await load(hass, entry)
    assert state(other) is ConfigEntryState.LOADED
    await asyncio.gather(
        entry.runtime_data.changer.async_set_profile(REF_2, PROFILE_IOT),
        other.runtime_data.changer.async_set_profile(
            PortRef(SWITCH_MAC, 4), PROFILE_IOT
        ),
    )
    profiles = {
        item["port_idx"]: item.get("portconf_id")
        for item in controller.switch["port_overrides"]
    }
    assert profiles == {2: PROFILE_IOT, 3: None, 4: PROFILE_IOT}


async def test_renamed_profile(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """The user chose a name, which has to mean the same as before."""
    await load(hass, entry)
    controller.profiles[1]["name"] = "Printers"
    await refuse(hass, "change_profile_renamed")
    assert controller.writes == []
    assert "Printers" in entity_state(hass).attributes["options"]


async def test_unknown_port_or_profile(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """What is not shown cannot be chosen."""
    await load(hass, entry)
    changer = entry.runtime_data.changer
    with pytest.raises(ChangeError) as error:
        await changer.async_set_profile(PortRef(SWITCH_MAC, 9), PROFILE_IOT)
    assert error.value.failure is Failure.PORT_MISSING
    with pytest.raises(ChangeError) as error:
        await changer.async_set_profile(REF_2, "unknown")
    assert error.value.failure is Failure.PROFILE_MISSING


async def test_invalid_payload(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The library mistakes this refusal for a login problem."""
    await load(hass, entry)
    monkeypatch.setattr(
        controller,
        "_write_device",
        lambda *_: controller._error("api.err.Invalid", 400),
    )
    await refuse(hass, "change_rejected")
    assert len(controller.writes) == 1
    assert not list(entry.async_get_active_flows(hass, {"reauth"}))


async def test_unexpected_answer(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An answer nobody understands does not say that nothing happened."""
    await load(hass, entry)
    monkeypatch.setattr(controller, "_write_device", lambda *_: web.json_response([]))
    await refuse(hass, "change_unconfirmed")


async def test_redirect_does_not_repeat_the_write(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A redirect would send the change again."""
    await load(hass, entry)
    monkeypatch.setattr(
        controller,
        "_write_device",
        lambda *_: web.Response(status=307, headers={"Location": "/elsewhere"}),
    )
    await refuse(hass, "change_unconfirmed")
    assert len(controller.writes) == 1


@pytest.mark.parametrize("applied", [True, False])
async def test_timeout_of_the_write(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
    applied: bool,
) -> None:
    """A write without an answer is read back, not repeated."""
    await load(hass, entry)
    api = entry.runtime_data.api
    original = api._controller.request

    async def request(request: Any) -> Any:
        if request.method != "put":
            return await original(request)
        if not applied:
            controller.fail_next("PUT", SWITCH_ID, Fault.DROP_BEFORE)
        with contextlib.suppress(aiounifi.RequestError):
            await original(request)
        raise TimeoutError

    monkeypatch.setattr(api._controller, "request", request)
    if applied:
        await select(hass, "IoT")
    else:
        await refuse(hass, "change_unconfirmed")
    assert len(controller.writes) == 1


async def test_login_lock_during_a_change(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refresh after a change respects the lock."""
    await load(hass, entry)
    controller.expire_sessions()
    controller.rate_limited = True
    await refuse(hass, "change_cannot_read")
    assert controller.logins == 2
    requests = len(controller.requests)
    await entry.runtime_data.async_refresh()
    assert len(controller.requests) == requests
    # The remaining time, so that further refreshes do not extend the pause
    monkeypatch.setattr(api_module, "monotonic", lambda: monotonic() + 600)
    await entry.runtime_data.async_refresh()
    assert 290 < entry.runtime_data.last_exception.retry_after <= 302
    assert len(controller.requests) == requests
    controller.rate_limited = False
    monkeypatch.setattr(api_module, "monotonic", lambda: monotonic() + 902)
    entry.runtime_data.api._controller.connectivity._last_relogin = None
    await entry.runtime_data.async_refresh()
    assert entity_state(hass).state == "All"


async def test_failure_after_the_caller_left(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    controller: FakeController,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The failure is logged once, without internals of the controller."""
    await load(hass, entry)
    controller.fail_next("PUT", SWITCH_ID, Fault.DROP_BEFORE)
    changer = entry.runtime_data.changer
    task = asyncio.create_task(changer.async_set_profile(REF_2, PROFILE_IOT))
    await until(lambda: bool(controller.writes))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done()
    assert "failed after its caller was cancelled: unconfirmed" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_with_profile_copies() -> None:
    """The original stays available for the comparison, order is kept."""
    before: list[dict[str, Any]] = [
        {"port_idx": 3, "a": [""]},
        {"port_idx": 2, "b": None},
    ]
    result = with_profile(before, 3, "new")
    assert result == [
        {"port_idx": 3, "a": [""], "portconf_id": "new"},
        {"port_idx": 2, "b": None},
    ]
    assert before == [{"port_idx": 3, "a": [""]}, {"port_idx": 2, "b": None}]
    assert result[0]["a"] is not before[0]["a"]


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        ([{"port_idx": 2, "name": "a", "portconf_id": "y"}, {"port_idx": 3}], ""),
        (
            [
                {"port_idx": 3},
                {"port_idx": 2, "name": "a", "portconf_id": "y", "added": 1},
            ],
            "",
        ),
        ([{"port_idx": 2, "portconf_id": "y"}, {"port_idx": 3}], "2"),
        ([{"port_idx": 2, "name": "b"}, {"port_idx": 3, "added": 1}], "2, 3"),
        ([{"port_idx": 4}], "2, 3, 4"),
    ],
)
def test_unexpected_changes(after: list[dict[str, Any]], expected: str) -> None:
    """The order does not matter, lost and changed settings do."""
    before: list[dict[str, Any]] = [
        {"port_idx": 2, "name": "a", "portconf_id": "x"},
        {"port_idx": 3},
    ]
    assert unexpected_changes(before, after, REF_2) == expected


def test_every_outcome_is_explained() -> None:
    """All reasons have a text in all languages."""
    keys = {f"change_{failure}" for failure in Failure} - {"change_protected"}
    keys |= {f"protected_{protection}" for protection in Protection}
    for language in TRANSLATIONS.values():
        assert keys <= set(language["exceptions"])
