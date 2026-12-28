# Testing

Home Assistant does not support Windows, so everything runs on Linux. With
Docker, `scripts/dev.sh` provides the environment on any system:

```sh
scripts/dev.sh ruff format --check .
scripts/dev.sh ruff check .
scripts/dev.sh mypy
scripts/dev.sh pytest --cov
```

On Linux, `uv run <command>` does the same. The versions are locked in `uv.lock`.

Hassfest, as in CI:

```sh
docker run --rm -v "$PWD:/github/workspace" ghcr.io/home-assistant/hassfest
```

## Simulated controller

`tests/fake_controller.py` is an HTTPS server that behaves like UniFi OS or a
self-hosted application. It replaces `port_overrides` as a whole, can break
connections before or after a write took effect, expire sessions, delay
convergence and simulate another writer. aiounifi and aiohttp run unmodified
against it.

It reflects what is written in [protocol.md](protocol.md). **It is no proof of
compatibility with real firmware.**

## Dialogs

`tests/flows.py` drives the setup and options like the frontend. It checks after
every step that all texts exist in English and German, and that nothing sent to
the frontend contains the password.

## Endurance

`tests/test_endurance.py` repeats loading, changes, failed changes, restarts of the
controller, outages and unloading. After each cycle no task, connection or session may
remain, and the log may contain one problem at most. The normal run does 10 cycles per
platform, for more:

```sh
scripts/dev.sh env ENDURANCE_CYCLES=200 pytest tests/test_endurance.py
```

## Checking a real controller

`uv run scripts/probe.py` answers the open questions in
[protocol.md](protocol.md). It runs on any system, sends one login and only GET
requests, and writes an anonymized report to the ignored folder `captures/`. Use
a local account with view-only rights.

### Write test on 2026-12-28

Done by the owner through Home Assistant on Network 10.6.109, on one port that
already had a profile. Changing the profile and changing it back both succeeded
without an error. Not tested on real hardware: ports without a profile, failures
during a write, simultaneous changes, other switch models and Network versions.

## Upgrading Home Assistant

1. Change `pytest-homeassistant`, `aiounifi`, `mypy` and `ruff` in
   `pyproject.toml` to the versions Home Assistant uses.
2. Clear `constraint-dependencies`, run `scripts/dev.sh python
   scripts/sync_constraints.py` and insert the output. Some packages are pinned
   only there, and tests fail without them.
3. Review the exceptions of the dependency audit in `ci.yml`.
