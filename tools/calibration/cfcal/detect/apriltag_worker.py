"""The pupil-apriltags worker: one process that runs AprilTag 3 and nothing else (tools/calibration/README.md, "cfcal detect").

`cfcal detect` starts it with `python -I apriltag_worker.py '<params JSON>'` and talks to it over pipes:

- request: one JSON line `{"width": w, "height": h}` followed by exactly w·h bytes of 8-bit grey pixels, row by row;
- reply: one JSON line `{"detections": [{"id", "hamming", "margin", "corners", "center"}]}` with the library's raw output
  (its corner order and its pixel origin; the caller converts them), or `{"error": "..."}`.

A request line `{"quit": true}` (or the end of stdin) ends it. It never imports OpenCV or cfcal: it shares its process with
no other native library.

Two defects of pupil-apriltags 1.0.4.post11 are worked round here:

1. **Use-after-free on teardown.** `Detector.__del__` destroys the tag family first and the detector second, but
   `apriltag_detector_destroy` walks the detector's families (`apriltag_detector_clear_families` → `quick_decode_uninit`),
   reading and writing the freed family. That corrupts the heap: the crashes at exit #186 saw. With glibc's
   `MALLOC_PERTURB_` set it crashes every time. `close()` destroys them in the right order and disarms `__del__`.
2. **`decode_sharpening` is truncated to an int** (0.25 → 0, so no sharpening). It is written into the C struct directly.

The struct below extends the binding's `_ApriltagDetector` with AprilTag 3.1's `apriltag_quad_thresh_params`, which follow
`debug`; reading the defaults back (min_cluster_pixels 5, max_nmaxima 10, cos_critical_rad cos 10°, max_line_fit_mse 10,
min_white_black_diff 5) pins the layout (tests/test_detect.py).
"""
from __future__ import annotations

import ctypes
import json
import sys

import numpy as np
import pupil_apriltags
from pupil_apriltags import bindings


class QuadThreshParams(ctypes.Structure):
    _fields_ = [('min_cluster_pixels', ctypes.c_int), ('max_nmaxima', ctypes.c_int), ('critical_rad', ctypes.c_float),
                ('cos_critical_rad', ctypes.c_float), ('max_line_fit_mse', ctypes.c_float), ('min_white_black_diff', ctypes.c_int),
                ('deglitch', ctypes.c_int)]


class DetectorStruct(ctypes.Structure):
    _fields_ = list(bindings._ApriltagDetector._fields_) + [('qtp', QuadThreshParams)]


class SafeDetector:
    """pupil_apriltags.Detector with the sharpening applied and a teardown in the right order."""

    def __init__(self, params: dict):
        self.detector = pupil_apriltags.Detector(
            families='tag36h11', nthreads=int(params.get('nthreads', 1)), quad_decimate=float(params.get('quadDecimate', 1.0)),
            quad_sigma=float(params.get('quadSigma', 0.0)), refine_edges=int(params.get('refineEdges', 1)), debug=0)
        self.struct = ctypes.cast(self.detector.tag_detector_ptr, ctypes.POINTER(DetectorStruct)).contents
        self.struct.decode_sharpening = float(params.get('decodeSharpening', 0.25))

    def settings(self) -> dict:
        s = self.struct
        return {'nthreads': s.nthreads, 'quadDecimate': round(float(s.quad_decimate), 6), 'quadSigma': round(float(s.quad_sigma), 6),
                'refineEdges': int(s.refine_edges), 'decodeSharpening': float(s.decode_sharpening),
                'qtp': {name: round(float(getattr(s.qtp, name)), 6) for name, _ in QuadThreshParams._fields_}}

    def detect(self, image: np.ndarray) -> list[dict]:
        return [{'id': int(d.tag_id), 'hamming': int(d.hamming), 'margin': float(d.decision_margin),
                 'corners': d.corners.tolist(), 'center': d.center.tolist()} for d in self.detector.detect(image)]

    def close(self) -> None:
        d = self.detector
        if d.tag_detector_ptr is None:
            return
        d.libc.apriltag_detector_destroy.restype = None
        d.libc.apriltag_detector_destroy(d.tag_detector_ptr)  # first: it still reads the families
        d.libc.tag36h11_destroy.restype = None
        for family in d.tag_families.values():
            d.libc.tag36h11_destroy(family)
        d.tag_families = {}
        d.tag_detector_ptr = None  # disarms Detector.__del__


def _read_exact(stream, n: int) -> bytes:
    chunks, got = [], 0
    while got < n:
        chunk = stream.read(n - got)
        if not chunk:
            raise EOFError
        chunks.append(chunk)
        got += len(chunk)
    return b''.join(chunks)


def main(argv: list[str]) -> int:
    params = json.loads(argv[0]) if argv else {}
    detector = SafeDetector(params)
    stdin, stdout = sys.stdin.buffer, sys.stdout
    try:
        stdout.write(json.dumps({'ready': True, 'version': getattr(pupil_apriltags, '__version__', None), 'settings': detector.settings()}) + '\n')
        stdout.flush()
        while True:
            line = stdin.readline()
            if not line:
                break
            request = json.loads(line)
            if request.get('quit'):
                break
            width, height = int(request['width']), int(request['height'])
            try:
                pixels = _read_exact(stdin, width * height)
            except EOFError:
                break
            image = np.frombuffer(pixels, np.uint8).reshape(height, width)
            crash = params.get('testCrashOnPixel')  # tests only: die like a native crash on images whose first pixel is this
            if crash is not None and int(image[0, 0]) == int(crash):
                ctypes.string_at(0)
            try:
                reply = {'detections': detector.detect(np.ascontiguousarray(image))}
            except Exception as error:  # a Python-level failure; a native crash ends the process instead
                reply = {'error': f'{type(error).__name__}: {error}'}
            stdout.write(json.dumps(reply) + '\n')
            stdout.flush()
    finally:
        detector.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
