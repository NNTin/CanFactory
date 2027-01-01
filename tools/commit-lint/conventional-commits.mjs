// Conventional Commits check for PR titles and commit messages (CONTRIBUTING.md, "Commit messages and PR titles").
//
// Dependency-free on purpose: the workflow (.github/workflows/conventional-commits.yml) runs it with the runner's Node and
// git alone, without `npm ci`, so it finishes in seconds. Only the header (the first line) is checked: bodies and footers
// (Co-Authored-By trailers, long lines, a BREAKING CHANGE footer) are free-form.
//
//   node tools/commit-lint/conventional-commits.mjs title "<PR title>"
//   node tools/commit-lint/conventional-commits.mjs range <base> <head>    # a PR's commits, base..head
//   node tools/commit-lint/conventional-commits.mjs push <before> <after>  # a push's commits, before..after
//
// It checks only what it is given: old commits on develop are never looked at.

import { execFileSync } from 'node:child_process';
import process from 'node:process';
import { pathToFileURL } from 'node:url';

export const TYPES = ['feat', 'fix', 'docs', 'chore', 'test', 'ci', 'refactor', 'perf', 'build', 'style', 'revert'];

export const EXAMPLES = [
  'feat(calibration): fit the support plane before meshing',
  'fix: route the diagnostic homepage at the exact root path',
  'feat(catio)!: one settings source for the planner',
];

