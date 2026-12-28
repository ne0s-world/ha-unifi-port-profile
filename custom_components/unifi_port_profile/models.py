"""Validated, immutable views of the controller data the integration needs.

Controller data is untrusted. Parsers skip what cannot be identified and keep
missing safety information as ``None``, so that callers can fail closed instead
of mistaking "unknown" for "no".
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple, Self

_MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")

# What an override of a port with a profile consists of
_PROFILE_OVERRIDE_KEYS = frozenset(
    {"name", "port_idx", "portconf_id", "setting_preference"}
)
# Settings that compete with those of a profile
_NETWORK_KEYS = frozenset(
    {
        "excluded_networkconf_ids",
        "forward",
        "native_networkconf_id",
        "tagged_networkconf_ids",
        "tagged_vlan_mgmt",
        "voice_networkconf_id",
    }
)


class PortRef(NamedTuple):
    """Identity of a port across restarts and renames."""

    mac: str
    port_index: int

    @property
    def key(self) -> str:
        """Return the identity as stored in config entries."""
        return f"{self.mac}_{self.port_index}"

    @classmethod
    def from_key(cls, key: str) -> Self | None:
        """Return the port for a stored identity, or None if it is malformed."""
        mac, _, index = key.partition("_")
        if _MAC.fullmatch(mac) and re.fullmatch(r"[1-9][0-9]{0,3}", index):
            return cls(mac, int(index))
        return None


def _text(raw: Mapping[str, Any], key: str) -> str | None:
    """Return a non-empty string or None."""
    value = raw.get(key)
    return value if isinstance(value, str) and value else None


def _flag(raw: Mapping[str, Any], key: str) -> bool | None:
    """Return a real boolean or None, never the truthiness of something else."""
    value = raw.get(key)
    return value if isinstance(value, bool) else None


def _mac(raw: Mapping[str, Any], key: str) -> str | None:
    """Return a normalized MAC address or None."""
    if (value := _text(raw, key)) is None:
        return None
    value = value.lower()
    return value if _MAC.fullmatch(value) else None


def _index(raw: Mapping[str, Any], key: str) -> int | None:
    """Return a positive port index or None. Booleans are integers in Python."""
    value = raw.get(key)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _mappings(value: object) -> list[Mapping[str, Any]]:
    """Return the objects of a JSON list."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


@dataclass(frozen=True, slots=True, kw_only=True)
class SystemInfo:
    """Identity and version of the Network application."""

    controller_id: str | None
    version: str | None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Self:
        """Create from an item of ``stat/sysinfo``."""
        return cls(
            controller_id=_text(raw, "anonymous_controller_id"),
            version=_text(raw, "version"),
        )


def entry_unique_id(system: SystemInfo, site: str) -> str | None:
    """Return the identity of a site, or None if the controller has none."""
    return f"{system.controller_id}_{site}" if system.controller_id else None


