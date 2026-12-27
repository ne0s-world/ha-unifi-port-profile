"""Tests for the dialogs against the simulated controller."""

from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util.ssl import get_default_context
from pytest_homeassistant.common import MockConfigEntry

from custom_components.unifi_port_profile import config_flow, connection
from custom_components.unifi_port_profile.api import UnifiApi
from custom_components.unifi_port_profile.config_flow import _parse_host
from custom_components.unifi_port_profile.const import DOMAIN
from custom_components.unifi_port_profile.errors import MfaRequiredError
from custom_components.unifi_port_profile.policy import Endpoint
from custom_components.unifi_port_profile.tls import ServerCertificate

from .conftest import Identity, state
from .fake_controller import (
    CLIENT_IP,
    CONTROLLER_ID,
    GATEWAY_IP,
    PASSWORD,
    PROFILE_ALL,
    PROFILE_GUEST,
    PROFILE_IOT,
    SWITCH_MAC,
    USERNAME,
    FakeController,
    Fault,
)
from .flows import TRANSLATIONS, Dialog

PORT_2 = f"{SWITCH_MAC}_2"
PORT_3 = f"{SWITCH_MAC}_3"
PORT_4 = f"{SWITCH_MAC}_4"
ALL_PROFILES = [PROFILE_ALL, PROFILE_IOT, PROFILE_GUEST]
UNIQUE_ID = f"{CONTROLLER_ID}_default"

pytestmark = pytest.mark.usefixtures(
    "enable_custom_integrations", "allow_rejected_handshakes"
)


@pytest.fixture(autouse=True)
def addresses() -> Generator[dict[Endpoint, frozenset[str]]]:
    """Locate both ends. The simulated controller itself is on loopback."""
    result = {
        Endpoint.HOME_ASSISTANT: frozenset({CLIENT_IP}),
        Endpoint.CONTROLLER: frozenset({GATEWAY_IP}),
    }

    async def get(host: str) -> dict[Endpoint, frozenset[str]]:
        return result

    with patch.object(connection, "async_get_addresses", get):
        yield result


@pytest.fixture
def credentials(address: tuple[str, int]) -> dict[str, Any]:
    """Return valid input for the connection form."""
    host, port = address
    return {"host": host, "port": port, "username": USERNAME, "password": PASSWORD}


@pytest.fixture
def entry(
    hass: HomeAssistant, credentials: dict[str, Any], identity: Identity
) -> MockConfigEntry:
    """Return an entry that is set up but not loaded."""
    result = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UNIQUE_ID,
        data=credentials | {"site": "default", "certificate": identity.pem},
        options={
            "ports": {PORT_2: [PROFILE_ALL, PROFILE_IOT]},
            "management": {},
            "released": [],
        },
    )
    result.add_to_hass(hass)
    return result


@pytest.fixture
def official(hass: HomeAssistant, credentials: dict[str, Any]) -> MockConfigEntry:
    """Return an entry of the official integration."""
    result = MockConfigEntry(
        domain="unifi",
        title="Official",
        data=credentials | {"site": "default", "verify_ssl": False},
    )
    result.add_to_hass(hass)
    return result


async def start(hass: HomeAssistant) -> Dialog:
    """Start the setup."""
    manager = hass.config_entries.flow
    return Dialog(manager, await manager.async_init(DOMAIN, context={"source": "user"}))


async def start_options(hass: HomeAssistant, entry: MockConfigEntry) -> Dialog:
    """Open the options."""
    manager = hass.config_entries.options
    return Dialog(manager, await manager.async_init(entry.entry_id))


async def connect(hass: HomeAssistant, credentials: dict[str, Any]) -> Dialog:
    """Get past the connection, including the certificate."""
    dialog = await start(hass)
    await dialog.submit(**credentials)
    assert dialog.step == "certificate"
    await dialog.submit()
    return dialog


