"""Tests for certificate pinning."""

import asyncio
import hashlib
import ssl
from unittest.mock import MagicMock, patch

import pytest

from custom_components.unifi_port_profile.errors import (
    CannotConnectError,
    CertificateError,
)
from custom_components.unifi_port_profile.tls import (
    ServerCertificate,
    async_fetch_certificate,
    create_pinned_context,
)

from .conftest import Identity
from .fake_controller import FakeController


async def test_fetch_certificate(
    address: tuple[str, int], identity: Identity, controller: FakeController
) -> None:
    """The presented certificate is returned without sending a request."""
    certificate = await async_fetch_certificate(*address)

    der = ssl.PEM_cert_to_DER_cert(identity.pem)
    assert ssl.PEM_cert_to_DER_cert(certificate.pem) == der
    assert certificate.fingerprint.replace(":", "") == (
        hashlib.sha256(der).hexdigest().upper()
    )
    assert controller.requests == []


async def test_fetch_from_closed_port(socket_enabled: None) -> None:
    """A refused connection is a connection error."""
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    with pytest.raises(CannotConnectError):
        await async_fetch_certificate("127.0.0.1", port)


async def test_fetch_without_certificate() -> None:
    """A server without a certificate cannot be pinned."""
    writer = MagicMock()
    writer.get_extra_info.return_value.getpeercert.return_value = None
    with (
        patch("asyncio.open_connection", return_value=(MagicMock(), writer)),
        pytest.raises(CertificateError),
    ):
        await async_fetch_certificate("192.0.2.1", 443)
    writer.transport.abort.assert_called_once()


def test_pinned_context_verifies(identity: Identity) -> None:
    """Pinning keeps verification on and trusts a single certificate."""
    context = create_pinned_context(identity.pem)
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.cert_store_stats()["x509"] == 1


@pytest.mark.parametrize("pem", ["not a certificate", ""])
def test_invalid_stored_certificate(pem: str) -> None:
    """Damaged data never results in a context with other trust."""
    with pytest.raises(CertificateError):
        create_pinned_context(pem)


def test_fingerprint_format(identity: Identity) -> None:
    """The fingerprint looks like the one browsers show."""
    parts = ServerCertificate(identity.pem).fingerprint.split(":")
    assert len(parts) == 32
    assert all(len(part) == 2 for part in parts)
