"""Adapter between aiounifi and the integration.

This is the only module that talks to aiounifi. A single method changes the
controller, and only ``change.py`` may call it.
"""

import asyncio
import ssl
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

import aiohttp
import aiounifi
import orjson
from aiounifi.controller import Controller
from aiounifi.models.api import ApiRequest
from aiounifi.models.client import ClientListRequest
from aiounifi.models.configuration import Configuration
from aiounifi.models.device import DeviceListRequest
from aiounifi.models.site import SiteListRequest
from aiounifi.models.system_information import SystemInformationRequest

from .errors import (
    AuthenticationError,
    CannotConnectError,
    CertificateError,
    InvalidResponseError,
    MfaRequiredError,
    PermissionDeniedError,
    RateLimitedError,
    SessionExpiredError,
    UnifiApiError,
    WriteError,
)
from .guard import permit_single_write
from .models import (
    Client,
    Device,
    PortProfile,
    Site,
    SiteEvent,
    SystemInfo,
    parse_all,
)

REQUEST_TIMEOUT = 15

# Every login during a lock extends it
LOGIN_PAUSE = 15 * 60

# Errors with which the controller itself refuses a request. Others, such as an
# unexpected answer, do not tell whether it took effect.
_REFUSALS = (aiounifi.Forbidden, aiounifi.NoPermission, aiounifi.Unauthorized)

DEFAULT_SITE = "default"


@dataclass(frozen=True, slots=True, kw_only=True)
class ConnectionSettings:
    """How to reach and log in to a controller."""

    host: str
    port: int
    username: str
    password: str = field(repr=False)
    site: str = DEFAULT_SITE


