"""TLS trust for controllers, including pinned self-signed certificates.

There is deliberately no way to turn verification off.
"""

import asyncio
import hashlib
import ssl
from dataclasses import dataclass

from .errors import CannotConnectError, CertificateError

FETCH_TIMEOUT = 10


@dataclass(frozen=True, slots=True)
class ServerCertificate:
    """The certificate a controller presents."""

    pem: str

    @property
    def fingerprint(self) -> str:
        """Return the SHA-256 fingerprint as browsers show it."""
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(self.pem)).hexdigest()
        return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2)).upper()


async def async_fetch_certificate(host: str, port: int) -> ServerCertificate:
    """Fetch the certificate without trusting it.

    Only the handshake is made, nothing is sent. The user has to compare the
    fingerprint before the certificate is stored.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        async with asyncio.timeout(FETCH_TIMEOUT):
            _, writer = await asyncio.open_connection(host, port, ssl=context)
            try:
                der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
            finally:
                writer.transport.abort()
    except (OSError, TimeoutError) as err:
        raise CannotConnectError("Could not read the server certificate") from err
    if not der:
        raise CertificateError("The server did not present a certificate")
    return ServerCertificate(ssl.DER_cert_to_PEM_cert(der))


def create_pinned_context(pem: str) -> ssl.SSLContext:
    """Return a context that trusts only the given certificate.

    The host name is not checked: self-signed controller certificates do not
    carry the address in use, and the pinned certificate already identifies the
    server. This blocks on OpenSSL, run it in an executor.
    """
    if not pem.strip():
        # OpenSSL would silently fall back to the system's authorities
        raise CertificateError("The stored certificate is not valid")
    try:
        # With cadata the system's certificate authorities are not loaded
        context = ssl.create_default_context(cadata=pem)
    except (ssl.SSLError, ValueError) as err:
        raise CertificateError("The stored certificate is not valid") from err
    context.check_hostname = False
    return context
