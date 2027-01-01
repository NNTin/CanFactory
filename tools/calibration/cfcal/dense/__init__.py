"""`cfcal dense`: the object's dense geometry in the marker world frame, in mm (README.md, "cfcal dense"; #190).

1. Sparse, COLMAP on the CPU: SIFT features with each session camera's intrinsics in COLMAP's convention (+0.5 px), held
   fixed; exhaustive or sequential matching.
2. Metric frame:
   - A (default, `sim3-camera-centres`): the COLMAP mapper (intrinsics held), then a Sim3 from COLMAP's camera centres to the
     camera centres of `cfcal solve`'s worldFromCamera (Umeyama inside RANSAC, cfcal.dense.sim3), applied with
     `colmap model_transformer` and checked by reading the model back. Cameras whose solve pose is weak (σ|t| above the
     alignment tolerance, cfcal.posesigma; #213) stay out of the fit, which is weighted by 1/σ²; they are named in the report;
   - B (`--fixed-poses`, `fixed-marker-triangulation`): the solve's poses and the session's intrinsics as a COLMAP model,
     completed by `colmap point_triangulator`. For scenes SfM cannot register (textureless objects).
3. The independent scale check: every marker's corners triangulated in that model (cfcal.dense.triangulate), for #192.
4. Dense and mesh, OpenMVS on the CPU: `colmap image_undistorter` → InterfaceCOLMAP → DensifyPointCloud → ReconstructMesh
   → RefineMesh (→ TextureMesh, off by default). The mesh is already in the world frame, in mm, and is written as STL.
"""
from __future__ import annotations

import hashlib
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from cfcal import __version__
from cfcal.camera import Camera
from cfcal.colmap import camera_to_colmap
from cfcal.dense.engines import LICENCES, EngineError, LocalRunner, Runner
from cfcal.dense.model import read_database, read_model, write_fixed_model
from cfcal.dense.sim3 import AlignmentError, Sim3, ransac_sim3
from cfcal.dense.triangulate import marker_check
from cfcal.posesigma import Screen, camera_sigmas, screen, spread_mm
from cfcal.transforms import Pose, _clean, matrix_to_quat
from cfcal.validation.tolerances import ALIGNMENT_SPREAD_PERCENT

MESH_FILE = 'mesh.stl'
SESSION_FILE = 'session.json'
#: The largest |coordinate| the schema allows (mm).
LENGTH_LIMIT_MM = 10_000
#: reconstruction.pipeline holds at most this many steps (the schema's bound).
PIPELINE_LIMIT = 32
#: Steps that only convert a model to text for cfcal to read; left out of the pipeline record when it would overflow.
BOOKKEEPING = ('colmap model_converter',)


class DenseError(ValueError):
    """The inputs cannot be reconstructed as asked (exit 2), or an engine failed."""


@dataclass
class Options:
    fixed_poses: bool = False
    component: int | None = None
    matcher: str = 'exhaustive'
    # Downscaling (README.md, "Downscaling"): COLMAP's longest side for features and for the undistorted images (0: full).
    max_image_size: int = 0
    dense_max_image_size: int = 0
    # OpenMVS: DensifyPointCloud --resolution-level (each level halves) and --max-resolution; RefineMesh's level.
    resolution_level: int = 1
    max_resolution: int = 2560
    # RefineMesh is opt-in (#209): on the phone-resolution rehearsal it moved the surface 0.7–1.4 mm outwards while the dense
    # points and ReconstructMesh's mesh were within 0.05 mm of the truth (README.md, "RefineMesh").
    refine: bool = False
    refine_resolution_level: int = 1
    texture: bool = False
    # The Sim3's inlier threshold (mm); default max(2 mm, 1 % of the cameras' RMS distance from their centroid).
    align_threshold_mm: float | None = None
    seed: int = 0


def _image_path(images_dir: Path, image: dict) -> Path:
    for candidate in (images_dir / image['file'], images_dir / Path(image['file']).name):
        if candidate.is_file():
            return candidate
    raise DenseError(f"Image {image['id']} ({image['file']}) is not in {images_dir}.")


