#!/usr/bin/env bash
# Install cfcal dense's engines, COLMAP and OpenMVS, as the pinned conda-forge CPU builds of conda-linux-64.lock, into a
# user-level prefix (default ~/.local/opt/calibration-engines). No sudo, no container runtime, nothing outside the prefix:
# micromamba is fetched as conda-forge's package, checked against a pinned SHA-256, and only its binary is extracted (its
# install.sh, which edits shell start-up files, is not used). README.md, "Engines".
#
#   tools/calibration/engines/install.sh [PREFIX]
#
# On the NUC it runs through ao-heavy (one heavy job at a time). The download is about 450 MB; the prefix takes about 2.8 GB
# on disk (the environment hard-links into micromamba's package cache under root/).
set -euo pipefail

ROOT="${1:-${CFCAL_ENGINES_ROOT:-$HOME/.local/opt/calibration-engines}}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCK="$HERE/conda-linux-64.lock"
MICROMAMBA_URL='https://conda.anaconda.org/conda-forge/linux-64/micromamba-2.10.0-1.tar.bz2'
MICROMAMBA_SHA256='ac4e93e4e20c41525042e7c789efc6a3a615a954dfed52afebe83ddafe4199ad'

heavy=()
if [[ "${AO_HEAVY_ACTIVE:-}" != 1 ]] && command -v ao-heavy >/dev/null; then heavy=(ao-heavy); fi

mkdir -p "$ROOT/bin"
if [[ ! -x "$ROOT/bin/micromamba" ]]; then
  download="$(mktemp -d)"
  trap 'rm -rf "$download"' EXIT
  curl -sSLf -o "$download/micromamba.tar.bz2" "$MICROMAMBA_URL"
  echo "$MICROMAMBA_SHA256  $download/micromamba.tar.bz2" | sha256sum -c --quiet
  tar -xjf "$download/micromamba.tar.bz2" -C "$download" bin/micromamba
  install -m 755 "$download/bin/micromamba" "$ROOT/bin/micromamba"
fi

export MAMBA_ROOT_PREFIX="$ROOT/root"
if [[ -d "$ROOT/env" ]]; then
  echo "$ROOT/env exists; remove it to reinstall." >&2
  exit 1
fi
# An explicit lockfile: every package by URL and MD5, no solver.
"${heavy[@]}" "$ROOT/bin/micromamba" create --no-rc -y -p "$ROOT/env" --file "$LOCK"
"$ROOT/env/bin/colmap" help 2>&1 | head -1
ls "$ROOT/env/bin/DensifyPointCloud" >/dev/null && echo "OpenMVS: $ROOT/env/bin"
