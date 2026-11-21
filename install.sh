#!/bin/sh
# Set up only this checkout and the current user's LMDash entry points.
set -eu
cd "$(dirname "$0")"
uv sync --frozen --python "${LMDASH_PYTHON:-3.12}"
npm --prefix web ci --no-fund --no-audit
npm --prefix web run build
.venv/bin/python packaging/install_user.py
printf 'Installed. Open LMDash from the application menu.\n'
