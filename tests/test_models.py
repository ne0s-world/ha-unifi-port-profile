"""Tests for parsing untrusted controller data."""

from typing import Any

import pytest

from custom_components.unifi_port_profile.models import (
    Device,
    Port,
    PortProfile,
    Site,
    SystemInfo,
    WiredClient,
)

MAC = "02:00:00:00:00:01"


def device(**changes: Any) -> dict[str, Any]:
    """Return a minimal raw device."""
    return {"_id": "id", "mac": MAC, "type": "usw", "state": 1, **changes}


@pytest.mark.parametrize(
    "changes",
    [
        {"_id": None},
        {"_id": 5},
        {"mac": None},
        {"mac": "not-a-mac"},
        {"adopted": False},
    ],
)
def test_unidentified_devices_are_skipped(changes: dict[str, Any]) -> None:
    """Devices without identity, or of a neighbour, are not used."""
    assert Device.from_raw(device(**changes)) is None


def test_minimal_device() -> None:
    """Optional data may be missing or malformed."""
    result = Device.from_raw(
        device(mac=MAC.upper(), port_table="broken", uplink={"uplink_mac": "x"})
    )
    assert result is not None
    assert result.mac == MAC
    assert result.name == "UniFi"
    assert result.ports == {}
    assert result.uplink is None


@pytest.mark.parametrize("state", [0, "1", None, 5])
def test_device_not_connected(state: object) -> None:
    """Only the known state counts as connected."""
    result = Device.from_raw(device(state=state))
    assert result is not None
    assert not result.is_connected


@pytest.mark.parametrize("duplicated", ["port_table", "port_overrides"])
def test_duplicate_ports_are_left_out(duplicated: str) -> None:
    """A port that cannot be told apart is not offered."""
    raw = device(
        port_table=[{"port_idx": 1}, {"port_idx": 2}],
        port_overrides=[{"port_idx": 1}],
    )
    raw[duplicated].append({"port_idx": 1})
    result = Device.from_raw(raw)
    assert result is not None
    assert set(result.ports) == {2}
    assert result.ambiguous_ports == {1}


@pytest.mark.parametrize("index", [None, 0, -1, "1", True, 1.0])
def test_ports_without_valid_index_are_skipped(index: object) -> None:
    """Gateway interfaces and malformed indexes are no switch ports."""
    result = Device.from_raw(device(port_table=[{"port_idx": index}, "broken"]))
    assert result is not None
    assert result.ports == {}


@pytest.mark.parametrize(
    ("value", "expected"),
    [(True, True), (False, False), (None, None), (0, None), ("false", None)],
)
def test_uplink_flag_is_never_guessed(value: object, expected: bool | None) -> None:
    """Missing role information stays unknown instead of becoming False."""
    port = Port.from_raw(1, {"is_uplink": value}, None)
    assert port.is_uplink is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"aggregated_by": False}, False),
        ({"aggregated_by": True}, True),
        ({"aggregated_by": 3}, True),
        ({"aggregated_by": 0}, True),
        ({}, None),
        ({"aggregated_by": "x"}, None),
    ],
)
def test_aggregation(raw: dict[str, Any], expected: bool | None) -> None:
    """Only an explicit false means the port is not aggregated."""
    assert Port.from_raw(1, raw, None).is_aggregated is expected


def test_override_wins_over_reported_values() -> None:
    """The configuration is preferred, both sources stay visible."""
    port = Port.from_raw(
        1,
        {"name": "Port 1", "portconf_id": "old", "op_mode": "switch"},
        {"name": "Desk", "portconf_id": "new", "op_mode": "mirror"},
    )
    assert (port.name, port.op_mode, port.profile_id) == ("Desk", "mirror", "new")
    assert port.reported_profile_id == "old"
    assert port.has_override


def test_port_without_profile() -> None:
    """No profile is reported as None, not as a default profile."""
    port = Port.from_raw(7, {"portconf_id": ""}, {})
    assert port.profile_id is None
    assert port.name == "Port 7"
    assert port.has_override


def test_profile_and_site_need_an_identity() -> None:
    """Names are optional, identities are not."""
    assert PortProfile.from_raw({"name": "x"}) is None
    assert PortProfile.from_raw({"_id": "a"}) == PortProfile(profile_id="a", name="a")
    assert Site.from_raw({"desc": "x"}) is None
    assert Site.from_raw({"name": "a"}) == Site(name="a", description="a", role=None)
    assert SystemInfo.from_raw({}) == SystemInfo(controller_id=None, version=None)


@pytest.mark.parametrize(
    "changes",
    [
        {"is_wired": False},
        {"is_wired": None},
        {"mac": None},
        {"sw_mac": None},
        {"sw_port": None},
    ],
)
def test_clients_without_port_are_skipped(changes: dict[str, Any]) -> None:
    """Only clients with a known switch port are useful."""
    raw = {"mac": MAC, "is_wired": True, "sw_mac": MAC, "sw_port": 1}
    assert WiredClient.from_raw(raw) is not None
    assert WiredClient.from_raw(raw | changes) is None
