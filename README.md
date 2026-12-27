# UniFi Port Profile

Home Assistant integration for switching the port profiles of UniFi switch ports.

> [!WARNING]
> In development and tested against a simulated controller only. The integration can
> display profiles, but not change them yet.

## Features

- One select entity per port, limited to the profiles you allow
- Uses the device of the official UniFi integration if there is one
- Detects changes made in UniFi within 30 seconds

## Planned

- Changing profiles
- Protection of uplinks, management ports and ports with an unknown role
- Every change is read back from the controller before it is shown

Requires Home Assistant 2026.12.3 or newer and a local UniFi account.

## Trying it out

1. Create a local UniFi account with view-only access.
2. Copy `custom_components/unifi_port_profile` into the `custom_components` folder
   of your Home Assistant configuration and restart Home Assistant.
3. Add **UniFi Port Profile** under **Settings > Devices & services**.

To remove it, delete the entry there first, then the folder, and restart.

## Documentation

- [Architecture](docs/architecture.md)
- [UniFi protocol notes](docs/protocol.md)
- [Testing](docs/testing.md)

## License

[MIT](LICENSE). Not affiliated with Ubiquiti Inc.
