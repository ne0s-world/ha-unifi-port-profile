# 0001: Access through aiounifi requests

Status: accepted, 2026-12-27

aiounifi 102 has no support for port profiles. It does export a generic
`ApiRequest` that `Controller.request()` sends with its own session, login and
error handling.

**Decision:** build the missing requests from `ApiRequest`. Do not write an own
HTTP or login layer.

**Alternatives:** a subclass of aiounifi's `APIHandler` depends on more of its
internals. A contribution to aiounifi remains desirable, but would make this
project wait for a release in Home Assistant.

**Consequences:** the manifest requires `aiounifi>=102`. An exact pin is
rejected by hassfest, because Home Assistant updates the library itself. A newer
version can therefore arrive without a release of this integration.
