"""The fallback without a profile or a board: an `exif-estimate` camera. Never a calibration.

fx = fy from EXIF, in this order of preference:

1. the focal length (mm) and the sensor width (mm): f_px = f_mm / sensor width × the stored image width (px). The sensor
   width is `--sensor-width-mm` when given, else EXIF's focal plane resolution (PixelXDimension / FocalPlaneXResolution),
   which phones often leave out or fill wrongly, so only 1–60 mm is believed;
2. the 35 mm-equivalent focal length: f_px = f35 / 43.27 mm × the image diagonal (px). Phones round it to a whole mm and
   compute it from the full sensor, so it is a few % off;
3. 26 mm equivalent, a phone's main lens, when EXIF has neither.

The principal point is at the image centre and there is no distortion. The result is **low confidence**: a starting point for
#189's self-calibration, which refines it, never presented as calibrated (`source: "exif-estimate"`).
"""
from __future__ import annotations

import hashlib
import math

from cfcal.exif import FULL_FRAME_DIAGONAL_MM, Exif

DEFAULT_FOCAL_35MM = 26.0
NOTE = ('A fallback, not a calibration: fx = fy from EXIF, the principal point at the image centre, no distortion. Low '
        'confidence; the solve (#189) should refine it (self-calibration), or calibrate the camera with a board.')


def _round(x: float, digits: int = 3) -> float:
    return float(round(float(x), digits))


def camera_key(width: int, height: int, exif: Exif, sensor_width_mm: float | None = None) -> tuple:
    """Everything `estimate_camera` reads: photos with equal keys get the same estimate, so they share one camera."""
    sensor = sensor_width_mm if sensor_width_mm else exif.sensor_width_mm
    swapped = exif.orientation in (5, 6, 7, 8) if sensor and exif.focal_mm else False  # only the sensor-width path reads it
    return (width, height, exif.focal_35mm, exif.focal_mm, sensor, swapped)


def camera_id(key: tuple) -> str:
    """A readable, unique id for a `camera_key`: `exif-WxH[-F35mm]`, plus a short hash of the key when the focal length (mm)
    or the sensor width also decide the estimate."""
    width, height, focal_35mm, focal_mm, sensor, _ = key
    name = f'exif-{width}x{height}' + (f'-{focal_35mm:g}mm' if focal_35mm else '')
    if focal_mm or sensor:
        name += '-' + hashlib.sha256(repr(key).encode()).hexdigest()[:8]
    return name


def estimate_camera(width: int, height: int, exif: Exif, camera_id: str, sensor_width_mm: float | None = None) -> tuple[dict, dict]:
    """(camera, how): an `exif-estimate` camera for an upright image of width × height px, and where its focal length came from."""
    # The sensor's width runs along the *stored* x axis; orientations 5–8 swap the axes of the upright image.
    stored_width = height if exif.orientation in (5, 6, 7, 8) else width
    sensor = sensor_width_mm if sensor_width_mm else exif.sensor_width_mm
    how: dict = {'cameraId': camera_id, 'confidence': 'low'}
    if exif.focal_mm and sensor:
        fx = exif.focal_mm / sensor * stored_width
        how.update(focalFrom='exif-focal-length-and-sensor-width', focalLengthMm=exif.focal_mm, sensorWidthMm=sensor,
                   sensorWidthFrom='given' if sensor_width_mm else 'exif-focal-plane-resolution')
    else:
        if exif.focal_35mm:
            f35, how['focalFrom'] = exif.focal_35mm, 'exif-35mm-equivalent'
        else:
            f35, how['focalFrom'] = DEFAULT_FOCAL_35MM, 'default-26mm-equivalent'
        fx = f35 / FULL_FRAME_DIAGONAL_MM * math.hypot(width, height)
        how['focalLength35mm'] = f35
        if exif.focal_mm:
            how['focalLengthMm'] = exif.focal_mm
    camera = {'id': camera_id, 'model': 'opencv', 'width': width, 'height': height, 'fx': _round(fx), 'fy': _round(fx),
              'cx': _round((width - 1) / 2), 'cy': _round((height - 1) / 2), 'distortion': [0.0, 0.0, 0.0, 0.0, 0.0],
              'source': 'exif-estimate'}
    if exif.device():
        camera['device'] = exif.device()
    return camera, how
