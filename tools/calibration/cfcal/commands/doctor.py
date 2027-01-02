"""cfcal doctor: check that everything a `cfcal run` needs is there, and say what is missing (README.md, "Setup"; #230).

It checks, and changes nothing: the Python (3.12) and the pinned packages of requirements.txt; the engines COLMAP and OpenMVS
in their user prefix (`~/.local/opt/calibration-engines/env`, or $CFCAL_ENGINES_PREFIX), for the dense step; npm and the
repository's node_modules, for validate's mesh gate; the profile stores. `tools/calibration/setup.sh` builds the venv with
uv and then runs this. Neither ever installs a system package: what is missing is reported with the command that provides it.
Exit 0 when every check the dense chain needs passes, 1 otherwise (the engines are needed only for the dense step: `--no-engines`
leaves them out, e.g. in CI or on synthetic data with a stand-in).
"""
from __future__ import annotations

import argparse
import importlib.metadata
import os
import shutil
import sys
from pathlib import Path

NAME = 'doctor'
HELP = ('Check the Python, the pinned packages, the engines (COLMAP, OpenMVS), npm and node_modules for the mesh gate, and the '
        'profile stores; report what is missing and how to get it (changes nothing).')
REQUIREMENTS = Path(__file__).resolve().parents[2] / 'requirements.txt'
PROGRAMS = ('colmap', 'InterfaceCOLMAP', 'DensifyPointCloud', 'ReconstructMesh')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--no-engines', action='store_true', help='do not require COLMAP and OpenMVS (no dense step here)')


def pins(path: Path = REQUIREMENTS) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.split('#', 1)[0].strip()
        if '==' in line:
            name, version = line.split('==', 1)
            out[name.strip()] = version.strip()
    return out


def checks(no_engines: bool = False) -> list[tuple[str, bool, str, bool]]:
    """(what, ok, detail, required) for every check."""
    from cfcal.dense.engines import DEFAULT_PREFIX
    from cfcal.intrinsics import profiles
    from cfcal.session import REPO_ROOT
    out = []
    version = sys.version_info
    out.append(('python 3.12', version[:2] == (3, 12), f'{sys.executable} is {version[0]}.{version[1]}.{version[2]}'
                + ('' if version[:2] == (3, 12) else '; build the venv with tools/calibration/setup.sh'), True))
    for name, pinned in pins().items():
        try:
            have = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            out.append((name, False, f'not installed (requirements.txt pins {pinned}); run tools/calibration/setup.sh', True))
            continue
        out.append((name, have == pinned, f'{have}' + ('' if have == pinned else f', requirements.txt pins {pinned}: run '
                                                                               'tools/calibration/setup.sh'), True))
    prefix = Path(os.environ.get('CFCAL_ENGINES_PREFIX', DEFAULT_PREFIX)).expanduser()
    for program in PROGRAMS:
        path = prefix / 'bin' / program
        out.append((f'engine {program}', path.is_file(), str(path) if path.is_file() else
                    f'not in {prefix}/bin: run `ao-heavy tools/calibration/engines/install.sh` (a user prefix, no sudo; '
                    'README.md, "Engines")', not no_engines))
    npm = os.environ.get('CFCAL_NPM') or shutil.which('npm')
    out.append(('npm (mesh gate)', bool(npm), npm or 'not on PATH: install Node 24 yourself (this never installs system '
                                                    'packages); without it mesh-integrity is not_checked', True))
    modules = REPO_ROOT / 'node_modules'
    out.append(('node_modules (mesh gate)', modules.is_dir(), str(modules) if modules.is_dir() else
                f'missing: run `npm ci` in {REPO_ROOT}; without it mesh-integrity is not_checked', True))
    local = profiles.local_dir()
    count = len(profiles.entries(local)) + len(profiles.entries(profiles.SHARED_DIR))
    out.append(('profiles', True, f'{count} saved (local {local}, shared {profiles.SHARED_DIR}); --camera auto uses one that '
                                  'holds for the photos', False))
    return out


def run(args: argparse.Namespace, argv: list[str]) -> int:
    results = checks(args.no_engines)
    width = max(len(r[0]) for r in results)
    for what, ok, detail, required in results:
        mark = 'ok' if ok else 'MISSING' if required else 'optional'
        print(f'  {what:<{width}}  {mark:<8} {detail}')
    missing = [r[0] for r in results if r[3] and not r[1]]
    if missing:
        print(f'cfcal doctor: missing {", ".join(missing)} (nothing was installed).')
        return 1
    print('cfcal doctor: ready.')
    return 0
