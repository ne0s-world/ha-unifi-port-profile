"""Tests that no changing request is sent unintentionally or twice."""

import asyncio
from collections.abc import AsyncGenerator

import aiohttp
import aiounifi
import pytest
from aiounifi.controller import Controller
from aiounifi.models.api import ApiRequest
from aiounifi.models.configuration import Configuration

from custom_components.unifi_port_profile.guard import (
    permit_single_write,
    session_options,
)
from custom_components.unifi_port_profile.tls import create_pinned_context

from .conftest import Identity
from .fake_controller import PASSWORD, SWITCH_ID, USERNAME, FakeController, Fault


@pytest.fixture
async def client(
    address: tuple[str, int], identity: Identity
) -> AsyncGenerator[Controller]:
    """Return a logged in aiounifi controller on a guarded session."""
    host, port = address
    async with aiohttp.ClientSession(**session_options()) as session:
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


PUT = ApiRequest("put", f"/rest/device/{SWITCH_ID}", {"port_overrides": []})


@pytest.mark.parametrize("method", ["put", "post", "delete", "patch"])
async def test_changes_need_a_permit(
    client: Controller, controller: FakeController, method: str
) -> None:
    """Without a permit nothing leaves the process, reads keep working."""
    with pytest.raises(aiounifi.RequestError):
        await client.request(ApiRequest(method, "/cmd/devmgr", {}))
    assert controller.writes == []
    assert await client.request(ApiRequest("get", "/stat/device"))


async def test_permit_allows_one_write(
    client: Controller, controller: FakeController
) -> None:
    """A permit is used up by one request and ends with its block."""
    with permit_single_write() as permit:
        used_before = permit.used
        await client.request(PUT)
        assert (used_before, permit.used) == (False, True)
        with pytest.raises(aiounifi.RequestError):
            await client.request(PUT)
    with pytest.raises(aiounifi.RequestError):
        await client.request(PUT)
    assert len(controller.writes) == 1


@pytest.mark.parametrize(
    ("fault", "applied"), [(Fault.DROP_BEFORE, False), (Fault.DROP_AFTER, True)]
)
async def test_disconnect_does_not_repeat_the_write(
    client: Controller,
    controller: FakeController,
    fault: Fault,
    applied: bool,
) -> None:
    """The write is sent once, and the error does not tell if it took effect."""
    controller.fail_next("PUT", SWITCH_ID, fault)
    with permit_single_write() as permit, pytest.raises(aiounifi.RequestError):
        await client.request(PUT)
    assert permit.used
    assert len(controller.writes) == 1
    assert (controller.switch["port_overrides"] == []) is applied


async def test_expired_session_does_not_repeat_the_write(
    client: Controller, controller: FakeController
) -> None:
    """The replay of aiounifi after a new login is stopped."""
    controller.expire_sessions()
    with permit_single_write(), pytest.raises(aiounifi.RequestError):
        await client.request(PUT)
    assert len(controller.writes) == 1
    assert controller.switch["port_overrides"] != []


async def test_parallel_tasks_do_not_share_permits(
    client: Controller, controller: FakeController
) -> None:
    """A write without permit fails while another task holds one."""
    holding = asyncio.Event()
    done = asyncio.Event()

    async def holder() -> None:
        with permit_single_write():
            holding.set()
            await done.wait()

    async def intruder() -> None:
        await holding.wait()
        with pytest.raises(aiounifi.RequestError):
            await client.request(PUT)
        done.set()

    async with asyncio.timeout(5):
        await asyncio.gather(holder(), intruder())
    assert controller.writes == []
