# 0005: Reusing the official integration's connection

Status: accepted, 2026-12-27

Many users already have the official UniFi integration. Home Assistant does not
isolate integrations, its config entries can be read by others.

**Decision:** if such an entry exists, the setup asks what to do:

1. Use an own local account (recommended). Address, port and site are filled in.
2. Copy the existing credentials, only after an explicit choice.

Declining leads to the form for own credentials. Without a usable entry only
that form is shown.

Rules:

- The password is never displayed, not even masked as a default value, and never
  appears in descriptions, errors, logs or diagnostics. Password fields always
  start empty.
- Nothing is copied before the user chose so.
- The data is copied once. There is no dependency at runtime.
- The certificate setting is not copied, the official integration does not
  verify by default. ADR 0003 applies.
- The permissions are checked afterwards like for any account.
- The structure of the foreign entry is not a public contract. Missing or
  unexpected values lead to the manual form.

**Consequences:** a shared account shares the login limit, and its changes cannot
be told apart in the controller. After a password change both integrations have
to be reauthenticated.
