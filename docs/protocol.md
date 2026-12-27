# UniFi protocol notes

Status labels:

- **VERIFIED**: read in version-matched source code or covered by a test here.
- **REPORTED**: observed by third parties on real controllers, linked.
- **ASSUMED**: not confirmed yet.
- **OBSERVED**: seen on a real controller by this project. None so far.

Baseline: Home Assistant 2026.12.3, aiounifi 102.

## Endpoints

Paths are relative to `/proxy/network/api` on UniFi OS and `/api` on a
self-hosted Network application. aiounifi detects the platform (VERIFIED).

| Purpose | Request | Status |
| --- | --- | --- |
| Sites | `GET /self/sites` | VERIFIED in aiounifi |
| Version, controller ID | `GET /s/{site}/stat/sysinfo` | VERIFIED in aiounifi |
| Devices, ports, overrides | `GET /s/{site}/stat/device` | VERIFIED in aiounifi |
| Clients with switch port | `GET /s/{site}/stat/sta` | VERIFIED in aiounifi |
| Port profiles | `GET /s/{site}/rest/portconf` | REPORTED [1], not in aiounifi |
| Port overrides | `PUT /s/{site}/rest/device/{id}` | VERIFIED in aiounifi for PoE and port state |

The official Network API v1 with API keys does not offer port overrides
(REPORTED [1]), so a local account is required.

## Writing port overrides

- The body is `{"port_overrides": [...]}`. The controller **replaces the whole
  list** (REPORTED [2]). A port left out loses its settings.
- Values have to be sent back exactly as read. Dropping empty strings enabled
  disabled ports again on Network 11.1.61 (REPORTED [3]). aiounifi passes raw
  data through unchanged (VERIFIED by test).
- Ports without explicit settings have no entry in `port_overrides`
  (VERIFIED in aiounifi, which adds one on demand).
- The controller provisions asynchronously. `port_table` can lag behind
  `port_overrides` (REPORTED [4]).
- No conditional write or version check was found. Another writer can be
  overwritten between read and write. This cannot be excluded, only made less
  likely and detected afterwards.
- The official UniFi integration builds its PoE and port switches from cached
  devices (VERIFIED). It can revert a profile changed shortly before.

## Hidden repetition of writes

Both found in the libraries and reproduced by tests (VERIFIED):

- aiohttp sends a PUT again when the connection breaks, even if the first one
  took effect.
- aiounifi sends any request again after a 401 and a new login.

`guard.py` prevents both. See [ADR 0002](adr/0002-guarded-writes.md).

## Authentication

- A login needs username and password. Multi-factor accounts are not supported.
- UniFi OS limits logins per user and extends the lock on each attempt
  (stated in the source of the official integration).
- UniFi OS answers wrong credentials with 401 or 403 depending on version
  (ASSUMED from the handling in the official integration).
- Site `_id` values change format with Network 11 (VERIFIED in the official
  integration, which migrates them). They are not used as identity.

## Open questions

To be answered with read-only access to a real controller:

1. Is `rest/portconf` readable with a view-only role?
2. How is a port stored that got its profile in the UI, compared to one with
   inline VLAN settings? Do inline fields stay effective next to a profile?
   Until this is known, ports with inline VLAN fields must not be written.
3. Which profile do ports without an override report?
4. Are `is_uplink`, `aggregated_by` and `op_mode` always present?
5. Do profile IDs survive an upgrade to Network 11?
6. Which role is the minimum for writing? ASSUMED: site administrator.

## Sources

1. https://github.com/oliverziegert/unifi-port-profile-switcher
2. https://github.com/filipowm/terraform-provider-unifi/pull/211
3. https://github.com/ubiquiti-community/terraform-provider-unifi/issues/831
4. https://github.com/ubiquiti-community/terraform-provider-unifi (`unifi/device_port_resource.go`)