class UnifiApi:
    """Access to one site of a controller."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        settings: ConnectionSettings,
        ssl_context: ssl.SSLContext,
    ) -> None:
        """Initialize the adapter.

        The session has to be created with ``guard.session_options`` and must
        not be shared: aiounifi clears cookies of the host, which would log out
        other integrations using the same controller. The caller closes it.
        """
        self._paused_until = 0.0
        self._controller = Controller(
            Configuration(
                session,
                settings.host,
                username=settings.username,
                password=settings.password,
                port=settings.port,
                site=settings.site,
                ssl_context=ssl_context,
            )
        )

    @property
    def is_unifi_os(self) -> bool:
        """Return if the controller runs UniFi OS. Known after the login."""
        return self._controller.connectivity.is_unifi_os

    async def async_login(self) -> None:
        """Detect the controller type and log in."""
        with self._errors(login=True):
            async with asyncio.timeout(REQUEST_TIMEOUT):
                await self._controller.login()

    async def async_get_system_info(self) -> SystemInfo:
        """Return the identity and version of the Network application."""
        data = await self._async_get(SystemInformationRequest.create())
        if not data:
            raise InvalidResponseError("The controller sent no system information")
        return SystemInfo.from_raw(data[0])

    async def async_get_sites(self) -> list[Site]:
        """Return the sites the account can access."""
        return parse_all(
            Site.from_raw(raw)
            for raw in await self._async_get(SiteListRequest.create())
        )

    async def async_get_port_profiles(self) -> list[PortProfile]:
        """Return the port profiles of the site.

        aiounifi has no model for them, so the request is built here.
        """
        request = ApiRequest(method="get", path="/rest/portconf")
        return parse_all(
            PortProfile.from_raw(raw) for raw in await self._async_get(request)
        )

    async def async_get_devices(self) -> list[Device]:
        """Return the adopted devices of the site with their ports."""
        return parse_all(map(Device.from_raw, await self.async_get_raw_devices()))

    async def async_get_raw_devices(self) -> list[dict[str, Any]]:
        """Return the devices as sent, which a change has to be based on."""
        return await self._async_get(DeviceListRequest.create())

    async def async_get_clients(self) -> list[Client]:
        """Return the active clients and the ports they are connected to."""
        return [
            Client.from_raw(raw)
            for raw in await self._async_get(ClientListRequest.create())
        ]

    async def async_set_port_overrides(
        self, device_id: str, overrides: Sequence[Mapping[str, Any]]
    ) -> None:
        """Replace all port overrides of a device. This is sent at most once.

        The controller drops the settings of every port missing from the list.
        """
        request = ApiRequest(
            method="put",
            path=f"/rest/device/{device_id}",
            data={"port_overrides": overrides},
        )
        with permit_single_write() as permit:
            try:
                with self._errors():
                    async with asyncio.timeout(REQUEST_TIMEOUT):
                        await self._controller.request(request)
            except UnifiApiError as err:
                cause = err.__cause__
                raise WriteError(
                    sent=permit.used,
                    answered=isinstance(cause, _REFUSALS)
                    # The type for error messages without a type of their own
                    or type(cause) is aiounifi.AiounifiException,
                ) from err

    async def async_listen(self, callback: Callable[[SiteEvent], None]) -> None:
        """Pass on messages of the controller until the connection ends.

        This never logs in. aiounifi's own message handler is not used, it
        would collect all clients and devices of the site.
        """

        def handle(text: str) -> None:
            try:
                event = SiteEvent.from_raw(orjson.loads(text))
            except orjson.JSONDecodeError:
                return
            if event:
                callback(event)

        try:
            await self._controller.connectivity.websocket(handle)
        except (aiohttp.ClientError, aiounifi.AiounifiException) as err:
            raise CannotConnectError("The connection for messages failed") from err

    @contextmanager
    def _errors(self, *, login: bool = False) -> Generator[None]:
        """Translate errors, and send nothing while logins are locked.

        Any request could lead to a login if the session has expired.
        """
        if (remaining := self._paused_until - monotonic()) > 0:
            err = RateLimitedError("Waiting until the controller allows logins")
            err.retry_after = remaining
            raise err
        try:
            with _translate_errors(login=login):
                yield
        except RateLimitedError as err:
            self._paused_until = monotonic() + LOGIN_PAUSE
            err.retry_after = LOGIN_PAUSE
            raise

    async def _async_get(self, request: ApiRequest) -> list[dict[str, Any]]:
        """Send a read request and return the validated list of items."""
        with self._errors():
            async with asyncio.timeout(REQUEST_TIMEOUT):
                response = await self._controller.request(request)
        data: object = response.get("data")
        if not isinstance(data, list) or not all(isinstance(i, dict) for i in data):
            raise InvalidResponseError("The controller sent data of unexpected shape")
        return data


def _translate(err: Exception, *, login: bool) -> UnifiApiError:  # noqa: PLR0911
    """Return the adapter's error for an error of aiounifi."""
    match err:
        case aiounifi.TwoFaTokenRequired():
            return MfaRequiredError("The account requires multi-factor authentication")
        case aiounifi.AuthenticationRateLimitError():
            return RateLimitedError("The controller limits logins at the moment")
        case aiounifi.Unauthorized():
            return AuthenticationError("The controller rejected the credentials")
        case aiounifi.LoginRequired() | aiounifi.Forbidden() if login:
            # UniFi OS answers wrong credentials with either, depending on version
            return AuthenticationError("The controller rejected the login")
        case aiounifi.LoginRequired():
            return SessionExpiredError("The session expired")
        case aiounifi.Forbidden() | aiounifi.NoPermission():
            return PermissionDeniedError("The account lacks the permission")
        case aiounifi.RequestError() | TimeoutError():
            return CannotConnectError("The controller did not answer the request")
        case _:
            return InvalidResponseError("The controller answered with an error")


@contextmanager
def _translate_errors(*, login: bool = False) -> Generator[None]:
    """Raise errors of aiounifi as errors of the adapter."""
    try:
        yield
    except (aiounifi.AiounifiException, TimeoutError) as err:
        if _is_certificate_error(err):
            raise CertificateError("The server certificate is not trusted") from err
        raise _translate(err, login=login) from err


def _is_certificate_error(err: BaseException) -> bool:
    """Return if a rejected certificate caused the error.

    aiounifi hides the cause, but Python still keeps it as the context.
    """
    current: BaseException | None = err
    while current is not None:
        if isinstance(
            current,
            aiohttp.ClientConnectorCertificateError | ssl.SSLCertVerificationError,
        ):
            return True
        current = current.__cause__ or current.__context__
    return False
