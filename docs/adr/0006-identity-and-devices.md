# 0006: Identity and devices

Status: accepted, 2026-12-27

**Decision:**

- Entities are identified by switch MAC address and port index.
- Config entries are identified by controller ID and the short site name. Site
  `_id` values change with Network 11.
- If the official integration already has a device for the switch, entities are
  linked to it by setting `device_entry`. Otherwise an own device is created.

Since Home Assistant 2026.8 a device belongs to one config entry, so devices are
no longer merged by MAC address.

**Consequences:** linking is documented for helper integrations. If Home
Assistant restricts it to those, an own device is the fallback. A linked entity
loses its device when the official integration removes it, and is linked again on
the next setup.
