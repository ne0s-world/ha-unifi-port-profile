"""Listens for changes made in UniFi, so that they appear without delay.

Messages only trigger a normal update. They are never shown or used for changes,
so a missed, outdated or malformed one does no harm.
"""

import asyncio
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER
from .errors import UnifiApiError
from .models import SiteEvent

if TYPE_CHECKING:
    from .coordinator import SiteCoordinator

# After connections without a single message, for example behind a proxy that
# does not support them. aiounifi logs an error for each.
MIN_PAUSE = 60
MAX_PAUSE = 60 * 60

# A lost controller never confirms the end of the connection
CLOSE_TIMEOUT = 2


class SiteListener:
    """Keeps one connection for the messages of a site.

    It has no retry loop. The coordinator starts it again after a successful
    update, which also takes care of an expired session.
    """

    def __init__(self, coordinator: SiteCoordinator) -> None:
        """Initialize without connecting."""
        self._coordinator = coordinator
        self._task: asyncio.Task[None] | None = None
        self._enabled = False
        self._received = False
        self._failures = 0
        self._paused_until = 0.0
        self.last_message: datetime | None = None

    @property
    def is_connected(self) -> bool:
        """Return if messages have arrived on the current connection."""
        return self._task is not None and self._received

    @callback
    def async_start(self) -> None:
        """Connect, and allow the coordinator to do so again later."""
        self._enabled = True
        self.async_ensure_running()

    @callback
    def async_ensure_running(self) -> None:
        """Connect if there is no connection and no pause."""
        if not self._enabled or self._task or monotonic() < self._paused_until:
            return
        self._received = False
        self._task = self._coordinator.config_entry.async_create_background_task(
            self._coordinator.hass,
            self._async_run(),
            f"{DOMAIN} listener",
            # The task has to be known before it can finish
            eager_start=False,
        )

    async def async_stop(self) -> None:
        """Disconnect for good."""
        self._enabled = False
        # The first attempt says goodbye, the second one does not wait for a reply
        for _ in range(2):
            if (task := self._task) is None:
                return
            task.cancel()
            await asyncio.wait([task], timeout=CLOSE_TIMEOUT)

    async def _async_run(self) -> None:
        """Listen until the connection ends."""
        try:
            await self._coordinator.api.async_listen(self._handle)
        except UnifiApiError as err:
            LOGGER.debug("Listening for changes failed: %s", err)
        finally:
            self._task = None
        if self._received:
            self._failures = 0
            return
        pause = min(MIN_PAUSE * 2**self._failures, MAX_PAUSE)
        self._failures += 1
        self._paused_until = monotonic() + pause

    @callback
    def _handle(self, event: SiteEvent) -> None:
        """Request an update if a message contradicts what is shown."""
        self._received = True
        self.last_message = dt_util.utcnow()
        coordinator = self._coordinator
        if self._enabled and coordinator.is_outdated(event):
            coordinator.config_entry.async_create_task(
                coordinator.hass,
                # Combines requests that follow each other within ten seconds
                coordinator.async_request_refresh(),
                f"{DOMAIN} refresh",
            )
