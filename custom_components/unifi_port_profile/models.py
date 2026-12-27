"""Validated, immutable views of the controller data the integration needs.

Controller data is untrusted. Parsers skip what cannot be identified and keep
missing safety information as ``None``, so that callers can fail closed instead
of mistaking "unknown" for "no".
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Self

_MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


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
    override_profile_id: str | None
    """Profile configured in ``port_overrides``."""
    reported_profile_id: str | None
    """Profile reported in ``port_table``, may lag behind the configuration."""

    @property
    def profile_id(self) -> str | None:
        """Return the assigned profile, preferring the configuration."""
        return self.override_profile_id or self.reported_profile_id

    @classmethod
    def from_raw(
        cls, index: int, raw: Mapping[str, Any], override: Mapping[str, Any] | None
    ) -> Self:
        """Create from a ``port_table`` entry and the matching override."""
        configured = override or {}
        # The controller sends false, or the index of the aggregating port
        aggregated_by = raw.get("aggregated_by")
        is_aggregated: bool | None = None
        if isinstance(aggregated_by, int):
            is_aggregated = aggregated_by is not False
        return cls(
            index=index,
            name=_text(configured, "name") or _text(raw, "name") or f"Port {index}",
            is_up=_flag(raw, "up"),
            is_uplink=_flag(raw, "is_uplink"),
            op_mode=_text(configured, "op_mode") or _text(raw, "op_mode"),
            is_aggregated=is_aggregated,
            has_override=override is not None,
            override_profile_id=_text(configured, "portconf_id"),
            reported_profile_id=_text(raw, "portconf_id"),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Uplink:
    """The remote end of a device's uplink."""

    mac: str
    port_index: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Device:
    """An adopted UniFi device."""

    device_id: str
    mac: str
    name: str
    model: str | None
    version: str | None
    device_type: str | None
    is_connected: bool
    uplink: Uplink | None
    ports: Mapping[int, Port]
    ambiguous_ports: frozenset[int]
    """Indexes listed more than once. They are left out of ``ports``."""

    @property
    def is_switch(self) -> bool:
        """Return if the device is a switch."""
        return self.device_type == "usw"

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
            name=_text(raw, "name") or _text(raw, "model") or "UniFi",
            model=_text(raw, "model"),
            version=_text(raw, "version"),
            device_type=_text(raw, "type"),
            is_connected=raw.get("state") == 1,
            uplink=uplink,
            ports={
                index: Port.from_raw(index, port, overrides.items.get(index))
                for index, port in sorted(table.items.items())
                if index not in ambiguous
            },
            ambiguous_ports=ambiguous,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class WiredClient:
    """Where a wired client is connected."""

    mac: str
    ip: str | None
    switch_mac: str
    port_index: int

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Self | None:
        """Create from an item of ``stat/sta``."""
        mac = _mac(raw, "mac")
        switch_mac = _mac(raw, "sw_mac")
        port_index = _index(raw, "sw_port")
        if (
            raw.get("is_wired") is not True
            or mac is None
            or switch_mac is None
            or port_index is None
        ):
            return None
        return cls(
            mac=mac, ip=_text(raw, "ip"), switch_mac=switch_mac, port_index=port_index
        )


@dataclass(frozen=True, slots=True)
class _Indexed:
    """Port entries by index, and the indexes that occur more than once."""

    items: Mapping[int, Mapping[str, Any]]
    ambiguous: frozenset[int]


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


def parse_all[T](items: Iterable[T | None]) -> list[T]:
    """Drop the items a parser could not identify."""
    return [item for item in items if item is not None]
