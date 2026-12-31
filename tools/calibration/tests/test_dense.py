"""cfcal dense without the engines (CI): the Sim3 fit, COLMAP's text models and database, the marker check, the runners and
the command's refusals. The engines themselves run in the opt-in test_dense_integration.py."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from cfcal.camera import Camera
from cfcal.colmap import camera_to_colmap, pose_to_colmap
from cfcal.dense import PIPELINE_LIMIT, DenseError, Options, default_threshold, pipeline_record, reconstruct
from cfcal.dense.engines import DockerRunner, Engine, EngineError, LocalRunner, Step, conda_engine
from cfcal.dense.model import Database, read_database, read_model, write_fixed_model
from cfcal.dense.sim3 import AlignmentError, Sim3, ransac_sim3, umeyama
from cfcal.dense.triangulate import marker_check
from cfcal.session import read_session
from cfcal.transforms import Pose, quat_to_matrix, rotvec_to_matrix

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'fixtures' / 'ring-seed-1'


def _random_sim3(rng) -> Sim3:
    return Sim3(float(rng.uniform(50, 400)), rotvec_to_matrix(rng.normal(size=3)), rng.uniform(-300, 300, size=3))


# --- Sim3 ---------------------------------------------------------------------------------------------------------------

def test_umeyama_recovers_an_exact_similarity():
    rng = np.random.default_rng(1)
    truth = _random_sim3(rng)
    src = rng.normal(size=(10, 3))
    fit = umeyama(src, truth.apply(src))
    assert abs(fit.scale / truth.scale - 1) < 1e-12
    assert np.abs(fit.R - truth.R).max() < 1e-12 and np.abs(fit.t - truth.t).max() < 1e-9
    assert np.linalg.det(fit.R) > 0


def test_umeyama_never_returns_a_reflection():
    rng = np.random.default_rng(2)
    src = rng.normal(size=(6, 3))
    mirrored = src * np.array([1, 1, -1])
    assert np.linalg.det(umeyama(src, mirrored).R) > 0


def test_ransac_rejects_outlying_cameras_and_reports_them():
    rng = np.random.default_rng(3)
    truth = _random_sim3(rng)
    src = rng.normal(size=(16, 3))
    dst = truth.apply(src) + rng.normal(scale=0.2, size=(16, 3))
    dst[[2, 9]] += [40, -25, 30]
    fit = ransac_sim3(src, dst, threshold=2.0)
    assert list(np.flatnonzero(~fit.inliers)) == [2, 9]
    assert abs(fit.sim3.scale / truth.scale - 1) < 2e-3
    assert fit.rms < 0.5
    # Deterministic: every minimal sample is tried (C(16, 3) = 560 ≤ 2000).
    again = ransac_sim3(src, dst, threshold=2.0)
    assert again.sim3.scale == fit.sim3.scale and fit.samples == 560


def test_ransac_draws_samples_reproducibly_when_there_are_many():
    rng = np.random.default_rng(4)
    truth = _random_sim3(rng)
    src = rng.normal(size=(40, 3))
    dst = truth.apply(src)
    a, b = ransac_sim3(src, dst, 1.0, seed=5), ransac_sim3(src, dst, 1.0, seed=5)
    assert a.samples == 2000 and a.sim3.scale == b.sim3.scale and a.inliers.all()


@pytest.mark.parametrize('src', [np.zeros((2, 3)), np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0], [3, 0, 0.0]])])
def test_ransac_refuses_too_few_or_collinear_cameras(src):
    with pytest.raises(AlignmentError):
        ransac_sim3(src, src * 2, threshold=1.0)


def test_colmap_transform_line_is_scale_then_quaternion_then_translation():
    rng = np.random.default_rng(6)
    sim3 = _random_sim3(rng)
    s, qw, qx, qy, qz, tx, ty, tz = (float(v) for v in sim3.colmap_line().split())
    p = rng.normal(size=(5, 3))
    # As `colmap model_transformer` applies it (checked against COLMAP 4.2.1: p' = s·R(q)·p + t).
    assert np.allclose(s * p @ quat_to_matrix([qw, qx, qy, qz]).T + [tx, ty, tz], sim3.apply(p))


def test_default_threshold_scales_with_the_camera_spread():
    ring = np.array([[400 * np.cos(a), 400 * np.sin(a), 300] for a in np.linspace(0, 6, 20)])
    assert default_threshold(ring) == pytest.approx(4.0, rel=0.01)
    assert default_threshold(ring / 100) == 2.0


# --- COLMAP models and database -----------------------------------------------------------------------------------------

CAMERA = Camera(640, 480, 520.0, 521.0, 319.2, 241.7, (-0.05, 0.02, 0.0003, -0.0002, 0.0))


def _database(path: Path, names: list[str]) -> None:
    """The tables of COLMAP 4's database that cfcal reads, with ids in a different order from the names (as threads give)."""
    c = sqlite3.connect(path)
    c.executescript('''
        CREATE TABLE cameras (camera_id INTEGER PRIMARY KEY, model INTEGER, width INTEGER, height INTEGER, params BLOB, prior_focal_length INTEGER);
        CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT, camera_id INTEGER);
        CREATE TABLE rigs (rig_id INTEGER PRIMARY KEY, ref_sensor_id INTEGER, ref_sensor_type INTEGER);
        CREATE TABLE frames (frame_id INTEGER PRIMARY KEY, rig_id INTEGER);
        CREATE TABLE frame_data (frame_id INTEGER, data_id INTEGER, sensor_id INTEGER, sensor_type INTEGER);''')
    _, w, h, params = camera_to_colmap(CAMERA)
    c.execute('INSERT INTO cameras VALUES (1, 4, ?, ?, ?, 1)', (w, h, np.array(params, dtype=np.float64).tobytes()))
    c.execute('INSERT INTO rigs VALUES (1, 1, 1)')
    for index, name in enumerate(reversed(names), start=1):
        c.execute('INSERT INTO images VALUES (?, ?, 1)', (index, name))
        c.execute('INSERT INTO frames VALUES (?, 1)', (index + 100,))
        c.execute('INSERT INTO frame_data VALUES (?, ?, 1, 1)', (index + 100, index))
    c.commit()
    c.close()


