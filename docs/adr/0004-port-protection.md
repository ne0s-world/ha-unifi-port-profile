# 0004: Port protection

Status: accepted, 2026-12-27

**Decision:** the integration refuses to write to

- uplinks, aggregated and mirroring ports,
- ports with an adopted UniFi device behind them,
- the ports through which Home Assistant and the controller are connected,
- ports whose role the controller does not report,
- ports with network equipment that is not adopted (LLDP), until the user releases
  them,
- ports configured without a profile. They are only displayed, because assigning a
  profile would replace their settings. The user assigns a profile once in UniFi.

If the port of Home Assistant or the controller cannot be found, for example
with virtual machines or other subnets, writing stays blocked for the whole
entry. The user then selects the port, or confirms that it is not on a managed
switch.

A device is located by its own uplink and by the tables of the switch. If neither
names the port, the whole switch is blocked. Offline devices only protect the port
they were last seen on, otherwise one retired access point would block a switch
forever.

If Home Assistant or the controller is reached through a UniFi device, such as an
access point or a console, it only counts as found if the port to that device is
known. Addresses of offline devices are ignored, they may be in use elsewhere.

A neighbor table that is missing is taken as empty, because controllers leave out
empty tables. One that cannot be read blocks the switch.

**Consequences:**

- The confirmation can be wrong. A release is the only exception to a protection,
  and it does not lift any other.
- Home Assistant is located by the address it uses to reach the controller.
  Further network interfaces are not recognized.
- A device that reports no uplink at all and is not seen by any switch cannot be
  protected.
