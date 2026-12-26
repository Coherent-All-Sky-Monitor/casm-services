# Contributing

## Workflow

- One change per branch. Keep a pull request to about 400 changed lines excluding
  tests; split larger work into steps that each make sense alone.
- Run `make check` before asking for review. It runs ruff and every package's
  tests. `make test PKG=casm_t2` runs one package's tests;
  `PYTEST_ADDOPTS="-n 4" make test PKG=casm_t2` spreads them over 4 processes,
  as CI does.
- Add a bullet under `## [Unreleased]` in the `CHANGELOG.md` of each package
  you touch. `make changelog-check` and CI fail without it.
- Only the maintainer pushes, opens and merges pull requests. Hand over the
  branch with the pull request text, written as below, in a file.

## Readability

Write code for the next person who has to change it.

- Plain names that say what a value is, with its unit when it has one:
  `freq_mhz`, `tsamp_s`, `n_beams`.
- Short functions that do one thing.
- Comments give the unit or the reason. They do not repeat the code, and they
  hold no dates, names or incident stories: those go in the changelog or the
  pull request.
- No layers, options or abstractions that nothing uses yet.
- Type hints on public functions.
- Docs follow the same rules: lead with the fact, no filler.

Names and units:

```python
# Before
def calc(f, d):
    # calculate the delay
    return 4.148808e3 * d * (f ** -2)

# After
def dispersion_delay_s(freq_mhz, dm):
    """Delay at freq_mhz relative to infinite frequency."""
    return 4.148808e3 * dm / freq_mhz**2
```

A comment that tells a story instead of the reason:

```python
# Before
# Fixed after the outage on 2026-09-03: the old code used 64 here and broke
# when the layout grew, see the thread on Slack
n_slots = len(layout.positions_enu)

# After
n_slots = len(layout.positions_enu)  # the layout can hold more than 64 inputs
```

A layer nobody asked for:

```python
# Before
class WeightsWriterFactory:
    def __init__(self, backend="hdf5", compress=None, verbose=False, dry_run=False):
        self.backend = backend
        ...

    def create(self):
        return _BACKENDS[self.backend](self.compress, self.verbose, self.dry_run)

# After
def save_weights(path, weights):
    with h5py.File(path, "w") as f:
        f["weights"] = weights
```

## Writing docs

- Lead with what readers can do.
- Write short sentences in active voice and present tense.
- Use commas, parentheses or sentence breaks in place of long dashes.
- Use a hyphen in numeric ranges such as 420-430 MHz.
- Describe the behavior directly and use plain language for limitations.
- Use text labels for statuses, warnings and steps. Keep scientific units.
- Remove filler, marketing language and repeated instructions.
- Use placeholders for site values and point readers to `site.example.toml`.
- Verify CLI flags with `--help` and check Python imports in the workspace venv.
- Keep existing figures and link to reference pages for detailed explanations.

Use this template for each package README.

````markdown
# <package>

<One sentence describing what the package does.>

## Install

```bash
uv sync --package <project-name>
```

## Quick start

<A 5-15 line example with the required inputs named.>

## <Feature or command>

<One sentence explaining what it does, followed by a copyable example.>

## Configuration

<Site keys, placeholder values and a link to site.example.toml.>

## Documentation

<Links to the package guides and reference.>
````

## Commits

- Subject in the imperative, specific, with an optional `module:` prefix such as
  `voltage: read the sub-bands a dump has`.
- A body only when the reason is not obvious from the diff.
- No AI attribution: no AI `Co-authored-by` trailer, session line or
  generated-by line. A human `Co-authored-by` trailer is fine. `make publish`
  and `tools/site_guard.py` refuse AI attribution.

## Pull requests

- A short title that names the change.
- Flat bullets of what a user of the package sees, names in backticks.
- A code example only for a new entry point.
- A `Breaking changes` section when callers must change.
- No summary, test plan or checklist sections.

```
Add a voltage dump preview

- `casm-voltage-dump` displays the selected time window and streams.

```

With a new entry point, show the invocation in the description.

```bash
casm-voltage-dump --last 2 --dry-run
```

## Changelog

Every package keeps a `CHANGELOG.md` in the
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format. Each pull
request adds bullets under `## [Unreleased]` for the packages it touches, in
the sections Added, Changed, Fixed, Removed and Breaking changes. Bullets read
like pull request bullets.

```
## [Unreleased]

### Added

- `read_full_band(subbands=...)` reads a contiguous range of streams.

### Fixed

- A `snap_id` or `adc` outside the hardware layout raises instead of returning
  another antenna's voltages.
```

`make changelog-check` compares against `main` (`BASE=<ref>` to change it). A
package passes when its files are unchanged, or when its changelog has a new
bullet under `## [Unreleased]` or a new release. An edit to `CHANGELOG.md`
alone needs no bullet.

## Releases

On `main`, with no uncommitted changes:

```
make release PKG=casm_t2 VERSION=0.2.0
```