def test_fixed_pose_model_round_trips_with_the_database_ids(tmp_path):
    names = ['IMG_0000.png', 'IMG_0001.png', 'IMG_0002.png']
    _database(tmp_path / 'db.db', names)
    database = read_database(tmp_path / 'db.db')
    assert database.images['IMG_0000.png'] == (3, 1) and database.frames[3] == (103, 1) and database.rigs == {1: 1}
    assert database.cameras[1][0] == 4 and database.cameras[1][3] == pytest.approx(camera_to_colmap(CAMERA)[3])
    rng = np.random.default_rng(7)
    poses = {n: Pose(rotvec_to_matrix(rng.normal(size=3)), rng.uniform(-300, 300, 3)) for n in names}
    write_fixed_model(tmp_path / 'model', database, {1: CAMERA}, poses)
    model = read_model(tmp_path / 'model')
    assert model.points == 0 and set(model.images) == set(names)
    for name in names:
        assert model.images[name].id == database.images[name][0]
        assert model.images[name].world_from_camera.almost_equal(poses[name], 1e-12, 1e-9)
    assert model.camera(1) == CAMERA
    frames = (tmp_path / 'model' / 'frames.txt').read_text().split('\n')[0].split()
    assert frames[:2] == ['101', '1'] and frames[-3:] == ['CAMERA', '1', '1']
    assert (tmp_path / 'model' / 'rigs.txt').read_text().strip() == '1 1 CAMERA 1'


