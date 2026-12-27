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

## Upgrading Home Assistant

1. Change `pytest-homeassistant`, `aiounifi`, `mypy` and `ruff` in
   `pyproject.toml` to the versions Home Assistant uses.
2. Clear `constraint-dependencies`, run `scripts/dev.sh python
   scripts/sync_constraints.py` and insert the output. Some packages are pinned
   only there, and tests fail without them.
3. Review the exceptions of the dependency audit in `ci.yml`.
