# /// script
# requires-python = ">=3.14.2"
# dependencies = ["aiounifi==102"]
# ///
"""Read-only compatibility check for a real UniFi controller.

Run it with ``uv run scripts/probe.py``. It asks for the connection, sends one
login and a few GET requests, and writes an anonymized report about the
structure of the data to ``captures/probe.json``.

- Changing requests are blocked by the integration's own guard.
- The password is read without echo and is not stored.
- The report only contains values that are listed here as harmless. Everything
  else is replaced by its type or by an alias such as ``network-2``.
"""

import asyncio
import getpass
import json
import logging
import re
import ssl
import sys
import warnings
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aiounifi.models.api import ApiRequest  # noqa: E402

from custom_components.unifi_port_profile.api import (  # noqa: E402
    ConnectionSettings,
    UnifiApi,
)
from custom_components.unifi_port_profile.errors import (  # noqa: E402
    CertificateError,
    UnifiApiError,
)
from custom_components.unifi_port_profile.guard import session_options  # noqa: E402
from custom_components.unifi_port_profile.models import (  # noqa: E402
    Client,
    Device,
    parse_all,
)
from custom_components.unifi_port_profile.tls import (  # noqa: E402
    async_fetch_certificate,
    create_pinned_context,
)

REPORT = ROOT / "captures" / "probe.json"

# Settings with a fixed set of values, none of which identifies anything
ENUM_KEYS = frozenset(
    {
        "dot1x_ctrl",
        "forward",
        "op_mode",
        "poe_mode",
        "setting_preference",
        "stormctrl_type",
        "tagged_vlan_mgmt",
    }
)
NUMBER_KEYS = frozenset({"aggregate_num_ports", "aggregated_by", "port_idx", "speed"})
# Larger numbers could be identifiers
MAX_NUMBER = 1000
PORT_KEYS = (
    "aggregated_by",
    "is_uplink",
    "op_mode",
    "portconf_id",
    "attr_no_edit",
    "masked",
    "up",
)
_ENUM_VALUE = re.compile(r"[a-z0-9_-]{1,24}")
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}")
_LONG_HEX = re.compile(r"[0-9a-fA-F]{12}")
_VERSION = re.compile(r"[0-9]+(\.[0-9]+){1,4}")
_MODEL = re.compile(r"[A-Z0-9-]{2,16}")
_ID_FORMATS = {
    "24 hex digits": re.compile(r"[0-9a-f]{24}"),
    "uuid": re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"),
}

type Raw = dict[str, Any]


class Anonymizer:
    """Replaces everything that is not known to be harmless."""

    def __init__(self) -> None:
        """Initialize without aliases."""
        self._aliases: dict[tuple[str, str], str] = {}

    def alias(self, kind: str, value: object) -> str:
        """Return the same alias for the same value."""
        if value == "":
            return ""
        if not isinstance(value, str):
            return _type_name(value)
        number = 1 + sum(known == kind for known, _ in self._aliases)
        return self._aliases.setdefault((kind, value), f"{kind}-{number}")

    def describe(self, key: str, value: object) -> object:
        """Return what may be reported about a setting."""
        result: object
        if value is None or isinstance(value, bool) or value == "":
            result = value
        elif isinstance(value, Mapping):
            result = self.settings(value)
        elif isinstance(value, list):
            if key.endswith("_ids"):
                result = [self.alias(_kind(key), item) for item in value]
            else:
                result = f"list of {len(value)}"
        elif key.endswith("_id"):
            result = self.alias(_kind(key), value)
        elif (key in NUMBER_KEYS and isinstance(value, int)) or (
            key in ENUM_KEYS
            and isinstance(value, str)
            and _ENUM_VALUE.fullmatch(value)
            and not _LONG_HEX.search(value)
        ):
            result = value
        else:
            result = _type_name(value)
        return result

    def settings(self, raw: Mapping[str, Any]) -> Raw:
        """Return the described settings of an object."""
        return {
            _safe_key(key): self.describe(key, value)
            for key, value in sorted(raw.items())
        }


def _kind(key: str) -> str:
    """Return the kind of object an ID refers to."""
    if "portconf" in key:
        return "profile"
    return "network" if "networkconf" in key else "id"


def _type_name(value: object) -> str:
    return f"<{type(value).__name__}>"


def _safe_key(key: str) -> str:
    """Return a field name, unless it could be data used as a key."""
    if _KEY.fullmatch(key) and not _LONG_HEX.search(key):
        return key
    return "<unusual key>"


def _matching(pattern: re.Pattern[str], value: object) -> str:
    """Return a value of the expected format only."""
    if isinstance(value, str) and pattern.fullmatch(value):
        return value
    return _type_name(value)


def _id_formats(items: list[Raw]) -> list[str]:
    """Return which formats the IDs have."""
    return sorted(
        {
            next(
                (
                    name
                    for name, pattern in _ID_FORMATS.items()
                    if pattern.fullmatch(str(item.get("_id")))
                ),
                "other",
            )
            for item in items
        }
    )


