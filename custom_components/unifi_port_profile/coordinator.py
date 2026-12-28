"""Polls the controller and keeps the last confirmed state of the site."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util

from .api import UnifiApi
from .change import ProfileChanger
from .connection import async_create_api
from .const import CONF_SITE, DOMAIN, LOGGER
from .errors import (
    AuthenticationError,
    CannotConnectError,
    CertificateError,
    PermissionDeniedError,
    RateLimitedError,
    UnifiApiError,
)
from .listener import SiteListener
from .models import Device, PortRef, SiteEvent, SystemInfo, entry_unique_id
from .policy import unique_labels
from .selection import Selection

UPDATE_INTERVAL = timedelta(seconds=30)

# Some versions of UniFi OS answer a changed password like a missing permission
MAX_PERMISSION_ERRORS = 3


@dataclass(frozen=True, slots=True, kw_only=True)
class SiteData:
    """What the controller reported in the last successful update."""

    devices: Mapping[str, Device]
    """Devices by MAC address."""
    profile_labels: Mapping[str, str]
    """Unique labels by profile ID, sorted for display."""


type UnifiPortProfileConfigEntry = ConfigEntry[SiteCoordinator]


class SiteCoordinator(DataUpdateCoordinator[SiteData]):
    """Reads one site for all entities of a config entry."""

    config_entry: UnifiPortProfileConfigEntry
    api: UnifiApi
    system: SystemInfo
    last_success: datetime | None = None

    def __init__(self, hass: HomeAssistant, entry: UnifiPortProfileConfigEntry) -> None:
        """Initialize without connecting."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=UPDATE_INTERVAL,
            always_update=False,
        )
        # What the entities were created for
        self.selection = Selection.from_options(entry.options)
        self.changer = ProfileChanger(self)
        self.listener = SiteListener(self)
        self._permission_errors = 0

    @override
    async def _async_setup(self) -> None:
        """Log in and make sure that it is still the same site."""
        data = self.config_entry.data
        with self._translate_errors():
            self.api, _ = await async_create_api(self.hass, data)
            await self.api.async_login()
            self.system = await self.api.async_get_system_info()
        if entry_unique_id(self.system, data[CONF_SITE]) != self.config_entry.unique_id:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="different_controller"
            )

    @override
    async def _async_update_data(self) -> SiteData:
        """Read devices and profiles."""
        with self._translate_errors():
            devices = await self.api.async_get_devices()
            profiles = await self.api.async_get_port_profiles()
        self._permission_errors = 0
        self.last_success = dt_util.utcnow()
        self.listener.async_ensure_running()
        labels = unique_labels({p.profile_id: p.name for p in profiles})
        return SiteData(
            devices={device.mac: device for device in devices},
            profile_labels=dict(
                sorted(labels.items(), key=lambda item: item[1].casefold())
            ),
        )

    @contextmanager
    def _translate_errors(self) -> Generator[None]:
        """Raise errors of the adapter as the matching ones of Home Assistant."""
        try:
            yield
        except UnifiApiError as err:
            raise self._translate(err) from err

    def _translate(self, err: UnifiApiError) -> Exception:  # noqa: PLR0911
        """Return the error that makes Home Assistant react as needed."""
        match err:
            case AuthenticationError():
                return ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                )
            case CertificateError():
                # Trusting another certificate is a decision for the user
                return ConfigEntryError(
                    translation_domain=DOMAIN, translation_key="certificate_changed"
                )
            case RateLimitedError():
                return UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="rate_limited",
                    # Timers may fire early, which would start the pause again
                    retry_after=err.retry_after + 2,
                )
            case PermissionDeniedError():
                self._permission_errors += 1
                if self._permission_errors >= MAX_PERMISSION_ERRORS:
                    return ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key="no_permission"
                    )
                return UpdateFailed(
                    translation_domain=DOMAIN, translation_key="no_permission"
                )
            case CannotConnectError():
                return UpdateFailedUnreachable(
                    translation_domain=DOMAIN, translation_key="cannot_connect"
                )
            case _:
                return UpdateFailed(
                    translation_domain=DOMAIN, translation_key="invalid_response"
                )

    def is_outdated(self, event: SiteEvent) -> bool:
        """Return if a message contradicts what the entities show."""
        if event.profiles_changed:
            return True
        reported = {device.mac: device for device in event.devices}
        for ref in self.selection.profiles:
            if (new := reported.get(ref.mac)) is None:
                continue
            if (old := self.switch(ref)) is None or old.is_offline != new.is_offline:
                return True
            old_port = old.ports.get(ref.port_index)
            new_port = new.ports.get(ref.port_index)
            if (old_port and old_port.profile_id) != (new_port and new_port.profile_id):
                return True
        return False

    def switch(self, ref: PortRef) -> Device | None:
        """Return the switch of a port, if the controller lists it."""
        device = self.data.devices.get(ref.mac)
        return device if device and device.is_switch else None
