#!/usr/bin/env bash
# The setup entry point of tools/calibration (README.md, "Setup"; #230): build the cfcal venv .data/calibration-tools with uv
# from requirements.txt, then run `cfcal doctor`, which checks the engines, npm and node_modules and says what is missing.
#
# It never installs system packages, engines or Node: those are reported with the command that provides them
# (tools/calibration/engines/install.sh for COLMAP and OpenMVS, a user prefix without sudo; `npm ci` for the mesh gate).
# On the NUC, start it through the heavy-job queue: `ao-heavy tools/calibration/setup.sh`.
#
#   tools/calibration/setup.sh [--no-engines]     from anywhere in the repository; arguments go to cfcal doctor
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
venv="$root/.data/calibration-tools"
cd "$root"

if ! command -v uv >/dev/null 2>&1; then
  echo "setup.sh: uv is not on PATH. Install it for your user (https://docs.astral.sh/uv/), then run this again." >&2
  exit 1
fi
if [ ! -x "$venv/bin/python" ]; then
  uv venv "$venv" --python 3.12
fi
uv pip install --python "$venv/bin/python" -r tools/calibration/requirements.txt
PYTHONPATH="$root/tools/calibration" "$venv/bin/python" -m cfcal doctor "$@"
