"""Tests for the aiounifi adapter against the simulated controller."""

import asyncio
import ssl
from unittest.mock import patch

import aiounifi
import pytest
from aiounifi.controller import Controller

from custom_components.unifi_port_profile import api as api_module
from custom_components.unifi_port_profile.api import ConnectionSettings, UnifiApi
from custom_components.unifi_port_profile.errors import (
    AuthenticationError,
    CannotConnectError,
    CertificateError,
    InvalidResponseError,
    MfaRequiredError,
    PermissionDeniedError,
    RateLimitedError,
    SessionExpiredError,
    UnifiApiError,
)

from .conftest import ApiFactory, Identity
from .fake_controller import (
    CLIENT_MAC,
    PASSWORD,
    PROFILE_ALL,
    PROFILE_GUEST,
    PROFILE_IOT,
    SWITCH_MAC,
    FakeController,
    Fault,
)


async def test_read_everything(api: UnifiApi, controller: FakeController) -> None:
    """All reads work on both platforms and change nothing."""
    info = await api.async_get_system_info()
    sites = await api.async_get_sites()
    profiles = await api.async_get_port_profiles()
    devices = await api.async_get_devices()
    clients = await api.async_get_wired_clients()

    assert (info.controller_id, info.version) == ("synthetic-id", "0.0.1")
    assert [(s.name, s.description, s.role) for s in sites] == [
        ("default", "Synthetic Site", "admin")
    ]
    assert {p.profile_id: p.name for p in profiles} == {
        PROFILE_ALL: "All",
        PROFILE_IOT: "IoT",
        PROFILE_GUEST: "Guest",
    }
    switch = next(d for d in devices if d.is_switch)
    assert switch.mac == SWITCH_MAC
    assert switch.ports[2].name == "Desk"
    assert switch.ports[1].is_uplink is True
    assert [(c.mac, c.switch_mac, c.port_index) for c in clients] == [
        (CLIENT_MAC, SWITCH_MAC, 4)
    ]
    assert controller.logins == 1
    assert controller.writes == []


async def test_wrong_password(make_api: ApiFactory) -> None:
    """Rejected credentials are told apart from connection problems."""
    api = await make_api(password="wrong")
    with pytest.raises(AuthenticationError):
        await api.async_login()


async def test_login_rate_limit(
    make_api: ApiFactory, controller: FakeController
) -> None:
    """A login lock is reported as such and not retried."""
    controller.rate_limited = True
    api = await make_api()
    with pytest.raises(RateLimitedError):
        await api.async_login()
    assert controller.logins == 1


async def test_session_recovers_once(api: UnifiApi, controller: FakeController) -> None:
    """An expired session is renewed, but not over and over."""
    controller.expire_sessions()
    assert await api.async_get_port_profiles()
    assert controller.logins == 2

    controller.expire_sessions()
    with pytest.raises(SessionExpiredError):
        await api.async_get_port_profiles()
    assert controller.logins == 2


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (Fault.UNAVAILABLE, CannotConnectError),
        (Fault.STARTING, CannotConnectError),
        (Fault.INVALID_JSON, CannotConnectError),
        (Fault.DROP_BEFORE, CannotConnectError),
        (Fault.MALFORMED, InvalidResponseError),
    ],
)
async def test_read_failures(
    api: UnifiApi,
    controller: FakeController,
    fault: Fault,
    error: type[UnifiApiError],
) -> None:
    """A failed read raises, and the next one works again."""
    # aiohttp itself repeats a GET once when a reused connection breaks
    controller.fail_next("GET", "/stat/device", fault)
    if fault is Fault.DROP_BEFORE:
        controller.fail_next("GET", "/stat/device", fault)
    with pytest.raises(error):
        await api.async_get_devices()
    assert await api.async_get_devices()


async def test_empty_system_info(api: UnifiApi) -> None:
    """A missing item is an invalid response, not an IndexError."""
    with (
        patch.object(UnifiApi, "_async_get", return_value=[]),
        pytest.raises(InvalidResponseError),
    ):
        await api.async_get_system_info()


async def test_timeout(api: UnifiApi) -> None:
    """A controller that never answers does not block forever."""

    async def never(*args: object) -> None:
        await asyncio.Event().wait()

    with (
        patch.object(api_module, "REQUEST_TIMEOUT", 0),
        patch.object(Controller, "request", never),
        pytest.raises(CannotConnectError),
    ):
        await api.async_get_devices()


async def test_cancellation_is_not_swallowed(api: UnifiApi) -> None:
    """Cancelling a request is not reported as a controller error."""
    started = asyncio.Event()

    async def never(*args: object) -> None:
        started.set()
        await asyncio.Event().wait()

    with patch.object(Controller, "request", never):
        task = asyncio.create_task(api.async_get_devices())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (aiounifi.TwoFaTokenRequired, MfaRequiredError),
        (aiounifi.Unauthorized, AuthenticationError),
        (aiounifi.Forbidden, PermissionDeniedError),
        (aiounifi.NoPermission, PermissionDeniedError),
        (aiounifi.AiounifiException, InvalidResponseError),
    ],
)
async def test_error_translation(
    api: UnifiApi, raised: type[Exception], expected: type[UnifiApiError]
) -> None:
    """Errors get their own type and lose the address of the controller."""
    with (
        patch.object(Controller, "request", side_effect=raised("https://192.0.2.1/x")),
        pytest.raises(expected) as caught,
    ):
        await api.async_get_devices()
    assert "192.0.2.1" not in str(caught.value)


async def test_other_certificate_is_rejected(
    make_api: ApiFactory, controller: FakeController, other_identity: Identity
) -> None:
    """A server with another certificate never sees the credentials."""
    context = ssl.create_default_context(cadata=other_identity.pem)
    context.check_hostname = False
    api = await make_api(ssl_context=context)
    with pytest.raises(CertificateError):
        await api.async_login()
    assert controller.requests == []


async def test_default_trust_rejects_self_signed(
    make_api: ApiFactory, controller: FakeController
) -> None:
    """Without pinning, a self-signed certificate is not accepted."""
    api = await make_api(ssl_context=ssl.create_default_context())
    with pytest.raises(CertificateError):
        await api.async_login()
    assert controller.requests == []


def test_password_is_not_in_repr() -> None:
    """The settings can be logged without leaking the password."""
    settings = ConnectionSettings(
        host="192.0.2.1", port=443, username="user", password=PASSWORD
    )
    assert PASSWORD not in repr(settings)
