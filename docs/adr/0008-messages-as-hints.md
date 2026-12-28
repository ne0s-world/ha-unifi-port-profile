# 0008: Messages are hints

Status: accepted, 2026-12-28. Tested against the simulator only.

The controller announces changes through a websocket. Its messages are not
documented, differ between versions and can be missed.

**Decision:**

- A message never becomes a state. If it contradicts what the entities show, the
  integration requests a normal update, at most one every ten seconds after the first.
- Polling every 30 seconds continues, so nothing depends on messages.
- There is no retry loop. After a successful update the coordinator connects again.
  The update renews an expired session, the listener never logs in.
- Attempts without a single message are repeated after 1 minute, then less often, up
  to once per hour. A proxy without websocket support therefore causes few log entries.
- `Connectivity.websocket()` of aiounifi is used directly. Its message handler would
  keep all clients and devices of the site in memory.

**Consequences:** changes made in UniFi usually appear within seconds. If the messages
have another format on some version, they appear with the next poll.
