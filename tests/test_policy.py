"""Tests for the rules that protect ports."""

from typing import Any

import pytest

from custom_components.unifi_port_profile.models import (
    Client,
    Device,
    PortRef,
    parse_all,
)
from custom_components.unifi_port_profile.policy import (
    Endpoint,
    Policy,
    PolicySettings,
    Protection,
    unique_labels,
)

SWITCH = "02:00:00:00:00:01"
OTHER_SWITCH = "02:00:00:00:00:02"
GATEWAY = "02:00:00:00:00:03"
AP = "02:00:00:00:00:04"
FOREIGN = "02:00:00:00:00:99"

HA_IP = "192.0.2.10"
CONTROLLER_IP = "192.0.2.11"
ADDRESSES = {Endpoint.HOME_ASSISTANT: {HA_IP}, Endpoint.CONTROLLER: {CONTROLLER_IP}}
ELSEWHERE: dict[Endpoint, PortRef | None] = dict.fromkeys(Endpoint)

type Raw = dict[str, Any]


def switch(mac: str = SWITCH, *, port: Raw | None = None, **changes: Any) -> Raw:
    """Return a switch whose only port is a normal one unless changed."""
    entry = {
        "port_idx": 1,
        "is_uplink": False,
        "aggregated_by": False,
        "op_mode": "switch",
        **(port or {}),
    }
    return {
        "_id": mac,
        "mac": mac,
        "type": "usw",
        "state": 1,
        "port_table": [entry],
        **changes,
    }


def access_point(uplink_port: int | None = None, **changes: Any) -> Raw:
    """Return an access point behind the switch."""
    uplink = {"uplink_mac": SWITCH, "uplink_remote_port": uplink_port}
    return {"_id": AP, "mac": AP, "type": "uap", "state": 1, "uplink": uplink} | changes


def check(
    *devices: Raw,
    clients: tuple[Raw, ...] = (),
    management: dict[Endpoint, PortRef | None] | None = None,
    released: frozenset[PortRef] = frozenset(),
) -> Protection | None:
    """Return the protection of port 1 of the first device."""
    parsed = parse_all(Device.from_raw(raw) for raw in devices)
    policy = Policy.create(
        parsed,
        [Client.from_raw(raw) for raw in clients],
        ADDRESSES,
        PolicySettings(
            management=ELSEWHERE if management is None else management,
            released=released,
        ),
    )
    return policy.check(parsed[0], parsed[0].ports[1])


def client(ip: str, port: int | None = 1, **changes: Any) -> Raw:
    """Return a client connected to the switch."""
    raw = {"ip": ip, "is_wired": True, "sw_mac": SWITCH, "sw_port": port}
    return raw | changes


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        ({}, None),
        ({"is_uplink": True}, Protection.UPLINK),
        ({"is_uplink": None}, Protection.UNKNOWN_ROLE),
        ({"aggregated_by": 2}, Protection.AGGREGATED),
        ({"aggregated_by": None}, Protection.UNKNOWN_ROLE),
        ({"op_mode": "aggregate"}, Protection.OPERATION_MODE),
        ({"op_mode": "mirror"}, Protection.OPERATION_MODE),
        ({"op_mode": None}, Protection.UNKNOWN_ROLE),
    ],
)
def test_role(port: Raw, expected: Protection | None) -> None:
    """Only a port known to be a plain access port may be changed."""
    assert check(switch(port=port)) is expected


def test_device_behind_port() -> None:
    """The uplink reported by a device protects the port, also when offline."""
    assert check(switch(), access_point(1)) is Protection.UNIFI_DEVICE
    assert check(switch(), access_point(1, state=0)) is Protection.UNIFI_DEVICE
    assert check(switch(), access_point(2)) is None


@pytest.mark.parametrize("table", ["downlink_table", "lldp_table"])
def test_device_known_by_the_switch_only(table: str) -> None:
    """One of both ends knowing the port is enough."""
    link = {"mac": AP, "port_idx": 1, "chassis_id": AP, "local_port_idx": 1}
    result = check(switch() | {table: [link]}, access_point(None))
    assert result is Protection.UNIFI_DEVICE
    link |= {"port_idx": 2, "local_port_idx": 2}
    assert check(switch() | {table: [link]}, access_point(None)) is None


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (1, Protection.UNKNOWN_TOPOLOGY),
        (4, Protection.UNKNOWN_TOPOLOGY),
        (None, Protection.UNKNOWN_TOPOLOGY),
        (0, None),
    ],
)
def test_device_without_port(state: int | None, expected: Protection | None) -> None:
    """A device behind an unknown port blocks the switch unless it is offline."""
    assert check(switch(), access_point(None, state=state)) is expected


