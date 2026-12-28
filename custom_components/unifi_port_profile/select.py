"""Select entities for the profile of each managed port."""

from collections.abc import Mapping
from typing import override

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceEntry,
    DeviceInfo,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .change import ChangeError
from .const import DOMAIN, OFFICIAL_DOMAIN
from .coordinator import SiteCoordinator, UnifiPortProfileConfigEntry
from .models import Port, PortRef

# Changes are queued per switch in change.py
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiPortProfileConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one entity per selected port."""
    coordinator = entry.runtime_data
    ports = coordinator.selection.profiles
    official = {
        mac: device
        for mac in {ref.mac for ref in ports}
        if (device := _official_device(hass, mac))
    }
    _clean_up_registries(hass, entry, official)
    async_add_entities(
        PortProfileSelect(coordinator, ref, official.get(ref.mac)) for ref in ports
    )


def _official_device(hass: HomeAssistant, mac: str) -> DeviceEntry | None:
    """Return the device the official UniFi integration has for a switch."""
    entry_ids = {
        entry.entry_id for entry in hass.config_entries.async_entries(OFFICIAL_DOMAIN)
    }
    devices = dr.async_get(hass).async_get_devices(
        connections={(CONNECTION_NETWORK_MAC, mac)}
    )
    return next((d for d in devices if d.config_entry_id in entry_ids), None)


def _clean_up_registries(
    hass: HomeAssistant,
    entry: UnifiPortProfileConfigEntry,
    official: Mapping[str, DeviceEntry],
) -> None:
    """Remove what belongs to deselected ports, and own devices without use.

    Entities are moved to the official device first. Removing their old device
    would remove them too, together with everything the user customized.
    """
    entities = er.async_get(hass)
    selected = {ref.key: ref for ref in entry.runtime_data.selection.profiles}
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        if (ref := selected.get(entity.unique_id)) is None:
            entities.async_remove(entity.entity_id)
        elif device := official.get(ref.mac):
            entities.async_update_entity(entity.entity_id, device_id=device.id)

    devices = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if not er.async_entries_for_device(
            entities, device.id, include_disabled_entities=True
        ):
            devices.async_remove_device(device.id)


class PortProfileSelect(CoordinatorEntity[SiteCoordinator], SelectEntity):
    """The profile of a switch port, as confirmed by the controller."""

    _attr_has_entity_name = True
    _attr_translation_key = "port_profile"

    def __init__(
        self,
        coordinator: SiteCoordinator,
        ref: PortRef,
        official_device: DeviceEntry | None,
    ) -> None:
        """Initialize the entity for a port, which may be missing at the moment."""
        super().__init__(coordinator)
        self._ref = ref
        self._attr_unique_id = ref.key
        port = self._port
        label = str(ref.port_index)
        if port and port.name != f"Port {ref.port_index}":
            label = f"{label} ({port.name})"
        self._attr_translation_placeholders = {"port": label}
        if official_device:
            self.device_entry = official_device
        else:
            self._attr_device_info = self._device_info()
        self._update()

    def _device_info(self) -> DeviceInfo:
        """Describe the switch, as far as it is known."""
        info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._ref.mac)},
            manufacturer="Ubiquiti Networks",
        )
        if switch := self.coordinator.switch(self._ref):
            info.name = switch.name
            info.model = switch.model
            info.sw_version = switch.version
        return info

    @property
    def _port(self) -> Port | None:
        """Return the port, if the controller reports it unambiguously."""
        switch = self.coordinator.switch(self._ref)
        return switch.ports.get(self._ref.port_index) if switch else None

    @property
    @override
    def available(self) -> bool:
        """Return if the state of the port is known."""
        switch = self.coordinator.switch(self._ref)
        return (
            super().available
            and switch is not None
            and not switch.is_offline
            and self._port is not None
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Show what the controller reported."""
        self._update()
        super()._handle_coordinator_update()

    def _update(self) -> None:
        """Take over the profile and the options.

        A current profile that is not allowed is added, because the state could
        not be shown otherwise. Deleted profiles have no label and are unknown.
        """
        port = self._port
        current = port.profile_id if port else None
        allowed = {*self.coordinator.selection.profiles[self._ref], current}
        labels = self.coordinator.data.profile_labels
        self._attr_options = [
            label for profile_id, label in labels.items() if profile_id in allowed
        ]
        self._attr_current_option = labels.get(current) if current else None

    @override
    async def async_select_option(self, option: str) -> None:
        """Assign a profile. The state follows what the controller confirms."""
        labels = self.coordinator.data.profile_labels
        profile_id = next((key for key, label in labels.items() if label == option), "")
        try:
            await self.coordinator.changer.async_set_profile(self._ref, profile_id)
        except ChangeError as err:
            key = f"change_{err.failure}"
            if err.protection:
                key = f"protected_{err.protection}"
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=key,
                translation_placeholders={"ports": err.ports} if err.ports else None,
            ) from err
