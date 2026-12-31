"""The `mesh-integrity` check through CanFactory's own mesh gate, never a copy of it.

The call path:

    cfcal validate  →  `npm run --silent stl-scad -- inspect <stl>`  (package.json: tsx tools/stl-to-scad/cli.ts)
      →  tools/stl-to-scad/cli.ts `inspect`, field "gate"  →  tools/stl-to-scad/gate.ts `meshGate`
      →  packages/server/src/mesh.ts `repairFloat32Slivers` + `inspectStl`, as the worker's `finishStl` (render.ts) runs them

so the verdict is the worker's: one closed, consistently wound, connected binary STL with positive volume. When Node or the
repository's node_modules are missing, the check is `not_checked`, never `pass`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from cfcal.session import REPO_ROOT

CALL_PATH = ('npm run stl-scad -- inspect → tools/stl-to-scad/gate.ts meshGate → packages/server/src/mesh.ts '
             'repairFloat32Slivers + inspectStl (the worker’s finishStl)')
TIMEOUT_S = 300


def inspect(stl: Path) -> tuple[dict | None, str]:
    """(`inspect`'s JSON for the file, '') or (None, why it could not run)."""
    npm = os.environ.get('CFCAL_NPM') or shutil.which('npm')
    if not npm:
        return None, 'npm is not on PATH, so CanFactory’s mesh gate could not run'
    if not (REPO_ROOT / 'node_modules').is_dir():
        return None, f'the repository’s node_modules are missing ({REPO_ROOT}): run npm ci, then validate again'
    try:
        done = subprocess.run([npm, 'run', '--silent', 'stl-scad', '--', 'inspect', str(Path(stl).resolve())], cwd=REPO_ROOT,
                              capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f'npm run stl-scad -- inspect did not finish: {error}'
    for line in done.stdout.splitlines():
        if line.startswith('{'):
            try:
                return json.loads(line), ''
            except ValueError:
                break
    tail = (done.stderr or done.stdout).strip().splitlines()[-3:]
    return None, f'npm run stl-scad -- inspect failed (exit {done.returncode}): {" / ".join(tail)[:600]}'
