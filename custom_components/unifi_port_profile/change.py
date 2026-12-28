"""Changes the profile of a port: read, check, write once, verify.

The controller only accepts the complete list of port settings of a switch and
offers no conditional write. Everything here keeps the time between reading and
writing short, sends a change at most once, and afterwards reports what the
controller really has.
"""

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, Any, TypeIs
from weakref import WeakValueDictionary

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .addresses import async_get_addresses
from .const import CONF_SITE, DOMAIN, LOGGER
from .errors import PermissionDeniedError, UnifiApiError, WriteError
from .models import Client, Device, PortRef, entry_unique_id, parse_all
from .policy import Policy, Protection, unique_labels
from .selection import Selection

if TYPE_CHECKING:
    from .coordinator import SiteCoordinator

# Waiting for other changes of the same switch
LOCK_TIMEOUT = 60
# A switch is briefly busy after each change
READY_TIMEOUT = 20
VERIFY_TIMEOUT = 20
POLL_INTERVAL = 2

# Shared by all config entries. A lock disappears when nobody uses it.
_LOCKS: HassKey[WeakValueDictionary[str, asyncio.Lock]] = HassKey(f"{DOMAIN}_locks")


type Overrides = list[dict[str, Any]]


class Failure(StrEnum):
    """Why a change was refused or could not be confirmed."""

    # Nothing was sent
    BUSY = "busy"
    CLOSING = "closing"
    CANNOT_READ = "cannot_read"
    CONFLICT = "conflict"
    DIFFERENT_CONTROLLER = "different_controller"
    NOT_ALLOWED = "not_allowed"
    NOT_SENT = "not_sent"
    PORT_MISSING = "port_missing"
    PROFILE_MISSING = "profile_missing"
    PROFILE_RENAMED = "profile_renamed"
    PROTECTED = "protected"
    SWITCH_OFFLINE = "switch_offline"
    # The request was sent
    NO_PERMISSION = "no_permission"
    OVERWRITTEN = "overwritten"
    REJECTED = "rejected"
    UNCONFIRMED = "unconfirmed"
    UNEXPECTED_CHANGES = "unexpected_changes"


class ChangeError(Exception):
    """A change was not made, or not as requested."""

    def __init__(
        self,
        failure: Failure,
        *,
        protection: Protection | None = None,
        ports: str = "",
    ) -> None:
        """Initialize with the reason."""
        super().__init__(failure)
        self.failure = failure
        self.protection = protection
        self.ports = ports


@dataclass(frozen=True, slots=True, kw_only=True)
class _Snapshot:
    """A switch and the site around it, read at one point in time."""

    devices: list[Device]
    switch: Device
    overrides: Overrides
    """Exactly as sent by the controller, including what is not understood."""


