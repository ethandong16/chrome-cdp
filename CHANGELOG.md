# Changelog

Notable changes to `chrome-cdp`. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.10.0] - 2026-12-17

### Added
- `chrome-cdp mcp --print-config CLIENT` and `--install CLIENT [--dry-run]` to emit or run MCP client registration commands (`opencode`, `claude`, `codex`, plus JSON snippets for `claude-desktop`, `cursor`, and `json`) with a resolved absolute CLI path and explicit mode flag.
- `chrome-cdp doctor` (text and `--json`) now reports the resolved `cli` path, whether it lies inside the default OS service `PATH`, and whether it runs from an ephemeral `uvx`/`pipx` cache.
- `chrome-cdp view` serves a token-protected viewer on `127.0.0.1` for watching and controlling a tab. `--open` opens the viewer in the default browser and `--json` prints connection details.
- `chrome-cdp handoff` and the native MCP tool `browser_handoff` wait for a person to press Done in the viewer. The default timeout is 300 seconds. Native MCP now has 12 tools and slim mode still has four.
- `chrome-cdp guide` prints the agent workflow. Both built-in MCP modes expose it through the `chrome-cdp://guide/core` resource and `chrome_cdp_workflow` prompt, with a summary in `initialize.instructions`.

### Changed
- Commands that require a running browser now suggest `chrome-cdp start` or `chrome-cdp open URL` when the instance is stopped.
- `doctor` and `state.tighten_permissions()` now cover the temporary `handoff.json` file.
- Release verification now generates and checks `SHA256SUMS`, so dry-run artifacts also include checksums.

### Fixed
- `net` and `browser_net` keep separate statuses and response bodies for repeated requests to the same URL. `--failed` no longer attributes an earlier failure to a successful retry.
- Primary clicks on a control now accept icons inside its associated label. Unrelated overlays still block the click.
- A console error seen during `expect` survives polling and is saved in `console.json` when the pipeline fails.
- `browser_act` validation in the native/slim MCP server now accepts `form`, `fill_form`, `drag`, `download`, and semantic `role`/`text` locators on supported actions instead of rejecting them before dispatch.
- `browser_snap` now includes the rendered `snapshot` text in `structuredContent` (and `outputSchema`) under MCP `2025-06-18`, so clients that surface `structuredContent` instead of `content[0].text` still receive the snapshot tree and `[eN]` refs.
- Linux Chrome discovery (`find_chrome()`) now falls back to standard absolute paths (`/usr/bin/...`, `/usr/local/bin/...`, `/snap/bin/chromium`, `/opt/...`, `~/.local/bin/...`) when launched under a stripped service `PATH`.
- `mcp --devtools` now explains in its missing-`npx` error that background services such as `systemd` and `launchd` do not inherit shell `PATH`.
- The viewer skips reverse DNS lookup when binding to loopback, avoiding startup delays on macOS.

## [0.9.0] - 2026-12-15

