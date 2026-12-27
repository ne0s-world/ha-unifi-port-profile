"""Tests that the probe changes nothing and reveals nothing."""

import asyncio
import getpass
import json
import logging
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts import probe

from .fake_controller import (
    CLIENT_MAC,
    PASSWORD,
    PROFILE_IOT,
    USERNAME,
    FakeController,
    Fault,
)

SECRETS = {
    "name": "Private Name",
    "mac": "02:00:00:00:00:99",
    "id": "0123456789abcdef01234567",
    "ip": "192.0.2.77",
}


@pytest.fixture
def report_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the report to a temporary directory."""
    path = tmp_path / "captures" / "probe.json"
    monkeypatch.setattr(probe, "REPORT", path)
    return path


@pytest.fixture
def answers(
    address: tuple[str, int], monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """Answer the questions of the probe. Tests may change the answers."""
    host, port = address
    result = {
        "Controller address": host,
        "Port": str(port),
        "Compare": "yes",
        "Site": "",
        "Username": USERNAME,
        "IP address of Home": "192.0.2.10",
    }

    def answer(prompt: str) -> str:
        return next(v for k, v in result.items() if prompt.startswith(k))

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: PASSWORD)
    return result


def strings(value: object) -> Iterator[str]:
    """Return all strings of a JSON document, including keys."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


async def test_report(
    answers: dict[str, str], report_path: Path, controller: FakeController
) -> None:
    """The report answers the open questions with a single login."""
    controller.switch["port_overrides"].append(
        {
            "port_idx": 4,
            "portconf_id": PROFILE_IOT,
            "native_networkconf_id": SECRETS["id"],
            "excluded_networkconf_ids": [SECRETS["id"]],
            "tagged_vlan_mgmt": "custom",
        }
    )
    controller.switch["downlink_table"] = [{"mac": SECRETS["mac"], "port_idx": 2}]
    assert await probe.async_main() == 0

    report = json.loads(report_path.read_text())
    assert report["system"] == {"version": "0.0.1", "has_controller_id": True}
    assert report["sites"] == {"count": 1, "roles": ["admin"]}
    assert report["profiles"]["id_formats"] == ["24 hex digits"]
    switch = next(d for d in report["devices"]["items"] if d["type"] == "usw")
    assert switch["model"] == "USL8LP"
    assert switch["ports"][0]["is_uplink"] is True
    assert switch["ports"][0]["attr_no_edit"] == "<missing>"
    assert switch["overrides"][1]["native_networkconf_id"] == ""
    assert switch["overrides"][2] == {
        "port_idx": 4,
        "portconf_id": "profile-2",
        "native_networkconf_id": "network-1",
        "excluded_networkconf_ids": ["network-1"],
        "tagged_vlan_mgmt": "custom",
    }
    assert report["locations"]["home_assistant"] == f"{switch['alias']} port 4"
    assert report["locations"]["controller"] == "not found"
    assert report["locations"]["clients"] == 1
    link = next(item for item in report["locations"]["links"] if item["type"] == "usw")
    assert link["uplink"]["port"] == 1
    assert link["last_uplink"] == "<missing>"
    assert link["downlinks"] == [{"to": "device-3", "port": 2}]
    assert controller.logins == 1
    assert controller.writes == []


async def test_nothing_private_is_reported(
    answers: dict[str, str], report_path: Path, controller: FakeController
) -> None:
    """Private values stay out, wherever a controller may put them."""
    for device in controller.devices:
        for item in (device, *device["port_table"], *device["port_overrides"]):
            item["name"] = SECRETS["name"]
            item["x_password"] = PASSWORD
            item["nested"] = {SECRETS["mac"]: SECRETS["ip"], "deep": dict(SECRETS)}
        device["ip"] = SECRETS["ip"]
        device["lldp_table"] = [
            {"chassis_id": SECRETS["mac"], "local_port_idx": SECRETS["ip"]}
        ]
        device["last_uplink"] = {
            "uplink_mac": SECRETS["mac"],
            "uplink_remote_port": SECRETS["name"],
            "type": SECRETS["mac"],
        }
        device["version"] = SECRETS["ip"] + "x"
        device["model"] = SECRETS["name"]
        device["port_overrides"].append(
            {
                "port_idx": 4,
                "forward": SECRETS["id"],
                "op_mode": SECRETS["mac"],
                "speed": SECRETS["ip"],
                "other_id": SECRETS["mac"],
                "port_security_mac_address": [SECRETS["mac"]],
                "0123456789abcdef01234567": 1,
            }
        )
    for profile in controller.profiles:
        profile["name"] = SECRETS["name"]
        profile["site_id"] = SECRETS["id"]
    original = {
        str(value)
        for item in (*controller.devices, *controller.profiles)
        for key, value in item.items()
        if key in {"_id", "mac"}
    }
    assert await probe.async_main() == 0

    text = report_path.read_text()
    private = {*SECRETS.values(), *original, PASSWORD, USERNAME, CLIENT_MAC}
    private |= {"192.0.2.10", "127.0.0.1", "Synthetic", "synthetic-id"}
    assert [value for value in private if value in text] == []
    assert all(len(value) < 48 for value in strings(json.loads(text)))


async def test_declined_certificate(
    answers: dict[str, str], report_path: Path, controller: FakeController
) -> None:
    """Without confirmation no credentials are asked for or sent."""
    answers["Compare"] = "no"
    del answers["Username"]
    assert await probe.async_main() == 1
    assert controller.requests == []
    assert not report_path.exists()


async def test_failing_section(
    answers: dict[str, str], report_path: Path, controller: FakeController
) -> None:
    """A section the account may not read does not stop the others."""
    controller.fail_next("GET", "/rest/portconf", Fault.MALFORMED)
    controller.fail_next("GET", "/stat/sta", Fault.UNAVAILABLE)
    controller.fail_next("GET", "/self/sites", Fault.UNAVAILABLE)
    assert await probe.async_main() == 0
    report = json.loads(report_path.read_text())
    assert report["profiles"] == "InvalidResponseError"
    assert report["sites"] == "CannotConnectError"
    assert report["locations"] == "not available"
    assert report["devices"]["items"]


async def test_wrong_password_is_tried_once(
    answers: dict[str, str],
    report_path: Path,
    controller: FakeController,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A rejected login ends the probe without showing the password."""
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "wrong-secret")
    monkeypatch.setattr(logging, "disable", lambda level: None)
    assert await asyncio.to_thread(probe.main) == 1
    output = capsys.readouterr()
    assert "AuthenticationError" in output.out
    assert "wrong-secret" not in output.out + output.err
    assert controller.logins == 1
    assert not report_path.exists()


def test_visible_password_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The probe stops if the terminal would show the password."""

    def visible(prompt: str) -> str:
        warnings.warn("echo", getpass.GetPassWarning, stacklevel=1)
        return PASSWORD

    monkeypatch.setattr(getpass, "getpass", visible)
    with pytest.raises(getpass.GetPassWarning):
        probe._ask_password()
