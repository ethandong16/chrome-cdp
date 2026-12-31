# Changelog

Notable changes to `chrome-cdp`. This changelog follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.12.2] - 2027-01-01

### Changed
- Snapshot capture reads the accessibility tree and pointer styles together. For a CSS selector, it requests the selected subtree when Chrome can return it in full. Filtered snapshots still preserve the full diff baseline.
- Actions skip unnecessary snapshot cache reads. `snap --find` formats each node once.
- Browser commands check for pending dialogs without waiting on an idle connection. Actions still wait for delayed dialogs and downloads.
- The live viewer acknowledges each frame as it arrives and keeps the latest frame available to viewers.

### Fixed
- A dismissed dialog no longer interrupts the next click or key press.
- If a page navigates during snapshot capture, `chrome-cdp` discards the incomplete result to keep data from different pages out of the same snapshot.
- With `--auto-restart`, the supervisor retries cleanup after a crash. A background supervisor also avoids a long wait for the instance lock during shutdown.
- On Linux and macOS, `chrome-cdp` reaps exited Chrome child processes and rechecks whether a process is running when `ps` returns no status.

## [0.12.1] - 2026-12-28

### Fixed
- After you click **Done**, the temporary viewer for `chrome-cdp handoff` and `browser_handoff` keeps the completion message visible and stops polling the server. A viewer started with `chrome-cdp view` stays live for later handoffs.
- On Windows, PowerShell probes in `doctor` and fallback process queries load only built-in PowerShell modules, preventing timeouts when third-party modules are installed.

## [0.12.0] - 2026-12-28

### Added
- Include read-only, destructive, idempotent, and open-world hints for each tool in native and slim MCP `tools/list` responses.
- Run OpenSSF Scorecard on the default branch and publish the results to GitHub code scanning and the Scorecard API.
- Publish the native MCP server to the official MCP Registry after a successful PyPI release through Trusted Publishing.
- Use `--attach` with Chrome’s remote debugging server, a profile directory containing `DevToolsActivePort`, or a browser WebSocket URL (`ws://` or `wss://`). Native and slim MCP sessions reuse the approved browser connection. When Chrome issues a local approval token, the CLI caches it for the same loopback port until you run `stop`.
- Capture a single element with `shot --ref e4` or the `ref` option in `browser_shot` and `run` screenshot steps. The output filename determines the format unless you specify one. JPEG and WebP quality must be an integer from 0 through 100.

### Changed
- When a page replaces a control without changing its URL, actions reuse the reference if exactly one control has the same role and accessible name. If several controls match, the error lists their references.
- When the center of a control is covered or a link wraps across lines, `click`, `fill`, and `drag` look for an exposed point on the control.
- If you haven’t selected a tab, the CLI prefers web pages over extensions and browser settings. The DevTools MCP bridge passes browser WebSocket URLs to `--wsEndpoint`.
- `status`, `ls`, `doctor`, and connection warnings mask credentials and query strings in attachment URLs. The `url` command still prints the full endpoint.

## [0.11.0] - 2026-12-25

