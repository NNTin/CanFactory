"""How `cfcal dense` runs COLMAP and OpenMVS: external programs, never imported, vendored or redistributed (#181, Q5).

Two runners, one interface:

- `LocalRunner` (the default): pinned CPU builds from conda-forge in a user-level prefix outside the repository, installed
  with micromamba (README.md, "Engines"). The exact package version, build string and package SHA-256 are read from the
  prefix's `conda-meta` records and written to `reconstruction.pipeline`.
- `DockerRunner`: pinned container images, referenced by digest (`repo@sha256:…`; tags are refused). A documented
  alternative for machines with a container runtime; the NUC has none.

Both keep every engine within the thread budget (`cfcal.THREADS`, at most two): COLMAP's `--*.num_threads`, OpenMVS's
`--max-threads` and `OMP_NUM_THREADS` are set by the steps and the runner. On the NUC the local runner also enters the shared
heavy-job queue through `ao-heavy` when it is on PATH and the process is not already inside it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from cfcal import THREADS

#: The user-level prefix the engines are installed in (README.md, "Engines"); CFCAL_ENGINES_PREFIX overrides it.
DEFAULT_PREFIX = Path.home() / '.local' / 'opt' / 'calibration-engines' / 'env'

#: Which package provides each program.
OPENMVS_TOOLS = ('InterfaceCOLMAP', 'DensifyPointCloud', 'ReconstructMesh', 'RefineMesh', 'TextureMesh')
PACKAGE_OF = {'colmap': 'colmap', **{tool: 'openmvs' for tool in OPENMVS_TOOLS}}

#: The licences, for the record (#181, Q5): both run as external programs, and neither is redistributed.
LICENCES = {'colmap': 'BSD-3-Clause', 'openmvs': 'AGPL-3.0-only'}

DIGEST = re.compile(r'^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$')


class EngineError(RuntimeError):
    """An engine is missing, unpinned, or failed."""


@dataclass(frozen=True)
class Engine:
    """One engine package as installed: what `reconstruction.pipeline[].version` records."""
    package: str
    version: str
    build: str = ''
    channel: str = ''
    sha256: str = ''
    image: str = ''

    def label(self) -> str:
        """The pipeline's `version` (≤ 128 characters): version, channel, build string and the package's SHA-256."""
        if self.image:
            return self.image.split('@', 1)[1]
        parts = [self.version, self.channel, self.build]
        if self.sha256:
            parts.append(f'sha256:{self.sha256}')
        return ' '.join(p for p in parts if p)[:128]

    def to_json(self) -> dict:
        out = {'package': self.package, 'version': self.version, 'licence': LICENCES.get(self.package, 'unknown')}
        for key in ('build', 'channel', 'sha256', 'image'):
            if getattr(self, key):
                out[key] = getattr(self, key)
        return out


@dataclass
class Step:
    """One engine run, as recorded."""
    tool: str
    args: list[str]
    engine: Engine
    seconds: float
    log: str
    queue_seconds: float = 0.0

    def pipeline_entry(self) -> dict:
        return {'tool': self.tool[:128], 'version': self.engine.label(), 'args': [a[:256] for a in self.args][:64]}


@dataclass
class Runner:
    """Runs one engine program in the work directory. Paths in `args` are relative to it, or `IMAGES` for the photos."""
    threads: int = THREADS
    #: Seconds one engine step may run, counted from when it starts: time waiting for the ao-heavy slot is not counted.
    timeout: float | None = None
    steps: list[Step] = field(default_factory=list)

    #: How the steps name the input photos; each runner maps it.
    IMAGES = 'images'
    kind = 'abstract'

    def engine(self, package: str) -> Engine:
        raise NotImplementedError

    def command(self, program: str, args: list[str], workdir: Path, started: Path | None = None) -> list[str]:
        """The command line. A runner that queues the step (ao-heavy) makes it create `started` when the queue lets it run."""
        raise NotImplementedError

    def queues(self) -> bool:
        return False

    def prepare(self, workdir: Path, images: Path) -> None:
        """Make the photos reachable from the work directory as `images/` (the session's image files point there)."""
        link = workdir / 'images'
        if link.is_symlink() or link.exists():
            if link.resolve() != images.resolve():
                raise EngineError(f'{link} exists and is not the image directory {images}.')
            return
        link.symlink_to(images.resolve(), target_is_directory=True)

    def environment(self) -> dict:
        env = dict(os.environ)
        for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
            env[name] = str(self.threads)
        # COLMAP links Qt; it must never look for a display.
        env['QT_QPA_PLATFORM'] = 'offscreen'
        return env

    def run(self, program: str, args: list[str], workdir: Path, label: str | None = None) -> Step:
        """Run it, log to `logs/NN-<label>.log`, raise EngineError (with the log's tail) if it fails."""
        package = PACKAGE_OF.get(program)
        if package is None:
            raise EngineError(f'{program} is not a COLMAP or OpenMVS program.')
        engine = self.engine(package)
        logs = workdir / 'logs'
        logs.mkdir(exist_ok=True)
        name = label or (program if program != 'colmap' else f'colmap-{args[0]}')
        log = logs / f'{len(self.steps):02d}-{name}.log'
        started = logs / f'.{len(self.steps):02d}-started'
        started.unlink(missing_ok=True)
        queued = self.queues()
        command = self.command(program, args, workdir, started if queued else None)
        submitted, submitted_wall = time.monotonic(), time.time()
        began = None if queued else submitted
        with open(log, 'w', encoding='utf-8') as out:
            out.write('$ ' + ' '.join(command) + '\n')
            out.flush()
            try:
                process = subprocess.Popen(command, cwd=workdir, stdout=out, stderr=subprocess.STDOUT, env=self.environment())
            except FileNotFoundError as error:
                raise EngineError(f'{name}: {error}') from None
            while True:
                try:
                    returncode = process.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if began is None and started.exists():
                    began = time.monotonic()
                if self.timeout is not None and began is not None and time.monotonic() - began > self.timeout:
                    process.kill()
                    process.wait()
                    raise EngineError(f'{name} ran over {self.timeout} s (not counting the wait for the heavy-job slot); '
                                      f'see {log}.')
        finished = time.monotonic()
        if began is None:  # it finished within one poll of starting: the marker's own time says when
            began = submitted + max(0.0, started.stat().st_mtime - submitted_wall) if started.exists() else submitted
        started.unlink(missing_ok=True)
        seconds, done_returncode = finished - began, returncode
        tool = f'colmap {args[0]}' if program == 'colmap' else program
        step = Step(tool, args[1:] if program == 'colmap' else list(args), engine, round(seconds, 3), str(log.relative_to(workdir)),
                    round(began - submitted, 3))
        self.steps.append(step)
        if done_returncode != 0:
            tail = log.read_text(encoding='utf-8', errors='replace').splitlines()[-15:]
            raise EngineError(f'{tool} failed (exit {done_returncode}); see {log}:\n' + '\n'.join(tail))
        return step

    def describe(self) -> dict:
        return {'kind': self.kind, 'threads': self.threads}


@dataclass
class LocalRunner(Runner):
    """The engines from a conda prefix (default `~/.local/opt/calibration-engines/env`)."""
    prefix: Path = field(default_factory=lambda: Path(os.environ.get('CFCAL_ENGINES_PREFIX', DEFAULT_PREFIX)))
    heavy: bool | None = None
    kind = 'local'

    def __post_init__(self):
        self.prefix = Path(self.prefix).expanduser()
        self._engines: dict[str, Engine] = {}

    def engine(self, package: str) -> Engine:
        if package not in self._engines:
            self._engines[package] = conda_engine(self.prefix, package)
        return self._engines[package]

    def binary(self, program: str) -> Path:
        path = self.prefix / 'bin' / program
        if not path.is_file():
            raise EngineError(f'{program} is not installed in {self.prefix} (README.md, "Engines").')
        return path

    def use_heavy(self) -> bool:
        if self.heavy is not None:
            return self.heavy
        return os.environ.get('AO_HEAVY_ACTIVE') != '1' and shutil.which('ao-heavy') is not None

    def queues(self) -> bool:
        return self.use_heavy()

    def command(self, program: str, args: list[str], workdir: Path, started: Path | None = None) -> list[str]:
        command = [str(self.binary(program)), *args]
        if not self.use_heavy():
            return command
        if started is None:
            return ['ao-heavy', *command]
        # ao-heavy waits for the slot, then execs this shell, which marks the start and execs the engine (same process).
        # Absolute: the command runs with the work directory as its cwd.
        return ['ao-heavy', 'sh', '-c', ': > "$0"; exec "$@"', str(started.resolve()), *command]

    def describe(self) -> dict:
        return {**super().describe(), 'prefix': str(self.prefix), 'heavyQueue': self.use_heavy()}


def conda_engine(prefix: Path, package: str) -> Engine:
    """The installed package's record from `<prefix>/conda-meta/<name>-<version>-<build>.json`."""
    records = sorted((prefix / 'conda-meta').glob(f'{package}-*.json'))
    for record in records:
        meta = json.loads(record.read_text(encoding='utf-8'))
        if meta.get('name') == package:
            channel = str(meta.get('channel', '')).rstrip('/').rsplit('/', 1)[-1]
            subdir = meta.get('subdir', '')
            return Engine(package, str(meta['version']), str(meta.get('build', '')),
                          f'{channel}/{subdir}' if channel and subdir else channel, str(meta.get('sha256', '')))
    raise EngineError(f'{package} is not installed in {prefix} (no conda-meta record; README.md, "Engines").')


@dataclass
class DockerRunner(Runner):
    """Pinned container images, by digest. Each run is `docker run --rm` with the work directory at /work, the photos read-only
    at /images, the caller's uid, `--cpus` = the thread budget, and `--label ao.session=…` under Orchestrator."""
    images: dict = field(default_factory=dict)
    docker: str = 'docker'
    kind = 'docker'
    IMAGES = '/images'

    def __post_init__(self):
        self._photos: Path | None = None
        for package in ('colmap', 'openmvs'):
            image = self.images.get(package)
            if image is None:
                raise EngineError(f'--{package}-image is required with --runner docker.')
            if not DIGEST.match(image):
                raise EngineError(f'{package} image {image!r} is not pinned by digest (repo@sha256:<64 hex>); tags can move.')

    def engine(self, package: str) -> Engine:
        image = self.images[package]
        return Engine(package, image.split('@', 1)[0], image=image)

    def prepare(self, workdir: Path, images: Path) -> None:
        super().prepare(workdir, images)
        self._photos = images.resolve()

    def command(self, program: str, args: list[str], workdir: Path, started: Path | None = None) -> list[str]:
        if self._photos is None:
            raise EngineError('DockerRunner.prepare was not called.')
        command = [self.docker, 'run', '--rm', '--cpus', str(self.threads), '--user', f'{os.getuid()}:{os.getgid()}',
                   '-e', f'OMP_NUM_THREADS={self.threads}', '-e', 'QT_QPA_PLATFORM=offscreen',
                   '-v', f'{workdir.resolve()}:/work', '-v', f'{self._photos}:/images:ro', '-w', '/work']
        session = os.environ.get('AO_SESSION_ID')
        if session:
            command += ['--label', f'ao.session={session}']
        return [*command, self.images[PACKAGE_OF[program]], program, *args]

    def describe(self) -> dict:
        return {**super().describe(), 'images': dict(self.images)}