### Added
- Isolated login promotion via `login --isolated` and `login --save`: isolated logins leave the persistent profile untouched, store a private pending snapshot, and append a non-secret `! login-detected` reminder to CLI/MCP snapshot output; after user confirmation (`[y/N]` or `--yes`) cookies are merged through CDP into the global `default` profile with rollback on partial failure. Saved session-only cookies persist in a private `0600` state file and are restored on start.
- Mouse and touch drag via `chrome-cdp drag` (`browser_act drag` and `run` `drag` steps), plus touch swipe scrolling via `scroll --touch` using CDP touch events; drag accepts ref/selector/coordinate endpoints, configurable steps/duration, and touch mode.
- File downloads: `click` and other actions save downloads to the instance `downloads/` directory (or `CHROME_CDP_DOWNLOAD_DIR`) and report the completed path; `chrome-cdp download` (`browser_act download` and `run` `download` steps) triggers a target and waits for a completed download with optional `--out DIR` and timeout.
- Network response bodies: `net --body` includes inline responses truncated to `--max-chars`, `--out DIR` writes full bodies to disk and returns paths, persisted fetch/XHR bodies are read from page hooks, and live CDP `Network.getResponseBody` data is captured for matching requests; `browser_net` exposes `body`, `out`, and `max_chars`.
- `run` and MCP `browser_run` gain an `expect` step supporting text, selector/count/visibility/value, URL/title, JS predicates, console-error and failed-network checks, plus optional polling timeout.
- `run --artifacts DIR` (and MCP `browser_run` `artifacts`) writes failure evidence on a failed pipeline: `failure.png`, `failure.snap.txt`, `console.json`, `net.json`, and `report.json`, returning their paths in the JSON report.
- Semantic locator fallback for click, fill, hover, select, drag, and download via `--role` / `--text` (or `role` / `text` in MCP and pipeline), resolved from a fresh transient accessibility tree when no ref/selector coordinate target is supplied.
- Form inspection and batch filling via `chrome-cdp form` and `chrome-cdp fill_form` (`browser_act` `form`/`fill_form`, and `run` steps): descriptors include label/name/id/type/value/options/required/disabled/read-only/visible/invalid/validation message, and batch fill matches label/name/id/placeholder across open shadow roots and same-origin frames, dispatching input/change events and reporting invalid fields with their validation messages.
- Isolated login promotion now also captures per-origin `localStorage`, `sessionStorage`, and IndexedDB snapshots (bounded per store), summarizes them without values in user confirmation, and restores them into the global `default` profile through a temporary same-origin page in the default browser context alongside cookie merging.
- Sensitive-value redaction in snapshots, diffs, JSON snapshots, form inspection, and `fill_form` results: credential-like fields (`password`/token/secret/auth/session/etc.) show `***` by default, with `--redact sensitive|all|off` (and `redact` in MCP/pipeline) for control.
- Infinite/lazy loading support: `scroll --until-end --max-steps N` repeats scrolling until scroll metrics stop changing, `scroll --load-more TEXT --max-steps N` clicks a visible load-more control repeatedly until it disappears, and `wait --stable --stable-ms N` waits for DOM content/dimensions to stop changing; exposed in pipeline and MCP scroll/wait actions.

### Changed
- Docs and security notes now describe the private `pending-login.json` and `session-cookies.json` state files used by explicit isolated login promotion.

## [0.8.0] - 2026-12-15

### Added
- Experimental Windows support for process lifecycle, locking, supervision, and CLI/MCP commands: `state.locked` uses `msvcrt.locking` on Windows (defaulting state to `%LOCALAPPDATA%\chrome-cdp`), Chrome discovery searches `PATH` (`PATHEXT`) and standard Windows install directories, process liveness/ownership/RSS use Win32 `OpenProcess` and PowerShell CIM (`Get-CimInstance Win32_Process`) with quoted `--user-data-dir=` matching, `stop` uses `taskkill /T` (escalating to `/F /T`), `mcp --devtools` runs via `subprocess.run`, `doctor` handles Windows ACLs and file-version fallback, and CI now tests Python 3.10–3.13 plus live headless Chrome E2E on `windows-latest`.
- Ephemeral CDP `BrowserContext` isolation alongside the persistent default profile: `run --isolated` (and MCP `browser_run` with `isolated: true`) executes inside a temporary `BrowserContext` (`disposeOnDetach: true`) without touching persistent cookies, storage, or `active_target`, and disposes the context and temporary snapshot cache files on exit.
- Interactive isolated tabs via `open --isolated`, `tabs new --isolated`, and MCP `browser_open` / `browser_tabs`: `tabs ls` marks isolated tabs with `[isolated]` (and includes `isolated` and `browserContextId` in `--json` / MCP structured output), `tabs close` and `tabs prune` automatically dispose an isolated `BrowserContext` when its last page tab closes, and `tabs prune --isolated` clears all isolated tabs and empty isolated contexts.
- `--on-dialog accept|dismiss` and `--dialog-prompt TEXT` flags on `fill` and `press` (plus `browser_act` and `browser_run` steps).
- `>>>` open Shadow DOM piercing in `shot --selector` and `text --markdown --selector`, and same-origin iframe offset plus `cursor: pointer` fallback handling in `shot --som`.
- Native file upload via `chrome-cdp upload` (`DOM.setFileInputFiles`, including hidden `<input type="file">` targets), `click --upload FILE...` (intercepting `Page.fileChooserOpened` via `Page.setInterceptFileChooserDialog`), `run` `upload` / `click.upload` steps, and MCP `browser_act` (`action="upload"` or `action="click"` with `files`).
- Network log filtering via `net --type TYPES` (comma-separated or repeatable, normalizing `xmlhttprequest`/`xhr` and `img`/`image`) and `net --match REGEX`, plus matching `type` and `match` parameters on MCP `browser_net`.
- `wait --network-idle` (tracking both live CDP `Network` events and `page_hooks.js` in-flight `fetch`/`XHR` counters across CLI invocations) and `scroll into-view --text TEXT` (`js/scroll_text.js`, supporting open Shadow DOM and same-origin iframes), across CLI, `run`, and MCP.
- `open --selector` and `open --max-depth` snapshot scoping across CLI, `run`, and MCP `browser_open`.
- `snap --find REGEX` searches the compressed AX snapshot with a case-insensitive regex and prints only matching lines plus two context lines per match, while still updating cached refs and the full diff baseline.

