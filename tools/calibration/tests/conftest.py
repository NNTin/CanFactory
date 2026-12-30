import sys
from pathlib import Path

# `pytest tools/calibration` from the repository root, or `pytest` here: cfcal and the helpers import either way.
ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / 'tests'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
