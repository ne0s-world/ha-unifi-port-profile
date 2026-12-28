# UniFi Port Profile

Home Assistant integration for switching the port profiles of UniFi switch ports. Each
port you choose becomes a select entity, for example to move a socket in the guest room
to another network or to switch off a port at night.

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
- Protection of uplinks, management ports and ports with an unknown role
- Every change is read back from the controller before it is shown
- Changes are never repeated automatically
- Diagnostics without names, addresses or credentials

The integration does not create or edit profiles, and it does not change PoE, VLANs or
other settings of a port directly.

## Requirements

- Home Assistant 2026.12.3 or newer
- A UniFi console, or a self-hosted UniFi Network application. Only Network 10.6.109
  has been tested.
- UniFi switches that are adopted, with port profiles created in UniFi Network
- A local UniFi account without multi-factor authentication. Cloud accounts and API
  keys do not work.

| Account | Show profiles | Change profiles |
| --- | --- | --- |
| View only | yes | no |
| Administrator of the site | yes | yes |

Create a separate account for this integration. It needs no access to other UniFi
applications and no rights to manage the console.

## Installation

With [HACS](https://www.hacs.xyz/):

1. Add this repository as a custom repository of the type **Integration**:

   [![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=wessl03-lang&repository=ha-unifi-port-profile&category=integration)
2. Download **UniFi Port Profile** and restart Home Assistant.

Manually: copy `custom_components/unifi_port_profile` into the `custom_components`
folder of your Home Assistant configuration and restart Home Assistant.

## Setup

Add **UniFi Port Profile** under **Settings > Devices & services**. The setup asks for:

1. **Connection.** Address, port, username and password. If the official UniFi
   integration is set up, its address can be used, and its credentials if you agree.
   The password is stored in Home Assistant and never displayed.
2. **Certificate**, if no known authority signed it. Compare the fingerprint with the
   one your browser shows for the controller. From then on only this certificate is
   trusted. Verification cannot be turned off.
3. **Site**, if there are several. Further sites can be added as separate entries.
4. **Your own connection**, if the ports of Home Assistant or the controller were not
   found. Answer carefully, a wrong answer removes the protection of these ports.
5. **Switches, ports and profiles.** Only allowed profiles can be selected later. Allow
   the current profile too if you want to be able to return to it.

Ports and profiles can be changed later in the options, address and account by
reconfiguring the integration.

## Usage

Select a profile on the device page, on a dashboard or in an automation:

```yaml
automation:
  - alias: Guest socket off at night
    triggers:
      - trigger: time
        at: "23:00:00"
    actions:
      - action: select.select_option
        target:
          entity_id: select.example_switch_port_5_profile
        data:
          option: Disabled
```

The action ends when the controller has confirmed the change, usually after a few
seconds. It fails with an error message if the change was refused or could not be
confirmed. The option is the name of the profile, so adapt automations after renaming
it in UniFi.

A device connected to the port can lose its network connection, its address or its
power, depending on the profile.

## Protected ports

These ports cannot be changed:

- uplinks, link aggregations and mirroring ports
- ports with another UniFi device behind them
- the ports through which Home Assistant and the controller are connected
- ports whose role the controller does not report
- ports with other network equipment, until you release them in the options

Ports that are configured without a profile are only displayed, because a profile would
replace their settings. Assign a profile once in UniFi Network to change them here.

The rules are checked again with fresh data before every change. Home Assistant is
found by the address it uses to reach the controller. Other connections that matter to
you, for example to a server, are not recognized. Do not select their ports.

## Known limitations

- The controller offers no protection against simultaneous changes. It only accepts all
  port settings of a switch at once, so a change made in UniFi or by another
  integration in the same moment can be lost. Avoid editing the ports of a switch while
  Home Assistant changes one of them.
- Ports that never had a profile or settings of their own have not been tested on real
  hardware.
- A port cannot be set to "no profile".

## Troubleshooting

**A change has cut a connection.** Assign the previous profile to the port in UniFi
Network. The integration never reverts a change on its own.

**"It is not known whether the change took effect."** Check the port in UniFi before you
try again. The controller did not answer in time.

**The controller refuses changes.** The account is not an administrator of the site.
Enter another one by reconfiguring the integration.

**The certificate is not trusted anymore.** It was replaced, for example by an update.
Reconfigure the integration and confirm the new fingerprint.

**Logins are blocked.** UniFi limits login attempts. The integration waits 15 minutes on
its own. Do not reload it in the meantime, attempts extend the block.

**A port is missing in the options.** It is protected. The dialog lists these ports.

**An entity is unavailable.** The controller cannot be reached, or the switch is offline.

When you [report a problem](https://github.com/wessl03-lang/ha-unifi-port-profile/issues),
attach the diagnostics from the menu of the integration. Do not attach debug logs
without checking them, they contain addresses and device names.

## Removal

1. Delete the entry under **Settings > Devices & services**.
2. Remove the integration in HACS, or delete its folder, and restart Home Assistant.
3. Delete the account in UniFi.

The ports keep the profiles they have at that moment.

## Documentation

- [Architecture](docs/architecture.md)
- [UniFi protocol notes](docs/protocol.md)
- [Testing](docs/testing.md)
- [Quality scale](docs/quality-scale.md)
- [Releasing](docs/releasing.md)

## License

[MIT](LICENSE). Not affiliated with Ubiquiti Inc.
