"""Setup, reauthentication, reconfiguration and options in the user interface."""

from collections.abc import Mapping
from typing import Any, override

import probatio
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from yarl import URL

from .connection import async_load_inventory, async_temporary_api
from .const import CONF_CERTIFICATE, CONF_SITE, DEFAULT_PORT, DOMAIN
from .errors import (
    AuthenticationError,
    CannotConnectError,
    CertificateError,
    InvalidResponseError,
    MfaRequiredError,
    PermissionDeniedError,
    RateLimitedError,
    SessionExpiredError,
    UnifiApiError,
)
from .flow_selection import SelectionFlow
from .models import Site, entry_unique_id
from .policy import unique_labels
from .selection import Selection
from .tls import ServerCertificate, async_fetch_certificate

OFFICIAL_DOMAIN = "unifi"

_ENTRY = "entry"

_ERROR_KEYS: dict[type[UnifiApiError], str] = {
    AuthenticationError: "invalid_auth",
    CannotConnectError: "cannot_connect",
    CertificateError: "invalid_certificate",
    InvalidResponseError: "invalid_response",
    MfaRequiredError: "mfa_required",
    PermissionDeniedError: "no_permission",
    RateLimitedError: "rate_limited",
    SessionExpiredError: "cannot_connect",
}


def _error_key(err: UnifiApiError) -> str:
    """Return the translation key for an error."""
    return _ERROR_KEYS[type(err)]


# The password never gets a default or a suggested value, not even a masked one
_LOGIN_FIELDS: dict[probatio.Marker, Any] = {
    probatio.Required(CONF_USERNAME): TextSelector(
        TextSelectorConfig(autocomplete="off")
    ),
    probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
        TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
    ),
}
_LOGIN_SCHEMA = probatio.Schema(_LOGIN_FIELDS)
_CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): TextSelector(),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=1, max=65535, step=1, mode=NumberSelectorMode.BOX
                )
            ),
            probatio.Coerce(int),
        ),
        **_LOGIN_FIELDS,
    }
)


def _parse_host(value: str) -> tuple[str, int | None] | None:
    """Return host and port of an address, which may be pasted from a browser."""
    value = value.strip()
    try:
        url = URL(value if "://" in value else f"https://{value}")
        host, port = url.host, url.explicit_port
    except ValueError:
        return None
    # aiounifi cannot address a controller by IPv6
    if not host or ":" in host or any(char.isspace() for char in host):
        return None
    return host, port


def _official_connections(entries: list[ConfigEntry]) -> dict[str, dict[str, Any]]:
    """Return usable connections of the official UniFi integration.

    The structure of its entries is not a public contract, so entries that look
    different are ignored.
    """
    kinds = {
        CONF_HOST: str,
        CONF_PORT: int,
        CONF_USERNAME: str,
        CONF_PASSWORD: str,
        CONF_SITE: str,
    }
    return {
        entry.entry_id: {key: entry.data[key] for key in kinds}
        for entry in entries
        if all(
            isinstance(entry.data.get(key), kind) and entry.data[key]
            for key, kind in kinds.items()
        )
    }


