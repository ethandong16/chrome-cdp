# Contributing

`chrome-cdp` uses only the Python standard library at runtime and targets Linux and macOS.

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

# Build wheel and sdist
uv build
```

End-to-end Playwright smoke test against a running browser:

```bash
uv run chrome-cdp start
uv run scripts/smoke_test.py
```

## Releasing

Push an annotated tag. CI runs the checks, builds the wheel and sdist, and attaches both files to a GitHub Release.

```bash
git tag -a v0.3.0 -m "chrome-cdp 0.3.0"
git push origin v0.3.0
```

Publishing to PyPI only runs when the repository variable `PYPI_PUBLISH` is `true`. Leave it unset until you add a Trusted Publisher on PyPI:

1. On PyPI, open Account settings -> Publishing and add a pending publisher for project `chrome-cdp` with owner `ethandong16`, repository `chrome-cdp`, workflow `release.yml`, and environment `pypi`.
2. Set the variable: `gh variable set PYPI_PUBLISH --body true`.
3. Publish an existing tag without moving it: `gh workflow run release.yml -f tag=v0.3.0`. Pushing the next tag works too.

Keep `version` in `pyproject.toml`, `src/chrome_cdp/__init__.py`, and the tag name in sync. Move the `Unreleased` entries in `CHANGELOG.md` under the new version before tagging.

## Guidelines

- Do not add third-party runtime dependencies.
- Keep changes working on both Linux and macOS (provide a fallback whenever `/proc` is used).
- Add unit tests for bug fixes and new CLI flags.
- Keep commits small and focused.
