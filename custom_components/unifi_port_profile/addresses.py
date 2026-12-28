"""Finds the addresses of both ends of the connection to the controller."""

import asyncio
import ipaddress
import socket
from collections.abc import Mapping

from .policy import Endpoint

RESOLVE_TIMEOUT = 10

# Reserved for documentation, so never a real destination. Nothing is sent.
_ANY_REMOTE_ADDRESS = "192.0.2.1"


async def async_get_addresses(host: str) -> Mapping[Endpoint, frozenset[str]]:
    """Return the IPv4 addresses of Home Assistant and the controller.

    An endpoint without addresses cannot be located on a switch. Inside a
    container, Home Assistant only sees an address that no switch knows.
    """
    try:
        async with asyncio.timeout(RESOLVE_TIMEOUT):
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, None, family=socket.AF_INET, type=socket.SOCK_STREAM
            )
    except OSError:  # Includes the timeout
        infos = []
    controller = {str(info[4][0]) for info in infos}
    own = {
        address for remote in controller if (address := _source_address(remote))
    } or {address for address in [_source_address(_ANY_REMOTE_ADDRESS)] if address}

    if any(ipaddress.ip_address(address).is_loopback for address in controller):
        # Both run on this machine, which the network knows by another address
        address = _source_address(_ANY_REMOTE_ADDRESS)
        own = controller = {address} if address else set()
    return {
        Endpoint.HOME_ASSISTANT: frozenset(own),
        Endpoint.CONTROLLER: frozenset(controller),
    }


def _source_address(remote: str) -> str | None:
    """Return the local address used to reach a remote one.

    Connecting a UDP socket only selects the route.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        try:
            sock.connect((remote, 9))
        except OSError:
            return None
        return str(sock.getsockname()[0])
