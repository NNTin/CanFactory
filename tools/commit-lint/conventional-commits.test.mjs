// node --test tools/commit-lint/conventional-commits.test.mjs (no dependencies; run by .github/workflows/conventional-commits.yml)

import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import process from 'node:process';
import { after, before, describe, it } from 'node:test';
import { headerOf, lintCommits, lintHeader, listCommits, main, pushRange, TYPES } from './conventional-commits.mjs';

const ZERO = '0000000000000000000000000000000000000000';
const commitAllow = { merge: true, autosquash: true };

describe('lintHeader: valid', () => {
  for (const header of [
    'feat(calibration): cfcal dense — COLMAP SfM aligned to the marker frame, OpenMVS mesh in mm (CPU) (#190) (#206)',
    'fix: route the KiPrint diagnostic homepage at the exact root path (#166)',
    'fix(rubber-band-launcher): one print-in-place print, not two parts to put together (#174)',
    'feat(catio)!: one settings source — sub-assembly pages are views of a project instance (#117) (#133)',
    'feat!: drop the legacy import',
    'ci: enforce Conventional Commits for PR titles and commits',
    'docs(catio): specify interactive planner and build packs with design studies',
    'build(web,api): bump Node',
    'build(web, api): bump Node',
    'chore(v1.2): tidy',
    'revert: feat(catio): the planner',
    ...TYPES.map(type => `${type}: something`),
  ]) it(header, () => assert.equal(lintHeader(header), null));

  it('ignores the body: long lines, trailers and a BREAKING CHANGE footer', () => {
    const message = `feat(parts): measured basis\n\n${'x'.repeat(300)}\n\nBREAKING CHANGE: parts move\nCo-Authored-By: Claude <noreply@anthropic.com>\n`;
    assert.equal(headerOf(message), 'feat(parts): measured basis');
    assert.equal(lintHeader(headerOf(message)), null);
  });
});