def _component(doc: dict, wanted: int | None) -> tuple[int, dict]:
    solution = doc.get('solution')
    if not solution or not solution.get('cameraPoses'):
        raise DenseError('The session has no solution.cameraPoses: run cfcal solve first.')
    counts: dict[int, int] = {}
    for p in solution['cameraPoses']:
        counts[p['componentId']] = counts.get(p['componentId'], 0) + 1
    if wanted is None:
        wanted = max(sorted(counts), key=lambda c: counts[c])
    if wanted not in counts:
        raise DenseError(f'Component {wanted} has no camera poses (components with poses: {sorted(counts)}).')
    poses = {p['imageId']: Pose.from_json(p['worldFromCamera']) for p in solution['cameraPoses'] if p['componentId'] == wanted}
    return wanted, poses


def _prepare_workdir(workdir: Path, force: bool) -> None:
    if workdir.exists() and any(workdir.iterdir()):
        if not force:
            raise FileExistsError(f'{workdir} is not empty; pass --force to replace its contents.')
        for child in workdir.iterdir():
            if child.is_symlink() or child.is_file():
                child.unlink()
            else:
                shutil.rmtree(child)
    workdir.mkdir(parents=True, exist_ok=True)


def _threads(runner: Runner) -> str:
    return str(runner.threads)


def extract_and_match(runner: Runner, workdir: Path, images: list[dict], cameras: dict, options: Options) -> None:
    """One `feature_extractor` run per session camera (its intrinsics given and fixed as a prior), then the matcher."""
    (workdir / 'colmap').mkdir(exist_ok=True)
    by_camera: dict[str, list[str]] = {}
    for image in images:
        by_camera.setdefault(image['cameraId'], []).append(image['name'])
    for index, camera_id in enumerate(sorted(by_camera)):
        listing = workdir / 'colmap' / f'images-{index}.txt'
        listing.write_text('\n'.join(sorted(by_camera[camera_id])) + '\n', encoding='utf-8')
        model, _, _, params = camera_to_colmap(cameras[camera_id])
        args = ['feature_extractor', '--database_path', 'colmap/database.db', '--image_path', runner.IMAGES,
                '--image_list_path', str(listing.relative_to(workdir)), '--ImageReader.camera_model', model,
                '--ImageReader.camera_params', ','.join(repr(float(v)) for v in params), '--ImageReader.single_camera', '1',
                '--FeatureExtraction.use_gpu', '0', '--FeatureExtraction.num_threads', _threads(runner)]
        if options.max_image_size:
            args += ['--FeatureExtraction.max_image_size', str(options.max_image_size)]
        runner.run('colmap', args, workdir, label=f'colmap-feature_extractor-{index}')
    matcher = {'exhaustive': 'exhaustive_matcher', 'sequential': 'sequential_matcher'}[options.matcher]
    runner.run('colmap', [matcher, '--database_path', 'colmap/database.db', '--FeatureMatching.use_gpu', '0',
                          '--FeatureMatching.num_threads', _threads(runner)], workdir)


HOLD_INTRINSICS = ['--Mapper.ba_refine_focal_length', '0', '--Mapper.ba_refine_principal_point', '0',
                   '--Mapper.ba_refine_extra_params', '0']


def _to_text(runner: Runner, workdir: Path, source: str, target: str) -> Path:
    (workdir / target).mkdir(parents=True, exist_ok=True)
    runner.run('colmap', ['model_converter', '--input_path', source, '--output_path', target, '--output_type', 'TXT'], workdir)
    return workdir / target


