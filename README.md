# UniFi Port Profile

Home Assistant integration for switching the port profiles of UniFi switch ports.

> [!WARNING]
> In development. There is nothing to install yet: the setup and the entities are
> still missing.

## Planned

- One select entity per port, limited to the profiles you allow
- Setup in the user interface, in English and German
- Protection of uplinks, management ports and ports with an unknown role
- Every change is read back from the controller before it is shown

Requires Home Assistant 2026.12.3 or newer and a local UniFi account.

## Documentation

- [Architecture](docs/architecture.md)
- [UniFi protocol notes](docs/protocol.md)
- [Testing](docs/testing.md)

## License

[MIT](LICENSE). Not affiliated with Ubiquiti Inc.