@dataclass(frozen=True, slots=True, kw_only=True)
class Site:
    """A site of the controller.

    ``name`` is the stable short name used in API paths. The ``_id`` is left out
    on purpose, its format changes with UniFi Network 11.
    """

    name: str
    description: str
    role: str | None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Self | None:
        """Create from an item of ``self/sites``."""
        if (name := _text(raw, "name")) is None:
            return None
        return cls(
            name=name,
            description=_text(raw, "desc") or name,
            role=_text(raw, "role"),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class PortProfile:
    """A port profile."""

    profile_id: str
    name: str

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Self | None:
        """Create from an item of ``rest/portconf``."""
        if (profile_id := _text(raw, "_id")) is None:
            return None
        return cls(profile_id=profile_id, name=_text(raw, "name") or profile_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class Port:
    """A physical switch port, merged from the port table and its override."""

    index: int
    name: str
    is_up: bool | None
    is_uplink: bool | None
    """None means the controller did not say, not that it is no uplink."""
    op_mode: str | None
    is_aggregated: bool | None
    has_override: bool
    has_direct_settings: bool
    """Whether the port has settings of its own that a profile would replace."""
    override_profile_id: str | None
    """Profile configured in ``port_overrides``."""
    reported_profile_id: str | None
    """Profile reported in ``port_table``, may lag behind the configuration."""

    @property
    def profile_id(self) -> str | None:
        """Return the assigned profile, preferring the configuration.

        With settings of its own the port has no profile, even if the port table
        still reports the one it had before.
        """
        if self.has_direct_settings:
            return self.override_profile_id
        return self.override_profile_id or self.reported_profile_id

    @classmethod
    def from_raw(
        cls,
        index: int,
        raw: Mapping[str, Any],
        override: Mapping[str, Any] | None,
        aggregated: frozenset[int] | None = frozenset(),
    ) -> Self:
        """Create from a ``port_table`` entry and the matching override.

        ``aggregated`` are the ports configured as members of an aggregation,
        which the port table may not show yet, or None if that is not clear.
        """
        configured = override or {}
        # The controller sends false, or the index of the aggregating port
        aggregated_by = raw.get("aggregated_by")
        is_aggregated: bool | None = None
        if isinstance(aggregated_by, int):
            is_aggregated = aggregated_by is not False
        if not is_aggregated and aggregated is None:
            is_aggregated = None
        elif aggregated and index in aggregated:
            is_aggregated = True
        own_keys = configured.keys() - _PROFILE_OVERRIDE_KEYS
        if _text(configured, "portconf_id"):
            # Others, such as a PoE mode set by Home Assistant, are independent
            own_keys &= _NETWORK_KEYS
        return cls(
            index=index,
            name=_text(configured, "name") or _text(raw, "name") or f"Port {index}",
            is_up=_flag(raw, "up"),
            is_uplink=_flag(raw, "is_uplink"),
            op_mode=_text(configured, "op_mode") or _text(raw, "op_mode"),
            is_aggregated=is_aggregated,
            has_override=override is not None,
            has_direct_settings=bool(own_keys),
            override_profile_id=_text(configured, "portconf_id"),
            reported_profile_id=_text(raw, "portconf_id"),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Uplink:
    """The remote end of a device's uplink."""

    mac: str
    port_index: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Link:
    """Something a switch sees behind one of its ports."""

    mac: str | None
    port_index: int | None

    @classmethod
    def from_table(cls, value: object, mac_key: str, port_key: str) -> tuple[Self, ...]:
        """Create from ``downlink_table`` or ``lldp_table``.

        Controllers leave out empty tables. Whatever else is not a proper entry
        becomes a link without address and port, which nobody can rule out.
        """
        if value is None:
            return ()
        rows = value if isinstance(value, list) else [None]
        return tuple(
            cls(mac=_mac(raw, mac_key), port_index=_index(raw, port_key))
            if isinstance(raw, Mapping)
            else cls(mac=None, port_index=None)
            for raw in rows
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Device:
    """An adopted UniFi device."""

    device_id: str
    mac: str
    ip: str | None
    name: str
    model: str | None
    version: str | None
    device_type: str | None
    is_connected: bool
    is_offline: bool
    """Whether the controller lists it as disconnected. Other states, such as
    an update in progress, are neither connected nor offline."""
    uplink: Uplink | None
    downlinks: tuple[Link, ...]
    neighbors: tuple[Link, ...]
    """LLDP neighbors, adopted or not."""
    ports: Mapping[int, Port]
    ambiguous_ports: frozenset[int]
    """Indexes listed more than once. They are left out of ``ports``."""

    @property
    def is_switch(self) -> bool:
        """Return if the device is a switch."""
        return self.device_type == "usw"

    @property
    def is_gateway(self) -> bool:
        """Return if the device is a gateway. Others may have switches behind."""
        return self.device_type in {"udm", "ugw", "uxg"}

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Self | None:
        """Create from an item of ``stat/device``."""
        device_id = _text(raw, "_id")
        mac = _mac(raw, "mac")
        # Devices pending adoption are listed too, but are not part of the site
        if device_id is None or mac is None or raw.get("adopted") is False:
            return None

        table = _by_index(raw.get("port_table"))
        overrides = _by_index(raw.get("port_overrides"))
        ambiguous = table.ambiguous | overrides.ambiguous

        aggregated = _aggregated(overrides.items.values())

        uplink = None
        raw_uplink = raw.get("uplink")
        if isinstance(raw_uplink, Mapping) and (
            uplink_mac := _mac(raw_uplink, "uplink_mac")
        ):
            uplink = Uplink(
                mac=uplink_mac,
                port_index=_index(raw_uplink, "uplink_remote_port"),
            )

        return cls(
            device_id=device_id,
            mac=mac,
            ip=_text(raw, "ip"),
            name=_text(raw, "name") or _text(raw, "model") or "UniFi",
            model=_text(raw, "model"),
            version=_text(raw, "version"),
            device_type=_text(raw, "type"),
            is_connected=raw.get("state") == 1,
            is_offline=raw.get("state") == 0,
            uplink=uplink,
            downlinks=Link.from_table(raw.get("downlink_table"), "mac", "port_idx"),
            neighbors=Link.from_table(
                raw.get("lldp_table"), "chassis_id", "local_port_idx"
            ),
            ports={
                index: Port.from_raw(
                    index, port, overrides.items.get(index), aggregated
                )
                for index, port in sorted(table.items.items())
                if index not in ambiguous
            },
            ambiguous_ports=ambiguous,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Client:
    """An active network client and where it is connected."""

    ip: str | None
    is_wired: bool | None
    port: PortRef | None
    access_point: str | None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Self:
        """Create from an item of ``stat/sta``."""
        switch_mac = _mac(raw, "sw_mac")
        port_index = _index(raw, "sw_port")
        port = None
        if switch_mac is not None and port_index is not None:
            port = PortRef(switch_mac, port_index)
        return cls(
            ip=_text(raw, "ip"),
            is_wired=_flag(raw, "is_wired"),
            port=port,
            access_point=_mac(raw, "ap_mac"),
        )


@dataclass(frozen=True, slots=True)
class _Indexed:
    """Port entries by index, and the indexes that occur more than once."""

    items: Mapping[int, Mapping[str, Any]]
    ambiguous: frozenset[int]


def _aggregated(overrides: Iterable[Mapping[str, Any]]) -> frozenset[int] | None:
    """Return the members of all aggregations, or None if one is not clear."""
    result: set[int] = set()
    for override in overrides:
        if override.get("op_mode") != "aggregate":
            continue
        members = override.get("aggregate_members")
        if not isinstance(members, list) or not members:
            return None
        if not all(type(member) is int for member in members):
            return None
        result.update(members)
    return frozenset(result)


def _by_index(value: object) -> _Indexed:
    """Index port entries. Gateway ports without an index are skipped."""
    indexed: list[tuple[int, Mapping[str, Any]]] = [
        (index, item)
        for item in _mappings(value)
        if (index := _index(item, "port_idx")) is not None
    ]
    counts = Counter(index for index, _ in indexed)
    return _Indexed(
        items=dict(indexed),
        ambiguous=frozenset(index for index, count in counts.items() if count > 1),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class SiteEvent:
    """What a message of the controller says about switches and profiles."""

    devices: tuple[Device, ...] = ()
    profiles_changed: bool = False

    @classmethod
    def from_raw(cls, raw: object) -> Self | None:
        """Create from a message. Those about something else are empty.

        Returns None if it is no message of the expected shape.
        """
        if not isinstance(raw, Mapping):
            return None
        meta, data = raw.get("meta"), raw.get("data")
        if not isinstance(meta, Mapping) or not isinstance(data, list):
            return None
        message = _text(meta, "message") or ""
        if message.startswith("portconf:"):
            return cls(profiles_changed=True)
        if message != "device:sync":
            return cls()
        return cls(
            devices=tuple(
                device
                for item in _mappings(data)
                # Without all of these, a port could seem to have changed
                if item.keys() >= {"port_overrides", "port_table", "state"}
                and (device := Device.from_raw(item))
            )
        )


def parse_all[T](items: Iterable[T | None]) -> list[T]:
    """Drop the items a parser could not identify."""
    return [item for item in items if item is not None]