def sparse_sfm(runner: Runner, workdir: Path, options: Options) -> tuple[str, dict]:
    """The COLMAP mapper; the model that registered the most images. Returns its path (relative) and a summary."""
    (workdir / 'colmap' / 'sparse').mkdir(parents=True, exist_ok=True)
    runner.run('colmap', ['mapper', '--database_path', 'colmap/database.db', '--image_path', runner.IMAGES, '--output_path',
                          'colmap/sparse', '--Mapper.num_threads', _threads(runner), '--Mapper.random_seed', str(options.seed),
                          *HOLD_INTRINSICS], workdir)
    models = sorted(p.name for p in (workdir / 'colmap' / 'sparse').iterdir() if p.is_dir())
    if not models:
        raise DenseError('COLMAP registered no images: the photos have too little texture or overlap. Try --fixed-poses.')
    sizes = {}
    for name in models:
        text = _to_text(runner, workdir, f'colmap/sparse/{name}', f'colmap/sparse-txt/{name}')
        sizes[name] = len(read_model(text).images)
    best = max(models, key=lambda n: (sizes[n], -int(n)))
    return f'colmap/sparse/{best}', {'models': len(models), 'modelImages': [sizes[n] for n in models], 'chosen': best}


def default_threshold(world_centres: np.ndarray) -> float:
    spread = float(np.sqrt(((world_centres - world_centres.mean(axis=0)) ** 2).sum(axis=1).mean()))
    return max(2.0, 0.01 * spread)


def pose_screen(doc: dict, component: int, poses: dict) -> Screen:
    """The solve's weak-pose cameras (#213), against the alignment tolerance `cfcal validate` judges: 0.5 % of the spread of the
    component's camera centres. The same screen leaves them out of the alignment RMS there."""
    tolerance = ALIGNMENT_SPREAD_PERCENT / 100 * spread_mm([p.t for p in poses.values()])
    return screen(camera_sigmas(doc, component), tolerance)


def fit_world_from_model(model_centres: dict, poses: dict, weak_screen: Screen | None, options: Options):
    """The Sim3 worldFromModel from the shared cameras' centres (image id → model centre; `poses`: image id → the solve's
    worldFromCamera): (fit, the image ids fitted in order, whether the weak ones had to be fitted too, the inlier threshold).

    The weak-pose cameras of `weak_screen` stay out unless fewer than 3 others remain; the refits weigh each camera by 1/σ²."""
    ids = sorted(model_centres)
    weak = set(weak_screen.weak) if weak_screen else set()
    fitted = [i for i in ids if i not in weak]
    weak_fallback = len(fitted) < 3
    if weak_fallback:
        fitted = ids
    src = np.array([model_centres[i] for i in fitted])
    dst = np.array([poses[i].t for i in fitted])
    weights = np.array([weak_screen.weight(i) for i in fitted]) if weak_screen else None
    threshold = options.align_threshold_mm or default_threshold(dst)
    try:
        fit = ransac_sim3(src, dst, threshold, seed=options.seed, weights=weights)
    except AlignmentError as error:
        raise DenseError(f'Alignment failed: {error}') from None
    return fit, fitted, weak_fallback, threshold