class Probe:
    """Collects the report with an adapter that is logged in."""

    def __init__(self, api: UnifiApi, addresses: Mapping[str, str]) -> None:
        """Initialize.

        Addresses are the IPs to locate, by the label used in the report.
        """
        self._api = api
        self._addresses = addresses
        self._anonymizer = Anonymizer()

    async def async_run(self) -> Raw:
        """Read all sections. A section that fails does not stop the others."""
        system = await self._get("/stat/sysinfo")
        profiles = await self._get("/rest/portconf")
        devices = await self._get("/stat/device")
        clients = await self._get("/stat/sta")
        # The IDs of profiles have to be known before they are referred to
        report: Raw = {
            "system": _or_error(system, self._system),
            "sites": await self._sites(),
            "profiles": _or_error(profiles, self._profiles),
            "devices": _or_error(devices, self._devices),
        }
        if isinstance(devices, list) and isinstance(clients, list):
            report["locations"] = self._locations(devices, clients)
        else:
            report["locations"] = "not available"
        return report

    async def _get(self, path: str) -> list[Raw] | str:
        """Return the raw items or the name of the error."""
        try:
            return await self._api._async_get(ApiRequest("get", path))
        except UnifiApiError as err:
            return type(err).__name__

    async def _sites(self) -> Raw | str:
        try:
            sites = await self._api.async_get_sites()
        except UnifiApiError as err:
            return type(err).__name__
        return {
            "count": len(sites),
            "roles": sorted({_matching(_ENUM_VALUE, site.role) for site in sites}),
        }

    @staticmethod
    def _system(items: list[Raw]) -> Raw:
        raw = items[0] if items else {}
        return {
            "version": _matching(_VERSION, raw.get("version")),
            "has_controller_id": bool(raw.get("anonymous_controller_id")),
        }

    def _profiles(self, items: list[Raw]) -> Raw:
        return {
            "id_formats": _id_formats(items),
            "items": [
                {"alias": self._anonymizer.alias("profile", item.get("_id"))}
                | self._anonymizer.settings(
                    {k: v for k, v in item.items() if k not in {"_id", "site_id"}}
                )
                for item in items
            ],
        }

    def _devices(self, items: list[Raw]) -> Raw:
        return {
            "id_formats": _id_formats(items),
            "items": [self._device(item) for item in items if item.get("port_table")],
            "without_ports": sum(not item.get("port_table") for item in items),
        }

    def _device(self, raw: Raw) -> Raw:
        parsed = Device.from_raw(raw)
        overrides = [o for o in raw.get("port_overrides") or [] if isinstance(o, dict)]
        return {
            "alias": self._anonymizer.alias("device", raw.get("mac")),
            "type": _matching(_ENUM_VALUE, raw.get("type")),
            "model": _matching(_MODEL, raw.get("model")),
            "firmware": _matching(_VERSION, raw.get("version")),
            "state": raw.get("state") if isinstance(raw.get("state"), int) else None,
            "usable_ports": len(parsed.ports) if parsed else 0,
            "ambiguous_ports": len(parsed.ambiguous_ports) if parsed else 0,
            "ports": [
                {"port_idx": self._anonymizer.describe("port_idx", p.get("port_idx"))}
                | {
                    key: self._anonymizer.describe(key, p[key])
                    if key in p
                    else "<missing>"
                    for key in PORT_KEYS
                }
                for p in raw["port_table"]
                if isinstance(p, dict)
            ],
            "overrides": [self._anonymizer.settings(o) for o in overrides],
        }

    def _locations(self, raw_devices: list[Raw], raw_clients: list[Raw]) -> Raw:
        """Return the ports that would be protected, by switch alias and index."""
        devices = parse_all(Device.from_raw(raw) for raw in raw_devices)
        clients = [
            client
            for client in map(Client.from_raw, raw_clients)
            if client.is_wired and client.port
        ]
        device_ips = {raw.get("ip"): "is a UniFi device" for raw in raw_devices}

        def port(mac: str, index: int | None) -> str:
            return f"{self._anonymizer.alias('device', mac)} port {index}"

        result: Raw = {
            "behind_ports": sorted(
                port(d.uplink.mac, d.uplink.port_index) for d in devices if d.uplink
            ),
            "links": [self._link(raw) for raw in raw_devices],
            "clients": len(raw_clients),
            "wired_clients": sum(raw.get("is_wired") is True for raw in raw_clients),
            "wired_clients_with_port": len(clients),
        }
        for label, address in self._addresses.items():
            client = next((c for c in clients if c.ip == address), None)
            result[label] = (
                port(*client.port)
                if client and client.port
                else device_ips.get(address, "not found")
            )
        return result

    def _link(self, raw: Raw) -> Raw:
        """Return every hint about where a device is connected."""

        def end(value: object) -> Raw | str:
            if not isinstance(value, dict):
                return "<missing>"
            return {
                "to": self._anonymizer.alias("device", value.get("uplink_mac")),
                "port": _number(value.get("uplink_remote_port", "<missing>")),
                "type": _matching(_ENUM_VALUE, value.get("type")),
            }

        def rows(key: str) -> list[Raw]:
            value = raw.get(key)
            return [v for v in value if isinstance(v, dict)] if value else []

        return {
            "device": self._anonymizer.alias("device", raw.get("mac")),
            "type": _matching(_ENUM_VALUE, raw.get("type")),
            "state": _number(raw.get("state")),
            "adopted": raw.get("adopted") is True,
            "uplink": end(raw.get("uplink")),
            "last_uplink": end(raw.get("last_uplink")),
            "downlinks": [
                {
                    "to": self._anonymizer.alias("device", row.get("mac")),
                    "port": _number(row.get("port_idx")),
                }
                for row in rows("downlink_table")
            ],
            "lldp": [
                {
                    "to": self._anonymizer.alias("device", row.get("chassis_id")),
                    "port": _number(row.get("local_port_idx")),
                }
                for row in rows("lldp_table")
            ],
        }