describe('lintHeader: invalid', () => {
  for (const [header, reason] of [
    ['Calibration: measure mesh size correctly (#209) (#210)', /unknown type "Calibration"/],
    ['Calibration 13/14: agent workflow doc (#194) (#208)', /expected "<type>/],
    ['Add AI rubber duck: eight printable assemblies (#35)', /expected "<type>/],
    ['update the readme', /expected "<type>/],
    ['Feat: add a part', /lowercase: "feat"/],
    ['feature: add a part', /unknown type "feature"/],
    ['feat:add a part', /one space after the colon/],
    ['feat:  add a part', /one space after the colon/],
    ['feat: ', /description after the colon is empty/],
    ['feat:', /description after the colon is empty/],
    ['feat(): add a part', /scope is empty/],
    ['feat(Calibration): add a part', /scope "Calibration"/],
    ['feat(rubber band): add a part', /scope "rubber band"/],
    ['feat (web): add a part', /expected "<type>/],
    ['', /empty/],
  ]) it(header || '(empty)', () => assert.match(lintHeader(header) ?? 'valid', reason));
});

describe('lintHeader: what git and GitHub generate', () => {
  const merges = [
    "Merge branch 'develop' into orchestrator/canfactory-25/conventional-commits",
    "Merge remote-tracking branch 'origin/develop' into feat/kubernetes",
    'Merge pull request #42 from nntin/feature',
    "Merge tag 'v1.0.0'",
    "Merge branch 'develop' of https://github.com/nntin/canfactory into feat/x",
    'Merge 0123456789abcdef0123456789abcdef01234567 into 89abcdef0123456789abcdef0123456789abcdef',
  ];
  for (const header of merges) {
    it(`accepts the merge commit "${header}"`, () => assert.equal(lintHeader(header, commitAllow), null));
    it(`rejects "${header}" as a PR title`, () => assert.notEqual(lintHeader(header), null));
  }
  it('does not take any "Merge ..." text for a merge', () => assert.notEqual(lintHeader('Merge the two planners', commitAllow), null));

  for (const header of ['Revert "feat(catio): the planner replaces the concept page (#116) (#132)"', 'Revert "Revert "fix: x""', 'Reapply "fix: x"']) {
    it(`accepts ${header} as a commit and a title`, () => {
      assert.equal(lintHeader(header, commitAllow), null);
      assert.equal(lintHeader(header), null);
    });
  }
  it('rejects a bare Revert', () => assert.notEqual(lintHeader('Revert the planner'), null));

  it('accepts fixup!/squash!/amend! of a conventional header in a PR', () => {
    assert.equal(lintHeader('fixup! feat(calibration): fit the plane', commitAllow), null);
    assert.equal(lintHeader('squash! fix: x', commitAllow), null);
    assert.equal(lintHeader('amend! fix: x', commitAllow), null);
    assert.equal(lintHeader('fixup! fixup! fix: x', commitAllow), null);
  });
  it('rejects fixup! of a non-conventional header', () => assert.match(lintHeader('fixup! Calibration: x', commitAllow) ?? '', /unknown type/));
  it('rejects fixup! on develop and in titles', () => {
    assert.match(lintHeader('fixup! fix: x', { merge: true }) ?? '', /must be squashed/);
    assert.match(lintHeader('fixup! fix: x') ?? '', /must be squashed/);
  });
});

describe('pushRange', () => {
  const present = () => true;
  it('checks only the pushed head for a new branch (zero before)', () => {
    assert.deepEqual(pushRange(ZERO, 'abc', present), { kind: 'single', sha: 'abc', reason: 'a new branch (no previous commit)' });
  });
  it('checks only the pushed head when the previous head is gone (force-push)', () => {
    const range = pushRange('def', 'abc', () => false);
    assert.equal(range.kind, 'single');
    assert.equal(range.kind === 'single' && range.sha, 'abc');
  });
  it('checks nothing when the branch is deleted (zero after)', () => assert.deepEqual(pushRange('abc', ZERO, present), { kind: 'none' }));
  it('checks before..after otherwise', () => assert.deepEqual(pushRange('def', 'abc', present), { kind: 'range', base: 'def', head: 'abc' }));
});

describe('against a git repository', () => {
  let repo = '';
  /** @type {Record<string, string>} */
  const sha = {};
  const env = { ...process.env, GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.com', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.com' };
  const git = (...args) => execFileSync('git', ['-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', ...args], { cwd: repo, env, encoding: 'utf8' }).trim();
  const commit = (name, message) => {
    git('commit', '-q', '--allow-empty', '-m', message);
    sha[name] = git('rev-parse', 'HEAD');
  };
  const quiet = fn => {
    const write = process.stdout.write;
    process.stdout.write = () => true;
    try {
      return fn();
    } finally {
      process.stdout.write = write;
    }
  };

  before(() => {
    repo = mkdtempSync(join(tmpdir(), 'conventional-commits-'));
    git('init', '-q');
    git('checkout', '-q', '-b', 'develop');
    commit('old', 'Calibration: an old non-conventional commit already on develop');
    commit('base', 'feat: the base');
    git('checkout', '-q', '-b', 'topic');
    commit('one', 'feat(calibration): one\n\nBody with a trailer.\n\nCo-Authored-By: Claude <noreply@anthropic.com>');
    git('checkout', '-q', 'develop');
    commit('dev', 'fix: on develop meanwhile');
    git('checkout', '-q', 'topic');
    git('merge', '-q', '--no-ff', '--no-edit', 'develop');
    sha.merge = git('rev-parse', 'HEAD');
    commit('fixup', 'fixup! feat(calibration): one');
    commit('bad', 'Update stuff');
  });
  after(() => rmSync(repo, { recursive: true, force: true }));

  it('lists only base..head, with merge commits, and never the older history', () => {
    const commits = listCommits(sha.base, sha.bad, repo);
    assert.deepEqual(commits.map(c => c.sha).sort(), [sha.one, sha.dev, sha.merge, sha.fixup, sha.bad].sort());
    assert.equal(commits.find(c => c.sha === sha.one)?.header, 'feat(calibration): one');
    assert.match(commits.find(c => c.sha === sha.merge)?.header ?? '', /^Merge branch 'develop' into topic$/);
    assert.deepEqual(lintCommits(commits, commitAllow).map(f => f.sha), [sha.bad]);
  });

  it('range passes for a clean PR and fails on a bad commit', () => {
    assert.equal(quiet(() => main(['range', sha.base, sha.fixup], repo)), 0);
    assert.equal(quiet(() => main(['range', sha.base, sha.bad], repo)), 1);
  });

  it('push with a zero before checks only the head, not the old non-conventional commit', () => {
    assert.equal(quiet(() => main(['push', ZERO, sha.one], repo)), 0);
    assert.equal(quiet(() => main(['push', ZERO, sha.bad], repo)), 1);
  });

  it('push checks before..after and rejects a fixup! landing on the branch', () => {
    assert.equal(quiet(() => main(['push', sha.base, sha.merge], repo)), 0);
    assert.equal(quiet(() => main(['push', sha.merge, sha.fixup], repo)), 1);
  });

  it('push after a force-push (unknown before) checks only the head', () => {
    assert.equal(quiet(() => main(['push', '1234567890123456789012345678901234567890', sha.one], repo)), 0);
  });

  it('title passes and fails', () => {
    assert.equal(quiet(() => main(['title', 'ci: enforce Conventional Commits for PR titles and commits'], repo)), 0);
    assert.equal(quiet(() => main(['title', 'Calibration: measure mesh size correctly'], repo)), 1);
    assert.equal(quiet(() => main([], repo)), 2);
  });
});
