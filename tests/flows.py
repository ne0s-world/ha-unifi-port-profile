"""Drives flows the way the frontend does."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntriesFlowManager, OptionsFlowManager
from homeassistant.helpers.data_entry_flow import FlowManagerResourceView

from .fake_controller import PASSWORD

TRANSLATIONS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in Path("custom_components/unifi_port_profile/translations").iterdir()
}


@dataclass
class Dialog:
    """A flow in progress. Every result is checked before it is returned.

    - All texts exist in all languages, with the same placeholders.
    - Whatever the frontend receives never contains the password.
    """

    manager: ConfigEntriesFlowManager | OptionsFlowManager
    result: Any

    def __post_init__(self) -> None:
        """Check the first result."""
        self._check()

    @property
    def step(self) -> str | None:
        """Return the current step, or None if the flow has ended."""
        step: str | None = self.result.get("step_id")
        return step

    @property
    def errors(self) -> dict[str, str]:
        """Return the errors shown."""
        return self.result.get("errors") or {}

    @property
    def placeholders(self) -> dict[str, str]:
        """Return the values in the description."""
        return self.result.get("description_placeholders") or {}

    @property
    def fields(self) -> dict[str, Any]:
        """Return the serialized fields by name."""
        return {field["name"]: field for field in self.payload["data_schema"]}

    @property
    def payload(self) -> dict[str, Any]:
        """Return what the frontend receives."""
        view = FlowManagerResourceView(self.manager)
        # The view replaces the entry by a summary without data
        result: Any = {k: v for k, v in self.result.items() if k != "result"}
        return view._prepare_result_json(result)

    def suggested(self, name: str) -> Any:
        """Return the value a field is filled with."""
        field = self.fields[name]
        return field.get("description", {}).get("suggested_value", field.get("default"))

    def options(self, name: str) -> dict[str, str]:
        """Return the choices of a field as labels by value."""
        options = self.fields[name]["selector"]["select"]["options"]
        return {option["value"]: option["label"] for option in options}

    async def submit(self, **user_input: Any) -> None:
        """Submit the current form."""
        self.result = await self.manager.async_configure(
            self.result["flow_id"], user_input
        )
        self._check()

    async def choose(self, option: str) -> None:
        """Choose from the current menu."""
        await self.submit(next_step_id=option)

    def _check(self) -> None:
        payload = self.payload
        assert PASSWORD not in json.dumps(payload, default=str)
        section = (
            "options" if isinstance(self.manager, OptionsFlowManager) else "config"
        )
        if payload["type"] == "abort":
            if payload.get("translation_domain") != "homeassistant":
                for language in TRANSLATIONS.values():
                    assert language[section]["abort"][payload["reason"]]
            return
        if payload["type"] == "create_entry":
            return
        for language in TRANSLATIONS.values():
            texts = language[section]["step"][self.step]
            assert texts["title"]
            used = set(re.findall(r"{(\w+)}", texts.get("description", "")))
            # Home Assistant adds the name of the entry to reauth flows
            assert used == set(self.placeholders) - {"name"}
            if payload["type"] == "menu":
                assert set(payload["menu_options"]) == set(texts["menu_options"])
                continue
            for name in self.fields:
                assert texts["data"][name]
            for error in self.errors.values():
                assert language[section]["error"][error]
