"""Rules that decide which ports may be changed.

Independent of Home Assistant and of any request, so that the setup and every
write apply the same rules to their own fresh snapshot of the controller.
"""

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from .models import Client, Device, Port, PortRef


class Endpoint(StrEnum):
    """The ends of the connection the integration itself depends on."""

    HOME_ASSISTANT = "home_assistant"
    CONTROLLER = "controller"


class Protection(StrEnum):
    """Why a port must not be changed."""

    UPLINK = "uplink"
    AGGREGATED = "aggregated"
    OPERATION_MODE = "operation_mode"
    UNIFI_DEVICE = "unifi_device"
    MANAGEMENT = "management"
    UNKNOWN_ROLE = "unknown_role"
    UNKNOWN_TOPOLOGY = "unknown_topology"
    """A UniFi device is behind the switch, but its port is not known."""
    UNKNOWN_MANAGEMENT = "unknown_management"
    """The port of Home Assistant or the controller is not known."""
    FOREIGN_NEIGHBOR = "foreign_neighbor"
    """Network equipment that is not adopted. The user can release the port."""
    DIRECT_SETTINGS = "direct_settings"
    """Assigning a profile would replace settings made for this port."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicySettings:
    """What the user decided about the protection."""

    management: Mapping[Endpoint, PortRef | None]
    """Ports the user named. None means not on a managed switch."""
    released: frozenset[PortRef]
    """Ports with foreign equipment the user wants to change anyway."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Policy:
    """The rules applied to one snapshot of a site."""

    device_ports: frozenset[PortRef]
    neighbor_ports: frozenset[PortRef]
    unclear_switches: frozenset[str]
    management_ports: frozenset[PortRef]
    unlocated: frozenset[Endpoint]
    """Endpoints that were not found. The user may have answered for them."""
    unanswered: frozenset[Endpoint]
    """Endpoints that were not found and that the user did not answer for."""
    released: frozenset[PortRef]

    @classmethod
    def create(
        cls,
        devices: Collection[Device],
        clients: Collection[Client],
        addresses: Mapping[Endpoint, Collection[str]],
        settings: PolicySettings,
    ) -> Self:
        """Evaluate a snapshot.

        ``addresses`` are the IP addresses under which each endpoint is known.
        """
        device_ports, neighbor_ports, unclear = _links(devices)
        management = {port for port in settings.management.values() if port}
        unlocated = set()
        for endpoint in Endpoint:
            found = _locate(addresses.get(endpoint, ()), devices, clients)
            if found is None:
                unlocated.add(endpoint)
            else:
                management |= found
        return cls(
            device_ports=device_ports,
            neighbor_ports=neighbor_ports,
            unclear_switches=unclear,
            management_ports=frozenset(management),
            unlocated=frozenset(unlocated),
            unanswered=frozenset(unlocated - settings.management.keys()),
            released=settings.released,
        )

    def check(self, switch: Device, port: Port) -> Protection | None:  # noqa: PLR0911
        """Return why the port must not be changed, or None if it may be.

        Reasons the user can do something about come last.
        """
        ref = PortRef(switch.mac, port.index)
        if port.is_uplink:
            return Protection.UPLINK
        if port.is_aggregated:
            return Protection.AGGREGATED
        if ref in self.management_ports:
            return Protection.MANAGEMENT
        if ref in self.device_ports:
            return Protection.UNIFI_DEVICE
        if port.is_uplink is None or port.is_aggregated is None or not port.op_mode:
            return Protection.UNKNOWN_ROLE
        if port.op_mode != "switch":
            return Protection.OPERATION_MODE
        if switch.mac in self.unclear_switches:
            return Protection.UNKNOWN_TOPOLOGY
        if self.unanswered:
            return Protection.UNKNOWN_MANAGEMENT
        if ref in self.neighbor_ports and ref not in self.released:
            return Protection.FOREIGN_NEIGHBOR
        if port.has_direct_settings:
            return Protection.DIRECT_SETTINGS
        return None


