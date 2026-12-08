# Changelog

Notable changes to `chrome-cdp`. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Exit status semantics for readiness checks: `status` returns 1 when the instance is stopped, stale, or unreachable; `url` returns 1 when it is not running; and `doctor` returns 1 when any check fails. `--json` output is still printed before the non-zero exit.
- `doctor` now checks every state file for `0600` mode and reports the MCP backend state, including whether `CHROME_CDP_MCP_BIN` is executable and whether `npx` is available for `--devtools`.
- `status`, `url`, and `doctor` exit-code behavior, `start --console --attach` rejection, and MCP lazy launching are documented in `README.md` and `docs/integration.md`.
- Auth-gate detection: `open` and `snap` append `! auth-required (confidence): reason` for main-document 401/403 responses, login/SSO redirects, and visible password or one-time-code forms.
- Session-only cookie preservation: `login`, `restart`, and supervisor restarts capture session cookies in memory and restore them after Chrome restarts, so SSO sessions such as CAS survive the headed-to-headless switch. `login --keep-headed` resumes in a headed window.
- `--attach [URL]` reuses an existing CDP endpoint without launching, supervising, stopping, or reading the profile of the external browser.

### Fixed
- `start --console --attach` now fails with status 1 and a message explaining that an attached browser owns its own process, instead of attempting to supervise an external Chrome.
- The stdio MCP server now starts Chrome lazily on the first browser tool call and routes `--supervise`, `--auto-restart`, and `--max-memory` to a detached supervisor, so MCP launches use the same lifecycle guarantees as the CLI.
- `doctor` no longer passes when state files are readable by group or others, and reports an unusable `CHROME_CDP_MCP_BIN` as a failed check.
- Updated the OpenCode MCP client example in `docs/integration.md` to the V2 `mcp.servers` config shape, and documented the `opencode mcp add` command and the absolute-path workaround when OpenCode cannot find `chrome-cdp` on its `PATH`.

### Changed
- CI now tests Python 3.11, runs `ruff format --check`, pins read-only permissions with cancellation for superseded runs, and gives every job a timeout.
- The CI and release build checks now derive the expected asset list from `src/chrome_cdp/js/*.js`, verify `py.typed` and every JS file in both the wheel and sdist, assert that runtime dependencies stay empty, and run a clean-venv install smoke test.
- Releases verify the tag against `pyproject.toml`, `src/chrome_cdp/__init__.py`, and `CHANGELOG.md`, build distributions once, share them between the GitHub Release and PyPI jobs as artifacts, and publish `SHA256SUMS` plus a build provenance attestation.
- Added a weekly Dependabot configuration for GitHub Actions and uv dependencies.
- `benchmarks/compare.py` checks for a browser before starting, supports `--rounds` and `--warmup`, and reports median round values. `benchmarks/real_sites.py` checks that the benchmark instance is running, clears the snapshot cache between rounds, and supports `--json` stdout output. `scripts/smoke_test.py` accepts `--url`, `--endpoint`, and `--out` and prints an actionable error when it cannot connect.

## [0.4.0] - 2026-12-07

### Added
- Named multi-instance management: `start [name]`, `--name`, `CHROME_CDP_NAME`, `ls` (`list`) showing PID, endpoint, mode, RSS memory, tab count, and uptime, `stop --all`, and `rm <name> [--force]`.
- Headed login takeover: `chrome-cdp login [url]` opens a visible window on the same profile for manual login or 2FA, then resumes headless when closed (`--no-resume` leaves the instance stopped).
- Process supervisor: `--console` foreground mode and detached `--supervise` daemon with crash auto-restart exponential backoff (`--auto-restart`), process-group RSS memory watchdog (`--max-memory MB`), and periodic copy-truncate log rotation.
- Tab management: `tabs [ls|new|focus|close|prune]` with `--keep`, `--blank-only`, `--duplicates`, `--match`, and `--dry-run`.
- Explicit launch flags: `--gpu` / `--no-gpu`, `--headless`, `--extension` (repeatable), `--proxy`, `--viewport`, `--user-agent`, and `--extra-arg`.
- Pure-Python CDP browser runtime with zero Node.js dependencies:
  - RFC 6455 WebSocket + CDP client (`chrome_cdp.cdp`) with dialog-interrupt handling (`send_or_event`).
  - Compressed AX tree snapshots with `[eN]` refs, isolated full-tree diff baselines (so filtered `snap -i` or `--selector` calls do not overwrite the diff baseline), and incremental diffs after actions.
  - Non-ARIA clickable refs: `snap` inspects `DOMSnapshot` computed `cursor: pointer` styles so clickable `<div>` and `<span>` elements without ARIA roles receive `[eN] clickable` refs.
  - Bundled browser JS helpers (`chrome_cdp/js/*.js`) for `<canvas>`, WebGL, complex `<svg>`, and cross-origin `<iframe>` detection, temporary Set-of-Marks (`shot --som`) overlays with `[mN]`/`[cN]` refs, and Markdown extraction.
  - Page CLI commands: `open`, `snap`, `click` (with `--on-dialog accept|dismiss`), `fill` (with `--append` and `--delay-ms`), `press`, `select`, `scroll`, `wait`, `eval`, `text` (`--markdown`), `shot` (`--som`), and sequential JSON `run` batches; selectors support `>>>` open Shadow DOM piercing.
  - Native zero-Node stdio MCP server: `mcp --native` (9 tools) and `mcp --slim` (4 tools), falling back to `--native` when `npx` and `CHROME_CDP_MCP_BIN` are absent, plus `--devtools` to bridge `chrome-devtools-mcp`.