def test_read_model_parses_colmap_4_text(tmp_path):
    """A model as COLMAP 4.2.1's model_converter writes it (comments, rigs and frames, 2D point lines)."""
    world_from_camera = Pose(rotvec_to_matrix([0.1, -0.2, 0.3]), [10.0, -20.0, 30.0])
    qvec, tvec = pose_to_colmap(world_from_camera)
    pose = ' '.join(repr(float(v)) for v in (*qvec, *tvec))
    (tmp_path / 'cameras.txt').write_text('# Camera list\n# Number of cameras: 1\n1 OPENCV 960 720 840 840 483.2 357.9 -0.08 0.05 0.0004 -0.0003\n')
    (tmp_path / 'images.txt').write_text(f'# Image list\n# Number of images: 2\n1 {pose} 1 IMG_0001.png\n680.4 1.9 -1 174.4 2.5 7\n'
                                         f'2 {pose} 1 IMG 0000.png\n\n')
    (tmp_path / 'points3D.txt').write_text('# 3D point list\n7 1.0 2.0 3.0 127 127 127 0.25 1 1 2 3\n8 1 2 3 1 1 1 0.75 1 2\n')
    model = read_model(tmp_path, points=True)
    assert set(model.images) == {'IMG_0001.png', 'IMG 0000.png'}
    assert np.allclose(model.images['IMG_0001.png'].centre, [10, -20, 30])
    assert model.points == 2 and model.mean_error_px == pytest.approx(0.5) and model.points_xyz.shape == (2, 3)
    assert model.camera(1).cx == pytest.approx(482.7)


# --- the marker check ---------------------------------------------------------------------------------------------------

def test_marker_check_recovers_the_printed_size_from_exact_poses():
    doc = read_session(FIXTURE / 'session.json')
    camera = Camera.from_json(doc['cameras'][0])
    poses = {p['imageId']: Pose.from_json(p['worldFromCamera']) for p in doc['solution']['cameraPoses']}
    check = marker_check(doc, poses, {i: camera for i in poses})
    assert check['markers'] >= 4
    # The observations are exact projections, rounded to 1e-4 px.
    assert check['edgeRelErrorMaxAbs'] < 1e-5 and check['solutionRmsMm'] < 1e-3
    first = check['results'][0]
    assert len(first['cornersMm']) == 4 and len(first['edgesMm']) == 4 and first['views'] >= 2


def test_marker_check_sees_a_wrong_scale():
    """Cameras 1 % too far from the origin: the triangulated edges come out 1 % long. This is what #192 checks."""
    doc = read_session(FIXTURE / 'session.json')
    camera = Camera.from_json(doc['cameras'][0])
    poses = {p['imageId']: Pose.from_json(p['worldFromCamera']) for p in doc['solution']['cameraPoses']}
    scaled = {i: Pose(p.R, p.t * 1.01) for i, p in poses.items()}
    check = marker_check(doc, scaled, {i: camera for i in poses})
    assert abs(check['edgeRelErrorMedian'] - 0.01) < 1e-4


# --- runners ------------------------------------------------------------------------------------------------------------

