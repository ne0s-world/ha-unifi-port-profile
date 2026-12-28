#!/bin/sh
# Run a command in the Linux development container, e.g. `scripts/dev.sh pytest`.
set -eu
root=$(cd "$(dirname "$0")/.." && (pwd -W 2>/dev/null || pwd))
MSYS_NO_PATHCONV=1 exec docker run --rm \
  -v "$root:/work" \
  -v upp-venv:/venv \
  -v upp-uvcache:/root/.cache/uv \
  -w /work \
  -e UV_PROJECT_ENVIRONMENT=/venv \
  -e UV_LINK_MODE=copy \
  -e PYTHONDONTWRITEBYTECODE=1 \
  ghcr.io/astral-sh/uv:0.13.8-python3.14-trixie \
  uv run "$@"