This moves the Unreleased bullets under `## [0.2.0] - <date>`, sets the version
in `packages/casm_t2/pyproject.toml`, refreshes `uv.lock`, commits, and creates
the annotated tag `casm_t2/v0.2.0`. It pushes nothing. The maintainer pushes the
tag, and the GitHub release text is that changelog section, unchanged.

Versions follow semantic versioning: a breaking change bumps the major
version, and a function is deprecated for one minor release before it is
removed.

Until casm-software makes its first release, `pyproject.toml` takes its
packages as editable installs from `../casm-software`, so a change there
reaches the services as soon as both checkouts are updated. After that first
release, the sources become version pins, and a casm-software change reaches
the services only through a pull request here that moves the pins. Its
changelog bullet names the library versions it takes in, for example "Takes in
`casm_io` 1.2.0 for `read_full_band(subbands=...)`".

## Publishing

The maintainer publishes from a clone that has a `github` remote. Name the
site denylist script once per clone; it lives outside the repository:

```
git config casm.siteScan <path to the denylist script>
```

Install the pre-push hook once per clone, as a copy. It refuses every push to
GitHub that does not come from `make publish` or `make publish-tag`, and
`make publish` refuses to run without it or with a symlinked hook. `rm -f`
drops a symlink first, so `cp` never writes into a hook shared with other
clones. Install it again when `tools/pre_push.py` changes; `make publish`
stops until you do:

```
hook=$(git rev-parse --git-path hooks/pre-push) && rm -f "$hook" && cp tools/pre_push.py "$hook" && chmod 755 "$hook"
```

Before the first publish, name the tree the review approved:

```
git config casm.reviewedTree <tree id>
```

`make publish` pushes `main` to GitHub. It reads the commit id of the branch
once, checks that commit and pushes exactly it. The checks read committed files
only: the branch need not be checked out, and uncommitted changes stay local.
It stops at the first failed step:

1. The pre-push hook is installed.
2. `tools/site_guard.py` and gitleaks pass over the files of the commit.
3. The branch on GitHub is the commit this tool pushed last, or is merged into
   the branch.
4. For `main`, the commits to send are those GitHub `main` lacks. When GitHub
   has no `main`, `main` must be one commit with no parent whose tree is
   `casm.reviewedTree`. Any other branch must share history with published
   `main` (`refs/publish/main`), and every commit that published `main` lacks
   is sent.
5. The denylist script passes over the branch name, and at every commit to send
   over its files, message, author and committer. No message or identity carries
   an AI attribution; a human `Co-authored-by` line is fine.
6. gitleaks finds no secret in the branch name, in the commits to send, merge
   commits included, or in their messages.
7. It names each binary file the commits add or change and asks about them.
8. It lists the commits and asks before it pushes. The branch must not have
   moved.

A pull request needs its branch on GitHub. Branch from published `main`,
commit, and publish the branch:

```
git switch -c fix-reader main
make publish BRANCH=fix-reader
```

This runs the same checks over every commit that published `main` lacks and
pushes the branch to `fix-reader` on GitHub. To update the pull request, add
commits, then publish again; the tool never force-pushes. The branch need not
hold the latest `main`: GitHub tests a pull request merged with `main`.

Name several branches to send them in one push, so the push key is asked for
once. Every branch is checked first, then all of them reach GitHub or none does:

```
make publish BRANCH="fix-reader fix-plot"
```

After GitHub merges a pull request, take the merge into `main` and record it as
published:

```
git switch main
git pull --ff-only github main
make publish
```

After `make release`, push the tag:

```
make publish-tag TAG=casm_t2/v0.2.0
```

This pushes one annotated tag of a commit, after the denylist, the attribution
check and gitleaks pass over its name, message and tagger. Its commit must
already be on published `main`.

## The import rule

casm-services is the online layer and depends on the casm-software packages:
editable installs from `../casm-software` until casm-software's first release,
pinned versions after it. casm-software never imports a package from here, so
code that both layers need belongs in casm-software.

## Tests and site data

- Tests use synthetic data and never read site paths. A test that needs a
  real file skips when the file is absent.
- CI checks out casm-software next to this repository and runs every test,
  as `make check` does locally, with one job per package. Without a
  casm-software checkout the tests skip instead of failing: a test module that
  needs a casm-software package starts with `pytest.importorskip("casm_io")`,
  naming the package it needs, and `casm_monitor` and `casm_t2`, which import
  `casm_io` themselves, skip every test module from their `tests/conftest.py`.
- CI also runs `npm ci`, `npm test` and `npm run build` in
  `packages/casm_monitor/frontend`.
- No IP addresses, host or site names, home or mount paths, MAC addresses or
  agent instruction files (`CLAUDE.md`, `AGENTS.md`, `.claude/`, `.codex/`)
  in the repository. `tools/site_guard.py` checks for the generic patterns in
  pre-commit and CI; site details live outside the repository.
- Notebooks are committed without outputs (nbstripout in pre-commit).