def test_unclear_device_blocks_only_its_switch() -> None:
    """Other switches stay usable."""
    other = switch(OTHER_SWITCH, uplink={"uplink_mac": GATEWAY})
    gateway = {"_id": "g", "mac": GATEWAY, "type": "ugw", "state": 1}
    assert check(other, switch(), access_point(None), gateway) is None


def test_unidentified_neighbor_without_port() -> None:
    """Nothing can be concluded from an entry without any identity."""
    placed = {"local_port_idx": 2}
    assert check(switch(lldp_table=[placed, {}])) is Protection.UNKNOWN_TOPOLOGY


def test_foreign_neighbor() -> None:
    """The port has to be released, and only that port is."""
    raw = switch(lldp_table=[{"chassis_id": FOREIGN, "local_port_idx": 1}])
    assert check(raw) is Protection.FOREIGN_NEIGHBOR
    other = frozenset({PortRef(SWITCH, 2)})
    assert check(raw, released=other) is Protection.FOREIGN_NEIGHBOR
    assert check(raw, released=frozenset({PortRef(SWITCH, 1)})) is None


@pytest.mark.parametrize(
    "raw",
    [
        switch(port={"is_uplink": True}),
        switch(
            port={"op_mode": "mirror"},
        ),
        switch(downlink_table=[{"mac": AP, "port_idx": 1}]),
    ],
)
def test_release_does_not_lift_other_protections(raw: Raw) -> None:
    """There is no bypass for protected ports."""
    assert check(raw, released=frozenset({PortRef(SWITCH, 1)})) is not None


def test_direct_settings() -> None:
    """Settings made for the port must not be replaced."""
    override = {"port_idx": 1, "forward": "native"}
    result = check(switch(port_overrides=[override]))
    assert result is Protection.DIRECT_SETTINGS


@pytest.mark.parametrize("address", [HA_IP, CONTROLLER_IP])
def test_management_port_is_found(address: str) -> None:
    """The ports of both ends are protected, whatever the user answered."""
    assert check(switch(), clients=(client(address),)) is Protection.MANAGEMENT
    assert check(switch(), clients=(client(address, 2),)) is None


def test_management_port_named_by_the_user() -> None:
    """An answer adds to what is found."""
    management = ELSEWHERE | {Endpoint.CONTROLLER: PortRef(SWITCH, 1)}
    assert check(switch(), management=management) is Protection.MANAGEMENT
    clients = (client(HA_IP, 2), client(CONTROLLER_IP, 2))
    result = check(switch(), clients=clients, management=management)
    assert result is Protection.MANAGEMENT


@pytest.mark.parametrize(
    "found",
    [
        (),
        (client("192.0.2.200"),),
        (client(CONTROLLER_IP, 2),),
        (client(CONTROLLER_IP, 2), client(HA_IP, None)),
        (client(CONTROLLER_IP, 2), client(HA_IP, 2), client(HA_IP, None)),
        (client(CONTROLLER_IP, 2), client(HA_IP, None, is_wired=None)),
    ],
)
def test_unknown_management_port(found: tuple[Raw, ...]) -> None:
    """Without an answer nothing may be changed."""
    result = check(switch(), clients=found, management={})
    assert result is Protection.UNKNOWN_MANAGEMENT
    assert check(switch(), clients=found) is None


CONSOLE: Raw = {
    "_id": "g",
    "mac": GATEWAY,
    "type": "udm",
    "ip": CONTROLLER_IP,
    "state": 1,
}
WIRELESS = client(HA_IP, None, is_wired=False, ap_mac=AP)
MESH = "02:00:00:00:00:05"


