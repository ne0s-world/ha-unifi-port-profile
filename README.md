# UniFi Port Profile

Home Assistant integration for switching the port profiles of UniFi switch ports.

> [!WARNING]
> In development. Apart from a simulated controller, changing profiles has only been
> tested on a single port with Network 10.6.109. Start with a port that is not
> important, and use an account with view-only access if you only want to see the
> profiles.

## Features

- One select entity per port, limited to the profiles you allow
- Uses the device of the official UniFi integration if there is one
- Shows changes made in UniFi within seconds, or within 30 seconds if the controller
  does not announce them
- Diagnostics without names, addresses or credentials
- Protection of uplinks, management ports and ports with an unknown role
- Every change is read back from the controller before it is shown
- Changes are never repeated automatically

The controller offers no protection against simultaneous changes. Avoid editing the
ports of a switch in UniFi while Home Assistant changes one of them.

Requires Home Assistant 2026.12.3 or newer and a local UniFi account.

## Trying it out

1. Create a local UniFi account. View-only access is enough to see the profiles,
   changing them requires an administrator of the site.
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
