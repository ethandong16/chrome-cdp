# AGENTS.md

Repository instructions for AI coding agents working on `chrome-cdp`.

## 1. Language
- The publishing language of this repository is **English**.
- All repository content must be written in English: code comments, docstrings, identifiers, CLI help/errors/logs, test descriptions, docs, `CHANGELOG.md`, commit messages, PRs, issues, and release notes.
- Only include non-English text inside test fixtures when specifically testing Unicode handling.
- Conversation with the user may be in English or Chinese (match the user's language).

## 2. Scope and Restraint
- Keep `chrome-cdp` focused on three things: local Chrome lifecycle/supervision, a low-token browser CLI, and a zero-Node stdio MCP server.
- **Zero third-party runtime dependencies**: keep `dependencies = []` in `pyproject.toml` (Python 3.10+ stdlib only). Never require Node.js, Playwright, or Pillow at runtime.
- Do not add speculative subcommands, CLI flags, MCP tools, or abstractions that were not requested. Keep `mcp --slim` minimal.
- `run` pipelines accept fixed JSON step schemas only. Never execute arbitrary local code (no `exec`/`eval` on local scripts).
- Ask before changing public CLI/MCP contracts, security defaults, or making large multi-module changes (~200+ lines).

## 3. Security and Platform Invariants
- Default bind must remain loopback (`127.0.0.1`). Keep Chrome's sandbox enabled (never pass `--no-sandbox` by default).
- Enforce `0700` on state directories and `0600` on state/log/lock/cache files (`state.json`, `lock`, `chrome.log`, `supervisor.log`, `active_target`, `cache/*.json`).
- Local CDP HTTP probes must bypass `HTTP_PROXY` and `ALL_PROXY`.
- Verify exact `--user-data-dir=` (and supervisor `--name`) argument boundaries before signaling a PID. Never kill an unverified or reused PID.
- Never commit secrets, cookies, `chrome-profile/`, or tokens, and never point tests or benchmarks at a user's personal browser profile.
- Support both **Linux and macOS** (Python 3.10–3.13). Provide a macOS fallback (or document the limitation explicitly) whenever using `/proc` or Linux-only APIs.

## 4. Architecture and Key Invariants
- Keep CLI handlers split under `src/chrome_cdp/cli/`. Avoid letting single files grow into monoliths.
- Put non-trivial browser scripts in `src/chrome_cdp/js/*.js` rather than large inline Python strings.
- Preserve snapshot/diff semantics: filtered snapshots (`snap -i`, `--selector`, `--max-depth`) update the ref map without overwriting the full diff baseline.
- Always remove temporary DOM overlays (e.g., `shot --som`) in `finally`.
- Serialize state mutations with blocking `flock`, and wait for process-group exit and port release before restarting.

## 5. Code Quality and Error Handling
- Do not silence errors with broad `except` blocks or blanket `contextlib.suppress`. Only suppress specific, expected cleanup failures (e.g., releasing a CDP object or removing a missing file).
- Write actionable CLI errors to `stderr` with a consistent non-zero exit code (state what failed and what to check/run next).
- Do not add `# noqa`, `# type: ignore`, or skip tests merely to pass checks; if strictly unavoidable, include a short comment explaining why.
- Follow `pyproject.toml` formatting, `ruff` lint rules, and `mypy --strict` checks (covering `src/chrome_cdp` and `tests`).

## 6. Verification and Testing
Run checks matching what you changed before reporting completion:
- Always for Python changes:
  - `uv run ruff check .`
  - `uv run ruff format --check .`
  - `uv run mypy`
  - `uv run pytest`
- If `src/chrome_cdp/js/*.js` or packaging changed:
  - `node --check src/chrome_cdp/js/*.js`
  - `uv build` (verify bundled JS assets exist inside `dist/*.whl`)
- If CDP, browser actions, or process lifecycle changed:
  - `CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v` (if Chrome is available; explicitly report if skipped).
- Every bug fix needs a regression test covering the broken path. Do not fake verification results.

## 7. Documentation Style
- Write plain, direct technical English. Avoid hype/marketing filler (e.g., "blazing fast", "game-changing", "seamless", stacked buzzwords), excessive em-dashes (`—`), and emojis.
- Never claim performance or token-reduction numbers without a reproducible script under `benchmarks/`.
- When user-facing behavior or security surfaces change, update the relevant docs (`README.md`, `docs/integration.md`, `SECURITY.md`) and the `[Unreleased]` section of `CHANGELOG.md` in the same change.

## 8. Git and Releases
- Use small, single-purpose commits in English with Conventional Commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `bench:`, `chore:`). Explain *why* in the commit body when non-obvious.
- Never commit, push, tag, amend pushed commits, or force-push unless the user explicitly asks.
- Leave unrelated uncommitted files untouched.
- If bumping the version, keep `pyproject.toml`, `src/chrome_cdp/__init__.py`, `CHANGELOG.md`, and `uv.lock` in sync (CI runs `uv sync --frozen`).
