# Contributing

`chrome-cdp` uses only the Python 3.10+ standard library at runtime and targets Linux and macOS.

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

# Strict type checking
uv run mypy

# Syntax-check bundled browser JS helpers
for f in src/chrome_cdp/js/*.js; do node --check "$f"; done

# Build wheel and sdist
uv build
```

Live headless Chrome end-to-end suite (requires a local Chrome/Chromium binary):

```bash
CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v
```

Playwright smoke test against a running instance:

```bash
uv run chrome-cdp start
uv run scripts/smoke_test.py
```

## Releasing

Push an annotated tag. CI runs `ruff`, `mypy`, `pytest`, and `uv build`, then attaches the wheel and sdist to a GitHub Release.

```bash
git tag -a v0.3.0 -m "chrome-cdp 0.3.0"
git push origin v0.3.0
```

Publishing to PyPI runs only when the repository variable `PYPI_PUBLISH` is set to `true`. Leave it unset until Trusted Publishing is configured on PyPI:

1. On PyPI, open Publishing under Account settings and add a pending publisher for project `chrome-cdp` with owner `ethandong16`, repository `chrome-cdp`, workflow `release.yml`, and environment `pypi`.
2. Set the variable: `gh variable set PYPI_PUBLISH --body true`.
3. Publish an existing tag without moving it: `gh workflow run release.yml -f tag=v0.3.0` (or push the next version tag).

When bumping the version, keep `version` in `pyproject.toml`, `__version__` in `src/chrome_cdp/__init__.py`, `uv.lock` (CI runs `uv sync --frozen`), `CHANGELOG.md`, and the git tag in sync.

## Guidelines

- Keep `dependencies = []` in `pyproject.toml` (Python stdlib only at runtime; no Node.js, Playwright, or Pillow runtime requirements).
- Keep changes working on both Linux and macOS (provide a fallback whenever `/proc` is used).
- Add regression unit tests for bug fixes and new CLI flags or MCP options.
- Update `README.md`, `docs/integration.md`, `SECURITY.md`, and the `[Unreleased]` section of `CHANGELOG.md` when user-facing behavior or security surfaces change.
- Keep commits small and focused.
