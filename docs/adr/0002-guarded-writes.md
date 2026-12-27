# 0002: Guarded writes

Status: accepted, 2026-12-27

aiohttp repeats a PUT after a broken connection, and aiounifi repeats requests
after an expired session. A repeated write sends a stale list of port settings
and may undo changes made in between.

**Decision:** every session uses an aiohttp client middleware that blocks all
changing requests except logins. `permit_single_write()` allows exactly one, for
the current task only.

**Alternatives:** aiohttp's `_retry_connection` switch is private. A direct PUT
without aiounifi would duplicate its session handling.

**Consequences:** sessions have to be created with `session_options()`. After an
error with a used permit the outcome is unknown and has to be read back.