### Fixed
- Snapshot description diffs now render `old.description` under `(was: desc:...)`, and StaticText deduplication no longer drops short tokens such as `"No"` or `"on"` when they match inside longer words of an ancestor name.
- Out-of-process iframe AX tree stitching now filters `Target.getTargets` iframes by `browserContextId` and iteratively verifies `DOM.getFrameOwner` ancestry so foreign tabs cannot leak into `--isolated` snapshots.
- `fill` now handles JavaScript dialogs opened while focusing or clearing an element via `send_or_event` instead of timing out.
- `FetchInterceptor` discards unused CDP continue, fulfill, and fail replies on long `--mock` sessions rather than retaining unread response entries in `CDPClient`.
- Native MCP `tools/call` now enforces top-level parameter types, enums, numeric/array bounds, and unknown fields (`-32602`) against each tool schema and aligns `browser_run` step schemas with `pipeline.py`.
- Concurrent `start --supervise` launches reuse an ownership-verified live supervised instance instead of failing when the losing launcher exits; running-instance mismatch warnings now cover `--user-agent`, `--extension`, `--extra-arg`, `--supervise`, `--auto-restart`, and `--max-memory`.
- `chrome-cdp --help` omits the internal `_supervise` subcommand while preserving internal dispatch, and `ls` aligns instance columns dynamically.
- Unhandled or delayed JavaScript dialogs (`alert`/`confirm`/`prompt`) are now auto-dismissed and cleared before subsequent commands so tabs never wedge, and `Page.downloadWillBegin` / `Browser.downloadWillBegin` events surface an explicit unsupported-download notice.
- `snap --selector` now extracts the full AX subtree beneath container elements instead of returning `(empty accessibility tree)`, same-origin `<iframe>` and `<frameset>` content is preserved in `snap` and `text`, collapsed `<select>` elements with >15 options are pruned to selected options, and `cursor: pointer` non-interactive icon containers receive `clickable` refs.
- `scroll into-view` centers target elements in the viewport to clear fixed bars, `open` without `--snap` invalidates cached snapshot refs with an actionable stale-ref error on `-32000`, and occlusion errors include parent selector context (`ancestor > tag`).
- `match_target()` matches all-digit hex target ID prefixes (such as `0467`) before raising an out-of-range tab index error, and `tabs new <url>` waits for the initial navigation to commit before returning.
- `open` surfaces `! http-status <code>: <url>` for HTTP 4xx/5xx main documents, `page_hooks.js` records failed resource loads (`img`/`script`/`link`), and `net` / `net --failed` includes navigation status entries.
- `doctor` probes the running instance's recorded `--port 0` port instead of defaulting to `9222`, `warn_if_mismatched()` ignores `--port 0`, MCP sessions emit mismatch warnings at most once, `open --timeout` / `wait --timeout` document `(seconds)`, `main()` exits cleanly on `BrokenPipeError`, `browser_act fill` hints `value` when passed `text`, `run_pipeline` reports the actual action name on step validation errors, and `require_running()` reports active supervisor restarts.

