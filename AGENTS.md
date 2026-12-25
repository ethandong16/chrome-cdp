# AGENTS.md

Repository instructions for AI coding agents working on `chrome-cdp`.

## Language

- The publishing language of this repository is **English**.
- Write all repository content in English: code comments, docstrings, identifiers, CLI help, error messages, logs, test descriptions, documentation, `CHANGELOG.md`, commit messages, pull requests, issues, and release notes.
- Include non-English text only inside test fixtures that explicitly test Unicode handling.
- Match the user’s language (English or Chinese) in conversation.

## Scope and restraint

- Keep `chrome-cdp` focused on three responsibilities: local Chrome lifecycle management and supervision, a low-token browser CLI, and a zero-Node stdio Model Context Protocol (MCP) server.
- **Keep zero third-party runtime dependencies:** leave `dependencies = []` in `pyproject.toml` (Python 3.10 or later standard library only). Never require Node.js, Playwright, or Pillow at runtime.
- Don’t add unrequested subcommands, CLI options, MCP tools, or speculative abstractions. Keep `mcp --slim` minimal.
- `run` pipelines accept fixed JSON step schemas only. Never execute arbitrary local code (no `exec` or `eval` on local scripts).
- Ask before changing public CLI or MCP contracts, security defaults, or large multi-module areas (roughly 200 or more lines).

## Security and platform invariants

- Keep the default bind address on loopback (`127.0.0.1`) and keep Chrome’s sandbox enabled (never pass `--no-sandbox` by default).
- On Linux and macOS, enforce mode `0700` on state directories and mode `0600` on state, log, lock, and cache files (`state.json`, `lock`, `chrome.log`, `supervisor.log`, `active_target`, `cache/*.json`). On Windows, preserve inherited NTFS permissions and report unsafe grants in `doctor`.
- Bypass `HTTP_PROXY` and `ALL_PROXY` for local Chrome DevTools Protocol (CDP) HTTP probes.
- Verify exact `--user-data-dir=` (and supervisor `--name`) argument boundaries before signaling a process ID (PID). Never signal an unverified or reused PID.
- Never commit secrets, cookies, `chrome-profile/`, or tokens, and never point tests or benchmarks at a user’s personal browser profile.
- Support **Linux, macOS, and Windows** on Python 3.10 through 3.13. Provide a fallback for other platforms (or document the limitation explicitly) whenever using `/proc` or platform-specific APIs.

## Architecture and key invariants

- Keep CLI handlers split across modules under `src/chrome_cdp/cli/`. Avoid growing single files into monoliths.
- Put nontrivial browser scripts in `src/chrome_cdp/js/*.js` rather than large inline Python strings.
- Preserve snapshot and diff semantics: filtered snapshots (`snap -i`, `--selector`, `--max-depth`) update the reference map without overwriting the full diff baseline.
- Always remove temporary DOM overlays (such as `shot --som`) inside a `finally` block.
- Serialize state mutations with `state.locked` (`flock` on POSIX and `msvcrt.locking` on Windows). Wait for the process group or tree to exit and the port to become available before restarting Chrome.

## Code quality and error handling

- Don’t silence errors with broad `except` blocks or blanket `contextlib.suppress`. Suppress only specific, expected cleanup failures (such as releasing a CDP object or removing a missing file).
- Write actionable CLI errors to standard error with a consistent nonzero exit status, stating what failed and what to check or run next.
- Don’t add `# noqa`, `# type: ignore`, or skipped tests merely to pass checks. If strictly unavoidable, add a brief comment explaining why.
- Follow `pyproject.toml` formatting, `ruff` lint rules, and `mypy --strict` checks covering both `src/chrome_cdp` and `tests`.

## Verification and testing

Run the checks that match your changes before reporting completion:

- Always for Python changes:
  - `uv run ruff check .`
  - `uv run ruff format --check .`
  - `uv run mypy`
  - `uv run mypy --platform win32`
  - `uv run pytest`
- If `src/chrome_cdp/js/*.js` or packaging changed:
  - `node --check src/chrome_cdp/js/*.js`
  - `uv build` (verify that bundled JavaScript assets exist inside `dist/*.whl`)
- If CDP, browser actions, or process lifecycle changed:
  - `CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v` (when Chrome is available; report explicitly if skipped).
- Add a regression test covering the broken path for every bug fix. Never fabricate verification results.

## Documentation style

- Follow the Apple Style Guide for plain, direct, task-oriented technical English. Use active voice, sentence-style headings, and consistent terminology. Avoid marketing hype (such as “blazing fast,” “game-changing,” or “seamless”), Latin abbreviations (`e.g.`, `i.e.`, `etc.`), unnecessary em dashes, and emojis.
- Never claim performance or token-reduction numbers without a reproducible script under `benchmarks/`.
- When user-facing behavior or security surfaces change, update the relevant documentation (`README.md`, `docs/integration.md`, `SECURITY.md`) and the `[Unreleased]` section of `CHANGELOG.md` in the same change.

## Git and releases

- Use small, single-purpose commits in English with Conventional Commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `bench:`, `chore:`). Explain why in the commit body when nonobvious.
- Never commit, push, tag, amend pushed commits, or force-push unless the user explicitly asks.
- Leave unrelated uncommitted files untouched.
- When bumping the version, keep `pyproject.toml`, `src/chrome_cdp/__init__.py`, `CHANGELOG.md`, and `uv.lock` in sync (CI runs `uv sync --frozen`).
