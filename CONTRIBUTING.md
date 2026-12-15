# Contributing

`chrome-cdp` uses only the Python 3.10+ standard library at runtime and targets Linux and macOS, with experimental Windows support.

## Development setup

Requires Python 3.10+ and [`uv`](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/ethandong16/chrome-cdp.git
cd chrome-cdp
uv sync
```

## Running checks

```bash
# Unit tests (no Chrome required)
uv run pytest

# Lint and formatting
uv run ruff check .
uv run ruff format --check .

# Strict type checking
uv run mypy
uv run mypy --platform win32

# Syntax-check bundled browser JS helpers
for f in src/chrome_cdp/js/*.js; do node --check "$f"; done

# Build wheel and sdist
uv build
```

Live headless Chrome end-to-end suite (requires a local Chrome/Chromium binary):

```bash
CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v
```

To regenerate the README demo, put `chrome-cdp`, `vhs` 0.11+, `ttyd`, `ffmpeg`, `ffprobe`, and `fuser` on `PATH`. Make sure port 18765 is free.

```bash
bash scripts/render-demo.sh
```

The wrapper records `docs/demo.tape` into `docs/demo.gif` and `docs/demo.mp4` against the local fixtures, then stops the temporary instances. It uses an isolated `.demo-state` directory and port 18765, so it never touches a personal browser profile.

The Playwright smoke test uses Python 3.12+. `uv` installs Playwright in the script's environment.

```bash
uv run chrome-cdp start
uv run scripts/smoke_test.py --url https://example.com --out /tmp/smoke.png
```

Reproducible benchmarks:

```bash
uv run python benchmarks/compare.py --rounds 3 --warmup 1
uv run chrome-cdp start bench-pub --port 0
uv run python benchmarks/real_sites.py --instance bench-pub --rounds 3 --json
```

## Releasing

Keep `version` in `pyproject.toml`, `__version__` in `src/chrome_cdp/__init__.py`, `uv.lock`, and the release heading in `CHANGELOG.md` in sync. Once the version bump is committed, push an annotated tag.

```bash
version=$(uv version --short)
git tag -a "v$version" -m "chrome-cdp $version"
git push origin "v$version"
```

The release workflow runs Ruff, mypy, pytest, and JavaScript syntax checks. It verifies the tag against the package version and changelog, builds the wheel and sdist once, and checks the bundled assets and `SHA256SUMS`. A tag push publishes the wheel, sdist, and checksums to GitHub Releases with build provenance attestations for both distributions.

To verify an existing tag without publishing, run `gh workflow run release.yml -f tag="v$version" -f dry_run=true`. The `dist` artifact includes the wheel, sdist, and `SHA256SUMS`.

Publishing to PyPI runs only when the repository variable `PYPI_PUBLISH` is set to `true`. Leave it unset until Trusted Publishing is configured on PyPI:

1. On PyPI, open Publishing under Account settings and add a pending publisher for project `chrome-cdp` with owner `ethandong16`, repository `chrome-cdp`, workflow `release.yml`, and environment `pypi`.
2. Set the variable: `gh variable set PYPI_PUBLISH --body true`.
3. To publish an existing tag to PyPI, run `gh workflow run release.yml -f tag="v$version"`. This uploads only the wheel and sdist and leaves the GitHub Release unchanged.

### Pinned GitHub Actions

Every external action in `.github/workflows/` is pinned to a full commit SHA, with the release tag kept in a trailing comment for readability. Tags are mutable, so pinning to a SHA makes builds reproducible and protects the release jobs from a moved or compromised tag. Dependabot checks the pins weekly and opens a grouped pull request when a newer release exists; review it like any other dependency bump.

To update a pin manually, resolve the tag to a commit SHA and replace both the SHA and the comment:

```bash
repo=actions/checkout
ref=v7
sha=$(gh api "repos/$repo/commits/$ref" --jq .sha)
# Edit each line to: uses: $repo@$sha # $ref
```

## Guidelines

- Keep `dependencies = []` in `pyproject.toml` (Python stdlib only at runtime; no Node.js, Playwright, or Pillow runtime requirements).
- Keep changes working on both Linux and macOS (provide a fallback whenever `/proc` is used).
- Add regression unit tests for bug fixes and new CLI flags or MCP options.
- Update `README.md`, `docs/integration.md`, `SECURITY.md`, and the `[Unreleased]` section of `CHANGELOG.md` when user-facing behavior or security surfaces change.
- Keep commits small and focused.