def _fake_prefix(tmp_path: Path, exit_code: int = 0) -> Path:
    prefix = tmp_path / 'env'
    (prefix / 'conda-meta').mkdir(parents=True)
    (prefix / 'bin').mkdir()
    for name, version, build in (('colmap', '4.2.1', 'cpu_lgpl_hbd58a20_11'), ('openmvs', '2.4.0', 'cpu_h74edffe_204')):
        (prefix / 'conda-meta' / f'{name}-{version}-{build}.json').write_text(json.dumps({
            'name': name, 'version': version, 'build': build, 'channel': 'https://conda.anaconda.org/conda-forge',
            'subdir': 'linux-64', 'sha256': 'ab' * 32}))
    # A colmap-maker that cannot be confused with a prefix (`colmap-extra`) comes first in sort order.
    (prefix / 'conda-meta' / 'colmap-extra-1.0-0.json').write_text(json.dumps({'name': 'colmap-extra', 'version': '1.0'}))
    script = prefix / 'bin' / 'colmap'
    script.write_text(f'#!/bin/sh\necho "args: $*"\necho "threads: $OMP_NUM_THREADS $QT_QPA_PLATFORM"\nexit {exit_code}\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return prefix


def test_local_runner_records_the_conda_build_and_keeps_the_thread_budget(tmp_path):
    prefix = _fake_prefix(tmp_path)
    engine = conda_engine(prefix, 'colmap')
    assert engine.label() == f"4.2.1 conda-forge/linux-64 cpu_lgpl_hbd58a20_11 sha256:{'ab' * 32}" and len(engine.label()) <= 128
    assert engine.to_json()['licence'] == 'BSD-3-Clause' and conda_engine(prefix, 'openmvs').to_json()['licence'] == 'AGPL-3.0-only'
    work = tmp_path / 'work'
    work.mkdir()
    runner = LocalRunner(prefix=prefix, heavy=False, threads=2)
    step = runner.run('colmap', ['mapper', '--database_path', 'colmap/database.db'], work)
    log = (work / step.log).read_text()
    assert 'args: mapper --database_path colmap/database.db' in log and 'threads: 2 offscreen' in log
    entry = step.pipeline_entry()
    assert entry == {'tool': 'colmap mapper', 'version': engine.label(), 'args': ['--database_path', 'colmap/database.db']}
    assert LocalRunner(prefix=prefix, heavy=True).command('colmap', ['x'], work)[0] == 'ao-heavy'


def test_local_runner_reports_a_failing_or_missing_engine(tmp_path):
    work = tmp_path / 'work'
    work.mkdir()
    with pytest.raises(EngineError, match='failed .exit 3.'):
        LocalRunner(prefix=_fake_prefix(tmp_path, exit_code=3), heavy=False).run('colmap', ['mapper'], work)
    with pytest.raises(EngineError, match='not installed'):
        LocalRunner(prefix=tmp_path / 'nowhere', heavy=False).run('colmap', ['mapper'], work)
    with pytest.raises(EngineError, match='not a COLMAP or OpenMVS'):
        LocalRunner(prefix=tmp_path / 'env', heavy=False).run('meshlab', [], work)


def test_docker_runner_needs_digests_and_labels_its_containers(tmp_path, monkeypatch):
    digest = 'sha256:' + 'c' * 64
    with pytest.raises(EngineError, match='not pinned by digest'):
        DockerRunner(images={'colmap': 'colmap/colmap:latest', 'openmvs': f'openmvs/openmvs@{digest}'})
    with pytest.raises(EngineError, match='required'):
        DockerRunner(images={'colmap': f'colmap/colmap@{digest}'})
    runner = DockerRunner(images={'colmap': f'colmap/colmap@{digest}', 'openmvs': f'openmvs/openmvs@{digest}'}, threads=2)
    (tmp_path / 'photos').mkdir()
    (tmp_path / 'work').mkdir()
    runner.prepare(tmp_path / 'work', tmp_path / 'photos')
    monkeypatch.setenv('AO_SESSION_ID', 'canfactory-15')
    command = runner.command('DensifyPointCloud', ['-i', 'mvs/scene.mvs'], tmp_path / 'work')
    assert command[:3] == ['docker', 'run', '--rm'] and command[command.index('--cpus') + 1] == '2'
    assert 'ao.session=canfactory-15' in command and f'{(tmp_path / "photos").resolve()}:/images:ro' in command
    assert command[-4:] == [f'openmvs/openmvs@{digest}', 'DensifyPointCloud', '-i', 'mvs/scene.mvs']
    assert runner.engine('colmap').label() == digest and runner.IMAGES == '/images'


# --- the command --------------------------------------------------------------------------------------------------------

def test_dense_refuses_a_session_without_a_solution(tmp_path):
    doc = read_session(FIXTURE / 'session.json')
    doc.pop('solution')
    doc.pop('reconstruction')
    with pytest.raises(DenseError, match='cfcal solve'):
        reconstruct(doc, FIXTURE / 'images', tmp_path / 'work', Options())


def test_dense_refuses_missing_photos_and_a_full_workdir(tmp_path):
    doc = read_session(FIXTURE / 'session.json')
    (tmp_path / 'empty').mkdir()
    with pytest.raises(DenseError, match='is not in'):
        reconstruct(doc, tmp_path / 'empty', tmp_path / 'work', Options())
    (tmp_path / 'work').mkdir()
    (tmp_path / 'work' / 'old').write_text('x')
    with pytest.raises(FileExistsError, match='--force'):
        reconstruct(doc, FIXTURE / 'images', tmp_path / 'work', Options(), runner=LocalRunner(prefix=tmp_path, heavy=False))


def test_rerun_on_its_own_output_relinks_the_real_photos(tmp_path):
    """`cfcal dense work/session.json --images work/images -o work --force` (review of #206): `work/images` is the link dense
    made; --force removes it, and the new link must point at the real photo directory, not at itself."""
    doc = read_session(FIXTURE / 'session.json')
    work, failing = tmp_path / 'work', LocalRunner(prefix=_fake_prefix(tmp_path, exit_code=3), heavy=False)
    with pytest.raises(EngineError):  # the fake engine fails at the first step, after the link is made
        reconstruct(doc, FIXTURE / 'images', work, Options(), runner=failing)
    assert (work / 'images').resolve() == (FIXTURE / 'images').resolve()
    failing.steps.clear()
    with pytest.raises(EngineError):
        reconstruct(doc, work / 'images', work, Options(), runner=failing, force=True)
    assert (work / 'images').is_symlink() and (work / 'images').resolve() == (FIXTURE / 'images').resolve()
    assert (work / 'images' / 'IMG_0000.png').is_file()


def test_dense_refuses_photos_inside_the_work_directory(tmp_path):
    doc = read_session(FIXTURE / 'session.json')
    (tmp_path / 'work').mkdir()
    photos = tmp_path / 'work' / 'real'
    photos.mkdir()
    for image in (FIXTURE / 'images').glob('*.png'):
        (photos / image.name).write_bytes(image.read_bytes())
    with pytest.raises(DenseError, match='inside the work directory'):
        reconstruct(doc, photos, tmp_path / 'work', Options(), force=True)
    assert len(list(photos.glob('*.png'))) == 6


def _steps(tools: list[str]) -> list[Step]:
    return [Step(tool, ['--x', str(i)], Engine('colmap', '4.2.1'), 1.0, f'logs/{i:02d}.log') for i, tool in enumerate(tools)]


DENSE_TAIL = ['colmap image_undistorter', 'InterfaceCOLMAP', 'DensifyPointCloud', 'ReconstructMesh', 'RefineMesh']


def test_pipeline_record_is_complete_when_it_fits():
    steps = _steps(['colmap feature_extractor', 'colmap exhaustive_matcher', 'colmap mapper', 'colmap model_converter', *DENSE_TAIL])
    pipeline, full = pipeline_record(steps)
    assert full is None and [p['tool'] for p in pipeline] == [s.tool for s in steps]


def test_pipeline_record_drops_conversions_first_and_says_so():
    """16 cameras and 8 SfM models: 34 steps, 24 without the model_converter runs."""
    tools = ['colmap feature_extractor'] * 16 + ['colmap exhaustive_matcher', 'colmap mapper'] + ['colmap model_converter'] * 8 + \
        ['colmap model_transformer'] + ['colmap model_converter'] * 2 + DENSE_TAIL
    pipeline, full = pipeline_record(_steps(tools))
    names = [p['tool'] for p in pipeline]
    assert len(pipeline) <= PIPELINE_LIMIT and 'colmap model_converter' not in names
    assert len(tools) == 34 and names[:16] == ['colmap feature_extractor'] * 16
    assert names[-len(DENSE_TAIL) - 1:] == [*DENSE_TAIL, 'cfcal dense (pipeline truncated)']
    assert full['omitted'] == 10 and len(full['entries']) == 34
    assert pipeline[-1]['args'][0] == '10 of 34 steps omitted to fit the schema’s 32'


def test_pipeline_record_keeps_the_dense_steps_when_even_that_overflows():
    tools = ['colmap feature_extractor'] * 40 + ['colmap exhaustive_matcher', 'colmap mapper', 'colmap model_transformer', *DENSE_TAIL]
    pipeline, full = pipeline_record(_steps(tools))
    names = [p['tool'] for p in pipeline]
    assert len(pipeline) == PIPELINE_LIMIT and names[-len(DENSE_TAIL):] == DENSE_TAIL
    assert names[-len(DENSE_TAIL) - 1] == 'cfcal dense (pipeline truncated)' and names[0] == 'colmap feature_extractor'
    assert full['omitted'] == len(tools) - (PIPELINE_LIMIT - 1)


def _fake_heavy(tmp_path: Path, wait: float, monkeypatch) -> None:
    """An ao-heavy that holds the step back `wait` s (the queue), then execs it, as the real one does."""
    bin_dir = tmp_path / 'heavy-bin'
    bin_dir.mkdir()
    script = bin_dir / 'ao-heavy'
    script.write_text(f'#!/bin/sh\nsleep {wait}\nexec "$@"\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv('PATH', f'{bin_dir}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.delenv('AO_HEAVY_ACTIVE', raising=False)


def _sleeping_colmap(prefix: Path, seconds: float) -> None:
    script = prefix / 'bin' / 'colmap'
    script.write_text(f'#!/bin/sh\nsleep {seconds}\n')


def test_timeout_does_not_count_the_wait_for_the_heavy_slot(tmp_path, monkeypatch):
    prefix = _fake_prefix(tmp_path)
    _sleeping_colmap(prefix, 0.2)
    _fake_heavy(tmp_path, 2.5, monkeypatch)
    work = tmp_path / 'work'
    work.mkdir()
    runner = LocalRunner(prefix=prefix, heavy=True, timeout=1.5)
    step = runner.run('colmap', ['mapper'], work)
    assert step.queue_seconds >= 2.0 and step.seconds < 1.5
    assert not list((work / 'logs').glob('.*-started'))


def test_timeout_stops_an_engine_that_runs_too_long(tmp_path, monkeypatch):
    prefix = _fake_prefix(tmp_path)
    _sleeping_colmap(prefix, 30)
    _fake_heavy(tmp_path, 0.5, monkeypatch)
    work = tmp_path / 'work'
    work.mkdir()
    start = time.monotonic()
    with pytest.raises(EngineError, match='ran over 1.0 s .not counting the wait'):
        LocalRunner(prefix=prefix, heavy=True, timeout=1.0).run('colmap', ['mapper'], work)
    assert time.monotonic() - start < 10


def test_wrapped_steps_work_from_a_relative_work_directory(tmp_path, monkeypatch):
    """Review of #206 (P1): with a relative work directory the start marker must still be absolute, since the step runs with
    the work directory as its cwd. /bin/sh (dash on the NUC and in CI) exits on the failed redirection otherwise."""
    prefix = _fake_prefix(tmp_path)
    _sleeping_colmap(prefix, 0.2)
    _fake_heavy(tmp_path, 1.0, monkeypatch)
    monkeypatch.chdir(tmp_path)
    work = Path('work')
    work.mkdir()
    runner = LocalRunner(prefix=prefix, heavy=True, timeout=5)
    step = runner.run('colmap', ['mapper'], work)
    assert step.queue_seconds >= 0.8 and step.seconds < 1.0
    _sleeping_colmap(prefix, 30)
    with pytest.raises(EngineError, match='ran over 1.0 s'):
        LocalRunner(prefix=prefix, heavy=True, timeout=1.0).run('colmap', ['mapper'], work)


def test_dense_runs_wrapped_with_relative_paths(tmp_path, monkeypatch):
    """`cfcal dense session.json --images photos -o work` from the photos' parent, each step queued through ao-heavy: the
    wrapped first step runs (the fake extractor reads nothing, so the run stops at the photo check, not at the shell)."""
    prefix = _fake_prefix(tmp_path)
    _fake_heavy(tmp_path, 0.1, monkeypatch)
    (tmp_path / 'photos').mkdir()
    for image in (FIXTURE / 'images').glob('*.png'):
        (tmp_path / 'photos' / image.name).write_bytes(image.read_bytes())
    monkeypatch.chdir(tmp_path)
    doc = read_session(FIXTURE / 'session.json')
    with pytest.raises(DenseError, match='COLMAP read 0 of the 6 photos'):
        reconstruct(doc, Path('photos'), Path('work'), Options(), runner=LocalRunner(prefix=prefix, heavy=True))
    assert Path('work/images').resolve() == (tmp_path / 'photos').resolve()
    log = next(Path('work/logs').glob('00-*.log')).read_text()
    assert f'{tmp_path.resolve()}/work/logs/.00-started' in log


def test_dense_fails_loudly_when_colmap_reads_no_photos(tmp_path):
    """An extractor that reads nothing (here a fake that writes no database) stops the run with the missing photos named."""
    doc = read_session(FIXTURE / 'session.json')
    with pytest.raises(DenseError, match='COLMAP read 0 of the 6 photos'):
        reconstruct(doc, FIXTURE / 'images', tmp_path / 'work', Options(), runner=LocalRunner(prefix=_fake_prefix(tmp_path), heavy=False))


def test_cli_without_engines_exits_2_and_writes_nothing(tmp_path):
    env = {**os.environ, 'CFCAL_ENGINES_PREFIX': str(tmp_path / 'no-engines'), 'AO_HEAVY_ACTIVE': '1'}
    run = subprocess.run([sys.executable, '-m', 'cfcal', 'dense', str(FIXTURE / 'session.json'), '--images', str(FIXTURE / 'images'),
                          '-o', str(tmp_path / 'work')], capture_output=True, text=True, cwd=ROOT, env=env)
    assert run.returncode == 2 and 'not installed' in run.stderr
    assert not (tmp_path / 'work' / 'session.json').exists()


@pytest.mark.parametrize('refine', [False, True])
def test_refine_mesh_is_opt_in(tmp_path, refine):
    """#209: RefineMesh biased the phone-resolution rehearsal's size by 0.7–1.4 mm, so the mesh is ReconstructMesh's unless
    --refine asks for the refinement."""
    from cfcal.commands.dense import configure
    from cfcal.dense import Options, densify_and_mesh
    import argparse
    parser = argparse.ArgumentParser()
    configure(parser)
    flags = parser.parse_args(['s.json', '--images', 'p', '-o', 'out', *(['--refine'] if refine else [])])
    assert flags.refine is refine and Options().refine is False

    class Recorder:
        IMAGES, threads = 'images', 2

        def __init__(self):
            self.programs = []

        def run(self, program, args, workdir, label=None):
            self.programs.append(program)

    (tmp_path / 'mvs').mkdir()
    (tmp_path / 'mvs' / 'mesh.ply').write_text('ply')
    (tmp_path / 'mvs' / 'refined.ply').write_text('ply')
    runner = Recorder()
    mesh = densify_and_mesh(runner, tmp_path, Options(refine=refine))
    assert ('RefineMesh' in runner.programs) is refine
    assert mesh.name == ('refined.ply' if refine else 'mesh.ply')
