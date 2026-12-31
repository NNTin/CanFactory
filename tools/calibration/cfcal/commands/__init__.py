"""The cfcal commands. Each module has NAME, HELP, configure(parser) and run(args, argv) -> exit code."""
from cfcal.commands import bundle, dense, detect, intrinsics, mesh_clean, solve, synth, synth_board, validate

COMMANDS = [synth, synth_board, validate, detect, intrinsics, solve, dense, mesh_clean, bundle]
