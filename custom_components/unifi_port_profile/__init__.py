"""UniFi Port Profile integration for Home Assistant."""

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)

from .api import UnifiApi
from .connection import async_create_api
from .const import CONF_SITE, DOMAIN
from .errors import (
    AuthenticationError,
    CertificateError,
    RateLimitedError,
    UnifiApiError,
)
from .models import entry_unique_id

# Every login during a lock extends it
RATE_LIMIT_PAUSE = 15 * 60


@dataclass(frozen=True, slots=True, kw_only=True)
class RuntimeData:
    """Objects that live as long as the config entry is loaded."""

    api: UnifiApi


type UnifiPortProfileConfigEntry = ConfigEntry[RuntimeData]


async def async_setup_entry(
    hass: HomeAssistant, entry: UnifiPortProfileConfigEntry
) -> bool:
    """Connect to the controller of a config entry."""
    try:
        api, _ = await async_create_api(hass, entry.data)
        await api.async_login()
        system = await api.async_get_system_info()
    except AuthenticationError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except CertificateError as err:
        # Trusting another certificate is a decision for the user
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="certificate_changed"
        ) from err
    except RateLimitedError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="rate_limited",
            retry_after=RATE_LIMIT_PAUSE,
        ) from err
    except UnifiApiError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err

    if entry_unique_id(system, entry.data[CONF_SITE]) != entry.unique_id:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="different_controller"
        )
    entry.runtime_data = RuntimeData(api=api)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: UnifiPortProfileConfigEntry
) -> bool:
    """Unload a config entry. Home Assistant detaches the session."""
    return True