### Changed
- Split `browser.py` authentication (`auth.py`), diagnostics (`diagnostics.py`), input dispatch (`input_events.py`), and bundled JS helpers (`js/page_hooks.js`, `js/hit_test.js`) into focused modules while keeping backwards-compatible module re-exports.
- README comparison table now reflects `chrome-devtools-mcp`'s opt-in network mocks and Chrome 144+ `--autoConnect` takeover, and Playwright MCP's `browser_find` search without diffs.

## [0.7.0] - 2026-12-13

### Added
- `chrome-cdp run --mock PATH` intercepts network requests via CDP `Fetch` on the driven page session, supporting `request` (fulfill or modify/continue), `response` (override status, headers, or body), and `fail` (`Fetch.failRequest`) phases from a JSON rule array or URL-pattern map.
- Native MCP server now negotiates protocol version `2025-06-18` in `initialize` (falling back to `2025-03-26`) and adds `outputSchema` and `structuredContent` alongside `content` for `browser_snap` (metadata only, without repeating full snapshot text), `browser_tabs`, and `browser_run` alongside `browser_console` and `browser_net`. `--slim` omits `outputSchema` and `structuredContent` to preserve its compact schema size.

### Fixed
- Tab close and activate now retry with PUT when newer Chrome builds reject GET on `/json/close` and `/json/activate` with 405, and `tabs prune` reports a close failure and exits 1 instead of claiming success.
- `start --attach <port>` now treats a digits-only argument as a port on the loopback bind (`http://127.0.0.1:<port>`) and rejects out-of-range ports (including `0`) at parse time instead of interpreting the port number as a hostname.

### Changed
- The repository now publishes `AGENTS.md`, the instructions AI coding agents follow for this project, and `.gitignore` no longer excludes it.
- `README.md`, `SECURITY.md`, and `docs/integration.md` now state that `--attach` discovers an endpoint over HTTP, that a `ws://` argument is shorthand for discovery at the same host and port with the path and query dropped, and that a hosted browser-level `wss://` URL belongs to a direct CDP client such as Playwright. The SSH guide shows the local attach command instead of only naming the address.

## [0.6.3] - 2026-12-10

### Fixed
- README badges, the demo image, and the LICENSE, SECURITY.md, and docs/integration.md links now use absolute GitHub URLs, so the PyPI long description renders the demo GIF and resolves those links instead of pointing at paths under pypi.org.

## [0.6.2] - 2026-12-10

### Added
- MCP clients that negotiate protocol version 2025-06-18 or later receive `outputSchema` on `browser_console` and `browser_net` plus a `structuredContent` payload alongside the text content. Older clients keep the text-only result, and the negotiated version is recorded during `initialize`.
- The release workflow accepts a `dry_run` input that runs verification and the build without creating a GitHub Release or publishing to PyPI.
- `scripts/demo.sh` runs a reproducible walkthrough against the local fixtures with an isolated profile, and `scripts/render_demo_gif.py` turns its transcript into the animated `docs/demo.gif` used by the README.

### Fixed
- `run` pipelines now reject unknown step options instead of silently ignoring them, so a typo such as `selctor` fails with the step index, action, and offending name.
- `--attach` now prints a warning on stderr when the endpoint host is not loopback, because CDP has no authentication and plain HTTP sends every command in clear text.
- The E2E suite reports the failing stage name and command, so a failure points at one phase of the workflow instead of a single monolithic assertion.
- The tabs pruning E2E case creates several blank tabs and prunes with `--blank-only`, so it no longer depends on which tab Chrome left active.

