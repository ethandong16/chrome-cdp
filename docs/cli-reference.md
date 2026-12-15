# CLI reference


## Process lifecycle and multi-instance

```bash
chrome-cdp start [name]              # Start Chrome in the background (default 127.0.0.1:9222)
chrome-cdp start work --port 0       # Named instance on an OS-assigned port (DevToolsActivePort)
chrome-cdp start --console           # Run supervisor loop in the foreground
chrome-cdp start --auto-restart --max-memory 2048
chrome-cdp restart [name]            # Restart preserving prior flags unless overridden
chrome-cdp stop [name]               # Stop instance (distinguishes stale vs reused PIDs)
chrome-cdp stop --all                # Stop every known instance
chrome-cdp ls [--json]               # Table of instances (PID, endpoint, mode, RSS, tabs, uptime)
chrome-cdp rm <name> [--force]       # Delete a named instance and its profile directory
chrome-cdp status [name] [--json]    # Detailed status for one instance
chrome-cdp url [name] [--ws]         # Print HTTP or WebSocket CDP URL
chrome-cdp logs [name] [-n 50] [-f]  # Streaming tail; -f follows rename and truncate rotations
chrome-cdp doctor [name] [--json]    # Check Chrome, port, file modes, and MCP backends
chrome-cdp login [url] [--isolated] [--no-resume] [--keep-headed]  # Open headed login, restore session cookies, then resume
chrome-cdp login --save [--yes]      # Confirm and merge a pending isolated login into the default profile
chrome-cdp start --attach http://127.0.0.1:9222       # Reuse a Chrome you started yourself
chrome-cdp start --attach 9222                        # Digits-only means loopback: http://127.0.0.1:9222
```

`ls` also accepts the alias `list`. `rm` refuses to delete the `default` instance.

`--attach` accepts `http://host:port`, `ws://host:port/...` (normalized to HTTP discovery), `host:port`, or a digits-only port on the loopback bind. Ports outside 1..65535 are rejected before any network probe.

`start --console` runs the supervisor loop in the foreground and owns the Chrome process. It cannot be combined with `--attach`, because an attached browser is already running outside this process. `chrome-cdp start --console --attach URL` exits with status 1 and asks you to drop `--console`.

`login --isolated` launches the headed login window in a fresh isolated CDP `BrowserContext` while leaving the persistent profile untouched. When the window closes, cookies plus per-origin `localStorage`, `sessionStorage`, and IndexedDB snapshots are stored in a private `0600` `pending-login.json` file, and the command prints a `! login-detected` reminder with the command to confirm. `login --save` prints the pending URL, cookie counts/domains, and non-secret storage counts, asks `[y/N]`, and on approval merges cookies and storage into the global `default` instance's profile through CDP (use `--yes` after the user confirms; use `--name` when the isolated login came from a named instance). Session-only cookies are stored in a private `0600` `session-cookies.json` file in the default instance directory and restored on start; localStorage/IndexedDB are written into the default profile through a temporary same-origin page. `login --save` cannot be combined with `--isolated` or a URL.

## Exit codes

Commands exit with status 0 on success and status 1 when the requested state or check fails:

- `status` returns 1 when the instance is stopped, the state is stale (the recorded PID is gone), or an attached endpoint is unreachable. With `--json`, the output still describes the state (`{"running": false, "state": "stopped"}`, `"stale"`, or `"unreachable"`).
- `url` returns 1 and writes `not running` to stderr when the instance is not live.
- `doctor` returns 1 when any check fails, including a missing browser binary, a port already in use, a state directory without `0700`, a state file without `0600`, or an unusable MCP backend. With `--json`, the report is printed before the non-zero exit.
- Other command failures, such as an invalid `--attach` URL or a refused operation, print an actionable message to stderr and return 1.
- Invalid command-line usage handled by `argparse` returns 2.

`doctor` reports the browser binary, port binding, state directory mode, and each state file mode. On Linux and macOS it expects `0700` on the state directory and `0600` on `state.json`, `lock`, `chrome.log`, `supervisor.log`, `active_target`, `pending-login.json`, `session-cookies.json`, and `handoff.json`, and warns when a file is readable by group or others; on Windows (experimental) it reports `windows-acl` for files under `%LOCALAPPDATA%\chrome-cdp`. It also checks the MCP backends: `CHROME_CDP_MCP_BIN` must point to an executable file, and the built-in native server reports whether `npx` is available for `--devtools`. Missing `npx` does not fail the check because the native server needs no Node.js.

