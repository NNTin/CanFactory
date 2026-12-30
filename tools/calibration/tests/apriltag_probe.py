"""Run pupil-apriltags on PNG files and print the detections as JSON: {file: [{id, hamming, corners}]}.

The tests run it in its own process. In one process with OpenCV's ArUco detector and a synthetic render, pupil-apriltags
1.0.4.post11 intermittently corrupted the heap at exit (`malloc(): mismatching next->prev_size`), with OpenCV 4.14 and 5.1
alike; each library alone never did. Until that is understood, keep the two detectors in separate processes (#187).
"""
import json
import sys

import cv2
import pupil_apriltags


def main(files: list[str]) -> None:
    detector = pupil_apriltags.Detector(families='tag36h11', nthreads=1)
    out = {}
    for file in files:
        image = cv2.imread(file, cv2.IMREAD_GRAYSCALE)
        out[file] = [{'id': int(d.tag_id), 'hamming': int(d.hamming), 'corners': d.corners.tolist()} for d in detector.detect(image)]
    print(json.dumps(out))


if __name__ == '__main__':
    main(sys.argv[1:])