const HEADER = /^(?<type>[^\s(:!]+)(?:\((?<scope>[^()]*)\))?(?<breaking>!)?:(?<space> ?)(?<subject>.*)$/;
const SCOPE = /^[a-z0-9][a-z0-9._/-]*(?:, ?[a-z0-9][a-z0-9._/-]*)*$/;
// What git and GitHub write themselves: merges (workers merge develop into their branches; GitHub's "Update branch"),
// reverts and git's "Reapply" for a reverted revert.
const MERGE = /^Merge (?:branch|branches|remote-tracking branch|remote-tracking branches|tag|commit|pull request #\d+) \S|^Merge [0-9a-f]{7,40} into [0-9a-f]{7,40}$/;
const REVERT = /^(?:Revert|Reapply) ".+"$/;
const AUTOSQUASH = /^(?:fixup|squash|amend)! (?<rest>.+)$/;
const ZERO_SHA = /^0+$/;

/**
 * Checks one header (a PR title or a commit message's first line).
 * @param {string} header
 * @param {{ merge?: boolean, autosquash?: boolean }} [allow] merge: accept git's merge subjects (commits, not titles).
 *   autosquash: accept `fixup! <valid header>` (a PR's commits, which the squash merge folds away; not develop itself).
 * @returns {string | null} why it is not conventional, or null when it is
 */
export function lintHeader(header, allow = {}) {
  if (header.trim() === '') return 'the header is empty';
  if (allow.merge && MERGE.test(header)) return null;
  if (REVERT.test(header)) return null;
  const autosquash = AUTOSQUASH.exec(header);
  if (autosquash?.groups) {
    if (!allow.autosquash) return 'fixup!/squash!/amend! commits must be squashed (git rebase -i --autosquash) before they land on develop';
    return lintHeader(autosquash.groups.rest, allow);
  }
  const match = HEADER.exec(header);
  if (!match?.groups) return 'expected "<type>(<optional scope>): <description>"';
  const { type, scope, space, subject } = match.groups;
  if (!TYPES.includes(type)) {
    const lower = type.toLowerCase();
    if (TYPES.includes(lower)) return `the type must be lowercase: "${lower}", not "${type}"`;
    return `unknown type "${type}"; use one of ${TYPES.join(', ')}`;
  }
  if (scope !== undefined && !SCOPE.test(scope)) {
    return scope === '' ? 'the scope is empty: drop the parentheses or name a scope' : `the scope "${scope}" must be lowercase words joined by - (e.g. rubber-band-launcher)`;
  }
  if (subject.trim() === '') return 'the description after the colon is empty';
  if (space !== ' ' || /^\s/.test(subject)) return 'put exactly one space after the colon';
  return null;
}

/** The first line of a commit message. */
export function headerOf(message) {
  return message.split(/\r?\n/, 1)[0] ?? '';
}

/**
 * Which commits a push to develop should check: never the branch's whole history.
 * @returns {{ kind: 'none' } | { kind: 'single', sha: string, reason: string } | { kind: 'range', base: string, head: string }}
 */
export function pushRange(before, after, hasCommit) {
  if (!after || ZERO_SHA.test(after)) return { kind: 'none' }; // the branch was deleted
  if (!before || ZERO_SHA.test(before)) return { kind: 'single', sha: after, reason: 'a new branch (no previous commit)' };
  if (!hasCommit(before)) return { kind: 'single', sha: after, reason: `the previous head ${before.slice(0, 12)} is not in the clone (force-push)` };
  return { kind: 'range', base: before, head: after };
}

function git(args, cwd) {
  return execFileSync('git', args, { cwd, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
}

export function hasCommit(sha, cwd) {
  try {
    git(['cat-file', '-e', `${sha}^{commit}`], cwd);
    return true;
  } catch {
    return false;
  }
}

/** The commits in base..head (or the single commit head when base is null), oldest first. */
export function listCommits(base, head, cwd) {
  const args = ['log', '--reverse', '--format=%H%x1f%B%x1e'];
  if (base) args.push(`${base}..${head}`);
  else args.push('-1', head);
  return git(args, cwd)
    .split('\x1e')
    .map(entry => entry.replace(/^\s+/, ''))
    .filter(entry => entry !== '')
    .map(entry => {
      const [sha = '', message = ''] = entry.split('\x1f');
      return { sha, header: headerOf(message) };
    });
}

/** @returns {{ sha: string, header: string, reason: string }[]} */
export function lintCommits(commits, allow) {
  return commits.flatMap(commit => {
    const reason = lintHeader(commit.header, allow);
    return reason ? [{ ...commit, reason }] : [];
  });
}

export function help(what) {
  return [
    `${what} must follow Conventional Commits (https://www.conventionalcommits.org):`,
    '',
    '  <type>(<optional scope>)<optional !>: <description>',
    '',
    `  types: ${TYPES.join(', ')}`,
    '  scope: lowercase, e.g. calibration, catio, rubber-band-launcher; ! marks a breaking change',
    '',
    'Examples:',
    ...EXAMPLES.map(example => `  ${example}`),
  ].join('\n');
}

function out(text) {
  process.stdout.write(`${text}\n`);
}

function annotate(message) {
  if (process.env.GITHUB_ACTIONS === 'true') out(`::error title=Conventional Commits::${message.replace(/%/g, '%25').replace(/\r/g, '%0D').replace(/\n/g, '%0A')}`);
}

function reportCommits(commits, allow, fix) {
  const failures = lintCommits(commits, allow);
  out(`Checked ${commits.length} commit${commits.length === 1 ? '' : 's'}.`);
  if (failures.length === 0) return 0;
  for (const failure of failures) {
    const line = `${failure.sha.slice(0, 12)} "${failure.header}": ${failure.reason}`;
    out(`✗ ${line}`);
    annotate(line);
  }
  out(`\n${help('Commit messages')}\n\n${fix}`);
  return 1;
}

export function main(argv, cwd = process.cwd()) {
  const [command, first, second] = argv;
  if (command === 'title' && first !== undefined) {
    const reason = lintHeader(first);
    if (!reason) {
      out(`✓ PR title "${first}"`);
      return 0;
    }
    out(`✗ PR title "${first}": ${reason}`);
    annotate(`PR title "${first}": ${reason}. Example: ${EXAMPLES[0]}`);
    out(`\n${help('The PR title (it becomes the squash-merge commit on develop)')}\n\nEdit the PR title: this check runs again by itself.`);
    return 1;
  }
  if (command === 'range' && first && second) {
    const base = hasCommit(first, cwd) ? first : null;
    if (!base) out(`The base ${first} is not in the clone: checking only ${second}.`);
    return reportCommits(listCommits(base, second, cwd), { merge: true, autosquash: true },
      'Reword them (git rebase -i, "reword") and force-push the branch. The squash merge keeps only the PR title.');
  }
  if (command === 'push' && first !== undefined && second !== undefined) {
    const range = pushRange(first, second, sha => hasCommit(sha, cwd));
    if (range.kind === 'none') {
      out('Nothing pushed to check (branch deleted).');
      return 0;
    }
    if (range.kind === 'single') out(`Checking only the pushed head: ${range.reason}.`);
    const commits = range.kind === 'single' ? listCommits(null, range.sha, cwd) : listCommits(range.base, range.head, cwd);
    return reportCommits(commits, { merge: true, autosquash: false },
      'These commits are already on the branch: use a conventional message next time (history is not rewritten).');
  }
  out('usage: conventional-commits.mjs title <title> | range <base> <head> | push <before> <after>');
  return 2;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = main(process.argv.slice(2));
}
