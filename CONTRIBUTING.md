# Contributing

`chrome-cdp` supports Linux, macOS, and Windows. It uses only the Python 3.10 or later standard library at runtime.

## Development setup

Install Python 3.10 or later and [uv](https://docs.astral.sh/uv/), then clone the repository and install development dependencies.

```bash
git clone https://github.com/ethandong16/chrome-cdp.git
cd chrome-cdp
uv sync
```

## Run checks

Run the unit tests, linter, formatter, type checker, JavaScript syntax checks, and package build before opening a pull request.

```bash
# Unit tests (no Chrome required)
uv run pytest

# Lint and formatting
uv run ruff check .
uv run ruff format --check .

# Strict type checking
uv run mypy
uv run mypy --platform win32

# Syntax-check bundled browser JavaScript helpers
for f in src/chrome_cdp/js/*.js; do node --check "$f"; done

# Build the wheel and source distribution
uv build
```

To run the live headless Chrome end-to-end suite (requires a local Chrome or Chromium installation):

```bash
CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v
```

In a new Windows PowerShell window, use the following commands.

```powershell
$env:CHROME_CDP_E2E = '1'
uv run pytest tests/test_e2e.py -v
Remove-Item Env:CHROME_CDP_E2E
```

For Windows changes, include the Windows, shell, Python, and browser versions in your pull request. Run both mypy checks and the live suite on Windows. For changes to `login`, `view --open`, or `handoff --open`, also test in a signed-in desktop session with a separate test profile. Remove personal paths and tokens from any diagnostic output you share.

### Regenerate the README demos

On Linux, run `uv sync` and install Chrome, Bash, VHS 2.0.1, `ttyd`, FFmpeg, and the JetBrainsMono Nerd Font. Make sure `python3`, `vhs`, `ttyd`, `ffmpeg`, and `ffprobe` are on `PATH`.

```bash
bash scripts/render-demo.sh
```

The script serves `docs/demo.html` on loopback, records the CLI with `docs/demo.tape`, and pairs each terminal frame with the latest Chrome capture. Each recording uses temporary profiles and dynamically assigned ports. A second Chrome instance operates the viewer during the handoff.

Review `docs/demo.gif`, `docs/demo.mp4`, `docs/network.gif`, and `docs/handoff.gif` before publishing. Check that the terminal text fits, the page updates match the commands, and the private viewer URL stays out of the recording.

### Run the Playwright smoke test and benchmarks

The Playwright smoke test requires Python 3.12 or later. `uv` installs Playwright inside the script’s isolated environment.

```bash
uv run chrome-cdp start
uv run scripts/smoke_test.py --url https://example.com --out /tmp/smoke.png
```

Run the reproducible benchmark scripts as follows:

```bash
uv run python benchmarks/compare.py --rounds 3 --warmup 1
uv run chrome-cdp start bench-pub --port 0
uv run python benchmarks/real_sites.py --instance bench-pub --rounds 3 --json
```

## Release a version

1. Update the version in `pyproject.toml`, `__version__` in `src/chrome_cdp/__init__.py`, `uv.lock`, both `version` fields in `server.json`, and the release heading in `CHANGELOG.md`.
2. Commit the version bump, then create and push an annotated tag:

   ```bash
   version=$(uv version --short)
   git tag -a "v$version" -m "chrome-cdp $version"
   git push origin "v$version"
   ```

The release workflow runs Ruff, mypy, pytest, and JavaScript syntax checks. It verifies that the tag matches the package version and changelog, builds the wheel and source distribution (sdist) once, and checks bundled assets and `SHA256SUMS`. Pushing a tag publishes the wheel, sdist, and checksums to GitHub Releases with build provenance attestations for both distributions.

To test an existing tag without publishing, run `gh workflow run release.yml -f tag="v$version" -f dry_run=true`. The resulting `dist` artifact contains the wheel, sdist, and `SHA256SUMS`.

### Publish to PyPI

PyPI publishing runs only when the repository variable `PYPI_PUBLISH` is set to `true`. The workflow uses GitHub OpenID Connect (OIDC) and includes a provenance attestation for each distribution. To check the configuration:

1. Open [Publishing in the PyPI project settings](https://pypi.org/manage/project/chrome-cdp/settings/publishing/). Check that the trusted publisher specifies owner `ethandong16`, repository `chrome-cdp`, workflow `release.yml`, and environment `pypi`.
2. Set the repository variable:

   ```bash
   gh variable set PYPI_PUBLISH --body true
   ```

3. To publish an existing tag to PyPI and the MCP Registry without changing the GitHub Release, run:

   ```bash
   gh workflow run release.yml -f tag="v$version"
   ```

### Publish to the MCP Registry

Keep the `mcp-name` comment in `README.md`. The [MCP Registry](https://modelcontextprotocol.io/registry/package-types) checks this marker in the PyPI description. Before publishing, the release workflow checks the manifest versions and the marker in the wheel. To check the manifest separately, run `mcp-publisher validate server.json`.

After PyPI accepts the distributions, the registry job uses GitHub OIDC to publish `io.github.ethandong16/chrome-cdp`. Dry runs and releases with PyPI publishing disabled skip this job. If only the registry job fails, rerun failed jobs in GitHub Actions to avoid uploading the distributions again. The publisher accepts an identical active entry on retry.

### Pinned GitHub Actions

Every external action in `.github/workflows/` is pinned to a full commit SHA, with the release tag in a trailing comment for readability. Because tags are mutable, pinning to a commit SHA makes builds reproducible and protects release jobs from moved or compromised tags. Dependabot checks the pins weekly and opens a grouped pull request when a newer release is available; review it like any other dependency update.

To update a pin manually, resolve the tag to a commit SHA and replace both the SHA and the trailing comment:

```bash
repo=actions/checkout
ref=v7
sha=$(gh api "repos/$repo/commits/$ref" --jq .sha)
# Update each reference to: uses: $repo@$sha # $ref
```

## Guidelines

- Keep `dependencies = []` in `pyproject.toml`. Use only the Python standard library at runtime, with no Node.js, Playwright, or Pillow runtime requirements.
- Keep changes working on Linux, macOS, and Windows. Provide a fallback for other platforms whenever you read `/proc` or use a platform-specific API.
- Add regression unit tests for bug fixes and new CLI options or MCP parameters.
- Update `README.md`, `docs/integration.md`, `SECURITY.md`, and the `[Unreleased]` section of `CHANGELOG.md` whenever user-facing behavior or security surfaces change.
- Keep commits small and focused.
