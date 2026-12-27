# Architecture

| Module | Responsibility | State |
| --- | --- | --- |
| `errors.py` | Error types with messages that are safe to show | done |
| `models.py` | Validated, immutable views of untrusted controller data | done |
| `tls.py` | Reading and pinning server certificates | done |
| `guard.py` | Stops unintended and repeated writes before the network | done |
| `api.py` | The only module that uses aiounifi, read-only so far | done |
| `policy.py` | Port protection rules and profile labels, without Home Assistant | planned |
| `writer.py` | Lock, fresh read, validation, single write, verification | planned |
| `coordinator.py` | Polling and availability | planned |
| `config_flow.py` | Setup, options, reauthentication, reconfiguration | planned |
| `select.py`, `diagnostics.py` | Entities and redacted diagnostics | planned |

## Principles

- Unknown is not "no". Models keep missing safety information as `None`, and
  the policy refuses such ports.
- A port listed twice is left out instead of guessed.
- Entities show controller data that was read back, never a requested value.
- Each config entry uses its own HTTP session. aiounifi clears the cookies of
  the host, which would log out the official integration on a shared one.

## Decisions

- [0001 Access through aiounifi requests](adr/0001-aiounifi-requests.md)
- [0002 Guarded writes](adr/0002-guarded-writes.md)
- [0003 Certificate pinning](adr/0003-certificate-pinning.md)
- [0004 Port protection](adr/0004-port-protection.md)
- [0005 Reusing the official integration's connection](adr/0005-connection-import.md)
- [0006 Identity and devices](adr/0006-identity-and-devices.md)