def align_option_a(runner: Runner, workdir: Path, model_path: str, poses: dict, names: dict, options: Options,
                   weak_screen: Screen | None = None) -> tuple[Sim3, dict]:
    """Fit worldFromModel on the shared images' camera centres, apply it with `colmap model_transformer`, check it.

    With `weak_screen`, its weak-pose cameras stay out of the fit (as long as 3 others remain) and the fit is weighted by 1/σ²
    of the solve's camera centres: a camera the solve barely placed must not pull the Sim3 (#213)."""
    model = read_model(workdir / model_path.replace('colmap/sparse/', 'colmap/sparse-txt/'))
    shared = [(image_id, name) for image_id, name in sorted(names.items()) if name in model.images and image_id in poses]
    if len(shared) < 3:
        raise DenseError(f'Only {len(shared)} images are both in the SfM model and the marker solution; the alignment needs 3. '
                         'Try --fixed-poses.')
    model_centres = {image_id: model.images[name].centre for image_id, name in shared}
    fit, fitted_ids, weak_fallback, threshold = fit_world_from_model(model_centres, poses, weak_screen, options)
    fitted = [(image_id, name) for image_id, name in shared if image_id in fitted_ids]
    (workdir / 'colmap' / 'world_from_model.txt').write_text(fit.sim3.colmap_line() + '\n', encoding='utf-8')
    (workdir / 'colmap' / 'aligned').mkdir(parents=True, exist_ok=True)
    runner.run('colmap', ['model_transformer', '--input_path', model_path, '--output_path', 'colmap/aligned', '--transform_path',
                          'colmap/world_from_model.txt'], workdir)
    aligned = read_model(_to_text(runner, workdir, 'colmap/aligned', 'colmap/aligned-txt'))
    all_src = np.array([model.images[name].centre for _, name in shared])
    expected = fit.sim3.apply(all_src)
    got = np.array([aligned.images[name].centre for _, name in shared])
    drift = float(np.abs(got - expected).max())
    if drift > 1e-3:
        raise DenseError(f'colmap model_transformer moved the cameras {drift:.3g} mm from the fitted Sim3: its transform format '
                         'differs from the one cfcal writes.')
    # Every shared camera's residual, the weak ones' included: they are reported, not hidden.
    all_residuals = np.linalg.norm(np.array([poses[image_id].t for image_id, _ in shared]) - expected, axis=1)
    residual = {image_id: _clean(float(r), 4) for (image_id, _), r in zip(shared, all_residuals)}
    report = {'method': 'sim3-camera-centres', 'estimator': 'umeyama-ransac' + ('-weighted' if weak_screen and weak_screen.screened else ''),
              'sharedImages': len(shared), 'fittedImages': len(fitted),
              'inliers': int(fit.inliers.sum()), 'outlierImages': [image_id for (image_id, _), ok in zip(fitted, fit.inliers) if not ok],
              'thresholdMm': _clean(threshold, 4), 'samples': fit.samples, 'scale': float(fit.sim3.scale),
              'rmsMm': _clean(fit.rms, 4), 'maxInlierMm': _clean(float(fit.residuals[fit.inliers].max()), 4),
              'residualsMm': residual}
    if weak_screen is not None:
        record = weak_screen.to_json()
        record['weakPoseImages'] = {i: {**v, 'residualMm': residual.get(i)} for i, v in record['weakPoseImages'].items()
                                    if i in residual}
        record['weights'] = '1/σ|t|²' if weak_screen.screened else 'equal'
        if weak_fallback and weak_screen.weak:
            record['note'] = ('Fewer than 3 shared cameras have a well-determined pose, so the weak ones were fitted too '
                              '(weighted by 1/σ²).')
        report['poseSigma'] = record
    return fit.sim3, report


def fixed_poses_option_b(runner: Runner, workdir: Path, poses: dict, names: dict, cameras: dict, camera_of: dict,
                         options: Options) -> dict:
    """The solve's poses and the session's intrinsics as a COLMAP model; `point_triangulator` adds the points, poses held.

    `camera_of`: image file name → session camera id."""
    database = read_database(workdir / 'colmap' / 'database.db')
    by_name = {name: image_id for image_id, name in names.items()}
    known = {name: poses[by_name[name]] for name in database.images if name in by_name and by_name[name] in poses}
    if len(known) < 2:
        raise DenseError('Fewer than 2 images have a pose in the solution: nothing to triangulate.')
    # Each database camera is one session camera (one feature_extractor run per camera).
    db_cameras = {}
    for name, (_, camera_id) in database.images.items():
        session_camera = cameras[camera_of[name]]
        if db_cameras.setdefault(camera_id, session_camera) != session_camera:
            raise DenseError(f'Database camera {camera_id} holds images of two session cameras.')
    write_fixed_model(workdir / 'colmap' / 'fixed', database, db_cameras, known)
    (workdir / 'colmap' / 'aligned').mkdir(parents=True, exist_ok=True)
    runner.run('colmap', ['point_triangulator', '--database_path', 'colmap/database.db', '--image_path', runner.IMAGES,
                          '--input_path', 'colmap/fixed', '--output_path', 'colmap/aligned', '--refine_intrinsics', '0',
                          '--Mapper.num_threads', _threads(runner), '--Mapper.random_seed', str(options.seed), *HOLD_INTRINSICS],
               workdir)
    aligned = read_model(_to_text(runner, workdir, 'colmap/aligned', 'colmap/aligned-txt'))
    drift = max(float(np.linalg.norm(aligned.images[name].centre - pose.t)) for name, pose in known.items() if name in aligned.images)
    if drift > 1e-3:
        raise DenseError(f'point_triangulator moved a camera {drift:.3g} mm: the poses were not held.')
    return {'method': 'fixed-marker-triangulation', 'images': len(known), 'poseDriftMm': _clean(drift, 6)}


