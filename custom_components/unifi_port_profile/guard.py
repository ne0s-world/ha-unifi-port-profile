"""Last line of defense against unintended or repeated writes.

Two layers below the integration repeat requests on their own: aiohttp sends a
PUT again when a connection breaks, and aiounifi after an expired session. Both
would replay a stale configuration. The guard sits directly before the network
and lets a changing request pass only once per explicit permission.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TypedDict

import aiohttp
from aiohttp import ClientHandlerType, ClientMiddlewareType

_LOGIN_PATHS = frozenset({"/api/auth/login", "/api/login"})


class WriteBlockedError(aiohttp.ClientError):
    """A changing request was stopped before it was sent."""


@dataclass(slots=True)
class WritePermit:
    """Permission to send one changing request."""

    used: bool = False
    """Whether the request was handed to the network. Its outcome is unknown
    until the controller answers."""


# Bound to the task, so parallel writes cannot use each other's permit
_permit: ContextVar[WritePermit | None] = ContextVar("write_permit", default=None)


@contextmanager
def permit_single_write() -> Generator[WritePermit]:
    """Allow the current task to send a single changing request."""
    permit = WritePermit()
    token = _permit.set(permit)
    try:
        yield permit
    finally:
        _permit.reset(token)


async def guard_writes(
    request: aiohttp.ClientRequest, handler: ClientHandlerType
) -> aiohttp.ClientResponse:
    """Client middleware that stops changing requests without a fresh permit."""
    is_login = request.method == "POST" and request.url.path in _LOGIN_PATHS
    if request.method != "GET" and not is_login:
        permit = _permit.get()
        if permit is None:
            raise WriteBlockedError("Changing request without permission")
        if permit.used:
            raise WriteBlockedError("Repeated changing request")
        permit.used = True
    return await handler(request)


class SessionOptions(TypedDict):
    """Arguments for the client session the adapter needs."""

    cookie_jar: aiohttp.CookieJar
    middlewares: tuple[ClientMiddlewareType, ...]


def session_options() -> SessionOptions:
    """Return the arguments every session to a controller has to be created with."""
    return {
        # Controllers are often addressed by IP, which the default jar ignores
        "cookie_jar": aiohttp.CookieJar(unsafe=True),
        "middlewares": (guard_writes,),
    }
