# 0003: Certificate pinning

Status: accepted, 2026-12-27

Controllers usually have a self-signed certificate that does not contain the
address in use.

**Decision:** verify normally by default. If that fails, the setup shows the
SHA-256 fingerprint of the presented certificate. After confirmation the
certificate is stored and is the only one trusted for this controller. There is
no option to turn verification off.

**Consequences:** the host name is not checked for pinned certificates. After a
certificate change the connection fails until the user confirms the new one.
Whoever confirms without comparing the fingerprint is not protected against an
attacker who is already in between.