### Changed
- The `--slim` MCP server now uses a compact `browser_run` step schema and omits per-parameter descriptions. The slim tool list drops from 10,758 to 3,335 characters while keeping action-key, value-shape, and unknown-option validation; `--native` is unchanged.
- `README.md` and `SECURITY.md` now state the closed shadow root, 24-frame/4-level iframe stitching, and Windows limitations, and describe the `--attach` warning and its trust boundary.
- The coverage floor rises from 70 to 75 percent. Supervisor coverage goes from 57 to 86 percent and `browser.py` from 66 to 72 percent through new unit tests for restart, cookie restore, hover, fill, press, select, scroll, wait, and text paths.
- The README opens with CI, PyPI, Python, and license badges, a quick start, and a capability matrix, and every quoted payload number names the benchmark script that produces it. The demo script is smoke-tested in CI so the GIF cannot drift silently.
- PyPI metadata names agent-oriented keywords (`mcp-server`, `ai-agents`, `browser-automation`, `agent-tools`, `llm`), points Homepage at PyPI, and adds a Documentation URL. The deprecated MIT license classifier is omitted because `license = "MIT"` already emits `License-Expression: MIT`.

## [0.6.1] - 2026-12-09

### Fixed
- Snapshots now stitch accessibility trees from out-of-process (cross-origin) iframes by attaching to iframe targets, fetching their AX trees through flattened sessions, and placing child nodes under the owning `<iframe>` node. Attached sessions are detached on every path.
- The cross-origin E2E fixture uses a threaded HTTP server, so an idle Chrome preconnect socket can no longer deadlock test teardown.

### Changed
- The test suite is now type-checked by `mypy` alongside `src/chrome_cdp`. All 44 pre-existing errors were fixed with typed mocks, boundary casts, and real-module patching; no `# type: ignore` comments or config relaxations were added.

## [0.6.0] - 2026-12-09

### Added
- `hover` page command moves a real `mouseMoved` event over a ref, CSS selector, or `--xy` point and prints the usual diff, so hover menus and tooltips can be opened before the next action.
- `console` page command merges `console.*` calls, page exceptions, and log entries, with `-n` and `--wait-ms` limits.
- `net` page command merges resource timings with live fetch/XHR events, with `--failed`, `-n`, and `--wait-ms` filters.
- Native MCP server gains `browser_console` and `browser_net` diagnostics tools (11 tools total); `browser_act` accepts `hover`, and `run` pipelines accept `hover` steps.

### Changed
- CI now runs `benchmarks/local_fixtures.py --check` against deterministic local fixtures to catch snapshot or diff token-ratio regressions.

## [0.5.0] - 2026-12-09

### Added
- Exit status semantics for readiness checks: `status` returns 1 when the instance is stopped, stale, or unreachable; `url` returns 1 when it is not running; and `doctor` returns 1 when any check fails. `--json` output is still printed before the non-zero exit.
- `doctor` now checks every state file for `0600` mode and reports the MCP backend state, including whether `CHROME_CDP_MCP_BIN` is executable and whether `npx` is available for `--devtools`.
- `status`, `url`, and `doctor` exit-code behavior, `start --console --attach` rejection, and MCP lazy launching are documented in `README.md` and `docs/integration.md`.
- Auth-gate detection: `open` and `snap` append `! auth-required (confidence): reason` for main-document 401/403 responses, login/SSO redirects, and visible password or one-time-code forms.
- Session-only cookie preservation: `login`, `restart`, and supervisor restarts capture session cookies in memory and restore them after Chrome restarts, so SSO sessions such as CAS survive the headed-to-headless switch. `login --keep-headed` resumes in a headed window.
- `--attach [URL]` reuses an existing CDP endpoint without launching, supervising, stopping, or reading the profile of the external browser.
- JSON-RPC 2.0 compliance in the native MCP server: notifications never receive responses, unknown tools and invalid parameters return `-32602`, `initialize` negotiates the supported protocol version, and tool input schemas set `additionalProperties: false` with a concrete `browser_run` step schema.

