"""Fixtures for the UniFi Port Profile tests."""

import asyncio
import ssl
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.unifi_port_profile import change, connection
from custom_components.unifi_port_profile.api import ConnectionSettings, UnifiApi
from custom_components.unifi_port_profile.const import DOMAIN
from custom_components.unifi_port_profile.guard import session_options
from custom_components.unifi_port_profile.policy import Endpoint
from custom_components.unifi_port_profile.tls import create_pinned_context

from .fake_controller import (
    CLIENT_IP,
    CONTROLLER_ID,
    GATEWAY_IP,
    PASSWORD,
    PROFILE_ALL,
    PROFILE_IOT,
    SWITCH_MAC,
    USERNAME,
    FakeController,
)

PORT_2 = f"{SWITCH_MAC}_2"
PORT_3 = f"{SWITCH_MAC}_3"
PORT_4 = f"{SWITCH_MAC}_4"
UNIQUE_ID = f"{CONTROLLER_ID}_default"


@dataclass(frozen=True)
class Identity:
    """A self-signed server identity."""

    pem: str
    context: ssl.SSLContext


def create_identity(directory: Path) -> Identity:
    """Create a self-signed certificate that does not name the server's address."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic.invalid")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    path = directory / "identity"
    path.write_bytes(
        pem
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(path)
    return Identity(pem=pem.decode(), context=context)


@pytest.fixture(scope="session")
def identity(tmp_path_factory: pytest.TempPathFactory) -> Identity:
    """Return the identity of the simulated controller."""
    return create_identity(tmp_path_factory.mktemp("identity"))


@pytest.fixture(scope="session")
def other_identity(tmp_path_factory: pytest.TempPathFactory) -> Identity:
    """Return the identity of a different server."""
    return create_identity(tmp_path_factory.mktemp("other"))


@pytest.fixture(params=[True, False], ids=["unifi_os", "classic"])
def controller(request: pytest.FixtureRequest) -> FakeController:
    """Return a simulated controller, once per supported platform."""
    return FakeController(unifi_os=request.param)


@pytest.fixture
async def address(
    socket_enabled: None, controller: FakeController, identity: Identity
) -> AsyncGenerator[tuple[str, int]]:
    """Run the controller and return its address."""
    server = controller.server()
    await server.start_server(ssl=identity.context)
    assert server.port is not None
    yield "127.0.0.1", server.port
    await server.close()


@pytest.fixture
def allow_rejected_handshakes(hass: HomeAssistant) -> None:
    """Let the simulator see connections that end during the handshake.

    It shares the event loop with Home Assistant, whose test fixture treats
    every unhandled error in the loop as a failure.
    """
    handler = hass.loop.get_exception_handler()
    assert handler is not None

    def handle(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if not context["message"].startswith(
            "Error on transport creation for incoming connection"
        ):
            handler(loop, context)

    hass.loop.set_exception_handler(handle)


@pytest.fixture
def addresses() -> Generator[dict[Endpoint, frozenset[str]]]:
    """Locate both ends. The simulated controller itself is on loopback."""
    result = {
        Endpoint.HOME_ASSISTANT: frozenset({CLIENT_IP}),
        Endpoint.CONTROLLER: frozenset({GATEWAY_IP}),
    }

    async def get(host: str) -> dict[Endpoint, frozenset[str]]:
        return result

    with (
        patch.object(connection, "async_get_addresses", get),
        patch.object(change, "async_get_addresses", get),
    ):
        yield result


@pytest.fixture
def credentials(address: tuple[str, int]) -> dict[str, Any]:
    """Return valid input for the connection form."""
    host, port = address
    return {"host": host, "port": port, "username": USERNAME, "password": PASSWORD}


@pytest.fixture
def entry(
    hass: HomeAssistant, credentials: dict[str, Any], identity: Identity
) -> MockConfigEntry:
    """Return an entry that is set up but not loaded."""
    result = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UNIQUE_ID,
        data=credentials | {"site": "default", "certificate": identity.pem},
        options={
            "ports": {PORT_2: [PROFILE_ALL, PROFILE_IOT]},
            "management": {},
            "released": [],
        },
    )
    result.add_to_hass(hass)
    return result


def state(entry: ConfigEntry) -> ConfigEntryState:
    """Return the current state, which type checkers assume to be constant."""
    return entry.state


async def wait_until(condition: Callable[[], object]) -> None:
    """Wait for something that arrives over the network."""
    async with asyncio.timeout(10):
        while not condition():  # noqa: ASYNC110 - nothing signals it
            await asyncio.sleep(0.01)


type ApiFactory = Callable[..., Awaitable[UnifiApi]]


@pytest.fixture
async def make_api(
    address: tuple[str, int], identity: Identity
) -> AsyncGenerator[ApiFactory]:
    """Return a factory for adapters connected to the controller."""
    sessions: list[aiohttp.ClientSession] = []

    async def factory(
        *, password: str = PASSWORD, ssl_context: ssl.SSLContext | None = None
    ) -> UnifiApi:
        session = aiohttp.ClientSession(**session_options())
        sessions.append(session)
        host, port = address
        return UnifiApi(
            session,
            ConnectionSettings(
                host=host, port=port, username=USERNAME, password=password
            ),
            ssl_context or create_pinned_context(identity.pem),
        )

    yield factory
    for session in sessions:
        await session.close()


@pytest.fixture
async def api(make_api: ApiFactory) -> UnifiApi:
    """Return a logged in adapter."""
    result = await make_api()
    await result.async_login()
    return result
