#!/bin/bash
set -euo pipefail

# mise (uv only — a full `mise install` would put the pinned Python ahead of
# the version under test)
eval "$(mise activate bash)"
mise install aqua:astral-sh/uv

# CI (compatibility.yml) runs this once per supported Python version — the
# requires-python floor upward — by setting UV_PYTHON. footfault depends on
# nothing at run time, so the Python version is what varies.
# Locally: UV_PYTHON=3.11 ./compatibility.sh
export UV_PROJECT_ENVIRONMENT=".venv-compat/${UV_PYTHON:-default}"

uv sync
uv run --no-sync pytest -n auto --dist worksteal
