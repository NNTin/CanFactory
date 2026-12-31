"""#194: every calibration skill's commands, and the workflow document's, are commands that exist, with flags that exist.

The skills tell agents what to run. A command or flag that the tools do not have is a capability claim nothing backs, so this
reads every `cfcal …` command line quoted in them (code blocks and inline code) and checks it against cfcal's own parser, and
every `stl-scad` command of the stl-to-scad skill against tools/stl-to-scad/cli.ts. The numbers the skills quote are each
backed by the test named beside them (see the skills).
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from cfcal.cli import parser
from cfcal.session import REPO_ROOT

SKILLS = REPO_ROOT / '.claude' / 'skills'
CALIBRATION_SKILLS = ('apriltag-detection', 'camera-calibration', 'marker-reconstruction', 'photo-reconstruction',
                      'dense-reconstruction', 'reconstruction-validation', 'stl-to-scad')
DOCUMENTS = [SKILLS / name / 'SKILL.md' for name in CALIBRATION_SKILLS] + [REPO_ROOT / 'docs' / 'calibration-workflow.md']

FENCE = re.compile(r'```[a-z]*\n(.*?)```', re.S)
SPAN = re.compile(r'`([^`\n]+)`')
COMMAND = re.compile(r'(?:^|[\s(])cfcal\s+([a-z][a-z-]*)')
FLAG = re.compile(r'(?<![\w-])(--[a-z][a-z0-9-]*)')


def snippets(text: str) -> list[str]:
    """Each code block's commands (continuation lines joined) and each inline code span."""
    out = []
    for block in FENCE.findall(text):
        out += [re.sub(r'\s#\s.*$', '', line) for line in block.replace('\\\n', ' ').splitlines()]  # without shell comments
    out += SPAN.findall(FENCE.sub('', text))
    return out


def subparsers(root: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    action = next(a for a in root._actions if isinstance(a, argparse._SubParsersAction))
    return dict(action.choices)


def options(p: argparse.ArgumentParser) -> set[str]:
    return {s for a in p._actions for s in a.option_strings}


def commands(text: str) -> list[tuple[str, str]]:
    """(command, its arguments) for every `cfcal <command> …` in the snippets."""
    found = []
    for snippet in snippets(text):
        starts = [(m.start(1), m.group(1)) for m in COMMAND.finditer(snippet)]
        for k, (start, name) in enumerate(starts):
            end = starts[k + 1][0] if k + 1 < len(starts) else len(snippet)
            found.append((name, snippet[start + len(name):end]))
    return found


@pytest.mark.parametrize('document', DOCUMENTS, ids=lambda p: p.parent.name if p.name == 'SKILL.md' else p.name)
def test_every_cfcal_command_and_flag_exists(document):
    root = subparsers(parser())
    text = document.read_text(encoding='utf-8')
    checked = 0
    for name, rest in commands(text):
        assert name in root, f'{document.name}: `cfcal {name}` is not a cfcal command'
        command = root[name]
        nested = [a for a in command._actions if isinstance(a, argparse._SubParsersAction)]
        if nested:  # cfcal intrinsics board|save|list|apply|estimate
            word = rest.split()[0] if rest.split() else ''
            sub = nested[0].choices
            if word not in sub:
                continue  # `cfcal intrinsics` named as a whole
            command = sub[word]
        allowed = options(command)
        for flag in FLAG.findall(rest):
            assert flag in allowed, f'{document.name}: `cfcal {name}` has no {flag} (in: cfcal {name}{rest})'
        checked += 1
    if document.parent.name != 'stl-to-scad':
        assert checked, f'{document.name} quotes no cfcal command'


def test_the_photo_reconstruction_index_links_every_step_skill():
    text = (SKILLS / 'photo-reconstruction' / 'SKILL.md').read_text(encoding='utf-8')
    rows = [line for line in text.splitlines() if re.match(r'\| [1-8] \|', line)]
    assert [r.split('|')[2].strip() for r in rows] == ['detect', 'intrinsics', 'solve', 'dense', 'mesh-clean', 'validate',
                                                       'bundle', 'SCAD']
    for row in rows:
        command, inputs, outputs, stop = (row.split('|')[i].strip() for i in (3, 4, 5, 6))
        assert command and inputs and outputs and stop, row
    for link in re.findall(r'\]\(\.\./([a-z-]+)/SKILL\.md\)', text):
        assert (SKILLS / link / 'SKILL.md').is_file(), link
    assert set(re.findall(r'\]\(\.\./([a-z-]+)/SKILL\.md\)', text)) == set(CALIBRATION_SKILLS) - {'photo-reconstruction'}
    assert (REPO_ROOT / 'docs' / 'calibration-workflow.md').is_file()


def test_every_stl_scad_command_and_flag_exists():
    cli = (REPO_ROOT / 'tools' / 'stl-to-scad' / 'cli.ts').read_text(encoding='utf-8')
    names = set(re.findall(r"case '([a-z-]+)':", cli))
    block = cli[cli.index('options: {'):]
    block = block[:block.index('}\n')] if '}\n' in block else block
    flags = {f'--{m}' for m in re.findall(r"'?([a-z][a-z0-9-]*)'?\s*:\s*\{\s*type:", cli)}
    text = (SKILLS / 'stl-to-scad' / 'SKILL.md').read_text(encoding='utf-8')
    table = [line for line in text.split('## Tools')[1].split('## Workflow')[0].splitlines() if line.startswith('| `')]
    assert len(table) >= 8
    for row in table:
        span = SPAN.search(row).group(1)
        command = span.split()[0]
        assert command in names, f'stl-scad has no {command}'
        for flag in FLAG.findall(span):
            assert flag in flags, f'stl-scad {command} has no {flag}'


def test_the_skills_name_their_own_directory():
    for name in CALIBRATION_SKILLS:
        head = (SKILLS / name / 'SKILL.md').read_text(encoding='utf-8').split('---')[1]
        assert re.search(rf'^name: {re.escape(name)}$', head, re.M), name


#: The option tables (rows whose first cell starts with a flag) and the command whose options they are.
OPTION_TABLES = {SKILLS / 'apriltag-detection' / 'SKILL.md': 'detect', SKILLS / 'marker-reconstruction' / 'SKILL.md': 'solve',
                 SKILLS / 'dense-reconstruction' / 'SKILL.md': 'dense', REPO_ROOT / 'docs' / 'calibration-workflow.md': 'run'}


@pytest.mark.parametrize('document', list(OPTION_TABLES), ids=lambda p: p.parent.name if p.name == 'SKILL.md' else p.name)
def test_every_option_table_lists_real_flags(document):
    allowed = options(subparsers(parser())[OPTION_TABLES[document]])
    rows = [line.split('|')[1] for line in document.read_text(encoding='utf-8').splitlines() if line.startswith('| `--')]
    assert len(rows) >= 3
    for cell in rows:
        for flag in FLAG.findall(cell):
            assert flag in allowed, f'{document.name}: cfcal {OPTION_TABLES[document]} has no {flag}'