def _links(
    devices: Collection[Device],
) -> tuple[frozenset[PortRef], frozenset[PortRef], frozenset[str]]:
    """Return ports with UniFi devices, ports with others, and unclear switches.

    A device is reported by itself and by the switch it is connected to. One of
    them knowing the port is enough. Offline devices only protect the port they
    were last seen on.
    """
    adopted = {device.mac for device in devices}
    offline = {device.mac for device in devices if device.is_offline}
    switches = {device.mac for device in devices if device.is_switch}
    device_ports: set[PortRef] = set()
    neighbor_ports: set[PortRef] = set()
    placed: set[tuple[str | None, str]] = set()
    unplaced: set[tuple[str | None, str]] = set()

    def add(mac: str | None, switch: str, index: int | None, *, foreign: bool) -> None:
        if index is None:
            unplaced.add((mac, switch))
            return
        placed.add((mac, switch))
        (neighbor_ports if foreign else device_ports).add(PortRef(switch, index))

    for device in devices:
        if device.uplink and device.uplink.mac in switches:
            uplink = device.uplink
            add(device.mac, uplink.mac, uplink.port_index, foreign=False)
        if device.is_switch:
            for link in device.downlinks:
                add(link.mac, device.mac, link.port_index, foreign=False)
            for link in device.neighbors:
                foreign = link.mac not in adopted
                add(link.mac, device.mac, link.port_index, foreign=foreign)

    unclear = {
        switch
        for mac, switch in unplaced
        # Without an address, two entries cannot be matched
        if mac not in offline and (mac is None or (mac, switch) not in placed)
    }
    return frozenset(device_ports), frozenset(neighbor_ports), frozenset(unclear)


def _locate(
    addresses: Collection[str],
    devices: Collection[Device],
    clients: Iterable[Client],
) -> set[PortRef] | None:
    """Return the ports an endpoint is connected to, or None if it is not found.

    No ports are returned for UniFi devices and wireless clients, as long as the
    port that leads to them is known and protected anyway.
    """
    # The address of an offline device may belong to somebody else by now
    own = [d for d in devices if d.ip in addresses and not d.is_offline]
    matches = [client for client in clients if client.ip in addresses]
    if not own and not matches:
        return None
    if not all(_is_placed(device.mac, devices) for device in own):
        return None
    ports = set()
    for client in matches:
        if client.is_wired is False:
            if not client.access_point or not _is_placed(client.access_point, devices):
                return None
        elif client.port is None or not _is_placed(client.port.mac, devices):
            return None
        else:
            ports.add(client.port)
    return ports


def _is_placed(mac: str, devices: Collection[Device]) -> bool:
    """Return if the switch port that leads to a UniFi device is known.

    Follows the uplinks, for example of a wireless access point. Two kinds of
    devices have no such port: a gateway above the switches, and the topmost
    switch, which is only certain if all others report what they are behind.
    """
    by_mac = {device.mac: device for device in devices}
    switches = [device for device in devices if device.is_switch]
    listed = {
        link.mac
        for switch in switches
        for link in (*switch.downlinks, *switch.neighbors)
        if link.port_index is not None
    }
    above_switches = {switch.uplink.mac for switch in switches if switch.uplink}
    seen: set[str] = set()
    while (device := by_mac.get(mac)) and mac not in seen:
        seen.add(mac)
        if mac in listed or (mac in above_switches and device.is_gateway):
            return True
        above = by_mac.get(device.uplink.mac) if device.uplink else None
        if device.uplink is None or above is None:
            return device.is_switch and all(
                switch.uplink for switch in switches if switch is not device
            )
        if above.is_switch:
            return device.uplink.port_index is not None
        mac = device.uplink.mac
    return False


def unique_labels(names: Mapping[str, str]) -> dict[str, str]:
    """Return labels by ID, extended by a part of the ID where names repeat."""
    labels = dict(names)
    for template in ("{name} ({short})", "{name} ({id})", "{id}"):
        counts = Counter(labels.values())
        labels = {
            key: template.format(name=names[key], short=key[-6:], id=key)
            if counts[label] > 1
            else label
            for key, label in labels.items()
        }
    return labels