async def test_setup(
    hass: HomeAssistant,
    credentials: dict[str, Any],
    controller: FakeController,
    identity: Identity,
) -> None:
    """The whole setup works on both platforms and leads to a loaded entry."""
    dialog = await start(hass)
    assert dialog.step == "connection"
    assert dialog.suggested("port") == 443
    assert dialog.suggested("password") is None

    await dialog.submit(**credentials)
    assert dialog.step == "certificate"
    assert dialog.placeholders == {
        "fingerprint": ServerCertificate(identity.pem).fingerprint
    }
    assert controller.requests == []

    await dialog.submit()
    assert dialog.step == "switches"
    assert dialog.options("switches") == {SWITCH_MAC: "Synthetic Switch"}
    await dialog.submit(switches=[SWITCH_MAC])
    assert dialog.step == "ports"
    assert dialog.options("ports") == {
        PORT_2: "Synthetic Switch · 2 · Desk",
        PORT_3: "Synthetic Switch · 3",
    }
    assert dialog.placeholders == {
        "protected": "Synthetic Switch · 1, Synthetic Switch · 4",
        "display_only": "Synthetic Switch · 3",
    }
    await dialog.submit(ports=[PORT_2])
    assert dialog.step == "profiles"
    assert dialog.suggested("profiles") == ALL_PROFILES
    await dialog.submit(profiles=[PROFILE_ALL, PROFILE_IOT], customize=False)
    await hass.async_block_till_done()

    entry = dialog.result["result"]
    assert entry.title == "Synthetic Site"
    assert entry.unique_id == UNIQUE_ID
    assert entry.data == {
        **credentials,
        "site": "default",
        "certificate": identity.pem,
    }
    assert entry.options == {
        "ports": {PORT_2: [PROFILE_ALL, PROFILE_IOT]},
        "management": {},
        "released": [],
    }
    assert state(entry) is ConfigEntryState.LOADED
    assert controller.writes == []


async def test_required_choices(
    hass: HomeAssistant, credentials: dict[str, Any]
) -> None:
    """Every step needs a choice, and each port can get its own profiles."""
    dialog = await connect(hass, credentials)
    await dialog.submit(switches=[])
    assert dialog.errors == {"switches": "nothing_selected"}
    await dialog.submit(switches=[SWITCH_MAC])
    await dialog.submit(ports=[])
    assert dialog.errors == {"ports": "nothing_selected"}
    await dialog.submit(ports=[PORT_2, PORT_3])
    await dialog.submit(profiles=[], customize=True)
    assert dialog.errors == {"profiles": "nothing_selected"}
    await dialog.submit(profiles=[PROFILE_ALL], customize=True)

    assert dialog.step == "port_profiles"
    assert dialog.placeholders == {"port": "Synthetic Switch · 2 · Desk"}
    assert dialog.suggested("profiles") == [PROFILE_ALL]
    await dialog.submit(profiles=[])
    assert dialog.errors == {"profiles": "nothing_selected"}
    await dialog.submit(profiles=[PROFILE_IOT])
    assert dialog.placeholders == {"port": "Synthetic Switch · 3"}
    await dialog.submit(profiles=[PROFILE_GUEST])
    assert dialog.result["options"]["ports"] == {
        PORT_2: [PROFILE_IOT],
        PORT_3: [PROFILE_GUEST],
    }


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"host": "not a host"}, {"host": "invalid_host"}),
        ({"password": "wrong"}, {"base": "invalid_auth"}),
        ({"port": 1}, {"base": "cannot_connect"}),
    ],
)
async def test_connection_errors(
    hass: HomeAssistant,
    credentials: dict[str, Any],
    changes: dict[str, Any],
    error: dict[str, str],
) -> None:
    """Input is kept after an error, except for the password."""
    dialog = await start(hass)
    await dialog.submit(**credentials | changes)
    if dialog.step == "certificate":
        await dialog.submit()
    assert dialog.step == "connection"
    assert dialog.errors == error
    assert dialog.suggested("username") == USERNAME
    assert dialog.suggested("host") == (credentials | changes)["host"]
    assert "description" not in dialog.fields["password"]
    assert "default" not in dialog.fields["password"]

    await dialog.submit(**credentials)
    await dialog.submit()
    assert dialog.step == "switches"


