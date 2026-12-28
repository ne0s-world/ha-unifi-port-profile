"""UniFi Port Profile integration for Home Assistant."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import SiteCoordinator, UnifiPortProfileConfigEntry

PLATFORMS = [Platform.SELECT]


async def async_setup_entry(
    hass: HomeAssistant, entry: UnifiPortProfileConfigEntry
) -> bool:
    """Connect to the controller of a config entry and create its entities."""
    coordinator = SiteCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.listener.async_start()
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: UnifiPortProfileConfigEntry
) -> bool:
    """Unload a config entry. Home Assistant detaches the session afterwards."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.listener.async_stop()
    await entry.runtime_data.changer.async_close()
    return True