### Changed
- Windows is now a supported platform. The [integration guide](docs/integration.md#windows) explains how to run a supervised browser at sign-in with Task Scheduler.
- Windows process queries use native APIs for command lines, process trees, and memory. PowerShell CIM remains a fallback for command-line and memory queries.
- On Windows, `doctor` reads browser version metadata without starting the browser. It warns about broad NTFS permissions or unreadable access control lists and exits with status 1.
- Updated the development tools to mypy 2.5.0 and Ruff 0.17.8 and the GitHub release action to 3.0.6.

### Fixed
- When you run `chrome-cdp` from PowerShell 7, Windows PowerShell can load its own modules for `doctor` and fallback process queries.
- `stop` now cancels a foreground supervisor’s pending restart. Detached supervisors preserve extra browser flags without duplicating `CHROME_CDP_ARGS`.
- If the CLI can’t save `state.json` during startup, it stops the browser it launched and reports the file error.
- The live viewer returns HTTP 403 reliably on Windows when it rejects a POST request with an invalid origin or token.
- Windows shutdown waits for browser descendants, handles localized `taskkill` output, and checks quoted profile paths and instance names before signaling a process. `rm --force` handles unresponsive browsers, transient file locks, and profile files with paths longer than 260 characters.
- Browser discovery checks per-user Chrome installations before system-wide Edge installations on Windows.
- MCP configuration detects temporary `uvx` executables when you set `UV_CACHE_DIR`.

## [0.10.1] - 2026-12-19

### Changed
- Updated documentation, CLI help text, and the package description to follow the Apple Style Guide.
- `ViewerSession` caches its Chrome DevTools Protocol connection across requests, streams live JPEG frames over `/api/stream` using `Page.startScreencast` with `/api/frame` polling as a fallback, and supports mouse drag (`mousedown`, `mousemove`, `mouseup`), coalesced wheel scrolling, keyboard shortcuts, and clipboard paste in `viewer.js`.
- `open_viewer_url()` launches the viewer in a detached standalone window without blocking or inheriting stdio pipes, `notify_handoff()` sends a detached desktop notification without exposing the viewer token URL, and `run_handoff()` brings headed tabs to the front.
- `browser_handoff` in native MCP mode now defaults to a 150-second timeout, runs on a background worker thread so `ping` and `notifications/cancelled` are handled immediately, and emits `notifications/progress` updates when the client provides `progressToken`.

## [0.10.0] - 2026-12-17

### Added
- `chrome-cdp mcp --print-config CLIENT` and `--install CLIENT [--dry-run]` print or run Model Context Protocol (MCP) client registration commands (`opencode`, `claude`, and `codex`) and JSON configurations (`claude-desktop`, `cursor`, and `json`) with a resolved absolute CLI path and an explicit mode flag.
- `chrome-cdp doctor` (text and `--json`) reports the resolved `cli` path, whether it resides on the default operating system service `PATH`, and whether it runs from an ephemeral `uvx` or `pipx` cache.
- `chrome-cdp view` serves a token-protected live viewer on `127.0.0.1` for watching and controlling a tab. `--open` opens the viewer in the default browser, and `--json` prints connection details.
- `chrome-cdp handoff` and the native MCP tool `browser_handoff` wait for someone to click Done in the viewer, with a 300-second default timeout. Native MCP now provides 12 tools, and slim mode continues to provide four.
- `chrome-cdp guide` prints the agent workflow. Both built-in MCP modes expose the same guide as the `chrome-cdp://guide/core` resource and the `chrome_cdp_workflow` prompt, with a summary in `initialize.instructions`.

### Changed
- Commands that require a running browser now suggest running `chrome-cdp start` or `chrome-cdp open URL` when the instance is stopped.
- `doctor` and `state.tighten_permissions()` now cover the temporary `handoff.json` file.
- Release verification now generates and verifies `SHA256SUMS`, so dry-run artifacts also include checksums.

### Fixed
- `net` and `browser_net` keep separate statuses and response bodies for repeated requests to the same URL. `--failed` no longer attributes an earlier failure to a successful retry.
- Primary clicks on a control now accept icons inside its associated label. Unrelated overlays still block the click.
- Console errors observed during `expect` now survive polling and are saved in `console.json` when a pipeline fails.
- `browser_act` validation in the native and slim MCP servers now accepts `form`, `fill_form`, `drag`, `download`, and semantic `role` and `text` locators on supported actions instead of rejecting them before dispatch.
- `browser_snap` now includes the rendered `snapshot` text in `structuredContent` (and `outputSchema`) under MCP `2025-06-18`, so clients that read `structuredContent` instead of `content[0].text` still receive the snapshot tree and `[eN]` references.
- Linux Chrome discovery (`find_chrome()`) now falls back to standard absolute paths (`/usr/bin/...`, `/usr/local/bin/...`, `/snap/bin/chromium`, `/opt/...`, and `~/.local/bin/...`) when launched under a stripped service `PATH`.
- `mcp --devtools` now explains in its missing-`npx` error that background services such as `systemd` and `launchd` don’t inherit your shell `PATH`.
- The live viewer skips reverse DNS lookup when binding to loopback, avoiding startup delays on macOS.

## [0.9.0] - 2026-12-15

### Added
- Isolated sign-in promotion with `login --isolated` and `login --save`: isolated sign-ins leave the persistent profile untouched, store a private pending snapshot, and append a nonsecret `! login-detected` reminder to CLI and MCP snapshot output. After confirmation (`[y/N]` or `--yes`), cookies merge through the Chrome DevTools Protocol (CDP) into the managed `default` profile with rollback on partial failure. Saved session-only cookies persist in a private `0600` state file and are restored at startup.
- Isolated sign-in promotion also captures per-origin `localStorage`, `sessionStorage`, and IndexedDB snapshots (bounded per store), summarizes them without values during confirmation, and restores them into the managed `default` profile through a temporary same-origin page in the default browser context.
- Mouse and touch drag with `chrome-cdp drag` (`browser_act` `drag` and `run` `drag` steps), plus touch swipe scrolling with `scroll --touch` using CDP touch events. Drag accepts reference, selector, and coordinate endpoints, configurable step count and duration, and touch mode.
- File downloads: `click` and other actions save downloads to the instance `downloads/` directory (or `CHROME_CDP_DOWNLOAD_DIR`) and report the completed path. `chrome-cdp download` (`browser_act` `download` and `run` `download` steps) activates a target and waits for a completed download with optional `--out DIR` and timeout.
- Network response bodies: `net --body` includes inline responses truncated to `--max-chars`, `--out DIR` writes full bodies to disk and reports their paths, persisted `fetch` and `XHR` bodies are read from page hooks, and live CDP `Network.getResponseBody` data is captured for matching requests. `browser_net` exposes `body`, `out`, and `max_chars`.
- `run` and MCP `browser_run` add an `expect` step supporting text, selector (with count, visibility, and value), URL, title, JavaScript predicates, console-error and failed-network checks, and an optional polling timeout.
- `run --artifacts DIR` (and MCP `browser_run` `artifacts`) writes diagnostic files when a pipeline fails (`failure.png`, `failure.snap.txt`, `console.json`, `net.json`, and `report.json`) and returns their paths in the JSON report.
- Semantic locator fallback for `click`, `fill`, `hover`, `select`, `drag`, and `download` using `--role` and `--text` (or `role` and `text` in MCP and pipelines), resolved from a fresh transient accessibility tree when no reference, selector, or coordinate target is provided.
- Form inspection and batch filling with `chrome-cdp form` and `chrome-cdp fill_form` (`browser_act` `form` and `fill_form`, and `run` steps). Field descriptors include label, name, ID, type, value, options, required, disabled, read-only, visible, invalid, and validation message. Batch filling matches by label, name, ID, or placeholder across open shadow roots and same-origin frames, dispatches `input` and `change` events, and reports invalid fields with their validation messages.
- Sensitive-value redaction in snapshots, diffs, JSON snapshots, form inspection, and `fill_form` results: likely credential fields (such as password, token, secret, auth, and session fields) display `***` by default, with `--redact sensitive`, `all`, or `off` (and `redact` in MCP and pipelines) for control.
- Lazy-loading support: `scroll --until-end --max-steps N` repeats scrolling until scroll metrics stop changing, `scroll --load-more TEXT --max-steps N` clicks a visible Load More control repeatedly until it disappears, and `wait --stable --stable-ms N` waits for DOM content and dimensions to stop changing. All three options are available in CLI, pipelines, and MCP.

### Changed
- Documentation and security notes now describe the private `pending-login.json` and `session-cookies.json` state files created by explicit isolated sign-in promotion.

## [0.8.0] - 2026-12-15

### Added
- Experimental Windows support for process lifecycle, locking, supervision, and CLI and MCP commands: `state.locked` uses `msvcrt.locking` on Windows (defaulting state to `%LOCALAPPDATA%\chrome-cdp`), Chrome discovery searches `PATH` (`PATHEXT`) and standard Windows installation directories, process liveness, ownership, and memory use Win32 `OpenProcess` and PowerShell CIM (`Get-CimInstance Win32_Process`) with quoted `--user-data-dir=` matching, `stop` uses `taskkill /T` (escalating to `/F /T`), `mcp --devtools` runs with `subprocess.run`, `doctor` handles Windows access control lists and file-version fallback, and CI now tests Python 3.10 through 3.13 plus live headless Chrome end-to-end tests on `windows-latest`.
- Ephemeral CDP `BrowserContext` isolation alongside the persistent default profile: `run --isolated` (and MCP `browser_run` with `isolated: true`) runs inside a temporary `BrowserContext` (`disposeOnDetach: true`) without touching persistent cookies, storage, or `active_target`, and disposes the context and temporary snapshot cache files on exit.
- Interactive isolated tabs with `open --isolated`, `tabs new --isolated`, and MCP `browser_open` and `browser_tabs`: `tabs ls` marks isolated tabs with `[isolated]` (and includes `isolated` and `browserContextId` in `--json` and MCP structured output), `tabs close` and `tabs prune` dispose an isolated `BrowserContext` when its last page tab closes, and `tabs prune --isolated` removes all isolated tabs and empty isolated contexts.
- `--on-dialog` (`accept` or `dismiss`) and `--dialog-prompt TEXT` options on `fill` and `press`, as well as `browser_act` and `browser_run` steps.
- `>>>` open Shadow DOM piercing in `shot --selector` and `text --markdown --selector`, and same-origin iframe offset and `cursor: pointer` fallback handling in `shot --som`.
- Native file upload with `chrome-cdp upload` (`DOM.setFileInputFiles`, including hidden `<input type="file">` elements), `click --upload FILE ...` (intercepting `Page.fileChooserOpened` with `Page.setInterceptFileChooserDialog`), `run` `upload` and `click.upload` steps, and MCP `browser_act` (`action="upload"` or `action="click"` with `files`).
- Network filtering with `net --type TYPES` (comma-separated or repeatable, normalizing `xmlhttprequest` to `xhr` and `img` to `image`) and `net --match REGEX`, plus matching `type` and `match` parameters on MCP `browser_net`.
- `wait --network-idle` (tracking both live CDP `Network` events and `page_hooks.js` in-flight `fetch` and `XHR` counters across CLI invocations) and `scroll into-view --text TEXT` (`js/scroll_text.js`, supporting open Shadow DOM and same-origin iframes) across CLI, `run`, and MCP.
- `open --selector` and `open --max-depth` snapshot scoping across CLI, `run`, and MCP `browser_open`.
- `snap --find REGEX` searches the compressed accessibility snapshot with a case-insensitive regular expression and prints matching lines plus two context lines on each side while updating cached references and the full diff baseline.

### Fixed
- Snapshot description diffs now render `old.description` under `(was: desc:...)`, and `StaticText` deduplication no longer drops short tokens such as `"No"` or `"on"` when they appear inside longer words of an ancestor name.
- Out-of-process iframe accessibility tree stitching now filters `Target.getTargets` iframes by `browserContextId` and iteratively verifies `DOM.getFrameOwner` ancestry so foreign tabs can’t leak into `--isolated` snapshots.
- `fill` now handles JavaScript dialogs opened while focusing or clearing an element using `send_or_event` instead of timing out.
- `FetchInterceptor` discards unused CDP continue, fulfill, and fail replies on long `--mock` sessions rather than retaining unread response entries in `CDPClient`.
- Native MCP `tools/call` now enforces top-level parameter types, enums, numeric and array bounds, and unknown fields (`-32602`) against each tool schema and aligns `browser_run` step schemas with `pipeline.py`.
- Concurrent `start --supervise` launches reuse an ownership-verified running supervised instance instead of failing when the losing launcher exits. Running-instance mismatch warnings now cover `--user-agent`, `--extension`, `--extra-arg`, `--supervise`, `--auto-restart`, and `--max-memory`.
- `chrome-cdp --help` hides the internal `_supervise` subcommand while preserving internal dispatch, and `ls` aligns instance columns dynamically.
- Unhandled or delayed JavaScript dialogs (`alert`, `confirm`, and `prompt`) are now automatically dismissed and cleared before subsequent commands so tabs don’t stall, and `Page.downloadWillBegin` and `Browser.downloadWillBegin` events surface an explicit unsupported-download notice.
- `snap --selector` now extracts the full accessibility subtree beneath container elements instead of returning `(empty accessibility tree)`, same-origin `<iframe>` and `<frameset>` content is preserved in `snap` and `text`, collapsed `<select>` elements with more than 15 options are pruned to selected options, and `cursor: pointer` noninteractive icon containers receive `clickable` references.
- `scroll into-view` centers target elements in the viewport to clear fixed bars, `open` without `--snap` invalidates cached snapshot references with an actionable stale-reference error on `-32000`, and occlusion errors include parent selector context (`ancestor > tag`).
- `match_target()` matches all-digit hexadecimal target ID prefixes (such as `0467`) before raising an out-of-range tab index error, and `tabs new URL` waits for the initial navigation to commit before returning.
- `open` surfaces `! http-status CODE: URL` for HTTP 400- and 500-range main documents, `page_hooks.js` records failed resource loads (`img`, `script`, and `link`), and `net` and `net --failed` include navigation status entries.
- `doctor` probes the running instance’s recorded `--port 0` port instead of defaulting to `9222`, `warn_if_mismatched()` ignores `--port 0`, MCP sessions emit mismatch warnings at most once, `open --timeout` and `wait --timeout` document seconds in help output, `main()` exits cleanly on `BrokenPipeError`, `browser_act fill` hints `value` when given `text`, `run_pipeline` reports the actual action name on step validation errors, and `require_running()` reports active supervisor restarts.

### Changed
- Split `browser.py` authentication (`auth.py`), diagnostics (`diagnostics.py`), input dispatch (`input_events.py`), and bundled JavaScript helpers (`js/page_hooks.js` and `js/hit_test.js`) into focused modules while keeping backward-compatible module re-exports.
- Updated the README comparison table to reflect `chrome-devtools-mcp` opt-in network mocks and Chrome 144 or later `--autoConnect` takeover, and Playwright MCP’s `browser_find` search without diffs.

## [0.7.0] - 2026-12-13

### Added
- `chrome-cdp run --mock PATH` intercepts network requests using CDP `Fetch` on the driven page session, supporting `request` (fulfill or modify and continue), `response` (override status, headers, or body), and `fail` (`Fetch.failRequest`) phases from a JSON rule array or URL-pattern map.
- Native MCP server now negotiates protocol version `2025-06-18` in `initialize` (falling back to `2025-03-26`) and adds `outputSchema` and `structuredContent` alongside `content` for `browser_snap` (metadata only, without repeating full snapshot text), `browser_tabs`, and `browser_run`, alongside `browser_console` and `browser_net`. `--slim` omits `outputSchema` and `structuredContent` to keep its schema compact.

### Fixed
- Tab close and activate now retry with `PUT` when newer Chrome builds reject `GET` on `/json/close` and `/json/activate` with HTTP 405, and `tabs prune` reports a close failure and exits with status 1 instead of claiming success.
- `start --attach PORT` now treats a digits-only argument as a port on the loopback bind (`http://127.0.0.1:PORT`) and rejects out-of-range ports (including `0`) during argument parsing instead of treating the port number as a hostname.

### Changed
- Published `AGENTS.md` (the repository instructions for AI coding agents) and removed it from `.gitignore`.
- Updated `README.md`, `SECURITY.md`, and `docs/integration.md` to explain that `--attach` discovers an endpoint over HTTP, that a `ws://` argument normalizes to discovery at the same host and port with path and query dropped, and that a hosted browser `wss://` URL belongs to a direct TLS CDP client such as Playwright. Added the local attach command to the SSH guide.

## [0.6.3] - 2026-12-10

### Fixed
- Updated README badges, the demo image, and links to `LICENSE`, `SECURITY.md`, and `docs/integration.md` to use absolute GitHub URLs so the PyPI description renders the demo GIF and resolves links instead of pointing to paths under `pypi.org`.

## [0.6.2] - 2026-12-10

### Added
- MCP clients that negotiate protocol version `2025-06-18` or later receive `outputSchema` on `browser_console` and `browser_net` plus a `structuredContent` payload alongside text content. Older clients continue to receive text-only results, and the negotiated version is recorded during `initialize`.
- The release workflow accepts a `dry_run` input that runs verification and builds artifacts without creating a GitHub Release or publishing to PyPI.
- `scripts/demo.sh` runs a reproducible walkthrough against local fixtures with an isolated profile, and `scripts/render_demo_gif.py` turns its transcript into the animated `docs/demo.gif` shown in the README.

### Fixed
- `run` pipelines now reject unknown step options instead of ignoring them silently, reporting the step index, action, and offending key on typos such as `selctor`.
- `--attach` now prints a warning to standard error when the endpoint host isn’t loopback, because CDP has no authentication and plain HTTP sends every command in clear text.
- The end-to-end suite now reports the failing stage name and command so failures point to one workflow phase instead of a single monolithic assertion.
- The tab-pruning end-to-end test now creates several blank tabs and prunes with `--blank-only`, removing its dependence on which tab Chrome left active.

### Changed
- The `--slim` MCP server now uses a compact `browser_run` step schema and omits parameter descriptions, reducing the slim tool list from 10,758 to 3,335 characters while keeping action-key, value-shape, and unknown-option validation. `--native` is unchanged.
- `README.md` and `SECURITY.md` now document closed shadow root, 24-frame and four-level iframe stitching, and Windows limitations, and explain the `--attach` warning and trust boundary.
- Raised the test coverage floor from 70% to 75%. Supervisor coverage increased from 57% to 86% and `browser.py` coverage increased from 66% to 72% with new unit tests for restart, cookie restoration, hover, fill, press, select, scroll, wait, and text paths.
- Updated `README.md` with CI, PyPI, Python, and license badges, a quick start, and a capability matrix, linking every quoted payload measurement to its benchmark script. Added a CI smoke test for the demo script so the GIF doesn’t drift silently.
- Updated PyPI metadata with agent-oriented keywords (`mcp-server`, `ai-agents`, `browser-automation`, `agent-tools`, and `llm`), pointed Homepage to PyPI, added a Documentation URL, and omitted the deprecated MIT license classifier because `license = "MIT"` already emits `License-Expression: MIT`.

## [0.6.1] - 2026-12-09

### Fixed
- Snapshots now stitch accessibility trees from out-of-process (cross-origin) iframes by attaching to iframe targets, fetching their accessibility trees through flattened sessions, and placing child nodes under the owning `<iframe>` node. Attached sessions are detached on every path.
- The cross-origin end-to-end fixture now uses a threaded HTTP server so an idle Chrome preconnect socket can’t deadlock test teardown.

### Changed
- Added the test suite to `mypy` type checking alongside `src/chrome_cdp`. Fixed all 44 preexisting errors using typed mocks, boundary casts, and real-module patching without adding `# type: ignore` comments or relaxing configuration.

## [0.6.0] - 2026-12-09

### Added
- `hover` page command sends a real `mouseMoved` event over a reference, CSS selector, or `--xy` point and prints the usual diff so hover menus and tooltips open before the next action.
- `console` page command merges `console.*` calls, page exceptions, and log entries, with `-n` and `--wait-ms` limits.
- `net` page command merges resource timings with live `fetch` and `XHR` events, with `--failed`, `-n`, and `--wait-ms` filters.
- Native MCP server adds `browser_console` and `browser_net` diagnostic tools (11 tools total). `browser_act` and `run` pipelines now accept `hover`.

### Changed
- CI now runs `benchmarks/local_fixtures.py --check` against deterministic local fixtures to catch snapshot or diff token-ratio regressions.

## [0.5.0] - 2026-12-09

### Added
- Exit-status semantics for readiness checks: `status` exits with status 1 when the instance is stopped, stale, or unreachable; `url` exits with status 1 when the instance isn’t running; and `doctor` exits with status 1 when any check fails. `--json` output still prints before the nonzero exit.
- `doctor` now verifies `0600` permissions on every state file and reports MCP backend readiness, including whether `CHROME_CDP_MCP_BIN` is executable and whether `npx` is available for `--devtools`.
- Documented `status`, `url`, and `doctor` exit codes, `start --console --attach` rejection, and lazy MCP launches in `README.md` and `docs/integration.md`.
- Authentication detection: `open` and `snap` append `! auth-required (confidence): reason` for main-document HTTP 401 or 403 responses, sign-in or single sign-on (SSO) redirects, and visible password or one-time-code forms.
- Session-only cookie preservation: `login`, `restart`, and supervisor restarts capture session cookies in memory and restore them after Chrome restarts, allowing SSO sessions such as CAS to survive switching from headed to headless mode. `login --keep-headed` resumes with a visible window.
- `--attach [URL]` reuses an existing CDP endpoint without launching, supervising, stopping, or reading the profile of the external browser.
- JSON-RPC 2.0 compliance in the native MCP server: notifications receive no responses, unknown tools and invalid parameters return `-32602`, `initialize` negotiates the supported protocol version, and tool input schemas set `additionalProperties: false` with a concrete `browser_run` step schema.

### Fixed
- `start --console --attach` now exits with status 1 and explains that an attached browser owns its own process instead of trying to supervise an external Chrome process.
- The stdio MCP server now starts Chrome on the first browser tool call and routes `--supervise`, `--auto-restart`, and `--max-memory` to a detached supervisor so MCP launches share the CLI’s lifecycle guarantees.
- `doctor` no longer passes when state files are readable by group or others, and reports an unusable `CHROME_CDP_MCP_BIN` as a failed check.
- Updated the OpenCode MCP client example in `docs/integration.md` to the V2 `mcp.servers` schema, and documented `opencode mcp add` and the absolute-path workaround when OpenCode can’t find `chrome-cdp` on `PATH`.
- `tabs --json ls` and `tabs --all ls` no longer lose parent-level flags to subparser defaults.
- WebSocket reads and writes that time out mid-frame now close the connection instead of leaving a desynchronized stream, and RFC 6455 frame validation rejects reserved bits, masked server frames, oversized payloads, and malformed control frames.
- `CDPClient` prunes stale pending responses, consumes buffered interrupt events in `send_or_event`, and no longer delivers dialog events twice.
- Session-cookie capture and restoration wrap connection errors in `SessionCookieError` and retry cookies individually when a batch `Storage.setCookies` call fails.
- Host classification in URL normalization now uses `urllib.parse` and `ipaddress`, preventing hostnames such as `localhost.evil.com` from downgrading to `http://`.
- Process helpers reject `pid <= 1`, `State.load` validates field types and ranges, state directories are created and tightened to `0700` at every level, and `CHROME_CDP_HOME` and `--profile` resolve to absolute paths.
- The supervisor probes the CDP endpoint for unresponsive Chrome instances, stops the process group and waits for port release before restarting, and removes `state.json` under the state lock only when the recorded PIDs still match.
- IPv6 `--bind` literals strip brackets before being passed to Chrome, and address families resolve with `ipaddress` and `getaddrinfo`.
- Snapshot references are preserved across actions by matching `backend_node_id`, diffs include `description` changes, and full DOM replacement on the same URL triggers the full-snapshot fallback.
- `click` and `fill` validate viewport bounds and occlusion before sending input, `fill`, `press`, and `open` handle page dialogs, and pipeline steps mark unhandled dialogs as failures instead of stalling later steps.
- `open` with `--wait networkidle` removes its temporary network listener, `parse_key_chord` handles uppercase and `Shift` chords accurately, and `text --selector` pierces open Shadow DOM like `snap --selector`.
- Auth query parameters match exact keys with `parse_qs`, benign `http` to `https` redirects are ignored, and main-document network status filters by `frameId`.
- `vision_detect.js` replaces substring WebGL heuristics with token matching, `text_markdown.js` emits valid table separators and nested list indents, and `auth_probe.js` traverses Shadow DOM and same-origin iframes for password and one-time-code fields.
- Set-of-Marks overlays respect the total mark budget, deduplicate overlapping boxes, filter passive `[tabindex]` wrappers, and clean up reliably.

### Changed
- CI now tests Python 3.11, runs `ruff format --check`, pins read-only permissions with cancellation for superseded runs, and sets timeouts on every job.
- CI and release build checks now derive the expected asset list from `src/chrome_cdp/js/*.js`, verify `py.typed` and every JavaScript file in both the wheel and source distribution, assert that runtime dependencies remain empty, and run a clean-environment install smoke test.
- The end-to-end CI job uses the runner’s preinstalled Chrome so sandboxing works under Ubuntu 24.04 user-namespace restrictions.
- Releases verify the tag against `pyproject.toml`, `src/chrome_cdp/__init__.py`, and `CHANGELOG.md`, build distributions once, share them between the GitHub Release and PyPI jobs as artifacts, and publish `SHA256SUMS` plus a build provenance attestation.
- Added a weekly Dependabot configuration for GitHub Actions and `uv` dependencies, and updated workflow actions to `checkout@v7`, `upload-artifact@v7`, `download-artifact@v8`, `attest-build-provenance@v4`, `action-gh-release@v3`, and a pinned `gh-action-pypi-publish@v1.14.3`.
- `benchmarks/compare.py` checks for a browser before starting, supports `--rounds` and `--warmup`, and reports median values. `benchmarks/real_sites.py` verifies that the benchmark instance is running, clears the snapshot cache between rounds, and supports `--json` output on standard output. `scripts/smoke_test.py` accepts `--url`, `--endpoint`, and `--out` and prints an actionable error when it can’t connect.

## [0.4.0] - 2026-12-07

### Added
- Named multi-instance management: `start [NAME]`, `--name`, `CHROME_CDP_NAME`, `ls` (`list`) showing PID, endpoint, mode, resident memory, tab count, and uptime, `stop --all`, and `rm NAME [--force]`.
- Headed sign-in takeover: `chrome-cdp login [URL]` opens a visible window on the same profile for manual sign-in or two-factor authentication (2FA), then resumes headless when closed (`--no-resume` leaves the instance stopped).
- Process supervisor: `--console` foreground mode and detached `--supervise` daemon with crash auto-restart exponential backoff (`--auto-restart`), process-group resident memory watchdog (`--max-memory MB`), and periodic copy-truncate log rotation.
- Tab management: `tabs` (`ls`, `new`, `focus`, `close`, and `prune`) with `--keep`, `--blank-only`, `--duplicates`, `--match`, and `--dry-run`.
- Explicit launch options: `--gpu`, `--no-gpu`, `--headless`, `--extension` (repeatable), `--proxy`, `--viewport`, `--user-agent`, and `--extra-arg`.
- Pure-Python CDP browser runtime with zero Node.js dependencies:
  - RFC 6455 WebSocket and CDP client (`chrome_cdp.cdp`) with dialog-interrupt handling (`send_or_event`).
  - Compressed accessibility tree snapshots with `[eN]` references, isolated full-tree diff baselines (so filtered `snap -i` and `--selector` calls don’t overwrite the diff baseline), and incremental diffs after actions.
  - Non-ARIA clickable references: `snap` inspects `DOMSnapshot` computed `cursor: pointer` styles so clickable `<div>` and `<span>` elements without ARIA roles receive `[eN] clickable` references.
  - Bundled browser JavaScript helpers (`chrome_cdp/js/*.js`) for `<canvas>`, WebGL, complex `<svg>`, and cross-origin `<iframe>` detection, temporary Set-of-Marks (`shot --som`) overlays with `[mN]` and `[cN]` references, and Markdown extraction.
  - Page CLI commands: `open`, `snap`, `click` (with `--on-dialog`), `fill` (with `--append` and `--delay-ms`), `press`, `select`, `scroll`, `wait`, `eval`, `text` (`--markdown`), `shot` (`--som`), and sequential JSON `run` pipelines; selectors support `>>>` open Shadow DOM piercing.
  - Native zero-Node stdio MCP server: `mcp --native` (nine tools) and `mcp --slim` (four tools), falling back to `--native` when `npx` and `CHROME_CDP_MCP_BIN` are absent, plus `--devtools` to bridge `chrome-devtools-mcp`.
- Opt-in live headless Chrome end-to-end test suite (`CHROME_CDP_E2E=1`), CI end-to-end, JavaScript syntax, and wheel-asset jobs, and reproducible benchmark scripts (`benchmarks/compare.py` and `benchmarks/real_sites.py`).

### Fixed
- `restart` and `stop` now wait for process-group exit and TCP port release before relaunching Chrome.
- `port_available()` now sets `SO_REUSEADDR` so `TIME_WAIT` sockets after a recent disconnect don’t cause false port-in-use failures on immediate restarts.
- `snap()`, `_after_action()`, `text()`, `wait --text`, `vision_detect.js`, and `som_inject.js` now traverse child iframes, stitching child accessibility subtrees under their owning `<iframe>` and recursing into same-origin `iframe.contentDocument`.
- `open --snap` now briefly settles (up to 1.5 seconds) when a client-rendered single-page app initially reports an empty accessibility tree after `loadEventFired`.
- `login` now notes when session-only cookies (such as CAS SSO) expire on headless restart.
- Local CDP HTTP probes now bypass `HTTP_PROXY` and `ALL_PROXY` using `urllib.request.ProxyHandler({})`.
- `restart` now preserves prior launch options recorded in `state.json` unless overridden on the command line.
- `--port 0` now passes `--remote-debugging-port=0` to Chrome and reads `PROFILE/DevToolsActivePort` instead of probing a free port before launch.
- Added runtime copy-truncate log rotation, backward-chunk streaming `tail_lines`, and inode- and truncation-aware `logs -f`.
- `owns_process()` now matches `--user-data-dir=` at exact argument boundaries (supporting spaces in paths and preventing prefix collisions); reuse mismatch checks normalize paths with `Path.resolve()`.
- `doctor` now verifies that `CHROME_CDP_MCP_BIN` is executable and checks state directory permissions.
- `stop` now distinguishes exited stale PIDs and PIDs reused by unrelated processes instead of printing `stopped`.
- Removed hardcoded `--disable-gpu` and `--disable-extensions` flags when GPU acceleration or extensions are explicitly enabled.

### Changed
- Split the CLI into a `chrome_cdp.cli` package (`common`, `lifecycle`, `supervisor`, `tabs`, `page`, and `mcp_cmd`) alongside `targets`, `pipeline`, and `js/` asset files.

## [0.3.0] - 2026-12-06

### Added
- macOS support: Chrome, Chromium, Brave, and Edge `.app` bundle lookup, plus `ps` fallbacks for process ownership and zombie checks when `/proc` is absent.
- `restart`, `logs` (`-n` and `-f`), and `doctor` (`--json`) subcommands.
- `status --json` and `url --ws` options.
- MCP options: pinned `chrome-devtools-mcp@1.15.0` default, `--mcp-package` and `CHROME_CDP_MCP_PACKAGE`, offline `CHROME_CDP_MCP_BIN`, `--usage-statistics` and `--performance-crux`, and `--` argument forwarding.
- Log rotation (`chrome.log` to `chrome.log.1` at 5 MiB) and owner-only permissions (`0700` state directory; `0600` state, lock, and log files).
- MIT License, GitHub Actions CI and release workflows, `CONTRIBUTING.md`, `SECURITY.md`, and updated documentation.

### Changed
- Removed the unused `playwright` dependency. `chrome-cdp` now has zero runtime dependencies and supports Python 3.10 or later.
- Changed file locking from fail-fast nonblocking to blocking with a timeout so concurrent `start` and `mcp` calls wait and share one browser.
- Made `--console` acquire the state lock and refuse to overwrite a running instance.
- Added a warning on standard error when reusing a running server whose settings differ from explicit CLI options.

### Fixed
- Fixed health checks and `endpoint_url` formatting for custom `--bind` addresses, wildcard binds (`0.0.0.0` and `::`), and IPv6 literals.
- Aligned `status` output columns and removed an unused import.

## [0.2.0] - 2026-12-06

### Added
- `chrome-cdp mcp` stdio bridge for `chrome-devtools-mcp`.
- Integration guide for Playwright, Puppeteer, MCP, SSH tunnels, `systemd`, and multiple instances.

## [0.1.0] - 2026-12-05

### Added
- Initial release with `start`, `stop`, `status`, and `url` for managing a background headless Chrome instance over CDP.
