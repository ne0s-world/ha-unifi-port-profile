# Quality scale

Self-assessment against the
[Home Assistant quality scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/),
target Gold. Custom integrations are not certified. Rules not listed are met, with
evidence in the README, the tests or the code.

| Rule | State | Reason |
| --- | --- | --- |
| `action-setup`, `docs-actions`, `docs-conditions`, `docs-triggers` | not applicable | Uses only the select entity |
| `dependency-transparency` | met by aiounifi | Used by Home Assistant itself |
| `discovery`, `discovery-update-info` | open | Setup can take over the address from the official integration instead |
| `dynamic-devices` | by design | New ports need a decision of the user |
| `entity-category`, `entity-device-class`, `entity-disabled-by-default` | not applicable | One entity per port, chosen by the user, no matching class |
| `repair-issues` | open | Changed certificates and accounts are reported by setup errors and reauthentication |
| `docs-supported-devices` | partly | Tested on one site with Network 10.6.109 |
| `inject-websession` | met | Own session created by Home Assistant's helper |
| `strict-typing` | met | mypy strict |
