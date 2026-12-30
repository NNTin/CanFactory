"""cfcal: CanFactory's calibration tools (docs/calibration.md, #181).

Every command reads and writes one CalibrationSession, validates it against docs/schemas/calibration-session.schema.json on
input and output, and appends itself to `provenance`. Importing the package caps numeric libraries at two threads, the NUC's
budget for one heavy job (AGENTS.md); set CFCAL_THREADS to lower it.
"""
import os

__version__ = '0.1.0'

#: The most threads any numeric library may use: the NUC budget allows at most two workers per heavy command.
MAX_THREADS = 2


def _thread_budget() -> int:
    try:
        wanted = int(os.environ.get('CFCAL_THREADS', MAX_THREADS))
    except ValueError:
        wanted = MAX_THREADS
    return max(1, min(MAX_THREADS, wanted))


THREADS = _thread_budget()
# Before numpy, scipy or OpenCV load their BLAS and OpenMP runtimes, which read these once.
for _name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'BLIS_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS',
              'NUMEXPR_NUM_THREADS'):
    _current = os.environ.get(_name)
    if _current is None or not _current.isdigit() or int(_current) > THREADS or int(_current) < 1:
        os.environ[_name] = str(THREADS)


def limit_opencv_threads() -> None:
    """Cap OpenCV's own thread pool, which ignores the variables above. Called by every module that imports cv2."""
    import cv2
    cv2.setNumThreads(THREADS)
