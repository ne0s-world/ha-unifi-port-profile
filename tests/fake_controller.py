"""A simulated UniFi controller that speaks HTTPS.

It models the behavior the integration depends on, as recorded in
``docs/protocol.md``. Passing against it does not prove compatibility with real
firmware. All data is synthetic.
"""

import asyncio
import json
from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any

from aiohttp import WSCloseCode, web
from aiohttp.test_utils import TestServer

USERNAME = "synthetic-user"
PASSWORD = "synthetic-password"

SWITCH_MAC = "02:00:00:00:00:01"
GATEWAY_MAC = "02:00:00:00:00:02"
CLIENT_MAC = "02:00:00:00:00:10"
GATEWAY_IP = "192.0.2.2"
CLIENT_IP = "192.0.2.10"
CONTROLLER_ID = "synthetic-id"
SWITCH_ID = "00000000000000000000a001"
PROFILE_ALL = "00000000000000000000b001"
PROFILE_IOT = "00000000000000000000b002"
PROFILE_GUEST = "00000000000000000000b003"


class Fault(Enum):
    """Ways a request can go wrong."""

    UNAVAILABLE = auto()
    """503, as while the application restarts behind the proxy."""
    STARTING = auto()
    """An HTML page instead of JSON, as while the application starts."""
    MALFORMED = auto()
    """JSON of a shape that was not asked for."""
    INVALID_JSON = auto()
    DROP_BEFORE = auto()
    """The connection breaks and the request has no effect."""
    DROP_AFTER = auto()
    """The connection breaks after the request took effect."""


@dataclass
class RecordedRequest:
    """A request the controller received."""

    method: str
    path: str
    body: Any = None


def _default_devices() -> list[dict[str, Any]]:
    """Return a gateway and a switch with four ports."""

    def port(index: int, *, uplink: bool = False) -> dict[str, Any]:
        return {
            "port_idx": index,
            "name": f"Port {index}",
            "up": True,
            "is_uplink": uplink,
            "op_mode": "switch",
            "aggregated_by": False,
            "portconf_id": PROFILE_ALL,
        }

    return [
        {
            "_id": "00000000000000000000a002",
            "mac": GATEWAY_MAC,
            "ip": GATEWAY_IP,
            "name": "Synthetic Gateway",
            "model": "UDM",
            "type": "udm",
            "version": "0.0.1",
            "adopted": True,
            "state": 1,
            "port_table": [port(1), {"ifname": "eth8", "name": "WAN"}],
            "port_overrides": [],
        },
        {
            "_id": SWITCH_ID,
            "mac": SWITCH_MAC,
            "ip": "192.0.2.3",
            "name": "Synthetic Switch",
            "model": "USL8LP",
            "type": "usw",
            "version": "0.0.1",
            "adopted": True,
            "state": 1,
            "uplink": {"uplink_mac": GATEWAY_MAC, "uplink_remote_port": 1},
            "port_table": [port(1, uplink=True), port(2), port(3), port(4)],
            "port_overrides": [
                {
                    "port_idx": 2,
                    "name": "Desk",
                    "portconf_id": PROFILE_ALL,
                    "poe_mode": "off",
                    "autoneg": False,
                },
                {
                    # A disabled port. Losing the empty strings enables it again.
                    "port_idx": 3,
                    "forward": "disabled",
                    "native_networkconf_id": "",
                    "voice_networkconf_id": "",
                    "x_unknown_future_field": {"nested": [1, None, ""]},
                },
            ],
        },
    ]