def densify_and_mesh(runner: Runner, workdir: Path, options: Options) -> Path:
    """Undistort (COLMAP), then OpenMVS: InterfaceCOLMAP → DensifyPointCloud → ReconstructMesh (→ RefineMesh with --refine)
    (→ TextureMesh)."""
    args = ['image_undistorter', '--image_path', runner.IMAGES, '--input_path', 'colmap/aligned', '--output_path', 'dense',
            '--output_type', 'COLMAP', '--num_threads', _threads(runner)]
    if options.dense_max_image_size:
        args += ['--max_image_size', str(options.dense_max_image_size)]
    runner.run('colmap', args, workdir)
    (workdir / 'mvs').mkdir(exist_ok=True)
    threads = ['--max-threads', _threads(runner)]
    runner.run('InterfaceCOLMAP', ['-i', 'dense', '-o', 'mvs/scene.mvs', *threads], workdir)
    # --tower-mode 0: OpenMVS would otherwise add synthetic points on a cylinder at the ROI's centre (a z-up assumption).
    runner.run('DensifyPointCloud', ['-i', 'mvs/scene.mvs', '-o', 'mvs/dense.mvs', '--resolution-level', str(options.resolution_level),
                                     '--max-resolution', str(options.max_resolution), '--tower-mode', '0', *threads], workdir)
    runner.run('ReconstructMesh', ['-i', 'mvs/dense.mvs', '-o', 'mvs/mesh.mvs', *threads], workdir)
    mesh = workdir / 'mvs' / 'mesh.ply'
    if options.refine:
        runner.run('RefineMesh', ['-i', 'mvs/dense.mvs', '-m', 'mvs/mesh.ply', '-o', 'mvs/refined.mvs', '--resolution-level',
                                  str(options.refine_resolution_level), *threads], workdir)
        mesh = workdir / 'mvs' / 'refined.ply'
    if options.texture:
        runner.run('TextureMesh', ['-i', 'mvs/dense.mvs', '-m', str(mesh.relative_to(workdir)), '-o', 'mvs/textured.mvs',
                                   '--export-type', 'obj', *threads], workdir)
    if not mesh.is_file():
        raise DenseError(f'OpenMVS wrote no mesh ({mesh.relative_to(workdir)}); see logs/.')
    return mesh


def pipeline_record(steps: list) -> tuple[list[dict], dict | None]:
    """`reconstruction.pipeline` within the schema's PIPELINE_LIMIT, never cut silently. When the steps overflow it (many
    cameras, many SfM models), the bookkeeping conversions go first; if that is not enough, the dense and mesh steps (from
    the undistorter on) and the first steps are kept and one marker entry says how many were left out. The full list is
    then returned too, for extensions["cfcal.dense"].pipeline."""
    entries = [step.pipeline_entry() for step in steps]
    if len(entries) <= PIPELINE_LIMIT:
        return entries, None
    kept = [e for e in entries if e['tool'] not in BOOKKEEPING]
    room = PIPELINE_LIMIT - 1  # one entry is the marker
    at = len(kept)  # where the marker goes: between the kept first steps and the dense tail
    if len(kept) > room:
        tail_from = next((i for i, e in enumerate(kept) if e['tool'] == 'colmap image_undistorter'), len(kept))
        tail = kept[tail_from:][-room:]
        at = room - len(tail)
        kept = kept[:at] + tail
    omitted = len(entries) - len(kept)
    marker = {'tool': 'cfcal dense (pipeline truncated)', 'version': __version__,
              'args': [f'{omitted} of {len(entries)} steps omitted to fit the schema’s {PIPELINE_LIMIT}',
                       'the full list is extensions["cfcal.dense"].pipeline']}
    return kept[:at] + [marker] + kept[at:], {'steps': len(entries), 'omitted': omitted, 'entries': entries}


