"""The cfcal commands. Each module has NAME, HELP, configure(parser) and run(args, argv) -> exit code."""
from cfcal.commands import dense, detect, intrinsics, solve, synth, synth_board, validate

COMMANDS = [synth, synth_board, validate, detect, intrinsics, solve, dense]
