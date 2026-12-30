"""AprilTag 3 (pupil-apriltags) as cfcal detect's primary detector, isolated in a worker process (apriltag_worker.py).

The worker is the only process that loads pupil-apriltags. If it dies (a native crash) or hangs, the client reports that
image as failed, starts a fresh worker and goes on with the next image; it never takes cfcal down with it.

The library's output is converted to the session's conventions here, and only here:

- **Corner order.** pupil-apriltags returns `[c1, c0, c3, c2]` of the canonical c0..c3 (docs/calibration.md, "Canonical
  corner order"), at every in-plane rotation: `canonical[k] = raw[PUPIL_TO_CANONICAL[k]]`.
- **Pixel origin.** AprilTag's C library puts the origin at the top-left pixel's outer corner (pixel (x, y) covers
  [x, x+1] × [y, y+1]); the session's origin is that pixel's centre. So `canonical = raw − 0.5 px`. Measured on the #186
  fixtures: the mean raw − truth offset is (+0.501, +0.501) px over 296 corners, and with the shift the median corner error
  is 0.08 px. tests/test_detect.py pins both.
"""
from __future__ import annotations

import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

import cfcal

PUPIL_TO_CANONICAL = (1, 0, 3, 2)
PIXEL_OFFSET_PX = -0.5
WORKER = Path(__file__).with_name('apriltag_worker.py')
#: How long a starting worker may take to import its libraries and say it is ready, whatever the per-image timeout.
STARTUP_TIMEOUT_S = 60.0


def to_canonical(raw_corners) -> np.ndarray:
    """pupil-apriltags' corners → c0..c3 in the session's pixel frame."""
    return np.asarray(raw_corners, dtype=float)[list(PUPIL_TO_CANONICAL)] + PIXEL_OFFSET_PX


class DetectorFailed(RuntimeError):
    """The worker crashed, hung or reported an error on one image."""


class AprilTagWorker:
    """A pupil-apriltags worker process. Use as a context manager; `detect(gray)` returns the raw detections."""

    def __init__(self, params: dict | None = None, timeout_s: float = 300.0):
        self.params = {'nthreads': cfcal.THREADS, 'quadDecimate': 1.0, 'quadSigma': 0.0, 'refineEdges': 1, 'decodeSharpening': 0.25,
                       **(params or {})}
        self.timeout_s = timeout_s
        self.process: subprocess.Popen | None = None
        self.info: dict = {}
        self.restarts = 0
        self._timed_out = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()

    def start(self) -> None:
        env = dict(os.environ)
        for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
            env[name] = str(cfcal.THREADS)
        self.process = subprocess.Popen([sys.executable, '-I', str(WORKER), json.dumps(self.params)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        line = self._readline(max(self.timeout_s, STARTUP_TIMEOUT_S))  # imports, not an image: not the per-image timeout
        if line is None:
            self._timed_out = False
            raise DetectorFailed(f'The AprilTag worker did not start: {self._stderr()}')
        self.info = json.loads(line)

    def detect(self, gray: np.ndarray) -> list[dict]:
        """Raw detections for one 8-bit grey image. Raises DetectorFailed (and restarts the worker) if the worker fails."""
        if self.process is None or self.process.poll() is not None:
            self._restart()
        image = np.ascontiguousarray(gray, dtype=np.uint8)
        height, width = image.shape
        try:
            self.process.stdin.write(json.dumps({'width': width, 'height': height}).encode() + b'\n')
            self.process.stdin.write(image.tobytes())
            self.process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass  # the read below reports it
        line = self._readline()
        if line is None:
            reason = self._failure()
            self._restart()
            raise DetectorFailed(reason)
        reply = json.loads(line)
        if 'error' in reply:
            raise DetectorFailed(reply['error'])
        return reply['detections']

    def close(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        try:
            if process.poll() is None:
                process.stdin.write(b'{"quit": true}\n')
                process.stdin.flush()
                process.stdin.close()
                process.wait(timeout=30)
        except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()
        for stream in (process.stdout, process.stderr):
            stream.close()

    # --- internals ---

    def _readline(self, timeout_s: float | None = None) -> str | None:
        """One reply line, or None if the worker died or did not answer within the timeout."""
        process = self.process
        deadline = time.monotonic() + (self.timeout_s if timeout_s is None else timeout_s)
        buffer = b''
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    process.kill()
                    process.wait()
                    self._timed_out = True
                    return None
                if not selector.select(timeout=min(left, 1.0)):
                    if process.poll() is not None:
                        return None
                    continue
                chunk = os.read(process.stdout.fileno(), 1 << 16)
                if not chunk:
                    process.wait()
                    return None
                buffer += chunk
                if b'\n' in buffer:
                    line, rest = buffer.split(b'\n', 1)
                    if rest:  # one request, one reply: nothing may follow
                        raise DetectorFailed('The AprilTag worker sent more than one reply.')
                    return line.decode()

    def _failure(self) -> str:
        process = self.process
        if getattr(self, '_timed_out', False):
            self._timed_out = False
            return f'the AprilTag worker did not answer within {self.timeout_s:g} s and was stopped'
        code = process.wait()
        signal = f' (signal {-code})' if code < 0 else ''
        return f'the AprilTag worker exited with code {code}{signal}: {self._stderr() or "no message"}'

    def _stderr(self) -> str:
        try:
            return self.process.stderr.read().decode(errors='replace').strip()[-500:]
        except (OSError, ValueError):
            return ''

    def _restart(self) -> None:
        old, self.process = self.process, None
        if old is not None:
            if old.poll() is None:
                old.kill()
            old.wait()
            for stream in (old.stdin, old.stdout, old.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
        self.restarts += 1
        self._timed_out = False  # the new worker has not timed out; a later crash must not be reported as a hang
        self.start()
