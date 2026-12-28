# UniFi protocol notes

Status labels:

- **VERIFIED**: read in version-matched source code or covered by a test here.
- **REPORTED**: observed by third parties on real controllers, linked.
- **ASSUMED**: not confirmed yet.
- **OBSERVED**: seen on a real controller by this project, on Network 10.6.109 with
  four switches of two models. Read-only on 2026-12-27, one write test on 2026-12-28.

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
| Port profiles | `GET /s/{site}/rest/portconf` | OBSERVED, not in aiounifi |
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
- A port with a profile has a short entry (OBSERVED on two ports, neither known to have had inline settings before): `port_idx`,
  `name`, `portconf_id` and `setting_preference`. All other settings come from
  the profile, including PoE.
- A port configured without a profile has an entry with about 20 inline settings
  and no `portconf_id` (OBSERVED on 15 ports).
- No port had both, so the effect of inline settings next to a profile is
  unknown. The integration must not create that combination.
- No conditional write or version check was found. Another writer can be
  overwritten between read and write. This cannot be excluded, only made less
  likely and detected afterwards.
- The official UniFi integration builds its PoE and port switches from cached
  devices (VERIFIED). It can revert a profile changed shortly before.

- Changing `portconf_id` in an existing entry works, and so does changing it back
  (OBSERVED on one port that already had a profile). The integration confirmed both
  by reading back `port_overrides`: no other entry changed, and the entry of the port
  lost nothing. It does not report fields that the controller adds to that entry.
- For a port without an entry, the integration adds `port_idx` and `portconf_id`
  only. That the controller accepts this is ASSUMED.

## Messages

- `/wss/s/{site}/events`, below `/proxy/network` on UniFi OS, sends JSON with `meta`
  and a list `data` (VERIFIED in aiounifi).
- `device:sync` carries devices as in `stat/device` (VERIFIED in aiounifi, which
  replaces its copy with them). Messages without the port lists or state are ignored.
- `portconf:add`, `portconf:sync` and `portconf:delete` announce changed profiles
  (VERIFIED as names in aiounifi, when they are sent is ASSUMED).

## Port roles

- `is_uplink`, `aggregated_by` and `op_mode` were present on all 33 switch ports
  (OBSERVED). Gateways do not report them.
- `portconf_id` is missing in `port_table` for ports without a profile, there is
  no default profile (OBSERVED).
- A link aggregation is configured on its lead port with `op_mode: aggregate` and
  `aggregate_members` (REPORTED [4], none was present on the observed switches).
- `attr_no_edit` is usually missing. This does not mean anything is wrong.
- `uplink_remote_port` was missing for one offline access point and for a switch
  behind a gateway (OBSERVED). `last_uplink` did not have it either. All
  connected devices behind a switch had a port.
- `downlink_table` and `lldp_table` of a switch agreed with the uplinks of the
  connected devices (OBSERVED), so they can serve as a cross-check.
- `lldp_table` also lists neighbors that are not adopted (OBSERVED on one port).
- Offline devices keep their last uplink port (OBSERVED on one device).
- Home Assistant and the controller were found by IP in `stat/sta` (OBSERVED).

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
- The role `readonly` can read everything the integration needs (OBSERVED).
- Site `_id` values change format with Network 11 (VERIFIED in the official
  integration, which migrates them). They are not used as identity.

## Open questions

1. What does the UI do with inline settings when a profile is assigned?
2. Do profile IDs survive an upgrade to Network 11?
3. Which role is the minimum for writing? ASSUMED: site administrator.
4. Does the controller add fields to the entry of the port after a write? Nothing was
   removed or changed elsewhere in the write test.

## Sources

1. https://github.com/oliverziegert/unifi-port-profile-switcher
2. https://github.com/filipowm/terraform-provider-unifi/pull/211
3. https://github.com/ubiquiti-community/terraform-provider-unifi/issues/831
4. https://github.com/ubiquiti-community/terraform-provider-unifi (`unifi/device_port_resource.go`)
