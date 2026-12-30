"""`cfcal synth`: synthetic calibration scenes with known ground truth (#186). See tools/calibration/README.md."""
from cfcal.synth.generate import Result, generate, write
from cfcal.synth.spec import PRESETS, resolve_spec

__all__ = ['PRESETS', 'Result', 'generate', 'resolve_spec', 'write']
