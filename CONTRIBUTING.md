# Contributing

Setup, checks and tests: [README.md, "Development and verification"](README.md#development-and-verification).

## Commit messages and PR titles

PR titles and commit messages follow [Conventional Commits](https://www.conventionalcommits.org). PRs are
squash-merged, so **the PR title becomes the commit on `develop`**.

```text
<type>(<optional scope>)<optional !>: <description>
```

| Type | For |
| --- | --- |
| `feat` | a new feature, model, part or tool |
| `fix` | a bug fix |
| `docs` | documentation only |
| `refactor` | a code change that is neither a feature nor a fix |
| `perf` | a performance improvement |
| `test` | tests only |
| `build` | the build, dependencies, images |
| `ci` | GitHub Actions workflows |
| `chore` | maintenance that fits nothing above |
| `style` | formatting only |
| `revert` | reverting an earlier change |

- Types and scopes are lowercase. The scope names the area, as a word or a kebab-case name: `calibration`, `catio`,
  `web`, `parts`, `rubber-band-launcher`. Several scopes: `build(web,api): …`.
- `!` before the colon marks a breaking change (`feat(catio)!: …`); a `BREAKING CHANGE: …` footer works too.
- Only the first line is checked. Bodies and footers, such as `Co-Authored-By:` trailers, are free-form, and there is no
  length limit.
- Issue numbers go at the end: `feat(calibration): cfcal detect and the apriltag-detection skill (#187)`.
- Also accepted: what git and GitHub write themselves: merge commits (`Merge branch 'develop' into …`,
  `Merge pull request #…`) and `Revert "…"`. In a PR, `fixup! <header>` / `squash! <header>` commits are fine too,
  because the squash merge folds them away; on `develop` they are rejected.

Examples:

```text
feat(calibration): fit the support plane before meshing
fix: route the diagnostic homepage at the exact root path (#166)
docs(catio): track the planner's sub-issues in the planner README
feat(catio)!: one settings source for the planner
```

The [Conventional Commits workflow](.github/workflows/conventional-commits.yml) checks a PR's title (again whenever
it is edited) and the PR's own commits, and on `develop` the commits of each push. Older commits are never checked.
Check locally before pushing:

```sh
node tools/commit-lint/conventional-commits.mjs title "feat(parts): add the M3 heat-set insert"
node tools/commit-lint/conventional-commits.mjs range origin/develop HEAD
```

To fix a failing title, edit it on the PR. To fix a commit, reword it (`git rebase -i origin/develop`, `reword`) and
force-push your branch.