async def test_login_problems(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """Problems with the account are explained."""
    controller.rate_limited = True
    dialog = await connect(hass, credentials)
    assert dialog.errors == {"base": "rate_limited"}
    assert controller.logins == 1

    with patch.object(UnifiApi, "async_login", side_effect=MfaRequiredError):
        await dialog.submit(**credentials)
    assert dialog.errors == {"base": "mfa_required"}

    controller.rate_limited = False
    controller.sites = {}
    await dialog.submit(**credentials)
    await dialog.submit()
    assert dialog.errors == {"base": "no_permission"}


async def test_error_while_reading(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """A failure after the login leads back to the form."""
    controller.fail_next("GET", "/stat/device", Fault.MALFORMED)
    dialog = await connect(hass, credentials)
    assert dialog.step == "connection"
    assert dialog.errors == {"base": "invalid_response"}


async def test_certificate_that_stays_invalid(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """A confirmed certificate that is rejected anyway does not loop."""
    with patch.object(connection, "create_pinned_context") as create:
        create.return_value = get_default_context()
        dialog = await connect(hass, credentials)
    assert dialog.errors == {"base": "invalid_certificate"}
    assert controller.requests == []


async def test_several_sites(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """The site is asked for if there are several."""
    controller.sites = {"default": "Office", "abc": "Office"}
    dialog = await connect(hass, credentials)
    assert dialog.step == "site"
    assert dialog.options("site") == {
        "default": "Office (efault)",
        "abc": "Office (abc)",
    }
    await dialog.submit(site="abc")
    assert dialog.step == "switches"
    assert any("/s/abc/" in request.path for request in controller.requests)


async def test_read_only_account(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """The user learns that changing profiles will not work."""
    controller.read_only = True
    dialog = await connect(hass, credentials)
    assert dialog.step == "read_only"
    assert dialog.placeholders == {"username": USERNAME}
    await dialog.submit()
    assert dialog.step == "switches"


async def test_already_configured(
    hass: HomeAssistant, credentials: dict[str, Any], entry: MockConfigEntry
) -> None:
    """A site can be set up once."""
    dialog = await connect(hass, credentials)
    assert dialog.result["reason"] == "already_configured"


async def test_unusable_controller(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """Without identity, switches or profiles there is nothing to set up."""
    profiles, controller.profiles = controller.profiles, []
    dialog = await connect(hass, credentials)
    assert dialog.result["reason"] == "no_profiles"

    controller.profiles = profiles
    controller.switch["port_table"] = []
    dialog = await connect(hass, credentials)
    assert dialog.result["reason"] == "no_switches"

    controller.controller_id = None
    dialog = await connect(hass, credentials)
    assert dialog.result["reason"] == "no_controller_id"


async def test_all_ports_protected(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """A switch without usable ports cannot be continued with."""
    for port in controller.switch["port_table"]:
        port["is_uplink"] = True
    dialog = await connect(hass, credentials)
    await dialog.submit(switches=[SWITCH_MAC])
    assert dialog.errors == {"switches": "no_ports"}


async def test_management_ports(
    hass: HomeAssistant,
    credentials: dict[str, Any],
    addresses: dict[Endpoint, frozenset[str]],
) -> None:
    """Ports that are not found have to be named, and are then protected."""
    addresses.clear()
    dialog = await connect(hass, credentials)
    assert dialog.step == "management"
    assert len(dialog.options("controller")) == 4

    neither = {"home_assistant_elsewhere": False, "controller_elsewhere": False}
    await dialog.submit(**neither)
    assert dialog.errors == {
        "home_assistant": "port_or_elsewhere",
        "controller": "port_or_elsewhere",
    }
    both = neither | {"home_assistant": PORT_2, "home_assistant_elsewhere": True}
    await dialog.submit(**both | {"controller_elsewhere": True})
    assert dialog.errors == {"home_assistant": "port_or_elsewhere"}

    await dialog.submit(
        home_assistant=PORT_2,
        home_assistant_elsewhere=False,
        controller_elsewhere=True,
    )
    await dialog.submit(switches=[SWITCH_MAC])
    assert set(dialog.options("ports")) == {PORT_3, PORT_4}
    await dialog.submit(ports=[PORT_4])
    await dialog.submit(profiles=[PROFILE_ALL], customize=False)
    assert dialog.result["options"]["management"] == {
        "home_assistant": PORT_2,
        "controller": None,
    }


async def test_foreign_neighbors(
    hass: HomeAssistant, credentials: dict[str, Any], controller: FakeController
) -> None:
    """Ports with foreign equipment are only offered after a release."""
    neighbor = {"chassis_id": "02:00:00:00:00:99"}
    controller.switch["lldp_table"] = [neighbor | {"local_port_idx": 2}]
    controller.switch["port_table"].pop(2)
    dialog = await connect(hass, credentials)
    await dialog.submit(switches=[SWITCH_MAC])
    assert dialog.step == "neighbors"
    assert dialog.options("released") == {PORT_2: "Synthetic Switch · 2 · Desk"}
    assert dialog.suggested("released") == []

    await dialog.submit(released=[])
    assert dialog.errors == {"base": "no_ports"}
    await dialog.submit(released=[PORT_2])
    assert set(dialog.options("ports")) == {PORT_2}
    await dialog.submit(ports=[PORT_2])
    await dialog.submit(profiles=[PROFILE_ALL], customize=False)
    assert dialog.result["options"]["released"] == [PORT_2]


async def test_official_address_only(
    hass: HomeAssistant, credentials: dict[str, Any], official: MockConfigEntry
) -> None:
    """The recommended way takes over no credentials."""
    dialog = await start(hass)
    assert dialog.step == "user"
    await dialog.choose("own_account")
    assert dialog.step == "connection"
    assert dialog.suggested("host") == credentials["host"]
    assert dialog.suggested("port") == credentials["port"]
    assert dialog.suggested("username") is None
    assert dialog.suggested("password") is None


async def test_official_credentials(
    hass: HomeAssistant,
    credentials: dict[str, Any],
    official: MockConfigEntry,
    controller: FakeController,
    identity: Identity,
) -> None:
    """Credentials are only used after choosing so, with a checked certificate."""
    controller.sites = {"other": "Other", "default": "Synthetic Site"}
    dialog = await start(hass)
    await dialog.choose("reuse_credentials")
    assert dialog.step == "certificate"
    await dialog.submit()
    assert dialog.step == "switches"
    await dialog.submit(switches=[SWITCH_MAC])
    await dialog.submit(ports=[PORT_2])
    await dialog.submit(profiles=[PROFILE_ALL], customize=False)
    assert dialog.result["result"].data == {
        **credentials,
        "site": "default",
        "certificate": identity.pem,
    }


async def test_official_credentials_rejected(
    hass: HomeAssistant, official: MockConfigEntry
) -> None:
    """Outdated credentials lead to the form for own ones."""
    hass.config_entries.async_update_entry(
        official, data=official.data | {"password": "outdated"}
    )
    dialog = await start(hass)
    await dialog.choose("reuse_credentials")
    await dialog.submit()
    assert dialog.step == "connection"
    assert dialog.errors == {"base": "invalid_auth"}
    assert dialog.suggested("password") is None


async def test_official_declined_or_ambiguous(
    hass: HomeAssistant, official: MockConfigEntry
) -> None:
    """The user can decline, and choose between several controllers."""
    dialog = await start(hass)
    await dialog.choose("connection")
    assert dialog.suggested("host") is None

    other = MockConfigEntry(
        domain="unifi", title="Other", data=official.data | {"host": "192.0.2.50"}
    )
    other.add_to_hass(hass)
    dialog = await start(hass)
    await dialog.choose("own_account")
    assert dialog.step == "existing"
    assert dialog.options("entry") == {
        official.entry_id: "Official",
        other.entry_id: "Other",
    }
    await dialog.submit(entry=other.entry_id)
    assert dialog.suggested("host") == "192.0.2.50"


async def test_official_entry_of_unknown_structure(
    hass: HomeAssistant, official: MockConfigEntry
) -> None:
    """An entry that cannot be read is not offered."""
    data = {k: v for k, v in official.data.items() if k != "site"}
    hass.config_entries.async_update_entry(official, data=data)
    assert (await start(hass)).step == "connection"


async def test_reauth(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """New credentials replace the old ones, nothing else changes."""
    before = dict(entry.data)
    hass.config_entries.async_update_entry(entry, data=before | {"password": "old"})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert state(entry) is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]

    manager = hass.config_entries.flow
    dialog = Dialog(manager, await manager.async_configure(flows[0]["flow_id"]))
    assert dialog.step == "reauth_confirm"
    assert dialog.suggested("username") == USERNAME
    assert set(dialog.fields) == {"username", "password"}
    await dialog.submit(username=USERNAME, password="wrong")
    assert dialog.errors == {"base": "invalid_auth"}
    await dialog.submit(username=USERNAME, password=PASSWORD)
    await hass.async_block_till_done()
    assert dialog.result["reason"] == "reauth_successful"
    assert entry.data == before
    assert state(entry) is ConfigEntryState.LOADED


async def test_reconfigure(
    hass: HomeAssistant, entry: MockConfigEntry, credentials: dict[str, Any]
) -> None:
    """A known certificate does not have to be confirmed again."""
    before = dict(entry.data)
    options = dict(entry.options)
    hass.config_entries.async_update_entry(entry, data=before | {"host": "old.invalid"})
    dialog = Dialog(hass.config_entries.flow, await entry.start_reconfigure_flow(hass))
    assert dialog.step == "reconfigure"
    assert dialog.suggested("host") == "old.invalid"
    assert dialog.suggested("password") is None
    await dialog.submit(**credentials)
    await hass.async_block_till_done()
    assert dialog.result["reason"] == "reconfigure_successful"
    assert entry.data == before
    assert entry.options == options


async def test_reconfigure_new_certificate(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    credentials: dict[str, Any],
    identity: Identity,
    other_identity: Identity,
) -> None:
    """A different certificate is a decision for the user."""
    hass.config_entries.async_update_entry(
        entry, data=entry.data | {"certificate": other_identity.pem}
    )
    dialog = Dialog(hass.config_entries.flow, await entry.start_reconfigure_flow(hass))
    await dialog.submit(**credentials)
    assert dialog.step == "certificate"
    await dialog.submit()
    await hass.async_block_till_done()
    assert entry.data["certificate"] == identity.pem


async def test_reconfigure_to_other_controller(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    credentials: dict[str, Any],
    controller: FakeController,
) -> None:
    """Entities must not end up on switches of another controller."""
    controller.controller_id = "other"
    before = dict(entry.data)
    dialog = Dialog(hass.config_entries.flow, await entry.start_reconfigure_flow(hass))
    await dialog.submit(**credentials)
    assert dialog.result["reason"] == "different_controller"
    assert entry.data == before


async def test_options(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """The current selection is suggested and can be extended."""
    dialog = await start_options(hass, entry)
    assert dialog.step == "switches"
    assert dialog.suggested("switches") == [SWITCH_MAC]
    await dialog.submit(switches=[SWITCH_MAC])
    assert dialog.suggested("ports") == [PORT_2]
    await dialog.submit(ports=[PORT_2, PORT_3])
    assert dialog.suggested("profiles") == [PROFILE_ALL, PROFILE_IOT]
    assert dialog.suggested("customize") is False
    await dialog.submit(profiles=[PROFILE_ALL], customize=False)
    assert entry.options["ports"] == {PORT_2: [PROFILE_ALL], PORT_3: [PROFILE_ALL]}
    assert controller.writes == []


async def test_options_reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Changed options take effect without a restart."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_data = entry.runtime_data
    dialog = await start_options(hass, entry)
    await dialog.submit(switches=[SWITCH_MAC])
    await dialog.submit(ports=[PORT_3])
    await dialog.submit(profiles=[PROFILE_ALL], customize=False)
    await hass.async_block_till_done()
    assert state(entry) is ConfigEntryState.LOADED
    assert entry.runtime_data is not runtime_data


async def test_options_keep_what_is_missing(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Ports that are gone or protected now are not dropped silently."""
    gone = "02:00:00:00:00:77"
    hass.config_entries.async_update_entry(
        entry,
        options={
            "ports": {
                PORT_4: [PROFILE_ALL],
                f"{gone}_9": [PROFILE_IOT, "deleted"],
                f"{SWITCH_MAC}_9": ["deleted"],
            },
            "management": {"home_assistant": PORT_2},
            "released": [PORT_4],
        },
    )
    dialog = await start_options(hass, entry)
    assert dialog.options("switches")[gone] == gone
    await dialog.submit(switches=[SWITCH_MAC, gone])
    # Home Assistant was found on port 4, so the old answer no longer applies
    assert dialog.options("ports") == {
        PORT_2: "Synthetic Switch · 2 · Desk",
        PORT_3: "Synthetic Switch · 3",
        PORT_4: "Synthetic Switch · 4",
        f"{gone}_9": f"{gone} · 9",
        f"{SWITCH_MAC}_9": "Synthetic Switch · 9",
    }
    selected = [PORT_4, f"{gone}_9", f"{SWITCH_MAC}_9"]
    assert dialog.suggested("ports") == selected
    await dialog.submit(ports=selected)
    assert dialog.suggested("profiles") == [PROFILE_ALL, PROFILE_IOT]
    assert dialog.suggested("customize") is True
    await dialog.submit(profiles=[PROFILE_GUEST], customize=True)
    assert dialog.suggested("profiles") == [PROFILE_ALL]
    await dialog.submit(profiles=[PROFILE_ALL])
    assert dialog.suggested("profiles") == [PROFILE_IOT]
    await dialog.submit(profiles=[PROFILE_IOT])
    assert dialog.suggested("profiles") == [PROFILE_GUEST]
    await dialog.submit(profiles=[PROFILE_GUEST])
    assert entry.options == {
        "ports": {
            PORT_4: [PROFILE_ALL],
            f"{gone}_9": [PROFILE_IOT],
            f"{SWITCH_MAC}_9": [PROFILE_GUEST],
        },
        "management": {},
        "released": [PORT_4],
    }


async def test_options_suggest_previous_answers(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    addresses: dict[Endpoint, frozenset[str]],
) -> None:
    """Answers can be reviewed as long as they are needed."""
    addresses.clear()
    hass.config_entries.async_update_entry(
        entry,
        options=entry.options
        | {"management": {"home_assistant": PORT_2, "controller": None}},
    )
    dialog = await start_options(hass, entry)
    assert dialog.step == "management"
    assert dialog.suggested("home_assistant") == PORT_2
    assert dialog.suggested("controller_elsewhere") is True

    hass.config_entries.async_update_entry(
        entry,
        options=entry.options | {"management": {"home_assistant": f"{SWITCH_MAC}_9"}},
    )
    dialog = await start_options(hass, entry)
    assert dialog.suggested("home_assistant") is None


async def test_options_errors(
    hass: HomeAssistant, entry: MockConfigEntry, controller: FakeController
) -> None:
    """Without the right controller there is nothing to choose from."""
    controller.fail_next("GET", "/stat/device", Fault.UNAVAILABLE)
    dialog = await start_options(hass, entry)
    assert dialog.result["reason"] == "cannot_connect"
    controller.controller_id = "other"
    dialog = await start_options(hass, entry)
    assert dialog.result["reason"] == "different_controller"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.0.2.1", ("192.0.2.1", None)),
        (" unifi.invalid ", ("unifi.invalid", None)),
        ("https://unifi.invalid:8443/manage/", ("unifi.invalid", 8443)),
        ("unifi.invalid:8443", ("unifi.invalid", 8443)),
        ("", None),
        ("https://", None),
        ("a b", None),
        ("unifi.invalid:port", None),
        ("2001:db8::1", None),
        ("https://[2001:db8::1]", None),
    ],
)
def test_parse_host(value: str, expected: tuple[str, int | None] | None) -> None:
    """Addresses can be pasted from a browser."""
    assert _parse_host(value) == expected


def test_languages_are_complete() -> None:
    """All languages have the same texts and placeholders."""

    def keys(value: Any, path: str = "") -> set[str]:
        if isinstance(value, dict):
            return {k for key in value for k in keys(value[key], f"{path}.{key}")}
        assert value
        return {path}

    assert set(TRANSLATIONS) == {"de", "en"}
    assert keys(TRANSLATIONS["de"]) == keys(TRANSLATIONS["en"])
    errors = set(config_flow._ERROR_KEYS.values())
    assert errors <= set(TRANSLATIONS["en"]["config"]["error"])
    assert errors <= set(TRANSLATIONS["en"]["options"]["abort"])
