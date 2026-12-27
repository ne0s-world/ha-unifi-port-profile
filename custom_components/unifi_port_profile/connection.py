"""Connects to the controller described by config entry data."""

import ssl
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import aiohttp
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util.ssl import get_default_context

from .addresses import async_get_addresses
from .api import ConnectionSettings, UnifiApi
from .const import CONF_CERTIFICATE, CONF_SITE
from .guard import session_options
from .models import Client, Device, PortProfile, SystemInfo
from .policy import Endpoint
from .tls import create_pinned_context


@dataclass(frozen=True, slots=True, kw_only=True)
class Inventory:
    """Everything the user can choose from, read at one point in time."""

    system: SystemInfo
    devices: tuple[Device, ...]
    clients: tuple[Client, ...]
    profiles: tuple[PortProfile, ...]
    addresses: Mapping[Endpoint, frozenset[str]]


async def async_create_api(
    hass: HomeAssistant, data: Mapping[str, Any], *, temporary: bool = False
) -> tuple[UnifiApi, aiohttp.ClientSession]:
    """Return an adapter with a session of its own, not logged in yet.

    A temporary session has to be detached by the caller. Otherwise Home
    Assistant does so when the config entry is unloaded.
    """
    context: ssl.SSLContext = get_default_context()
    if certificate := data.get(CONF_CERTIFICATE):
        context = await hass.async_add_executor_job(create_pinned_context, certificate)
    session = async_create_clientsession(
        hass, auto_cleanup=not temporary, **session_options()
    )
    settings = ConnectionSettings(
        host=data[CONF_HOST],
        port=data[CONF_PORT],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        site=data.get(CONF_SITE, "default"),
    )
    return UnifiApi(session, settings, context), session


@asynccontextmanager
async def async_temporary_api(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> AsyncGenerator[UnifiApi]:
    """Log in for the duration of a block."""
    api, session = await async_create_api(hass, data, temporary=True)
    try:
        await api.async_login()
        yield api
    finally:
        session.detach()


async def async_load_inventory(api: UnifiApi, host: str) -> Inventory:
    """Read what the setup needs from the site of the adapter."""
    return Inventory(
        system=await api.async_get_system_info(),
        devices=tuple(await api.async_get_devices()),
        clients=tuple(await api.async_get_clients()),
        profiles=tuple(await api.async_get_port_profiles()),
        addresses=await async_get_addresses(host),
    )