These exit codes make the commands usable in shell conditions, for example `chrome-cdp status --json >/dev/null || chrome-cdp start`.

### When no browser is listening

`open`, `run`, `tabs new`, and MCP tool calls start Chrome lazily when the configured instance is not running. `view`, `handoff`, and page commands such as `snap` and `click` require a live instance; they exit 1 with an actionable message to run `chrome-cdp start` or `chrome-cdp open URL`. `status` and `url` return 1 when stopped, stale, or unreachable, and `doctor` returns 1 when a check fails. `--attach` never launches a browser and fails when the endpoint is unreachable. See the [integration guide](integration.md#when-no-browser-is-listening) for details.

## Launch flags and environment variables

Run flags apply to `start`, `restart`, `login`, `mcp`, and `doctor` (CLI flags override environment variables):

| Flag | Env var | Description |
| --- | --- | --- |
| `--name NAME` | `CHROME_CDP_NAME` | Instance name (default `default`) |
| `--port N` | `CHROME_CDP_PORT` | CDP port (default `9222`; `0` lets Chrome pick a free port) |
| `--bind ADDR` | `CHROME_CDP_BIND` | Listen address (default `127.0.0.1`; supports IPv6) |
| `--headed` / `--headless` | - | Show or hide the browser window (`restart` keeps prior mode unless set) |
| `--profile DIR` | `CHROME_CDP_PROFILE` | Chrome `--user-data-dir` path |
| `--attach [URL]` | - | Attach to an existing CDP endpoint instead of launching Chrome; a digits-only value is a port on the loopback bind (default `http://127.0.0.1:<port>`) |
| `--chrome PATH` | `CHROME_CDP_CHROME` / `CHROME_PATH` | Browser binary path |
| `--gpu` / `--no-gpu` | `CHROME_CDP_GPU` | Explicitly enable or disable GPU acceleration |
| `--extension DIR` | `CHROME_CDP_EXTENSIONS` | Unpacked extension directory (`--extension` repeats; env var is comma-separated) |
| `--proxy URL` | `CHROME_CDP_PROXY` | Proxy server URL (`http://...`, `socks5://...`) |
| `--viewport WxH` | `CHROME_CDP_VIEWPORT` | Window size (for example `1280x800`) |
| `--user-agent UA` | `CHROME_CDP_USER_AGENT` | Override the `User-Agent` header |
| `--extra-arg FLAG` | `CHROME_CDP_ARGS` | Extra Chrome flag in `--switch=value` form (env var is shell-split) |
| `--supervise` | - | Run a detached supervisor daemon |
| `--auto-restart` | `CHROME_CDP_AUTO_RESTART` | Restart Chrome with exponential backoff on crash |
| `--max-memory MB` | `CHROME_CDP_MAX_MEMORY` | Restart Chrome after two consecutive process-group RSS checks over `MB` |
| - | `CHROME_CDP_HOME` | Root state directory (default `$XDG_STATE_HOME/chrome-cdp` on POSIX, `%LOCALAPPDATA%\chrome-cdp` on Windows) |
| - | `CHROME_CDP_LOG_MAX_BYTES` | Log rotation threshold in bytes (default `5242880`, `0` disables) |
| - | `CHROME_CDP_DEBUG` | Set to `1` to print non-fatal CDP fallback diagnostics to stderr |
| - | `CHROME_CDP_MCP_BIN` | Executable path for upstream `chrome-devtools-mcp` |
| - | `CHROME_CDP_MCP_PACKAGE` | npm package spec for `npx` (default `chrome-devtools-mcp@1.15.0`) |

## Tabs

```bash
chrome-cdp tabs [ls] [--all] [--json]
chrome-cdp tabs new [url] [--isolated] [--json]
chrome-cdp tabs focus <index|id|substring>
chrome-cdp tabs close <target...>
chrome-cdp tabs prune [--keep N] [--blank-only] [--duplicates] [--isolated] [--match REGEX] [--dry-run]
```

Pass `--isolated` to `tabs new` (or `open`) to create a fresh CDP `BrowserContext` with separate cookies, storage, and caches while keeping your authenticated default profile untouched. Isolated tabs are marked `[isolated]` in `tabs ls` (with `"isolated": true` and `"browserContextId"` in `--json`). Closing the last open page tab of an isolated context via `tabs close` or `tabs prune` automatically disposes that `BrowserContext` and removes its snapshot cache files. Run `tabs prune --isolated` to close all isolated tabs and dispose any remaining empty isolated contexts.

`tabs ls` orders tabs most-recent-first, so `tabs new` and `open --new-tab` insert the new tab at index `[0]` and shift existing numeric indices. When `tabs new <url>` is given a non-blank URL, it waits for the initial navigation to commit before returning.

## Live viewer, handoff, and guide

```bash
chrome-cdp view [--name NAME] [--target SPEC] [--port N] [--open] [--json]
chrome-cdp handoff "message" [--name NAME] [--target SPEC] [--timeout SECONDS] [--open]
chrome-cdp guide
```

`view` serves a live loopback-only viewer for the running instance on `127.0.0.1` (default port 0 picks a free port). It prints a URL containing a random per-process token, streams page frames from CDP, accepts clicks, scrolling, keys, and text, and polls the instance's private `handoff.json` file so pending handoff messages appear with a Done button. `--json` prints the viewer URL, port, instance, target, and page URL as one JSON line before serving; `--open` opens the URL in the default browser. `view` requires a running browser and exits 1 with a `start` / `open` hint otherwise.

`handoff` prints its own temporary viewer URL, writes a private `0600` `handoff.json`, and blocks until a person presses Done in the viewer or `--timeout` seconds elapse (default 300). It requires a running browser; on success it prints `handoff completed` and removes the transient handoff file. On timeout or cancellation it exits 1. Snapshot again after it returns because the person may have changed the page. The viewer accepts page input, so treat its URL and token as credentials and keep them on loopback.

`guide` prints the agent workflow (startup behavior, the snapshot/ref loop, waiting, isolation, login, and handoff) without requiring a browser. The same text is available to MCP clients as resource `chrome-cdp://guide/core` and prompt `chrome_cdp_workflow`.

## Page interaction

Every page command accepts `--name` and `--target` (tab index, target ID prefix, or URL/title substring). Action commands dispatch real CDP mouse or keyboard input and print an incremental diff (`--no-diff` to skip, `--full` for a full snapshot, `--stats` for size stats, `--json` for structured output). Selectors support `host >>> inner` to pierce open Shadow DOM.

```bash
chrome-cdp open https://example.com --snap [--selector CSS] [--max-depth N]  # Auto-starts Chrome if stopped
chrome-cdp open https://example.com --isolated --snap  # Fresh isolated BrowserContext (separate cookies/storage)
chrome-cdp snap [-i] [--all-refs] [--diff] [--selector CSS] [--max-depth N] [--urls] [--stats] [--find REGEX] [--redact sensitive|all|off]
chrome-cdp click e4 [--double] [--right] [--on-dialog accept|dismiss] [--dialog-prompt TEXT] [--upload FILE...]
chrome-cdp click --selector "#host >>> #shadow-btn"
chrome-cdp click --xy 420,310
chrome-cdp click --role button --text "Save Profile"   # Semantic accessible role/name locator
chrome-cdp upload e5 avatar.png                  # Or upload --selector "#file" a.png b.png (supports hidden inputs)
chrome-cdp download e5 --out ./downloads         # Click target, wait for completed file download
chrome-cdp hover e4 [--no-diff] [--full] [--stats]   # Move the pointer without clicking
chrome-cdp hover --selector "#menu"
chrome-cdp hover --xy 420,310
chrome-cdp drag e4 e5 [--touch] [--steps 10] [--duration-ms 250]  # Refs, selectors, or coordinates
chrome-cdp drag e4 --to-xy 420,310
chrome-cdp drag --selector "#slider" --to-xy 240,40 --touch
chrome-cdp fill e2 "hello world" [--submit] [--on-dialog accept|dismiss] [--dialog-prompt TEXT]
chrome-cdp fill --selector "#email" "a@b.com"
chrome-cdp fill --append "more text" [--delay-ms 20]  # Appends without clearing (uses focus if untargeted)
chrome-cdp form [--json]                         # Inspect fields, options, values, and validation state
chrome-cdp fill_form '{"Email":"a@b.com","Role":"Developer","Accept terms":true}'
chrome-cdp press Control+a [--on-dialog accept|dismiss] [--dialog-prompt TEXT]
chrome-cdp select e3 --value ops                 # Or --label / --index
chrome-cdp scroll down 600                       # Or into-view --ref e8 / --selector CSS / --text "Heading"
chrome-cdp scroll left 300 --ref e4 --touch      # Touch swipe scroll (uses dispatchTouchEvent)
chrome-cdp scroll down --until-end --max-steps 20  # Repeat until scroll metrics stop changing
chrome-cdp scroll down --load-more "加载更多" --max-steps 10  # Click a load-more control repeatedly
chrome-cdp wait --text "Results" [--gone] [--timeout 15]
chrome-cdp wait --network-idle [--timeout 15]    # Wait until in-flight fetch/XHR and CDP requests settle
chrome-cdp wait --stable [--stable-ms 500] [--timeout 15]  # Wait until DOM stops changing
chrome-cdp eval "document.title" [--no-await]
chrome-cdp text [--markdown] [--selector main]
chrome-cdp shot [OUT] [--som] [--full-page] [--selector CSS] [--format png|jpeg|webp]  # Defaults to ./chrome-cdp-shot.<fmt> unless --base64
chrome-cdp console [-n 50] [--wait-ms 500]       # Console messages and page errors
chrome-cdp net [--failed] [--type fetch,xhr] [--match REGEX] [-n 50] [--wait-ms 500]  # Resource timings and fetch/XHR requests
chrome-cdp net --match "/api/" --body --out ./net-bodies --max-chars 0  # Save full response bodies to disk
```

Downloads triggered by actions are saved under the instance's `downloads/` directory (override with `CHROME_CDP_DOWNLOAD_DIR`) and produce a `! downloaded <name> -> <path>` notice. `download` clicks a ref/selector/coordinate target and requires a completed download, optionally into `--out DIR` with `--timeout SECONDS`. Downloaded files remain on disk; only metadata and paths are returned to the agent.

`drag` moves from a source target (`from_ref`, `--selector`, `--xy`) to a destination (`to_ref`, `--to-selector`, `--to-xy`) with an interpolated mouse press/move/release sequence; pass `--touch` for `touchStart`/`touchMove`/`touchEnd` events, and use `--steps` / `--duration-ms` to tune the path and timing. `scroll --touch` sends an `Input.dispatchTouchEvent` swipe at the target point opposite the scroll direction instead of a mouse wheel event and cannot be combined with `into-view` or `--text`.

`net --body` reports response bodies captured from persisted fetch/XHR page hooks and live CDP network events. Bodies are included inline up to `--max-chars` (default 2000; set `0` to disable) and, when `--out DIR` is passed, full bodies are written to files under `DIR` with `body_path` and character counts returned instead of dumping large payloads into the model context.

Snapshots, diffs, JSON snapshots, form inspection, and `fill_form` results redact credential-like values (password/token/secret/auth/session/OTP/etc.) as `***` by default. Pass `--redact all` to hide every input value or `--redact off` to show raw values; MCP `browser_snap`, `browser_act` `form`/`fill_form`, and `run` steps accept the same `redact` option.

`form` lists form controls with their label, name, id, type, current value, select options, required/disabled/read-only flags, visibility, invalid state, and validation message. `fill_form` accepts a JSON object keyed by label, name, id, or placeholder (or a `{"values": {...}}` wrapper) and fills text/date/contenteditable/select/checkbox/radio fields in one step, dispatching input and change events. If filled fields are invalid afterward, the action appends a `! form-invalid` notice with the affected labels and messages.

`--role` and `--text` provide semantic locators when no stable ref or CSS selector is available: `click --role button --text Save`, `fill --role textbox --text Email a@b.com`, or `click --text "Next"`. The role and accessible name/text are matched against a fresh transient AX tree, preferring exact names and interactive elements; ambiguous or missing matches fail with a clear error. Semantic locators cannot be combined with ref/selector/xy targets.

`hover` dispatches a real `mouseMoved` event over a ref, selector, viewport point, or semantic locator, so CSS hover menus and tooltips open before the next action. `console` merges `console.*` calls, page exceptions, and log entries; `net` merges navigation/resource timings, failed resource loads, and live fetch/XHR events. Both accept `-n` to limit the most recent entries and `--wait-ms` to collect live events before printing. Use `--json` for the raw entry list.

`scroll --until-end` repeats scrolling until scroll position/size metrics stop changing or `--max-steps` is reached (default 20). `scroll --load-more TEXT` repeatedly clicks a visible element containing `TEXT` until it disappears or `--max-steps` is reached. `wait --stable` waits until DOM element count, text/html length, and scroll dimensions stay unchanged for `--stable-ms` (default 500).

`wait --network-idle` tracks in-flight `fetch`/XHR and CDP network requests only; for `setTimeout`-driven DOM updates, use `wait --text` or `wait --selector`. If an action opens an unexpected JavaScript dialog without `--on-dialog`, `chrome-cdp` auto-dismisses it so the tab does not wedge (re-run with `--on-dialog accept|dismiss` to handle it intentionally). `open` also appends `! http-status <code>: <url>` when the main document responds with HTTP 4xx or 5xx.

`open` and `snap` append a single `! auth-required (confidence): reason` line when the page looks like a login gate: an HTTP 401/403 main document, a login/SSO redirect, or a visible password or one-time-code form on a short page. Public pages with a login modal are not flagged.

`snap --find REGEX` searches the rendered snapshot with a case-insensitive regular expression and prints only matching lines plus two context lines on either side, marking matches with `>` and separating far-apart blocks with `...`. It still updates the cached ref map and full diff baseline; `--find` cannot be combined with `--diff` or `--json`.

`snap` flags `<canvas>`, WebGL, complex `<svg>`, and cross-origin `<iframe>` elements with `[cN]` coordinate hints. `shot out.png --som` injects temporary numbered bounding boxes (`[mN]` for interactive controls including open Shadow DOM and same-origin iframes, `[cN]` for canvas/vision regions), takes the screenshot, and removes the overlay in a `finally` block. Both `click m3` and `click c1` read from the cached coordinates.

To batch multiple actions in one command, pass a JSON array to `run` (inline JSON, a `.json` file path, or `-` for stdin). Supported step keys are `open`, `snap`, `click`, `download`, `upload`, `form`, `fill_form`, `hover`, `drag`, `fill`, `press`, `select`, `scroll`, `wait`, `expect`, `eval`, `text`, and `shot`. Attach `"save": "key"` to collect step output into the returned `saved` object:

```bash
chrome-cdp run '[
  {"open": "https://example.com"},
  {"click": {"selector": "a"}},
  {"wait": {"text": "Example"}},
  {"expect": {"text": "Example", "url": "/page$"}},
  {"text": {"selector": "h1", "save": "heading"}}
]'
```

`expect` steps assert conditions and return a clear failed step when they do not hold. They support `text`, `selector`, `count`, `visible`, `gone`, `value`, `url` (regex), `title`, `js`, `console_errors=false`, `net_failed=false`, and `timeout` seconds for polling async updates.

Pass `--artifacts DIR` to `run` to capture failure evidence when a step fails: `failure.png`, `failure.snap.txt`, `console.json`, `net.json`, and `report.json` are written under `DIR` and their paths are added to the JSON report. Passing pipelines do not create an artifact directory.

Pass `--diff` to include AX diffs on each action step, or `--continue-on-error` to keep running after a step fails.

Pass `--isolated` to execute the pipeline inside a temporary CDP `BrowserContext` (`disposeOnDetach: true`) that does not read or modify the default profile's cookies, storage, or active tab; the context and its temporary snapshot cache files are disposed on exit. `--isolated` cannot be combined with `--target`.

Pass `--mock rules.json` to intercept requests and mock responses via CDP `Fetch` on the driven page session for the duration of the `run` pipeline (`Fetch.disable` runs in a `finally` block on exit). Rules can be a JSON array or a `{url_pattern: spec}` object covering `request`, `response`, and `fail` phases:

```json
[
  {
    "url": "https://api.example.com/v1/*",
    "phase": "request",
    "status": 200,
    "headers": {"X-Mock": "1"},
    "body_json": {"ok": true}
  },
  {
    "url": "regex:^https://cdn\\.example\\.com/.*\\.css$",
    "phase": "response",
    "headers": {"Cache-Control": "no-store"}
  },
  {
    "url": "*://tracker.example.com/*",
    "phase": "fail",
    "error_reason": "BlockedByClient"
  }
]
```

URL patterns match `*` and `?` wildcards (or a `regex:` prefix), with optional `method`, `resource_type`, `body` / `body_json` / `body_base64`, `request_headers`, `override_url`, and `override_method` fields. Mocking applies only to the driven browser page session and never configures a system proxy or intercepts traffic from other processes.

## MCP server

`chrome-cdp mcp` serves newline-delimited JSON-RPC 2.0 over stdio in three modes:

- `--native`: built-in pure-Python server with 12 tools (`browser_open`, `browser_snap`, `browser_act`, `browser_text`, `browser_eval`, `browser_wait`, `browser_shot`, `browser_tabs`, `browser_run`, `browser_handoff`, `browser_console`, `browser_net`). `browser_open`, `browser_run`, and `browser_tabs` (`action="new"` and `action="prune"`) accept `isolated: true` to run in or clean up isolated CDP `BrowserContext` instances. `browser_handoff` writes the handoff message, starts a temporary loopback viewer (opening it in the default browser when possible), and blocks until Done or timeout.
- `--slim`: built-in pure-Python server with 4 tools (`browser_open`, `browser_snap`, `browser_act`, `browser_run`). It supports `isolated: true` on `browser_open` and `browser_run`, uses a compact `browser_run` step schema, and omits per-parameter descriptions so its tool list stays small; the server still rejects unknown step options at run time. Use the CLI `handoff` for human help with slim clients.
- `--devtools`: bridges upstream `chrome-devtools-mcp` via `CHROME_CDP_MCP_BIN` or `npx` (disabling telemetry by default; pass `--usage-statistics`, `--performance-crux`, `--mcp-package`, or `-- <args>` to override).

In the built-in servers, `browser_act` supports `drag` with `to_ref` / `to_selector` / `to_xy`, `touch`, `steps`, `duration_ms`, and `button`, `download` with `out` / `timeout`, `form` and `fill_form` (`values` object), and `scroll` accepts `touch: true` for a touch scroll swipe; `scroll` also accepts `until_end`, `max_steps`, and `load_more`, and `browser_wait` accepts `stable` / `stable_ms`; `browser_net` accepts `body`, `out`, and `max_chars`; `browser_run` accepts `artifacts` for failure evidence and supports the same step fields as `run`.

Both built-in modes advertise `resources` and `prompts` in `initialize` and include a short workflow in `initialize.instructions`. `resources/list` exposes `chrome-cdp://guide/core` (read it with `resources/read`), and `prompts/list` exposes `chrome_cdp_workflow` (render it with `prompts/get`); both return the same workflow text as `chrome-cdp guide` without adding to the tool schema.

With no mode flag, `chrome-cdp mcp` selects `--devtools` if `CHROME_CDP_MCP_BIN` or `npx` is available, and falls back to `--native` otherwise.

When the built-in `--native` or `--slim` server starts, it does not launch Chrome immediately. The first tool call that needs a browser starts the configured instance, and later calls reuse it. If the MCP launch flags request supervision (`--supervise`, `--auto-restart`, or `--max-memory`), `chrome-cdp mcp` routes them to a detached supervisor instead of starting a bare Chrome process; otherwise it starts Chrome directly. `--attach` is respected and never launches a new browser. When a `--native` client negotiates MCP protocol `2025-06-18` or later (falling back to `2025-03-26`), `browser_snap`, `browser_tabs`, `browser_run`, `browser_console`, and `browser_net` return `outputSchema` and `structuredContent` alongside `content`; `--slim` omits them to keep its schema minimal. `browser_open` and `browser_snap` append a non-secret `! login-detected` reminder when the instance has an unsaved isolated login waiting for user confirmation.

Client configs for Claude Code, Cursor, OpenCode, and Codex, along with Playwright, Puppeteer, SSH forwarding, and OS service examples, are in [integration.md](integration.md).