- Opt-in live headless Chrome E2E test suite (`CHROME_CDP_E2E=1`), CI E2E/JS-check/wheel-asset jobs, and reproducible benchmark scripts `benchmarks/compare.py` and `benchmarks/real_sites.py`.

### Fixed
- `restart` and `stop` now wait for process-group exit and TCP port release before relaunching Chrome.
- `port_available()` now sets `SO_REUSEADDR` so `TIME_WAIT` sockets after a recent disconnect do not trigger false "port in use" failures on immediate restarts.
- `snap()`, `_after_action()`, `text()`, `wait --text`, `vision_detect.js`, and `som_inject.js` now traverse child iframes, stitching child AX subtrees under their owning `<iframe>` and recursing into same-origin `iframe.contentDocument`.
- `open --snap` now briefly settles (up to 1.5s) when a client-side rendered SPA initially reports an empty accessibility tree after `loadEventFired`.
- `login` now notes when session-only cookies (such as CAS SSO) expire on headless restart.
- Local CDP HTTP probes now bypass `HTTP_PROXY` and `ALL_PROXY` via `urllib.request.ProxyHandler({})`.
- `restart` now preserves prior launch options recorded in `state.json` unless overridden on the CLI.
- `--port 0` now passes `--remote-debugging-port=0` to Chrome and reads `<profile>/DevToolsActivePort` instead of probing a free port ahead of launch.
- Added runtime copy-truncate log rotation, backward-chunk streaming `tail_lines`, and inode/truncation-aware `logs -f`.
- `owns_process()` now matches `--user-data-dir=` at exact argument boundaries (supporting spaces in paths and preventing prefix collisions); reuse mismatch checks normalize paths with `Path.resolve()`.
- `doctor` now verifies `CHROME_CDP_MCP_BIN` is executable and checks state directory permissions.
- `stop` now distinguishes exited stale PIDs and PIDs reused by unrelated processes instead of printing `stopped`.
- Removed hardcoded `--disable-gpu` and `--disable-extensions` flags when explicitly enabled.

### Changed
- Split the CLI into a `chrome_cdp.cli` package (`common`, `lifecycle`, `supervisor`, `tabs`, `page`, `mcp_cmd`) alongside `targets`, `pipeline`, and `js/` asset files.

## [0.3.0] - 2026-12-06

### Added
- macOS support: Chrome, Chromium, Brave, and Edge `.app` bundle lookup, plus `ps` fallbacks for process ownership and zombie checks when `/proc` is absent.
- `restart`, `logs` (`-n`, `-f`), and `doctor` (`--json`) subcommands.
- `status --json` and `url --ws` options.
- MCP options: pinned `chrome-devtools-mcp@1.15.0` default, `--mcp-package` / `CHROME_CDP_MCP_PACKAGE`, offline `CHROME_CDP_MCP_BIN`, `--usage-statistics` / `--performance-crux`, and `--` argument forwarding.
- Log rotation (`chrome.log` to `chrome.log.1` at 5 MiB) and owner-only permissions (`0700` state directory, `0600` state, lock, and log files).
- MIT license, GitHub Actions CI and release workflows, `CONTRIBUTING.md`, `SECURITY.md`, and updated documentation.

### Changed
- Removed the unused `playwright` dependency; `chrome-cdp` now has zero runtime dependencies and supports Python 3.10+.
- Changed file locking from fail-fast non-blocking to blocking with a timeout, so concurrent `start` and `mcp` calls wait and share one browser.
- Made `--console` acquire the state lock and refuse to overwrite a running instance.
- Added a stderr warning when reusing an existing server whose settings differ from explicit CLI flags.

### Fixed
- Fixed health checks and `endpoint_url` formatting for custom `--bind` addresses, wildcard binds (`0.0.0.0`, `::`), and IPv6 literals.
- Aligned `status` output columns and removed an unused import.

## [0.2.0] - 2026-12-06

### Added
- `chrome-cdp mcp` stdio bridge for `chrome-devtools-mcp`.
- Integration guide for Playwright, Puppeteer, MCP, SSH tunnels, systemd, and multiple instances.

## [0.1.0] - 2026-12-05

### Added
- Initial release with `start`, `stop`, `status`, and `url` for a background headless Chrome over CDP.
