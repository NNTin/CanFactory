"""The cfcal commands. Each module has NAME, HELP, configure(parser) and run(args, argv) -> exit code."""
from cfcal.commands import detect, intrinsics, synth, synth_board, validate

COMMANDS = [synth, synth_board, validate, detect, intrinsics]
