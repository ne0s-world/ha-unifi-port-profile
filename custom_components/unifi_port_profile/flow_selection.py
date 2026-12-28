"""Steps for choosing ports and profiles, shared by setup and options."""

from collections.abc import Iterable, Mapping
from typing import Any

import probatio
from homeassistant.config_entries import ConfigEntryBaseFlow, ConfigFlowResult
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .connection import Inventory
from .models import Device, PortRef
from .policy import Endpoint, Policy, Protection, unique_labels
from .selection import Selection

_SWITCHES = "switches"
_RELEASED = "released"
_PORTS = "ports"
_PROFILES = "profiles"
_CUSTOMIZE = "customize"


def _choice(labels: Mapping[str, str], *, multiple: bool) -> SelectSelector:
    """Return a selector for stable values with readable labels."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=value, label=label)
                for value, label in labels.items()
            ],
            multiple=multiple,
            mode=SelectSelectorMode.LIST if multiple else SelectSelectorMode.DROPDOWN,
        )
    )


def _elsewhere(endpoint: Endpoint) -> str:
    """Return the field that states an endpoint is not on a managed switch."""
    return f"{endpoint}_elsewhere"


class SelectionFlow(ConfigEntryBaseFlow):
    """Asks for ports and profiles, based on an inventory of the site."""

    _inventory: Inventory
    _previous: Selection
    """What was selected before. Used as the suggestion."""

    async def async_finish_selection(self, selection: Selection) -> ConfigFlowResult:
        """Store the result."""
        raise NotImplementedError

    async def async_start_selection(
        self, inventory: Inventory, previous: Selection
    ) -> ConfigFlowResult:
        """Begin with the first step that applies."""
        self._inventory = inventory
        self._previous = previous
        self._switches = {d.mac: d for d in inventory.devices if d.is_switch}
        self._switch_labels = unique_labels(
            {mac: switch.name for mac, switch in self._switches.items()}
        )
        self._profile_labels = unique_labels(
            {profile.profile_id: profile.name for profile in inventory.profiles}
        )
        self._management = dict(previous.management)
        self._released = previous.released
        self._chosen_switches: list[str] = []
        self._chosen_ports: list[PortRef] = []
        self._chosen_profiles: dict[PortRef, tuple[str, ...]] = {}

        if not any(switch.ports for switch in self._switches.values()):
            return self.async_abort(reason="no_switches")
        if not self._profile_labels:
            return self.async_abort(reason="no_profiles")
        unlocated = self._policy().unlocated
        # What was found needs no answer, an old one could name the wrong port
        self._management = {
            endpoint: port
            for endpoint, port in previous.management.items()
            if endpoint in unlocated
        }
        if unlocated:
            return await self.async_step_management()
        return await self.async_step_switches()

    def _policy(self) -> Policy:
        """Return the protection with the answers given so far."""
        settings = Selection(management=self._management, released=self._released)
        return Policy.create(
            self._inventory.devices,
            self._inventory.clients,
            self._inventory.addresses,
            settings.policy_settings,
        )

    def _label(self, ref: PortRef) -> str:
        """Return a readable name, also for a port that no longer exists."""
        switch = self._switches.get(ref.mac)
        port = switch.ports.get(ref.port_index) if switch else None
        name = self._switch_labels.get(ref.mac, ref.mac)
        # The number stays visible, names of ports are neither set nor unique
        if port is None or port.name == f"Port {ref.port_index}":
            return f"{name} · {ref.port_index}"
        return f"{name} · {ref.port_index} · {port.name}"

    def _labels(self, refs: Iterable[PortRef]) -> dict[str, str]:
        """Return the options for a selection of ports."""
        return {ref.key: self._label(ref) for ref in refs}

    def _names(self, refs: Iterable[PortRef]) -> str:
        """Return ports as text for a description."""
        return ", ".join(self._label(ref) for ref in refs) or "-"

    def _protections(
        self, switches: Iterable[Device]
    ) -> dict[PortRef, Protection | None]:
        """Return the state of all ports of some switches."""
        policy = self._policy()
        return {
            PortRef(switch.mac, port.index): policy.check(switch, port)
            for switch in switches
            for port in switch.ports.values()
        }

    async def async_step_management(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the ports that could not be found automatically."""
        endpoints = [e for e in Endpoint if e in self._policy().unlocated]
        errors: dict[str, str] = {}
        if user_input is not None:
            for endpoint in endpoints:
                port = PortRef.from_key(user_input.get(endpoint, ""))
                elsewhere = user_input[_elsewhere(endpoint)]
                if (port is None) is not elsewhere:
                    errors[endpoint] = "port_or_elsewhere"
                self._management[endpoint] = port
            if not errors:
                return await self.async_step_switches()

        labels = self._labels(
            PortRef(switch.mac, index)
            for switch in self._switches.values()
            for index in switch.ports
        )
        fields: dict[probatio.Marker, Any] = {}
        suggested: dict[str, Any] = {}
        for endpoint in endpoints:
            fields[probatio.Optional(endpoint.value)] = _choice(labels, multiple=False)
            fields[probatio.Required(_elsewhere(endpoint), default=False)] = (
                BooleanSelector()
            )
            if endpoint in self._previous.management:
                port = self._previous.management[endpoint]
                suggested[_elsewhere(endpoint)] = port is None
                if port and port.key in labels:
                    suggested[endpoint.value] = port.key
        return self.async_show_form(
            step_id="management",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(fields), user_input or suggested
            ),
            errors=errors,
        )

    async def async_step_switches(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the switches."""
        labels = {
            mac: self._switch_labels[mac]
            for mac, switch in self._switches.items()
            if switch.ports
        }
        # A switch that is gone stays selectable, so that it is not lost silently
        previous = list(dict.fromkeys(ref.mac for ref in self._previous.profiles))
        labels |= {mac: mac for mac in previous if mac not in labels}

        errors: dict[str, str] = {}
        if user_input is not None:
            self._chosen_switches = user_input[_SWITCHES]
            if not self._chosen_switches:
                errors[_SWITCHES] = "nothing_selected"
            elif not self._selectable_ports() and not self._foreign_ports():
                errors[_SWITCHES] = "no_ports"
            elif self._foreign_ports():
                return await self.async_step_neighbors()
            else:
                return await self.async_step_ports()

        return self.async_show_form(
            step_id="switches",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {probatio.Required(_SWITCHES): _choice(labels, multiple=True)}
                ),
                user_input or {_SWITCHES: previous},
            ),
            errors=errors,
        )

    def _current_protections(self) -> dict[PortRef, Protection | None]:
        """Return the state of the ports of the chosen switches."""
        return self._protections(
            self._switches[mac]
            for mac in self._chosen_switches
            if mac in self._switches
        )

    def _foreign_ports(self) -> list[PortRef]:
        """Return the ports the user may release, whether released or not."""
        released, self._released = self._released, frozenset()
        try:
            protections = self._current_protections()
        finally:
            self._released = released
        return [
            ref
            for ref, protection in protections.items()
            if protection is Protection.FOREIGN_NEIGHBOR
        ]

    def _selectable_ports(self) -> list[PortRef]:
        """Return the ports that are offered.

        Ports with settings of their own are offered for display. Ports selected
        before stay in the list even if they are protected or missing now.
        """
        selectable = [
            ref
            for ref, protection in self._current_protections().items()
            if protection in (None, Protection.DIRECT_SETTINGS)
        ]
        known = set(selectable)
        return selectable + [
            ref
            for ref in self._previous.profiles
            if ref.mac in self._chosen_switches and ref not in known
        ]

    async def async_step_neighbors(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to release ports with foreign network equipment."""
        foreign = self._foreign_ports()
        errors: dict[str, str] = {}
        if user_input is not None:
            chosen = {PortRef.from_key(key) for key in user_input[_RELEASED]}
            # Answers for switches that are not chosen now are kept
            self._released = frozenset(
                ref for ref in self._released if ref not in foreign
            ) | {ref for ref in chosen if ref}
            if self._selectable_ports():
                return await self.async_step_ports()
            errors["base"] = "no_ports"

        return self.async_show_form(
            step_id="neighbors",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(_RELEASED, default=[]): _choice(
                            self._labels(foreign), multiple=True
                        )
                    }
                ),
                {_RELEASED: [ref.key for ref in foreign if ref in self._released]},
            ),
            errors=errors,
        )

    async def async_step_ports(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the ports."""
        selectable = self._selectable_ports()
        errors: dict[str, str] = {}
        if user_input is not None:
            chosen = set(user_input[_PORTS])
            self._chosen_ports = [ref for ref in selectable if ref.key in chosen]
            if self._chosen_ports:
                return await self.async_step_profiles()
            errors[_PORTS] = "nothing_selected"

        protections = self._current_protections()
        return self.async_show_form(
            step_id="ports",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(_PORTS): _choice(
                            self._labels(selectable), multiple=True
                        )
                    }
                ),
                {
                    _PORTS: [
                        ref.key for ref in selectable if ref in self._previous.profiles
                    ]
                },
            ),
            errors=errors,
            description_placeholders={
                "protected": self._names(
                    ref
                    for ref, protection in protections.items()
                    if protection not in (None, Protection.DIRECT_SETTINGS)
                ),
                "display_only": self._names(
                    ref
                    for ref, protection in protections.items()
                    if protection is Protection.DIRECT_SETTINGS
                ),
            },
        )

    def _previous_profiles(self, ref: PortRef) -> tuple[str, ...]:
        """Return the profiles allowed before, without those that are gone."""
        return tuple(
            profile_id
            for profile_id in self._previous.profiles.get(ref, ())
            if profile_id in self._profile_labels
        )

    async def async_step_profiles(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the profiles allowed for all ports."""
        errors: dict[str, str] = {}
        if user_input is not None:
            profiles = tuple(user_input[_PROFILES])
            if profiles:
                self._chosen_profiles = dict.fromkeys(self._chosen_ports, profiles)
                if user_input[_CUSTOMIZE]:
                    self._remaining = list(self._chosen_ports)
                    return await self.async_step_port_profiles()
                return await self._async_finish()
            errors[_PROFILES] = "nothing_selected"

        previous = [
            self._previous_profiles(ref)
            for ref in self._chosen_ports
            if ref in self._previous.profiles
        ]
        allowed = {profile_id for ids in previous for profile_id in ids}
        return self.async_show_form(
            step_id="profiles",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(_PROFILES): _choice(
                            self._profile_labels, multiple=True
                        ),
                        probatio.Required(_CUSTOMIZE, default=False): BooleanSelector(),
                    }
                ),
                user_input
                or {
                    _PROFILES: [
                        profile_id
                        for profile_id in self._profile_labels
                        if profile_id in allowed or not previous
                    ],
                    # Keep differences between ports unless the user drops them
                    _CUSTOMIZE: len({frozenset(ids) for ids in previous}) > 1,
                },
            ),
            errors=errors,
        )

    async def async_step_port_profiles(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the profiles for one port after the other."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if profiles := tuple(user_input[_PROFILES]):
                self._chosen_profiles[self._remaining.pop(0)] = profiles
                if not self._remaining:
                    return await self._async_finish()
            else:
                errors[_PROFILES] = "nothing_selected"

        ref = self._remaining[0]
        suggested = self._previous_profiles(ref) or self._chosen_profiles[ref]
        return self.async_show_form(
            step_id="port_profiles",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(_PROFILES): _choice(
                            self._profile_labels, multiple=True
                        )
                    }
                ),
                {_PROFILES: list(suggested)},
            ),
            errors=errors,
            description_placeholders={"port": self._label(ref)},
        )

    async def _async_finish(self) -> ConfigFlowResult:
        """Hand over the complete selection."""
        return await self.async_finish_selection(
            Selection(
                profiles=self._chosen_profiles,
                management=self._management,
                released=self._released,
            )
        )
