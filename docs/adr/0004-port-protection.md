# 0004: Port protection

Status: accepted, 2026-12-27

**Decision:** the integration refuses to write to

- uplinks, aggregated and mirroring ports,
- ports with an adopted UniFi device behind them,
- the ports through which Home Assistant and the controller are connected,
- ports whose role the controller does not report.

If the port of Home Assistant or the controller cannot be found, for example
with virtual machines or other subnets, writing stays blocked for the whole
entry. The user then selects the port, or confirms that it is not on a managed
switch.

**Consequences:** the confirmation can be wrong. There is no bypass for
protected ports.