@dataclass(slots=True, kw_only=True, eq=False)
class _Request:
    """What the user wants, and what they saw when they decided."""

    ref: PortRef
    profile_id: str
    label: str
    current: str | None
    """The profile the port had. Follows changes made by this integration."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LastChange:
    """What became of the most recent request, for diagnostics."""

    time: datetime
    outcome: str
    """``confirmed``, also if there was nothing to do, a failure, the reason why the
    port is protected, or ``aborted`` after an unexpected error."""


class ProfileChanger:
    """Makes the changes for one config entry."""

    def __init__(self, coordinator: SiteCoordinator) -> None:
        """Initialize without any change in progress."""
        self._coordinator = coordinator
        self._tasks: dict[asyncio.Task[ChangeError | None], _Request] = {}
        self._closing = False
        self.last_change: LastChange | None = None
        self._confirmed: dict[PortRef, str] = {}
        """Changes the coordinator does not know about until its next refresh."""

    async def async_set_profile(self, ref: PortRef, profile_id: str) -> None:
        """Assign a profile, and return only after the controller confirmed it.

        A change that was started is finished even if the caller is cancelled,
        for example by an automation that restarts. Otherwise nobody would know
        what became of it. Raises ``ChangeError``.
        """
        coordinator = self._coordinator
        switch = coordinator.switch(ref)
        port = switch.ports.get(ref.port_index) if switch else None
        if port is None:
            raise ChangeError(Failure.PORT_MISSING)
        if (label := coordinator.data.profile_labels.get(profile_id)) is None:
            raise ChangeError(Failure.PROFILE_MISSING)
        request = _Request(
            ref=ref,
            profile_id=profile_id,
            label=label,
            current=self._confirmed.get(ref, port.profile_id),
        )
        task = coordinator.hass.async_create_task(
            self._async_change(request),
            f"{DOMAIN} change {ref.port_index}",
            # The task has to be known before it can finish
            eager_start=False,
        )
        self._tasks[task] = request
        task.add_done_callback(self._tasks.pop)
        # Runs also if the caller is gone
        task.add_done_callback(self._remember)
        try:
            error = await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(partial(_log_unattended, request))
            raise
        if error:
            raise error

    @callback
    def _remember(self, task: asyncio.Task[ChangeError | None]) -> None:
        """Keep the outcome for diagnostics."""
        if task.cancelled() or task.exception():
            outcome = "aborted"
        elif error := task.result():
            outcome = (
                f"protected_{error.protection}" if error.protection else error.failure
            )
        else:
            outcome = "confirmed"
        self.last_change = LastChange(time=dt_util.utcnow(), outcome=outcome)

    async def async_close(self) -> None:
        """Refuse changes that were not sent, and wait for the one that was.

        It needs the session to find out what became of it.
        """
        self._closing = True
        if self._tasks:
            await asyncio.wait(self._tasks)

    @property
    def _is_closing(self) -> bool:
        """Return if a change could no longer be verified."""
        return self._closing or not self._coordinator.hass.is_running

    async def _async_change(self, request: _Request) -> ChangeError | None:
        """Make a change and return why it failed.

        The error is returned, because asyncio would report a raised one as
        unhandled if the caller is gone.
        """
        lock = _async_get_lock(self._coordinator.hass, request.ref.mac)
        try:
            async with asyncio.timeout(LOCK_TIMEOUT):
                await lock.acquire()
        except TimeoutError:
            return ChangeError(Failure.BUSY)
        try:
            await self._async_change_locked(request)
        except ChangeError as err:
            return err
        finally:
            try:
                if not self._is_closing:
                    await self._coordinator.async_refresh()
            finally:
                self._confirmed.pop(request.ref, None)
                lock.release()
        return None

    async def _async_change_locked(self, request: _Request) -> None:
        """Make a change while no other one touches the switch."""
        ref, profile_id = request.ref, request.profile_id
        options = self._coordinator.config_entry.options
        try:
            before = await self._async_prepare(request, Selection.from_options(options))
        except UnifiApiError as err:
            raise ChangeError(Failure.CANNOT_READ) from err
        if before is None:
            return

        overrides = with_profile(before.overrides, ref.port_index, profile_id)
        # Nothing may be awaited between this check and sending
        if self._is_closing or self._coordinator.config_entry.options != options:
            raise ChangeError(Failure.CLOSING)
        LOGGER.debug("Changing the profile of port %s", ref.port_index)
        error: WriteError | None = None
        try:
            await self._coordinator.api.async_set_port_overrides(
                before.switch.device_id, overrides
            )
        except WriteError as err:
            if not err.sent:
                raise ChangeError(Failure.NOT_SENT) from err
            error = err

        after = await self._async_verify(
            ref, profile_id, wait=error is None or not error.answered
        )
        current = _configured_profile(after.overrides, ref) if after else None
        if after is None or current != profile_id:
            unchanged = after is not None and current == _configured_profile(
                before.overrides, ref
            )
            raise ChangeError(
                _failure(error, known=after is not None, unchanged=unchanged)
            ) from error

        self._confirmed[ref] = profile_id
        for other in self._tasks.values():
            if other.ref == ref:
                other.current = profile_id
        if differences := unexpected_changes(before.overrides, after.overrides, ref):
            LOGGER.warning(
                "The profile of port %s was changed, but the settings of these ports"
                " changed at the same time: %s",
                ref.port_index,
                differences,
            )
            raise ChangeError(Failure.UNEXPECTED_CHANGES, ports=differences)

    async def _async_prepare(
        self, request: _Request, selection: Selection
    ) -> _Snapshot | None:
        """Read the current state and make sure that the change is allowed.

        Returns None if the port already has the profile.
        """
        ref, profile_id = request.ref, request.profile_id
        entry = self._coordinator.config_entry
        api = self._coordinator.api
        if profile_id not in selection.profiles.get(ref, ()):
            raise ChangeError(Failure.NOT_ALLOWED)
        system = await api.async_get_system_info()
        if entry_unique_id(system, entry.data[CONF_SITE]) != entry.unique_id:
            raise ChangeError(Failure.DIFFERENT_CONTROLLER)
        profiles = await api.async_get_port_profiles()
        if [p.profile_id for p in profiles].count(profile_id) != 1:
            raise ChangeError(Failure.PROFILE_MISSING)
        labels = unique_labels({p.profile_id: p.name for p in profiles})
        if labels[profile_id] != request.label:
            raise ChangeError(Failure.PROFILE_RENAMED)
        addresses = await async_get_addresses(entry.data[CONF_HOST])
        clients, snapshot = await self._async_read_ready(ref)

        port = snapshot.switch.ports.get(ref.port_index)
        if port is None:
            raise ChangeError(Failure.PORT_MISSING)
        # The port table may still show a profile that was removed
        if port.override_profile_id == profile_id:
            return None
        policy = Policy.create(
            snapshot.devices, clients, addresses, selection.policy_settings
        )
        if protection := policy.check(snapshot.switch, port):
            raise ChangeError(Failure.PROTECTED, protection=protection)
        if port.profile_id != request.current:
            raise ChangeError(Failure.CONFLICT)
        return snapshot

    async def _async_read_ready(self, ref: PortRef) -> tuple[list[Client], _Snapshot]:
        """Return clients and devices once the switch is connected and not busy.

        The devices are read last, because the change is based on them.
        """
        deadline = monotonic() + READY_TIMEOUT
        while True:
            if self._is_closing:
                raise ChangeError(Failure.CLOSING)
            clients = await self._coordinator.api.async_get_clients()
            snapshot = await self._async_read(ref)
            if snapshot is None:
                raise ChangeError(Failure.PORT_MISSING)
            if snapshot.switch.is_connected:
                return clients, snapshot
            if snapshot.switch.is_offline:
                raise ChangeError(Failure.SWITCH_OFFLINE)
            if monotonic() >= deadline:
                raise ChangeError(Failure.BUSY)
            await asyncio.sleep(POLL_INTERVAL)

    async def _async_read(self, ref: PortRef) -> _Snapshot | None:
        """Read the site. Returns None if the switch cannot be identified."""
        raw_devices = await self._coordinator.api.async_get_raw_devices()
        devices = parse_all(map(Device.from_raw, raw_devices))
        matches = [
            (raw, device)
            for raw in raw_devices
            if (device := Device.from_raw(raw)) and device.mac == ref.mac
        ]
        if len(matches) != 1:
            return None
        raw, switch = matches[0]
        overrides = raw.get("port_overrides")
        if not switch.is_switch or not _is_complete(overrides):
            return None
        return _Snapshot(devices=devices, switch=switch, overrides=overrides)

    async def _async_verify(
        self, ref: PortRef, profile_id: str, *, wait: bool
    ) -> _Snapshot | None:
        """Read until the port has the profile, or the time is over.

        Returns the last state that could be read, or None if there is none.
        """
        deadline = monotonic() + (VERIFY_TIMEOUT if wait else 0)
        last: _Snapshot | None = None
        while True:
            try:
                last = await self._async_read(ref)
            except UnifiApiError as err:
                # What was read before the outage may be outdated by now
                last = None
                LOGGER.debug("Could not verify a change: %s", err)
            if last and _configured_profile(last.overrides, ref) == profile_id:
                return last
            if monotonic() >= deadline:
                return last
            await asyncio.sleep(POLL_INTERVAL)


@callback
def _log_unattended(request: _Request, task: asyncio.Task[ChangeError | None]) -> None:
    """Report a failure that nobody is waiting for anymore."""
    if not task.cancelled() and not task.exception() and (error := task.result()):
        LOGGER.warning(
            "Changing the profile of port %s failed after its caller was cancelled: %s",
            request.ref.port_index,
            error.failure,
        )


@callback
def _async_get_lock(hass: HomeAssistant, mac: str) -> asyncio.Lock:
    """Return the lock of a switch."""
    locks = hass.data.setdefault(_LOCKS, WeakValueDictionary())
    if (lock := locks.get(mac)) is None:
        lock = locks[mac] = asyncio.Lock()
    return lock


def _failure(error: WriteError | None, *, known: bool, unchanged: bool) -> Failure:
    """Return what is known about a change that did not take effect."""
    if not known:
        return Failure.UNCONFIRMED
    if not unchanged:
        return Failure.OVERWRITTEN
    if error is None or not error.answered:
        # It could still take effect
        return Failure.UNCONFIRMED
    if isinstance(error.__cause__, PermissionDeniedError):
        return Failure.NO_PERMISSION
    return Failure.REJECTED


def _is_complete(value: object) -> TypeIs[Overrides]:
    """Return if every entry can be assigned to exactly one port.

    Otherwise it is not known what a new list would replace.
    """
    if not isinstance(value, list):
        return False
    indexes = [item.get("port_idx") for item in value if isinstance(item, dict)]
    return (
        len(indexes) == len(value)
        and all(type(index) is int and index > 0 for index in indexes)
        and len(set(indexes)) == len(indexes)
    )


def with_profile(overrides: Overrides, index: int, profile_id: str) -> Overrides:
    """Return a copy of the list in which only the profile of a port differs."""
    result = deepcopy(overrides)
    entry = _entry(result, index)
    if entry is None:
        result.append({"port_idx": index, "portconf_id": profile_id})
    else:
        entry["portconf_id"] = profile_id
    return result


def _entry(overrides: Overrides, index: int) -> dict[str, Any] | None:
    """Return the settings of a port."""
    return next((item for item in overrides if item["port_idx"] == index), None)


def _configured_profile(overrides: Overrides, ref: PortRef) -> str | None:
    """Return the profile in the configuration of a port."""
    entry = _entry(overrides, ref.port_index)
    return entry.get("portconf_id") if entry else None


def unexpected_changes(before: Overrides, after: Overrides, ref: PortRef) -> str:
    """Return the ports whose settings changed besides the requested profile.

    For the port itself, additions are fine: the controller may complete the
    entry. For all others any difference counts.
    """
    old = {item["port_idx"]: item for item in before}
    new = {item["port_idx"]: item for item in after}
    changed = {
        index
        for index in old.keys() | new.keys()
        if index != ref.port_index and old.get(index) != new.get(index)
    }
    own = new.get(ref.port_index, {})
    if any(
        key not in own or own[key] != value
        for key, value in old.get(ref.port_index, {}).items()
        if key != "portconf_id"
    ):
        changed.add(ref.port_index)
    return ", ".join(str(index) for index in sorted(changed))
