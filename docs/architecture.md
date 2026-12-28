# Architecture

| Module | Responsibility | State |
| --- | --- | --- |
| `errors.py` | Error types with messages that are safe to show | done |
| `models.py` | Validated, immutable views of untrusted controller data | done |
| `tls.py` | Reading and pinning server certificates | done |
| `guard.py` | Stops unintended and repeated writes before the network | done |
| `api.py` | The only module that uses aiounifi, with a single changing request | done |
| `policy.py` | Port protection rules and unique labels, without Home Assistant | done |
| `addresses.py` | Addresses of Home Assistant and the controller | done |
| `selection.py` | Chosen ports, profiles and protection answers in the entry options | done |
| `connection.py` | Sessions and login for config entry data | done |
| `config_flow.py` | Setup, reauthentication, reconfiguration | done |
| `flow_selection.py` | Port and profile steps shared by setup and options | done |
| `__init__.py` | Loading and unloading of config entries | done |
| `change.py` | Lock, fresh read, checks, single write, verification | done |
| `coordinator.py` | Login, polling every 30 seconds, mapping of errors | done |
| `select.py` | Entities, link to the official device | done |
| `listener.py` | Messages of the controller that trigger an update | done |
| `diagnostics.py` | State of an entry without identifying data | done |

## Principles

- Unknown is not "no". Models keep missing safety information as `None`, and
  the policy refuses such ports.
- A port listed twice is left out instead of guessed.
- Entities show controller data that was read back, never a requested value.
- An entity is unavailable if the controller cannot be read, or if its switch is
  offline or missing. It is unknown if the port has no profile or a deleted one.
- A profile that is not allowed is listed as an option while it is assigned,
  because Home Assistant could not show it otherwise.
- Each config entry uses its own HTTP session. aiounifi clears the cookies of
  the host, which would log out the official integration on a shared one.

## Stored data

- Entry data: `host`, `port`, `username`, `password`, `site` and `certificate`
  (PEM of the pinned certificate, or null if a known authority signed it).
- Entry options: `ports` (allowed profile IDs by port), `management` (answers for
  endpoints that were not found, null means not on a managed switch) and
  `released` (ports with foreign equipment).
- Ports are stored as `<switch MAC>_<port index>`.

The setup only makes suggestions based on its own snapshot. `change.py` applies
`policy.py` again to fresh data before every change.

## Decisions

- [0001 Access through aiounifi requests](adr/0001-aiounifi-requests.md)
- [0002 Guarded writes](adr/0002-guarded-writes.md)
- [0003 Certificate pinning](adr/0003-certificate-pinning.md)
- [0004 Port protection](adr/0004-port-protection.md)
- [0005 Reusing the official integration's connection](adr/0005-connection-import.md)
- [0006 Identity and devices](adr/0006-identity-and-devices.md)
- [0007 Changing a profile](adr/0007-changing-a-profile.md)
- [0008 Messages are hints](adr/0008-messages-as-hints.md)
