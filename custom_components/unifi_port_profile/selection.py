"""The user's choice of ports and profiles, as stored in the entry options."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Self

from .models import PortRef
from .policy import Endpoint, PolicySettings

_PORTS = "ports"
_MANAGEMENT = "management"
_RELEASED = "released"


@dataclass(frozen=True, slots=True, kw_only=True)
class Selection:
    """Managed ports with the profiles allowed for each, and protection answers."""

    profiles: Mapping[PortRef, tuple[str, ...]] = field(default_factory=dict)
    management: Mapping[Endpoint, PortRef | None] = field(default_factory=dict)
    released: frozenset[PortRef] = frozenset()

    @property
    def policy_settings(self) -> PolicySettings:
        """Return the part that concerns the protection of ports."""
        return PolicySettings(management=self.management, released=self.released)

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> Self:
        """Create from entry options. Malformed ports are left out.

        A malformed answer for an endpoint counts as not given, which blocks
        changes until the user answers again.
        """
        management: dict[Endpoint, PortRef | None] = {}
        for endpoint in Endpoint:
            if endpoint in (answers := options.get(_MANAGEMENT, {})):
                answer = answers[endpoint]
                port = PortRef.from_key(answer) if answer else None
                if port or answer is None:
                    management[endpoint] = port
        return cls(
            profiles={
                port: tuple(profile_ids)
                for key, profile_ids in options.get(_PORTS, {}).items()
                if (port := PortRef.from_key(key))
            },
            management=management,
            released=frozenset(
                port
                for key in options.get(_RELEASED, ())
                if (port := PortRef.from_key(key))
            ),
        )

    def to_options(self) -> dict[str, Any]:
        """Return the entry options."""
        return {
            _PORTS: {port.key: list(ids) for port, ids in self.profiles.items()},
            _MANAGEMENT: {
                endpoint.value: port.key if port else None
                for endpoint, port in self.management.items()
            },
            _RELEASED: sorted(port.key for port in self.released),
        }
