"""Run pupil-apriltags on PNG files and print the detections as JSON: {file: [{id, hamming, corners}]}, raw (the library's
corner order and pixel origin).

The tests run it in its own process, with the detect tool's SafeDetector (cfcal/detect/apriltag_worker.py): pupil-apriltags
1.0.4.post11's own teardown is a use-after-free that corrupts the heap (tools/calibration/README.md, "cfcal detect").
"""
import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cfcal' / 'detect'))
from apriltag_worker import SafeDetector  # noqa: E402


def main(files: list[str]) -> None:
    detector = SafeDetector({'nthreads': 1, 'quadDecimate': 2.0, 'decodeSharpening': 0.0})  # pupil-apriltags' effective defaults
    out = {}
    try:
        for file in files:
            image = cv2.imread(file, cv2.IMREAD_GRAYSCALE)
            out[file] = [{'id': d['id'], 'hamming': d['hamming'], 'corners': d['corners']} for d in detector.detect(image)]
    finally:
        detector.close()
    print(json.dumps(out))


if __name__ == '__main__':
    main(sys.argv[1:])
