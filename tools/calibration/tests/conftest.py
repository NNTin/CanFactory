import os
import sys
from pathlib import Path

import pytest

# `pytest tools/calibration` from the repository root, or `pytest` here: cfcal and the helpers import either way.
ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / 'tests'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

# --- shards (#240) ---------------------------------------------------------------------------------------------------
# CI runs the suite as parallel jobs, one per shard, each at CFCAL_THREADS=2 (.github/workflows/calibration-tools.yml,
# tools/calibration/README.md). CFCAL_SHARD=<name> keeps only that shard's tests; without it every test runs, as before.
# An entry is a test file, or `file::test_function` (every parametrisation of it). Keep module-scoped fixtures in mind
# when splitting a file: each shard that runs part of it builds them again. Every test that no entry names falls into
# DEFAULT_SHARD, so a new test always runs somewhere, and a sharded run of the whole suite stops if an entry names no test.
# Rebalance from `pytest tools/calibration --durations=0` and the shards' CI times (times below: local, 2 threads,
# 2027-01-02, #240: 24 min in all; CI runners are up to twice as slow on some files).
SHARDS = {
    # cfcal run end to end on each synthetic scene (~4 min): scenes is built once per shard, in ~15 s.
    'run-scenes': ['test_run.py::test_synthetic_scene_through_cfcal_run_to_a_bundle'],
    # The rest of the one-command chain: stops, resumes, crop boxes, the mesh gate through validate (~5.5 min).
    'run': ['test_run.py'],
    # cfcal run --camera auto, harmonised sizes, previews and the run report (~3 min here, ~6 in CI).
    'run-auto': ['test_run_auto.py'],
    # Cards that are not flat: solve's bent and twisted cards, and the support plane under them (~3.5 min).
    'cards': ['test_solve.py::test_twisted_and_bent_cards_are_fitted_not_rejected', 'test_support.py'],
    # The rest of cfcal solve: self-calibration, duplicate ids, mis-sized markers, runtime (~4 min).
    'solve': ['test_solve.py'],
    # Everything else: detect, synth, intrinsics, validate, mesh-clean, dense stand-ins, session and docs (~4.5 min).
    'core': [],
}
DEFAULT_SHARD = 'core'


def shard_of(file_name: str, function: str) -> str:
    """The shard a test (its file's base name and its function's name, without parameters) runs in."""
    for key in (f'{file_name}::{function}', file_name):
        for shard, entries in SHARDS.items():
            if key in entries:
                return shard
    return DEFAULT_SHARD


def pytest_collection_modifyitems(config, items):
    shard = os.environ.get('CFCAL_SHARD', '').strip()
    if not shard:
        return
    if shard not in SHARDS:
        raise pytest.UsageError(f'CFCAL_SHARD={shard!r} is not one of {", ".join(SHARDS)}')
    collected = {item.path.name for item in items} | {f'{item.path.name}::{item.originalname}' for item in items}
    files = {item.path.name for item in items}
    stale = [entry for entries in SHARDS.values() for entry in entries
             if entry.split('::')[0] in files and entry not in collected]
    if stale:
        raise pytest.UsageError(f'tests/conftest.py SHARDS names no collected test: {", ".join(stale)}')
    keep, drop = [], []
    for item in items:
        (keep if shard_of(item.path.name, item.originalname) == shard else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