@dataclass
class FakeController:
    """State and behavior of the simulated controller."""

    unifi_os: bool = True
    read_only: bool = False
    denied: bool = False
    """Whether the account lost all permissions."""
    controller_id: str | None = CONTROLLER_ID
    sites: dict[str, str] = field(default_factory=lambda: {"default": "Synthetic Site"})
    """Descriptions by short name. All sites have the same content."""
    devices: list[dict[str, Any]] = field(default_factory=_default_devices)
    profiles: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"_id": PROFILE_ALL, "name": "All"},
            {"_id": PROFILE_IOT, "name": "IoT"},
            {"_id": PROFILE_GUEST, "name": "Guest"},
        ]
    )
    clients: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "mac": CLIENT_MAC,
                "ip": CLIENT_IP,
                "is_wired": True,
                "sw_mac": SWITCH_MAC,
                "sw_port": 4,
            }
        ]
    )
    auto_converge: bool = True
    """Whether the port table follows the configuration immediately."""
    before_write: Callable[[FakeController], None] | None = None
    """Called when a write arrives, to simulate another writer."""

    requests: list[RecordedRequest] = field(default_factory=list)
    logins: int = 0
    websockets_supported: bool = True
    websockets: list[web.WebSocketResponse] = field(default_factory=list)
    """Open connections for messages."""
    rate_limited: bool = False
    _transports: set[asyncio.Transport] = field(default_factory=set)
    _sessions: set[str] = field(default_factory=set)
    _faults: dict[tuple[str, str], deque[Fault]] = field(default_factory=dict)

    @property
    def switch(self) -> dict[str, Any]:
        """Return the raw switch."""
        return next(d for d in self.devices if d["mac"] == SWITCH_MAC)

    @property
    def writes(self) -> list[RecordedRequest]:
        """Return the requests that may change configuration."""
        return [
            r
            for r in self.requests
            if r.method != "GET" and not r.path.endswith("/login")
        ]

    def fail_next(self, method: str, path_end: str, *faults: Fault) -> None:
        """Let the next matching requests fail in order."""
        self._faults.setdefault((method, path_end), deque()).extend(faults)

    def expire_sessions(self) -> None:
        """Log everybody out, as a restart does."""
        self._sessions.clear()

    def converge(self) -> None:
        """Apply the configuration to the reported port table."""
        for device in self.devices:
            overrides = {o.get("port_idx"): o for o in device["port_overrides"]}
            for port in device["port_table"]:
                override = overrides.get(port.get("port_idx"), {})
                if "portconf_id" in override:
                    port["portconf_id"] = override["portconf_id"]

    def server(self) -> TestServer:
        """Return a server for this controller."""
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self._handle)
        app.on_shutdown.append(self._abort_websockets)
        return TestServer(app, host="127.0.0.1", scheme="https")

    async def push(self, message: str, *data: Any) -> None:
        """Send a message to everybody who listens."""
        await self.push_text(json.dumps({"meta": {"message": message}, "data": data}))

    async def push_text(self, text: str) -> None:
        """Send something that may not even be a message."""
        for websocket in self.websockets:
            await websocket.send_str(text)

    async def _abort_websockets(self, _: web.Application) -> None:
        """End without waiting for clients, some of which are gone already."""
        self.websockets_supported = False
        for transport in self._transports:
            transport.abort()

    async def restart(self) -> None:
        """Lose all sessions and connections for messages."""
        self.expire_sessions()
        for websocket in list(self.websockets):
            await websocket.close(code=WSCloseCode.GOING_AWAY)

    async def _listen(self, request: web.Request) -> web.StreamResponse:
        """Keep a connection for messages open."""
        if not self.websockets_supported:
            return web.Response(status=404)
        if not self._is_authenticated(request):
            return web.Response(status=401)
        assert request.transport is not None
        transport = request.transport
        self._transports.add(transport)
        websocket = web.WebSocketResponse()
        try:
            await websocket.prepare(request)
            self.websockets.append(websocket)
            async for _ in websocket:
                pass
        finally:
            self._transports.remove(transport)
            if websocket in self.websockets:
                self.websockets.remove(websocket)
        return websocket

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        """Record a request, apply faults and answer it."""
        raw = await request.read()
        body = json.loads(raw) if raw else None
        self.requests.append(RecordedRequest(request.method, request.path, body))

        prefix = "/proxy/network" if self.unifi_os else ""
        if request.path.removeprefix(f"{prefix}/wss/s/") in {
            f"{name}/events" for name in self.sites
        }:
            return await self._listen(request)

        fault = self._pop_fault(request)
        match fault:
            case Fault.UNAVAILABLE:
                return web.Response(status=503)
            case Fault.STARTING:
                return web.Response(text="<html></html>", content_type="text/html")
            case Fault.MALFORMED:
                return web.json_response({"meta": {"rc": "ok"}, "data": "unexpected"})
            case Fault.INVALID_JSON:
                return web.Response(text="{", content_type="application/json")
            case Fault.DROP_BEFORE:
                return self._drop(request)

        response = self._route(request, body)
        if fault is Fault.DROP_AFTER:
            return self._drop(request)
        return response

    def _pop_fault(self, request: web.Request) -> Fault | None:
        for (method, path_end), faults in self._faults.items():
            if faults and request.method == method and request.path.endswith(path_end):
                return faults.popleft()
        return None

    @staticmethod
    def _drop(request: web.Request) -> web.Response:
        assert request.transport is not None
        request.transport.abort()
        return web.Response()

    def _route(self, request: web.Request, body: Any) -> web.Response:
        path = request.path
        if path == "/":
            if self.unifi_os:
                return web.Response(text="<html></html>", content_type="text/html")
            return web.Response(status=302, headers={"Location": "/manage"})
        if path == ("/api/auth/login" if self.unifi_os else "/api/login"):
            return self._login(body)

        prefix = "/proxy/network" if self.unifi_os else ""
        if not path.startswith(f"{prefix}/api/"):
            return web.Response(status=404)
        if not self._is_authenticated(request):
            return self._error("api.err.LoginRequired", 401)
        return self._api(request.method, path.removeprefix(f"{prefix}/api"), body)

    def _login(self, body: Any) -> web.Response:
        self.logins += 1
        if self.rate_limited:
            return web.json_response(
                {"code": "AUTHENTICATION_FAILED_LIMIT_REACHED"}, status=429
            )
        if (body["username"], body["password"]) != (USERNAME, PASSWORD):
            if self.unifi_os:
                return web.json_response({"message": "Forbidden"}, status=403)
            return self._error("api.err.Invalid", 400)
        token = f"token-{self.logins}"
        self._sessions.add(token)
        response = self._ok([])
        response.set_cookie("TOKEN" if self.unifi_os else "unifises", token)
        if self.unifi_os:
            response.headers["x-csrf-token"] = f"csrf-{token}"
        return response

    def _is_authenticated(self, request: web.Request) -> bool:
        token = request.cookies.get("TOKEN" if self.unifi_os else "unifises")
        if token not in self._sessions:
            return False
        # UniFi OS wants the token of the same login for changes
        return (
            not self.unifi_os
            or request.method == "GET"
            or request.headers.get("x-csrf-token") == f"csrf-{token}"
        )

    def _api(self, method: str, path: str, body: Any) -> web.Response:
        if self.denied:
            return self._error("api.err.NoPermission", 403)
        for name in self.sites:
            if path.startswith(f"/s/{name}/"):
                path = path.replace(f"/s/{name}/", "/s/default/", 1)
        collections: dict[str, list[Any]] = {
            "/self/sites": [
                {
                    "_id": f"00000000000000000000c{number:03}",
                    "name": name,
                    "desc": description,
                    "role": "readonly" if self.read_only else "admin",
                }
                for number, (name, description) in enumerate(self.sites.items(), 1)
            ],
            "/s/default/stat/sysinfo": [
                {"anonymous_controller_id": self.controller_id, "version": "0.0.1"}
            ],
            "/s/default/rest/portconf": self.profiles,
            "/s/default/stat/device": self.devices,
            "/s/default/stat/sta": self.clients,
        }
        if method == "GET" and path in collections:
            return self._ok(collections[path])
        if method == "PUT" and path.startswith("/s/default/rest/device/"):
            return self._write_device(path.rpartition("/")[2], body)
        return self._error("api.err.NotFound", 404)

    def _write_device(self, device_id: str, body: Any) -> web.Response:
        if self.read_only:
            return self._error("api.err.NoPermission", 403)
        if self.before_write is not None:
            self.before_write(self)
        device = next((d for d in self.devices if d["_id"] == device_id), None)
        if device is None:
            return self._error("api.err.IdInvalid", 400)
        # Named keys are replaced as a whole. The controller does not merge the
        # list, a port missing from it loses its settings.
        device.update(deepcopy(body))
        if self.auto_converge:
            self.converge()
        return self._ok([device])

    @staticmethod
    def _ok(data: list[Any]) -> web.Response:
        return web.json_response({"meta": {"rc": "ok"}, "data": data})

    @staticmethod
    def _error(message: str, status: int) -> web.Response:
        return web.json_response(
            {"meta": {"rc": "error", "msg": message}, "data": []}, status=status
        )
