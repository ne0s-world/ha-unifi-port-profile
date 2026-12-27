"""Tests for finding the addresses of both ends of the connection."""

import socket
from collections.abc import Mapping
from unittest.mock import patch

import pytest

from custom_components.unifi_port_profile import addresses
from custom_components.unifi_port_profile.addresses import async_get_addresses
from custom_components.unifi_port_profile.policy import Endpoint

LAN = "192.0.2.10"


async def _get(
    routes: Mapping[str, str | None], resolved: list[str] | OSError
) -> Mapping[Endpoint, frozenset[str]]:
    """Look up with simulated name resolution and routing."""

    async def getaddrinfo(*args: object, **kwargs: object) -> list[object]:
        if isinstance(resolved, OSError):
            raise resolved
        return [(0, 0, 0, "", (address, 0)) for address in resolved]

    with (
        patch.object(addresses, "_source_address", routes.get),
        patch("asyncio.base_events.BaseEventLoop.getaddrinfo", getaddrinfo),
    ):
        return await async_get_addresses("controller.invalid")


async def test_different_machines() -> None:
    """The local address depends on the route to the controller."""
    result = await _get({"192.0.2.20": LAN, "192.0.2.1": "wrong"}, ["192.0.2.20"])
    assert result == {
        Endpoint.HOME_ASSISTANT: {LAN},
        Endpoint.CONTROLLER: {"192.0.2.20"},
    }


async def test_same_machine() -> None:
    """The loopback address is replaced by the one the network knows."""
    routes: dict[str, str | None] = {"127.0.0.1": "127.0.0.1", "192.0.2.1": LAN}
    result = await _get(routes, ["127.0.0.1"])
    assert result == dict.fromkeys(Endpoint, frozenset({LAN}))
    assert await _get({}, ["127.0.0.1"]) == dict.fromkeys(Endpoint, frozenset())


async def test_unresolved_controller() -> None:
    """Without an address the controller cannot be located."""
    result = await _get({"192.0.2.1": LAN}, OSError())
    assert result == {Endpoint.HOME_ASSISTANT: {LAN}, Endpoint.CONTROLLER: set()}


@pytest.mark.usefixtures("socket_enabled")
def test_source_address() -> None:
    """The operating system selects the address, without sending anything."""
    assert addresses._source_address("127.0.0.1") == "127.0.0.1"
    with patch.object(socket.socket, "connect", side_effect=OSError):
        assert addresses._source_address("127.0.0.1") is None