### Fixed
- `start --console --attach` now fails with status 1 and a message explaining that an attached browser owns its own process, instead of attempting to supervise an external Chrome.
- The stdio MCP server now starts Chrome lazily on the first browser tool call and routes `--supervise`, `--auto-restart`, and `--max-memory` to a detached supervisor, so MCP launches use the same lifecycle guarantees as the CLI.
- `doctor` no longer passes when state files are readable by group or others, and reports an unusable `CHROME_CDP_MCP_BIN` as a failed check.
- Updated the OpenCode MCP client example in `docs/integration.md` to the V2 `mcp.servers` config shape, and documented the `opencode mcp add` command and the absolute-path workaround when OpenCode cannot find `chrome-cdp` on its `PATH`.
- `tabs --json ls` and `tabs --all ls` no longer lose the parent-level flags to subparser defaults.
- WebSocket reads and writes that time out mid-frame now close the connection instead of leaving a desynchronized stream, and RFC 6455 frame validation rejects reserved bits, masked server frames, oversized payloads, and malformed control frames.
- `CDPClient` prunes stale pending responses, consumes buffered interrupt events in `send_or_event`, and no longer double-delivers dialog events.
- Session cookie capture and reinjection wrap connection errors in `SessionCookieError` and retry cookies individually when a batch `Storage.setCookies` call fails.
- Host classification in URL normalization now uses `urllib.parse` and `ipaddress`, so hostnames such as `localhost.evil.com` are no longer downgraded to `http://`.
- Process helpers reject `pid <= 1`, `State.load` validates field types and ranges, state directories are created and tightened to `0700` at every level, and `CHROME_CDP_HOME` and `--profile` are resolved to absolute paths.
- The supervisor probes the CDP endpoint for hung Chrome instances, stops the process group and waits for port release before restarting, and only removes `state.json` under the state lock when the recorded PIDs still match.
- IPv6 `--bind` literals lose the bracket form before being passed to Chrome, and address families are resolved with `ipaddress` and `getaddrinfo`.
- Snapshot refs are preserved across actions by matching `backend_node_id`, diffs include `description` changes, and full DOM replacement on the same URL now triggers the full-snapshot fallback.
- `click` and `fill` validate viewport bounds and occlusion before dispatching input, `fill`, `press`, and `open` can handle page dialogs, and pipeline steps mark unhandled dialogs as failures instead of hanging later steps.
- `open(networkidle)` removes its temporary network listener, `parse_key_chord` handles uppercase and `Shift` chords correctly, and `text --selector` pierces open Shadow DOM like `snap --selector`.
- Auth query parameters match exact keys through `parse_qs`, benign `http` to `https` redirects are ignored, and main-document network status is filtered by `frameId`.
- `vision_detect.js` replaces substring WebGL heuristics with token matching, `text_markdown.js` emits valid table separators and nested list indents, and `auth_probe.js` traverses Shadow DOM and same-origin iframes for password and one-time-code fields.
- Set-of-Marks overlays respect a total mark budget, deduplicate overlapping boxes, filter passive `[tabindex]` wrappers, and clean up safely.

### Changed
- CI now tests Python 3.11, runs `ruff format --check`, pins read-only permissions with cancellation for superseded runs, and gives every job a timeout.
- The CI and release build checks now derive the expected asset list from `src/chrome_cdp/js/*.js`, verify `py.typed` and every JS file in both the wheel and sdist, assert that runtime dependencies stay empty, and run a clean-venv install smoke test.
- The E2E job uses the runner's pre-installed Chrome so sandboxing works under Ubuntu 24.04 user-namespace restrictions.
- Releases verify the tag against `pyproject.toml`, `src/chrome_cdp/__init__.py`, and `CHANGELOG.md`, build distributions once, share them between the GitHub Release and PyPI jobs as artifacts, and publish `SHA256SUMS` plus a build provenance attestation.
- Added a weekly Dependabot configuration for GitHub Actions and uv dependencies, and updated the workflow actions to `checkout@v7`, `upload-artifact@v7`, `download-artifact@v8`, `attest-build-provenance@v4`, `action-gh-release@v3`, and a pinned `gh-action-pypi-publish@v1.14.3`.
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
