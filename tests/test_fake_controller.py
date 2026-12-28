"""Tests that the simulator has the write behavior the design relies on.

They send aiounifi requests directly, the integration cannot write yet.
"""

from collections.abc import AsyncGenerator
from copy import deepcopy
from typing import Any

import aiohttp
import aiounifi
import pytest
from aiounifi.controller import Controller
from aiounifi.models.api import ApiRequest
from aiounifi.models.configuration import Configuration

from custom_components.unifi_port_profile.tls import create_pinned_context

from .conftest import Identity
from .fake_controller import (
    PASSWORD,
    PROFILE_IOT,
    SWITCH_ID,
    USERNAME,
    FakeController,
    Fault,
)


@pytest.fixture
async def client(
    address: tuple[str, int], identity: Identity
) -> AsyncGenerator[Controller]:
    """Return a logged in aiounifi controller."""
    host, port = address
    async with aiohttp.ClientSession(
        cookie_jar=aiohttp.CookieJar(unsafe=True)
    ) as session:
        result = Controller(
            Configuration(
                session,
                host,
                port=port,
                username=USERNAME,
                password=PASSWORD,
                ssl_context=create_pinned_context(identity.pem),
            )
        )
        await result.login()
        yield result


def put(overrides: list[dict[str, Any]]) -> ApiRequest:
    """Return a request that writes port overrides."""
    return ApiRequest("put", f"/rest/device/{SWITCH_ID}", {"port_overrides": overrides})


async def test_put_replaces_the_whole_list(
    client: Controller, controller: FakeController
) -> None:
    """Ports missing from the list lose their settings, nothing is merged."""
    entry = {"port_idx": 4, "portconf_id": PROFILE_IOT}
    await client.request(put([entry]))
    assert controller.switch["port_overrides"] == [entry]
    assert controller.switch["name"] == "Synthetic Switch"


async def test_round_trip_keeps_every_value(
    client: Controller, controller: FakeController
) -> None:
    """Aiounifi passes empty strings, false, null and unknown fields through."""
    before = deepcopy(controller.switch["port_overrides"])
    response = await client.request(ApiRequest("get", "/stat/device"))
    raw = next(d for d in response["data"] if d["_id"] == SWITCH_ID)
    await client.request(put(raw["port_overrides"]))
    assert controller.writes[-1].body == {"port_overrides": before}
    assert controller.switch["port_overrides"] == before


async def test_aiounifi_repeats_a_put_after_401(
    client: Controller, controller: FakeController
) -> None:
    """Document the replay the write path has to prevent."""
    controller.expire_sessions()
    await client.request(put([]))
    assert len(controller.writes) == 2


async def test_replay_can_be_prevented(
    client: Controller, controller: FakeController
) -> None:
    """The public ``can_retry_login`` attribute stops the replay."""
    client.connectivity.can_retry_login = False
    controller.expire_sessions()
    with pytest.raises(aiounifi.LoginRequired):
        await client.request(put([]))
    assert len(controller.writes) == 1


async def test_aiohttp_repeats_a_put_after_disconnect(
    client: Controller, controller: FakeController
) -> None:
    """Document the replay below aiounifi that the guard has to prevent."""
    controller.fail_next("PUT", SWITCH_ID, Fault.DROP_AFTER)
    await client.request(put([]))
    assert len(controller.writes) == 2


async def test_read_only_account_cannot_write(
    client: Controller, controller: FakeController
) -> None:
    """A read-only account changes nothing."""
    controller.read_only = True
    before = deepcopy(controller.switch)
    with pytest.raises(aiounifi.Forbidden):
        await client.request(put([]))
    assert controller.switch == before


async def test_external_writer_and_convergence(
    client: Controller, controller: FakeController
) -> None:
    """Another writer can be simulated, and the port table can lag behind."""

    def other_writer(fake: FakeController) -> None:
        fake.switch["port_overrides"].append({"port_idx": 4, "name": "Other"})

    controller.before_write = other_writer
    controller.auto_converge = False
    await client.request(put([{"port_idx": 2, "portconf_id": PROFILE_IOT}]))

    # The change of the other writer is lost, which is the documented race
    assert len(controller.switch["port_overrides"]) == 1
    assert controller.switch["port_table"][1]["portconf_id"] != PROFILE_IOT
    controller.converge()
    assert controller.switch["port_table"][1]["portconf_id"] == PROFILE_IOT