class UnifiPortProfileConfigFlow(SelectionFlow, ConfigFlow, domain=DOMAIN):
    """Sets up a site of a controller."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize without any input."""
        self._data: dict[str, Any] = {}
        self._suggested: dict[str, Any] = {}
        self._reuse = False
        self._connections: dict[str, dict[str, Any]] = {}
        self._certificate: ServerCertificate
        self._return_to: str
        self._site: Site
        self._sites: list[Site] = []

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return UnifiPortProfileOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer what the official integration knows, if it is set up."""
        self._connections = _official_connections(
            self.hass.config_entries.async_entries(
                OFFICIAL_DOMAIN, include_ignore=False
            )
        )
        if not self._connections:
            return await self.async_step_connection()
        return self.async_show_menu(
            step_id="user",
            menu_options=["own_account", "reuse_credentials", "connection"],
        )

    async def async_step_own_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Take over the address only."""
        self._reuse = False
        return await self.async_step_existing()

    async def async_step_reuse_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Take over the address and the credentials."""
        self._reuse = True
        return await self.async_step_existing()

    async def async_step_existing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose one of several controllers of the official integration."""
        if user_input is None and len(self._connections) == 1:
            user_input = {_ENTRY: next(iter(self._connections))}
        if user_input is None:
            options = [
                SelectOptionDict(
                    value=entry_id,
                    label=self.hass.config_entries.async_get_known_entry(
                        entry_id
                    ).title,
                )
                for entry_id in self._connections
            ]
            return self.async_show_form(
                step_id="existing",
                data_schema=probatio.Schema(
                    {
                        probatio.Required(_ENTRY): SelectSelector(
                            SelectSelectorConfig(options=options)
                        )
                    }
                ),
            )

        known = self._connections[user_input[_ENTRY]]
        self._suggested = {k: known[k] for k in (CONF_HOST, CONF_PORT, CONF_SITE)}
        if self._reuse:
            self._data = dict(known)
            return await self._async_connect("connection")
        return await self.async_step_connection()

    async def async_step_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the address and the credentials."""
        return await self._async_step_connection("connection", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or the account of an entry."""
        if not self._suggested:
            self._suggested = dict(self._get_reconfigure_entry().data)
        return await self._async_step_connection("reconfigure", user_input)

    async def _async_step_connection(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Handle the form for a complete connection."""
        if user_input is None:
            return self._show_connection(step_id)
        self._suggested |= user_input
        if (address := _parse_host(user_input[CONF_HOST])) is None:
            return self._show_connection(step_id, {CONF_HOST: "invalid_host"})
        host, port = address
        self._data = user_input | {
            CONF_HOST: host,
            CONF_PORT: port or user_input[CONF_PORT],
        }
        return await self._async_connect(step_id)

    def _show_connection(
        self, step_id: str, errors: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Show a form for credentials, with an empty password."""
        schema = _LOGIN_SCHEMA if step_id == "reauth_confirm" else _CONNECTION_SCHEMA
        suggested = {k: v for k, v in self._suggested.items() if k != CONF_PASSWORD}
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle credentials that are no longer accepted."""
        self._suggested = {CONF_USERNAME: entry_data[CONF_USERNAME]}
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials."""
        if user_input is None:
            return self._show_connection("reauth_confirm")
        self._suggested |= user_input
        self._data = {**self._get_reauth_entry().data, **user_input}
        return await self._async_connect("reauth_confirm")

    def _existing_entry(self) -> ConfigEntry | None:
        """Return the entry that is being changed."""
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    async def _async_connect(self, step_id: str) -> ConfigFlowResult:
        """Log in with the collected data and continue with the site.

        ``step_id`` is the form to return to if this fails.
        """
        self._return_to = step_id
        entry = self._existing_entry()
        if entry:
            self._data[CONF_SITE] = entry.data[CONF_SITE]
        try:
            try:
                async with async_temporary_api(self.hass, self._data) as api:
                    if entry:
                        system = await api.async_get_system_info()
                        return await self._async_update(
                            entry, entry_unique_id(system, entry.data[CONF_SITE])
                        )
                    self._sites = await api.async_get_sites()
            except CertificateError:
                # Nothing but the handshake was sent so far
                return await self._async_untrusted_certificate(entry)
        except UnifiApiError as err:
            return self._show_connection(step_id, {"base": _error_key(err)})
        return await self._async_choose_site()

    async def _async_choose_site(self) -> ConfigFlowResult:
        """Continue with the site, and only ask if there is a choice."""
        names = [site.name for site in self._sites]
        if not names:
            return self._show_connection(self._return_to, {"base": "no_permission"})
        if (known := self._suggested.get(CONF_SITE)) in names:
            return await self._async_use_site(known)
        if len(names) == 1:
            return await self._async_use_site(names[0])
        return await self.async_step_site()

    async def _async_untrusted_certificate(
        self, entry: ConfigEntry | None
    ) -> ConfigFlowResult:
        """Trust a certificate that was confirmed before, otherwise ask."""
        certificate = await async_fetch_certificate(
            self._data[CONF_HOST], self._data[CONF_PORT]
        )
        if certificate.pem == self._data.get(CONF_CERTIFICATE):
            raise CertificateError("The certificate is not valid")
        if entry and certificate.pem == entry.data.get(CONF_CERTIFICATE):
            self._data[CONF_CERTIFICATE] = certificate.pem
            return await self._async_connect(self._return_to)
        self._certificate = certificate
        return await self.async_step_certificate()

    async def async_step_certificate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user compare the fingerprint of the certificate."""
        if user_input is None:
            return self.async_show_form(
                step_id="certificate",
                description_placeholders={"fingerprint": self._certificate.fingerprint},
            )
        self._data[CONF_CERTIFICATE] = self._certificate.pem
        return await self._async_connect(self._return_to)

    async def _async_update(
        self, entry: ConfigEntry, unique_id: str | None
    ) -> ConfigFlowResult:
        """Store a changed connection to the same site."""
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_mismatch(reason="different_controller")
        self._data.setdefault(CONF_CERTIFICATE, None)
        return self.async_update_reload_and_abort(entry, data=self._data)

    async def async_step_site(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the site."""
        if user_input is not None:
            return await self._async_use_site(user_input[CONF_SITE])
        labels = unique_labels({site.name: site.description for site in self._sites})
        options = [
            SelectOptionDict(value=name, label=label) for name, label in labels.items()
        ]
        return self.async_show_form(
            step_id="site",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_SITE): SelectSelector(
                        SelectSelectorConfig(options=options)
                    )
                }
            ),
        )

    async def _async_use_site(self, name: str) -> ConfigFlowResult:
        """Read the site and check that it is not set up yet."""
        self._data[CONF_SITE] = name
        self._site = next(site for site in self._sites if site.name == name)
        try:
            async with async_temporary_api(self.hass, self._data) as api:
                self._inventory = await async_load_inventory(api, self._data[CONF_HOST])
        except UnifiApiError as err:
            return self._show_connection(self._return_to, {"base": _error_key(err)})

        unique_id = entry_unique_id(self._inventory.system, name)
        if unique_id is None:
            return self.async_abort(reason="no_controller_id")
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        if self._site.role != "admin":
            return await self.async_step_read_only()
        return await self.async_start_selection(self._inventory, Selection())

    async def async_step_read_only(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Point out that the account can probably not change anything."""
        if user_input is None:
            return self.async_show_form(
                step_id="read_only",
                description_placeholders={"username": self._data[CONF_USERNAME]},
            )
        return await self.async_start_selection(self._inventory, Selection())

    @override
    async def async_finish_selection(self, selection: Selection) -> ConfigFlowResult:
        """Create the entry."""
        self._data.setdefault(CONF_CERTIFICATE, None)
        return self.async_create_entry(
            title=self._site.description,
            data=self._data,
            options=selection.to_options(),
        )


class UnifiPortProfileOptionsFlow(SelectionFlow, OptionsFlowWithReload):
    """Changes the managed ports and the allowed profiles."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the site again and start with the current selection."""
        data = self.config_entry.data
        try:
            async with async_temporary_api(self.hass, data) as api:
                inventory = await async_load_inventory(api, data[CONF_HOST])
        except UnifiApiError as err:
            return self.async_abort(reason=_error_key(err))
        if (
            entry_unique_id(inventory.system, data[CONF_SITE])
            != self.config_entry.unique_id
        ):
            return self.async_abort(reason="different_controller")
        return await self.async_start_selection(
            inventory, Selection.from_options(self.config_entry.options)
        )

    @override
    async def async_finish_selection(self, selection: Selection) -> ConfigFlowResult:
        """Store the options."""
        return self.async_create_entry(data=selection.to_options())
