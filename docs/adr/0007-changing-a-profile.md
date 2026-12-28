# 0007: Changing a profile

Status: accepted, 2026-12-27. Tested against the simulator, and on one real port
on 2026-12-28, see [Testing](../testing.md).

The controller replaces all port settings of a switch at once, offers no
conditional write, and applies changes asynchronously.

**Decision:** every change follows these steps:

1. Wait for other changes of the same switch, across all config entries.
2. Check that the profile is allowed and that it is the same controller and site.
3. Read profiles, clients and, last, the devices. Cached data is never the basis.
4. Stop without writing if the port already has the profile.
5. Refuse if the options changed, the integration is closing, the switch is not
   ready, the list of settings contains entries that cannot be assigned to exactly
   one port, a protection applies, or the assigned profile or the name of the new
   one is no longer what the user saw.
6. Copy the list, set only `portconf_id` of the port, and send it once.
7. Read the devices until the configuration contains the profile, for up to 20
   seconds.
8. Compare all other settings and report differences without reverting them.
9. Refresh the entities, whatever happened.

The configuration (`port_overrides`) decides about success. The port table lags
behind and only shows what the switch has applied.

| Result | Meaning |
| --- | --- |
| No error | The controller has the profile, nothing else changed |
| "Nothing was changed" | Refused or failed before anything was sent |
| Refused by the controller | An error was returned and the old profile read back |
| Unconfirmed | The outcome is not known. The change is not repeated |
| Other settings changed | The profile is set, but other ports differ |

A change that was started is finished even if the automation behind it is
cancelled. Unloading waits for the change that was sent and drops all others.

An independent review before the first release of this logic led to the last two
rules, the stricter location of management ports in ADR 0004, and the detection of
link aggregations from the configuration.

**Consequences:**

- A change made elsewhere between step 3 and 6 is overwritten without being
  noticed. This is usually a fraction of a second. The official integration has the
  same weakness with a longer gap, see [protocol.md](../protocol.md).
- If the controller adjusts other ports on its own after a change, step 8 reports
  it. Whether real controllers do that is not known yet.