def _number(value: object) -> object:
    """Return a small number such as a port or state, else its type."""
    if isinstance(value, int) and -1 <= value <= MAX_NUMBER:
        return value
    return value if value == "<missing>" else _type_name(value)


def _or_error(items: list[Raw] | str, build: Callable[[list[Raw]], Raw]) -> Raw | str:
    """Build a section or pass on the name of the error."""
    return items if isinstance(items, str) else build(items)


def _ask(question: str, default: str = "") -> str:
    """Ask for a value."""
    suffix = f" [{default}]" if default else ""
    return input(f"{question}{suffix}: ").strip() or default


def _ask_password() -> str:
    """Ask for the password, and refuse if it would be visible."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Password (not shown): ")


async def _with_api[T](
    settings: ConnectionSettings,
    context: ssl.SSLContext,
    action: Callable[[UnifiApi], Awaitable[T]],
) -> T:
    """Log in once and run an action."""
    async with aiohttp.ClientSession(**session_options()) as session:
        api = UnifiApi(session, settings, context)
        await api.async_login()
        return await action(api)


async def _trusted_context(host: str, port: int) -> ssl.SSLContext | None:
    """Return a context for the controller, or None if it is not trusted."""
    context = ssl.create_default_context()
    try:
        async with (
            asyncio.timeout(10),
            aiohttp.ClientSession() as session,
            session.get(f"https://{host}:{port}/", ssl=context, allow_redirects=False),
        ):
            return context
    except aiohttp.ClientConnectorCertificateError:
        certificate = await async_fetch_certificate(host, port)
    print("\nThe certificate is not signed by a known authority. SHA-256:")  # noqa: T201
    print(f"  {certificate.fingerprint}")  # noqa: T201
    if _ask("Compare it with your browser. Trust it? Type yes") != "yes":
        return None
    return create_pinned_context(certificate.pem)


async def async_main() -> int:
    """Ask for the connection, run the probe and write the report."""
    host = _ask("Controller address").removeprefix("https://").rstrip("/")
    port = int(_ask("Port (UniFi OS 443, self-hosted 8443)", "443"))
    context = await _trusted_context(host, port)
    if context is None:
        print("Cancelled, nothing was sent.")  # noqa: T201
        return 1
    settings = ConnectionSettings(
        host=host,
        port=port,
        site=_ask("Site, as in the address bar", "default"),
        username=_ask("Username of the read-only account"),
        password=_ask_password(),
    )
    addresses = {"controller": host}
    if address := _ask("IP address of Home Assistant (optional)"):
        addresses["home_assistant"] = address

    report = await _with_api(
        settings, context, lambda api: Probe(api, addresses).async_run()
    )
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nReport: {REPORT}\nPlease read it before you share it.")  # noqa: T201
    return 0


def main() -> int:
    """Run the probe and turn expected errors into short messages."""
    # aiounifi logs addresses, and with debug logging complete responses
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(async_main())
    except CertificateError as err:
        print(f"Certificate problem: {err}")  # noqa: T201
    except UnifiApiError as err:
        print(f"{type(err).__name__}: {err}")  # noqa: T201
    except aiohttp.ClientError, TimeoutError:
        print("The controller cannot be reached.")  # noqa: T201
    except getpass.GetPassWarning:
        print("This terminal cannot hide the password. Use another one.")  # noqa: T201
    except ValueError:
        print("The port has to be a number.")  # noqa: T201
    except KeyboardInterrupt, EOFError:
        print("\nCancelled.")  # noqa: T201
    return 1


if __name__ == "__main__":
    sys.exit(main())
