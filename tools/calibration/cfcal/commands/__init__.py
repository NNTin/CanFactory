"""The cfcal commands. Each module has NAME, HELP, configure(parser) and run(args, argv) -> exit code."""
from cfcal.commands import detect, synth, validate

COMMANDS = [synth, validate, detect]
