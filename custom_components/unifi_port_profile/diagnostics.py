"""Diagnostics without anything that identifies the network.

Everything is listed explicitly instead of redacting complete data, so nothing
new can slip through. Switches and profiles are numbered.
"""

from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_CERTIFICATE
from .coordinator import SiteCoordinator, UnifiPortProfileConfigEntry
from .models import Device, Port, PortRef


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UnifiPortProfileConfigEntry
) -> dict[str, Any]:
    """Return the state of an entry. This sends nothing to the controller."""
    coordinator = entry.runtime_data
    error = coordinator.last_exception
    change = coordinator.changer.last_change
    listener = coordinator.listener
    return {
        "controller": {
            "network_version_at_start": coordinator.system.version,
            "unifi_os": coordinator.api.is_unifi_os,
            "certificate_pinned": bool(entry.data.get(CONF_CERTIFICATE)),
        },
        "updates": {
            "last_successful": coordinator.last_success,
            "available": coordinator.last_update_success,
            # The type of the original error, its message could name the host
            "error": type(error.__cause__ or error).__name__ if error else None,
        },
        "listener": {
            "connected": listener.is_connected,
            "last_message": listener.last_message,
        },
        "last_change": {"time": change.time, "outcome": change.outcome}
        if change
        else None,
        "devices": len(coordinator.data.devices),
        "profiles": len(coordinator.data.profile_labels),
        "switches": _switches(coordinator),
    }


def _switches(coordinator: SiteCoordinator) -> list[dict[str, Any]]:
    """Return the switches with managed ports."""
    # IDs are random, so their order reveals nothing
    known = {
        profile_id: f"profile_{number}"
        for number, profile_id in enumerate(sorted(coordinator.data.profile_labels), 1)
    }

    def port(ref: PortRef, device: Device | None) -> dict[str, Any]:
        """Return a managed port."""
        found = device.ports.get(ref.port_index) if device else None
        return {
            "index": ref.port_index,
            "allowed_profiles": [
                known.get(profile_id, "deleted")
                for profile_id in coordinator.selection.profiles[ref]
            ],
            "state": _port_state(found, known) if found else None,
        }

    refs = sorted(coordinator.selection.profiles)
    result = []
    for mac in dict.fromkeys(ref.mac for ref in refs):
        device = coordinator.data.devices.get(mac)
        result.append(
            {
                "found": device is not None,
                "model": device.model if device else None,
                "firmware": device.version if device else None,
                "type": device.device_type if device else None,
                "connected": device.is_connected if device else None,
                "offline": device.is_offline if device else None,
                "ports": [port(ref, device) for ref in refs if ref.mac == mac],
            }
        )
    return result


def _port_state(port: Port, known: dict[str, str]) -> dict[str, Any]:
    """Return what decides about the display and protection of a port."""
    profile = port.profile_id
    return {
        "profile": known.get(profile, "deleted") if profile else None,
        "up": port.is_up,
        "uplink": port.is_uplink,
        "op_mode": port.op_mode,
        "aggregated": port.is_aggregated,
        "has_override": port.has_override,
        "has_direct_settings": port.has_direct_settings,
    }
