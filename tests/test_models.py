"""Tests for parsing untrusted controller data."""

from typing import Any

import pytest

from custom_components.unifi_port_profile.models import (
    Client,
    Device,
    Port,
    PortProfile,
    PortRef,
    Site,
    SystemInfo,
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
    """Only the known states count as connected or offline."""
    result = Device.from_raw(device(state=state))
    assert result is not None
    assert not result.is_connected
    assert result.is_offline is (state == 0)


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


def test_port_with_direct_settings_has_no_profile() -> None:
    """A profile the port table still reports is outdated."""
    port = Port.from_raw(1, {"portconf_id": "old"}, {"forward": "native"})
    assert port.profile_id is None


def test_profile_and_site_need_an_identity() -> None:
    """Names are optional, identities are not."""
    assert PortProfile.from_raw({"name": "x"}) is None
    assert PortProfile.from_raw({"_id": "a"}) == PortProfile(profile_id="a", name="a")
    assert Site.from_raw({"desc": "x"}) is None
    assert Site.from_raw({"name": "a"}) == Site(name="a", description="a", role=None)
    assert SystemInfo.from_raw({}) == SystemInfo(controller_id=None, version=None)


@pytest.mark.parametrize("changes", [{"sw_mac": None}, {"sw_port": None}])
def test_client_without_port(changes: dict[str, Any]) -> None:
    """A location needs both the switch and the port."""
    raw = {"ip": "192.0.2.5", "is_wired": True, "sw_mac": MAC.upper(), "sw_port": 1}
    assert Client.from_raw(raw).port == PortRef(MAC, 1)
    client = Client.from_raw(raw | changes)
    assert client.port is None
    assert client.is_wired


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        (None, False),
        ({"port_idx": 1, "name": "x", "setting_preference": "auto"}, False),
        ({"portconf_id": "a", "setting_preference": "manual"}, False),
        ({"portconf_id": "a", "poe_mode": "off"}, False),
        ({"portconf_id": "a", "native_networkconf_id": ""}, True),
        ({"portconf_id": "", "poe_mode": "auto"}, True),
        ({"forward": "disabled"}, True),
        ({"x_unknown": 1}, True),
    ],
)
def test_direct_settings(override: dict[str, Any] | None, expected: bool) -> None:
    """Settings a profile would replace are recognized, also unknown ones."""
    assert Port.from_raw(1, {}, override).has_direct_settings is expected


def test_links() -> None:
    """Neighbors stay visible even if they cannot be identified."""
    result = Device.from_raw(
        device(
            downlink_table=[{"mac": MAC, "port_idx": 2}],
            lldp_table=[{"chassis_id": "name", "local_port_idx": 3}, {}, "broken"],
        )
    )
    assert result is not None
    assert [(i.mac, i.port_index) for i in result.downlinks] == [(MAC, 2)]
    assert [(i.mac, i.port_index) for i in result.neighbors] == [
        (None, 3),
        (None, None),
        (None, None),
    ]
    malformed = Device.from_raw(device(lldp_table="broken"))
    assert malformed is not None
    assert [(i.mac, i.port_index) for i in malformed.neighbors] == [(None, None)]


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({"op_mode": "aggregate", "aggregate_members": [1, 2]}, [True, True, False]),
        ({"op_mode": "aggregate", "aggregate_members": []}, [None] * 3),
        ({"op_mode": "aggregate", "aggregate_members": ["2"]}, [None] * 3),
        ({"op_mode": "aggregate", "aggregate_num_ports": 2}, [None] * 3),
        ({"op_mode": "switch", "aggregate_members": [2]}, [False] * 3),
    ],
)
def test_configured_aggregation(
    override: dict[str, Any], expected: list[bool | None]
) -> None:
    """Members are known before the port table shows them."""
    table = [{"port_idx": index, "aggregated_by": False} for index in (1, 2, 3)]
    result = Device.from_raw(
        device(port_table=table, port_overrides=[{"port_idx": 1, **override}])
    )
    assert result is not None
    assert [port.is_aggregated for port in result.ports.values()] == expected


@pytest.mark.parametrize("key", ["", MAC, f"{MAC}_0", f"{MAC}_x", "x_1", f"{MAC}_1_2"])
def test_malformed_port_key(key: str) -> None:
    """Only complete identities are accepted."""
    assert PortRef.from_key(key) is None


def test_port_key() -> None:
    """The stored identity can be read back."""
    port = PortRef(MAC, 12)
    assert port.key == f"{MAC}_12"
    assert PortRef.from_key(port.key) == port
