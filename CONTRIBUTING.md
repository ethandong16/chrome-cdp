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

## Guidelines

- Do not add third-party runtime dependencies.
- Keep changes working on both Linux and macOS (provide a fallback whenever `/proc` is used).
- Add unit tests for bug fixes and new CLI flags.
- Keep commits small and focused.