def write_stl(ply: Path, target: Path) -> tuple[dict, int]:
    import trimesh
    mesh = trimesh.load(ply, force='mesh', process=False)
    vertices = np.asarray(mesh.vertices, dtype=float)
    if len(mesh.faces) == 0:
        raise DenseError('The reconstructed mesh has no triangles.')
    if not np.all(np.isfinite(vertices)) or np.abs(vertices).max() > LENGTH_LIMIT_MM:
        raise DenseError('The mesh has vertices outside ±10 m: the alignment or the reconstruction went wrong.')
    data = trimesh.exchange.stl.export_stl(mesh)
    target.write_bytes(data)
    stored = vertices.astype(np.float32)
    return {'file': target.name, 'sha256': hashlib.sha256(data).hexdigest(), 'frame': 'world', 'units': 'mm',
            'triangles': int(len(mesh.faces)),
            'bboxMm': {'min': [_clean(float(v), 4) for v in stored.min(axis=0)], 'max': [_clean(float(v), 4) for v in stored.max(axis=0)]}}, len(vertices)


def reconstruct(doc: dict, images_dir: Path, workdir: Path, options: Options, runner: Runner | None = None,
                force: bool = False) -> dict:
    """Run the pipeline and fill `doc` (in place): `reconstruction`, `extensions["cfcal.dense"]`, image paths relative to the
    work directory. Returns a summary. Writes nothing to the session file itself (the command does)."""
    runner = runner or LocalRunner()
    # Resolved before the work directory is cleared: a rerun on dense's own output passes `work/images`, the link to the
    # photos, which `--force` removes; the real directory is what the new link must point at.
    images_dir = Path(images_dir).resolve()
    # Every path derived from the work directory is absolute: the engines run with it as their cwd, so a relative path
    # such as the ao-heavy start marker would otherwise be resolved against itself.
    workdir = Path(workdir).resolve()
    if not images_dir.is_dir():
        raise FileNotFoundError(f'{images_dir} is not a directory.')
    if images_dir.is_relative_to(Path(workdir).resolve()):
        raise DenseError(f'The photos ({images_dir}) are inside the work directory {workdir}, which dense clears; '
                         'keep them elsewhere.')
    component, poses = _component(doc, options.component)
    cameras = {c['id']: Camera.from_json(c) for c in doc.get('cameras', [])}
    selected, names = [], {}
    for image in doc.get('images', []):
        if image['id'] not in poses or image.get('used', True) is False:
            continue
        path = _image_path(images_dir, image)
        if path.parent.resolve() != images_dir.resolve():
            raise DenseError(f"Image {image['id']}: {image['file']} is in a subdirectory; put the photos in one directory.")
        if image['cameraId'] not in cameras:
            raise DenseError(f"Image {image['id']} uses camera {image['cameraId']}, which the session does not have.")
        selected.append({'id': image['id'], 'name': path.name, 'cameraId': image['cameraId']})
        names[image['id']] = path.name
    if len(selected) < 2:
        raise DenseError(f'Component {component} has {len(selected)} posed image(s) in {images_dir}; dense needs at least 2.')
    if len(set(names.values())) != len(names):
        raise DenseError('Two images have the same file name.')

    _prepare_workdir(workdir, force)
    runner.prepare(workdir, images_dir)
    started = time.monotonic()
    extract_and_match(runner, workdir, selected, cameras, options)
    database = workdir / 'colmap' / 'database.db'
    extracted = set(read_database(database).images) if database.is_file() else set()
    missing = sorted({i['name'] for i in selected} - extracted)
    if missing:
        raise DenseError(f'COLMAP read {len(extracted)} of the {len(selected)} photos from {images_dir}; missing: '
                         f'{", ".join(missing[:5])}{" …" if len(missing) > 5 else ""} (see logs/).')
    sparse_info: dict = {}
    if options.fixed_poses:
        alignment_report = fixed_poses_option_b(runner, workdir, poses, names, cameras,
                                                {i['name']: i['cameraId'] for i in selected}, options)
        sim3 = Sim3(1.0, np.eye(3), np.zeros(3))
        # The model is the world: its text copy is what `cfcal validate --model` maps through the identity worldFromModel.
        validate_model = 'colmap/aligned-txt'
    else:
        model_path, sparse_info = sparse_sfm(runner, workdir, options)
        sim3, alignment_report = align_option_a(runner, workdir, model_path, poses, names, options,
                                                 pose_screen(doc, component, poses))
        # `cfcal validate --model` takes the model before the Sim3 and applies worldFromModel itself (#192).
        validate_model = model_path.replace('colmap/sparse/', 'colmap/sparse-txt/')
    aligned = read_model(workdir / 'colmap' / 'aligned-txt')
    registered = {image_id for image_id, name in names.items() if name in aligned.images}
    sparse_info.update({'registeredImages': len(registered), 'images': len(selected), 'points': aligned.points,
                        'meanReprojectionErrorPx': _clean(aligned.mean_error_px, 4),
                        'unregistered': sorted(set(names) - registered)})

    image_poses = {image_id: aligned.images[name].world_from_camera for image_id, name in names.items() if name in aligned.images}
    image_cameras = {image_id: aligned.camera(aligned.images[name].camera_id) for image_id, name in names.items() if name in aligned.images}
    check = marker_check(doc, image_poses, image_cameras)

    mesh_ply = densify_and_mesh(runner, workdir, options)
    mesh, vertices = write_stl(mesh_ply, workdir / MESH_FILE)
    seconds = round(time.monotonic() - started, 3)

    if options.fixed_poses:
        # B: the model is the world; its own check is the triangulated corners against the solution's.
        rms_mm = check.get('solutionRmsMm', 0.0)
        count = check.get('solutionCorners', 0)
    else:
        rms_mm = alignment_report['rmsMm']
        count = alignment_report['inliers']
    # B records the identity: its model was built in the world frame, so #192 measures it like A's.
    q = matrix_to_quat(sim3.R)
    alignment = {'method': alignment_report['method'], 'rmsMm': _clean(max(0.0, rms_mm), 4), 'count': int(count),
                 'worldFromModel': {'q': [_clean(float(v), 12) for v in q / np.linalg.norm(q)],
                                    'tMm': [_clean(float(v), 6) for v in sim3.t], 'scale': float(sim3.scale)}}

    pipeline, full_pipeline = pipeline_record(runner.steps)
    doc['reconstruction'] = {
        'componentId': component,
        'pipeline': pipeline,
        'alignment': alignment,
        'mesh': mesh,
    }
    # The session now lives in the work directory: point every image found in the photo directory at work/images/.
    for image in doc.get('images', []):
        try:
            image['file'] = f"images/{_image_path(images_dir, image).name}"
        except DenseError:
            pass
    engines = {package: runner.engine(package).to_json() for package in sorted(LICENCES)}
    doc.setdefault('extensions', {})['cfcal.dense'] = {
        'mode': 'fixed-poses' if options.fixed_poses else 'sfm-sim3',
        'settings': asdict(options),
        'runner': runner.describe(),
        'engines': engines,
        'alignment': alignment_report,
        'sparse': sparse_info,
        'markerCheck': check,
        'validateModel': validate_model,
        'mesh': {'source': str(mesh_ply.relative_to(workdir)), 'vertices': int(vertices), 'triangles': mesh['triangles']},
        'runtime': {'totalSeconds': seconds, 'queueSeconds': round(sum(s.queue_seconds for s in runner.steps), 3),
                    'steps': [{'tool': s.tool, 'seconds': s.seconds, 'queueSeconds': s.queue_seconds, 'log': s.log}
                              for s in runner.steps]},
        **({'pipeline': full_pipeline} if full_pipeline else {}),
        'note': 'Images were registered by file name. Validation (#192) judges these numbers; cfcal dense only reports them.',
    }
    return {'component': component, 'mode': doc['extensions']['cfcal.dense']['mode'], 'registered': len(registered),
            'images': len(selected), 'alignment': alignment_report, 'check': check, 'mesh': mesh, 'seconds': seconds,
            'points': aligned.points}


__all__ = ['DenseError', 'EngineError', 'Options', 'reconstruct', 'MESH_FILE', 'SESSION_FILE']