def test_management_without_switch_port() -> None:
    """Wireless clients and UniFi devices are protected by their uplink."""
    root = switch(uplink={"uplink_mac": GATEWAY})
    result = check(root, CONSOLE, access_point(2), clients=(WIRELESS,), management={})
    assert result is None
    result = check(root, CONSOLE, access_point(1), clients=(WIRELESS,), management={})
    assert result is Protection.UNIFI_DEVICE
    # The switch knows the port although the access point does not report it
    listing = root | {"downlink_table": [{"mac": AP, "port_idx": 2}]}
    unknown = access_point(uplink=None)
    result = check(listing, CONSOLE, unknown, clients=(WIRELESS,), management={})
    assert result is None
    # An access point without cable, behind another one
    mesh = access_point(_id=MESH, mac=MESH, uplink={"uplink_mac": AP})
    behind_mesh = WIRELESS | {"ap_mac": MESH}
    result = check(
        root, CONSOLE, access_point(2), mesh, clients=(behind_mesh,), management={}
    )
    assert result is None


@pytest.mark.parametrize(
    ("devices", "clients"),
    [
        # An address that an offline device had before
        (({**CONSOLE, "state": 0, "ip": HA_IP},), (client(CONTROLLER_IP, 2),)),
        # A console that nobody knows the port of
        ((CONSOLE,), (client(HA_IP, 2),)),
        ((access_point(uplink=None),), (client(CONTROLLER_IP, 2), WIRELESS)),
        ((), (client(CONTROLLER_IP, 2), WIRELESS)),
        # A switch behind an access point does not make it a gateway
        (
            (
                access_point(uplink=None),
                switch(OTHER_SWITCH, uplink={"uplink_mac": AP}),
            ),
            (client(CONTROLLER_IP, 2), WIRELESS),
        ),
        # A cable to an access point, or to a switch, that nobody can place
        (
            (access_point(uplink=None),),
            (client(CONTROLLER_IP, 2), client(HA_IP, 3, sw_mac=AP)),
        ),
        (
            (switch(OTHER_SWITCH),),
            (client(CONTROLLER_IP, 2), client(HA_IP, 3, sw_mac=OTHER_SWITCH)),
        ),
        ((), (client(CONTROLLER_IP, 2), client(HA_IP, 3, sw_mac=FOREIGN))),
        ((), (client(CONTROLLER_IP, 2), WIRELESS | {"ap_mac": None})),
        # Two access points that claim to be behind each other
        (
            (
                access_point(uplink={"uplink_mac": MESH}),
                access_point(_id=MESH, mac=MESH, uplink={"uplink_mac": AP}),
            ),
            (client(CONTROLLER_IP, 2), WIRELESS),
        ),
    ],
)
def test_management_behind_unknown_port(
    devices: tuple[Raw, ...], clients: tuple[Raw, ...]
) -> None:
    """A UniFi device only counts as found if the port to it is known."""
    result = check(switch(), *devices, clients=clients, management={})
    assert result is Protection.UNKNOWN_MANAGEMENT


def test_management_behind_another_switch() -> None:
    """The port to the other switch is protected, all others stay usable."""
    clients = (client(CONTROLLER_IP, 2), client(HA_IP, 3, sw_mac=OTHER_SWITCH))
    for port, expected in ((2, None), (1, Protection.UNIFI_DEVICE)):
        uplink = {"uplink_mac": SWITCH, "uplink_remote_port": port}
        other = switch(OTHER_SWITCH, uplink=uplink)
        assert check(switch(), other, clients=clients, management={}) is expected


def test_malformed_neighbors() -> None:
    """A table that cannot be read is not an empty one."""
    assert check(switch(lldp_table="x")) is Protection.UNKNOWN_TOPOLOGY
    assert check(switch(lldp_table=None)) is None


def test_aggregation_that_is_only_configured() -> None:
    """The port table may lag behind a new link aggregation."""
    lead = {"port_idx": 2, "op_mode": "aggregate"}
    known = switch(port_overrides=[lead | {"aggregate_members": [1, 2]}])
    assert check(known) is Protection.AGGREGATED
    assert check(switch(port_overrides=[lead])) is Protection.UNKNOWN_ROLE


def test_labels() -> None:
    """Repeated names are told apart, others stay as they are."""
    assert unique_labels({"a": "A", "b": "B"}) == {"a": "A", "b": "B"}
    assert unique_labels({"1-000001": "A", "2-000002": "A", "3": "B"}) == {
        "1-000001": "A (000001)",
        "2-000002": "A (000002)",
        "3": "B",
    }
    # The same end of the ID, and a name that looks like a label
    labels = unique_labels({"1-same-id": "A", "2-same-id": "A", "3": "A (1-same-id)"})
    assert len(set(labels.values())) == 3
