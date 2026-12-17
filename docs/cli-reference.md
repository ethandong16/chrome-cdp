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

`ls` also accepts the alias `list`. `rm` deletes the named instance directory, including its default profile and downloads. It refuses to delete the `default` instance.

`--attach` accepts `http://host:port`, `ws://host:port/...` (normalized to HTTP discovery), `host:port`, or a digits-only port on the loopback bind. Ports outside 1..65535 are rejected before any network probe.

`start --console` runs the supervisor loop in the foreground and owns the Chrome process. It cannot be combined with `--attach`, because an attached browser is already running outside this process. `chrome-cdp start --console --attach URL` exits with status 1 and asks you to drop `--console`.

`login` opens a visible window for manual sign-in. Close the window to resume the instance. `--keep-headed` keeps Chrome visible after the restart. `--no-resume` leaves it stopped.

`login --isolated` uses a fresh CDP `BrowserContext`. When the window closes, the command writes captured cookies and per-origin `localStorage`, `sessionStorage`, and IndexedDB snapshots to `pending-login.json`. The `! login-detected` reminder includes the command to save the login.

`login --save` shows the URL, cookie counts, domains, and storage counts, then asks `[y/N]`. Answering `n` discards the pending login. Use `--yes` for non-interactive confirmation after the user agrees. If the login came from a named instance, pass `--name NAME` to select the source. The destination is always the managed `default` profile. `--save` cannot be combined with `--isolated` or a URL.

On approval, `chrome-cdp` merges cookies through CDP and restores site storage through a temporary tab for each origin. `localStorage` and IndexedDB persist in the profile. `sessionStorage` belongs to the temporary tab and disappears when it closes. Saved session-only cookies go into `session-cookies.json` and are restored on startup.

## Exit codes

Commands exit with status 0 on success and status 1 when the requested state or check fails:

- `status` returns 1 when the instance is stopped, the managed process or endpoint has stopped responding, or an attached endpoint is unreachable. `status --json` reports `"running": false` and a `state` of `"stopped"`, `"stale"`, or `"unreachable"`.
- `url` returns 1 and writes `not running` to stderr when the instance is not live.
- `doctor` returns 1 when a required check fails. `doctor --json` prints the report before exiting.
- `run` returns 1 if any step fails, even with `--continue-on-error`. The JSON report identifies each failed step.
- Other command failures, such as an invalid `--attach` URL or a refused operation, print an actionable message to stderr and return 1.
- Invalid command-line usage handled by `argparse` returns 2.

`doctor` checks the resolved `cli` executable path (noting whether it resides in the default OS service `PATH` or an ephemeral cache), the browser binary, and port availability. With `--attach URL`, it checks the external endpoint instead. On Linux and macOS, it checks that group and other users have no access to the state directory and that existing state files have mode `0600`. On Windows it reports `windows-acl`. If set, `CHROME_CDP_MCP_BIN` must point to an executable file. Missing `npx` does not fail the check.

These exit codes make the commands usable in shell conditions, for example `chrome-cdp status --json >/dev/null || chrome-cdp start`.

### When no browser is listening

`open`, `run`, and `tabs new` start Chrome automatically. Before using `view`, `handoff`, or a page command such as `snap` or `click`, run `chrome-cdp start` or `chrome-cdp open URL`. For named instances, use the same `--name` on both commands. See the [integration guide](integration.md#when-no-browser-is-listening) for MCP and `--attach`.

## Launch flags and environment variables

`start`, `restart`, `login`, `mcp`, and `doctor` accept launch flags. CLI flags override environment variables, except that `--extra-arg` appends to `CHROME_CDP_ARGS`.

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
| `--extra-arg=FLAG` | `CHROME_CDP_ARGS` | Extra Chrome flag, e.g. `--extra-arg=--lang=en-US` (repeatable, env var is shell-split) |
| `--supervise` | - | Run a detached supervisor daemon |
| `--auto-restart` | `CHROME_CDP_AUTO_RESTART` | Restart Chrome with exponential backoff on crash |
| `--max-memory MB` | `CHROME_CDP_MAX_MEMORY` | Restart Chrome after two consecutive process-group RSS checks above the threshold in MiB |
| - | `CHROME_CDP_HOME` | Override the [state directory](state-files.md) for all instances |
| - | `CHROME_CDP_DOWNLOAD_DIR` | Download directory (default `downloads/` under the instance directory) |
| - | `CHROME_CDP_LOG_MAX_BYTES` | Log rotation threshold in bytes (default `5242880`, `0` disables) |
| - | `CHROME_CDP_DEBUG` | Set to `1` to print non-fatal CDP fallback diagnostics to stderr |
| - | `CHROME_CDP_MCP_BIN` | Executable path for upstream `chrome-devtools-mcp` |
| `--mcp-package SPEC` | `CHROME_CDP_MCP_PACKAGE` | npm package spec for `mcp --devtools` via `npx` (default `chrome-devtools-mcp@1.15.0`) |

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

`view` and `handoff` each start a viewer on `127.0.0.1` and print a URL containing a random token. Anyone with access to that URL can click, scroll, and type in the selected tab. Keep the URL private. Use `--open` to open it in the default browser.

`view` refreshes the page image with periodic CDP screenshots until you press Ctrl-C. `--port` sets the viewer port, separate from the CDP port. The default (`0`) picks a free port. `--json` prints one line with `url`, `port`, `instance`, `target`, and `page_url` before serving.

`handoff` displays the message and a Done button in its temporary viewer and any other viewers for the same instance. Only one handoff can be pending per instance. A new one replaces the previous request. The command prints `handoff completed` and exits 0 on Done, or exits 1 on timeout (default 300 seconds), cancellation, or replacement. Run `snap` again to check what changed.

`guide` prints the agent workflow (startup behavior, the snapshot/ref loop, waiting, isolation, login, and handoff) without requiring a browser. The same text is available to MCP clients as resource `chrome-cdp://guide/core` and prompt `chrome_cdp_workflow`.

## Page interaction

Every page command accepts `--name` and `--target` (tab index, target ID prefix, or URL/title substring). `open --isolated` and `run --isolated` create their own tabs and reject `--target`. Selectors support `host >>> inner` to pierce open Shadow DOM.

Most actions print an incremental diff by default. Use `--no-diff` to skip it or `--full` for a full snapshot where supported. For `scroll` and `download`, opt in with `--diff`. Use `--stats` for size statistics and `--json` for structured output.

```bash
chrome-cdp open https://example.com --snap [--selector CSS] [--max-depth N]  # Auto-starts Chrome if stopped
chrome-cdp open https://example.com --new-tab --wait domcontentloaded --timeout 30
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
chrome-cdp scroll down --load-more "Load more" --max-steps 10  # Click a load-more control repeatedly
chrome-cdp wait --text "Results" [--gone] [--timeout 15]
chrome-cdp wait --selector "#results"             # Also accepts --url REGEX or --js EXPR
chrome-cdp wait --network-idle [--timeout 15]    # Wait until in-flight fetch/XHR and CDP requests settle
chrome-cdp wait --stable [--stable-ms 500] [--timeout 15]  # Wait until DOM stops changing
chrome-cdp eval "document.title" [--no-await]
chrome-cdp text [--markdown] [--selector main]
chrome-cdp shot [OUT] [--som] [--full-page] [--selector CSS] [--format png|jpeg|webp]  # Defaults to ./chrome-cdp-shot.<fmt> unless --base64
chrome-cdp console [-n 50] [--wait-ms 500]       # Console messages and page errors
chrome-cdp net [--failed] [--type fetch,xhr] [--match REGEX] [-n 50] [--wait-ms 500]  # Resource timings and fetch/XHR requests
chrome-cdp net --match "/api/" --body --out ./net-bodies --max-chars 0  # Save captured response bodies to disk
```

Downloads triggered by actions are saved under the instance's `downloads/` directory (override with `CHROME_CDP_DOWNLOAD_DIR`) and produce a `! downloaded <name> -> <path>` notice. `download` clicks a ref/selector/coordinate target and requires a completed download, optionally into `--out DIR` with `--timeout SECONDS`. Downloaded files remain on disk; only metadata and paths are returned to the agent.

`drag` moves from a source target (`from_ref`, `--selector`, `--xy`) to a destination (`to_ref`, `--to-selector`, `--to-xy`) with an interpolated mouse press/move/release sequence; pass `--touch` for `touchStart`/`touchMove`/`touchEnd` events, and use `--steps` / `--duration-ms` to tune the path and timing. `scroll --touch` sends an `Input.dispatchTouchEvent` swipe at the target point opposite the scroll direction instead of a mouse wheel event and cannot be combined with `into-view` or `--text`.

`net` lists repeated requests to the same URL separately. Use `--failed` to select the attempts that failed. `net --body` reports response bodies captured from fetch/XHR page hooks and live CDP network events. `--max-chars` limits each inline preview (default 2,000). `--out DIR` writes the captured bodies to disk and reports their paths. Use `--max-chars 0` to omit previews from JSON as well. Page hooks retain at most 1,048,576 characters per body.

Snapshots, diffs, and form results show `***` for fields that look like credentials. `open --snap`, `snap`, `form`, and `fill_form` accept `--redact all` to hide all field values or `--redact off` to show them. Redaction applies to output. [Cached snapshots](../SECURITY.md#sensitive-data-on-disk) can still contain the original values.

`form` lists each control's type, label, value, and flags. `form --json` also includes names, IDs, select options, and validation messages. `fill_form` accepts a JSON object keyed by label, name, ID, or placeholder (or a `{"values": {...}}` wrapper). Pass the JSON inline, as a file path, or via `-` for stdin. The command dispatches input and change events and reports invalid fields in a `! form-invalid` notice.

`--role` and `--text` provide semantic locators when no stable ref or CSS selector is available: `click --role button --text Save`, `fill --role textbox --text Email a@b.com`, or `click --text "Next"`. The role and accessible name/text are matched against a fresh transient AX tree, preferring exact names and interactive elements; ambiguous or missing matches fail with a clear error. Semantic locators cannot be combined with ref/selector/xy targets.

`hover` dispatches a real `mouseMoved` event over a ref, selector, viewport point, or semantic locator, so CSS hover menus and tooltips open before the next action. `console` merges `console.*` calls, page exceptions, and log entries; `net` merges navigation/resource timings, failed resource loads, and live fetch/XHR events. Both accept `-n` to limit the most recent entries and `--wait-ms` to collect live events before printing. Use `--json` for the raw entry list.

`scroll --until-end` repeats scrolling until scroll position/size metrics stop changing or `--max-steps` is reached (default 20). `scroll --load-more TEXT` repeatedly clicks a visible element containing `TEXT` until it disappears or `--max-steps` is reached. `wait --stable` waits until DOM element count, text/html length, and scroll dimensions stay unchanged for `--stable-ms` (default 500).

`open --wait` accepts `none`, `domcontentloaded`, `load` (default), or `networkidle`. Navigation times out after 30 seconds by default. The separate `wait` command defaults to 15 seconds. `wait --network-idle` tracks in-flight `fetch`/XHR and CDP network requests. For `setTimeout`-driven DOM updates, use `wait --text` or `wait --selector`.

`click` accepts a primary click through a decorative icon inside the control's associated label. A nested link or button still counts as an obstruction.

`click`, `fill`, and `press` dismiss unexpected JavaScript dialogs. Pass `--on-dialog accept|dismiss` to handle an expected dialog. `open` accepts dialogs during navigation by default and appends `! http-status <code>: <url>` when the main document responds with HTTP 4xx or 5xx.

`open` and `snap` append a single `! auth-required (confidence): reason` line when the page looks like a login gate: an HTTP 401/403 main document, a login/SSO redirect, or a visible password or one-time-code form on a short page. Public pages with a login modal are not flagged.

`snap --find REGEX` searches the rendered snapshot with a case-insensitive regular expression and prints matching lines plus two context lines on either side, marking matches with `>` and separating far-apart blocks with `...`. It always refreshes cached refs. Only unfiltered snapshots replace the full diff baseline. `--find` cannot be combined with `--diff` or `--json`.

`snap` flags `<canvas>`, WebGL, complex `<svg>`, and cross-origin `<iframe>` elements with `[cN]` coordinate hints. `shot out.png --som` injects temporary numbered bounding boxes (`[mN]` for interactive controls including open Shadow DOM and same-origin iframes, `[cN]` for canvas/vision regions), takes the screenshot, and removes the overlay in a `finally` block. Both `click m3` and `click c1` read from the cached coordinates.

## Run pipelines

To batch multiple actions in one command, pass a JSON array to `run` (inline JSON, a `.json` file path, or `-` for stdin). Supported step keys are `open`, `snap`, `click`, `download`, `upload`, `form`, `fill_form`, `hover`, `drag`, `fill`, `press`, `select`, `scroll`, `wait`, `expect`, `eval`, `text`, and `shot`. Attach `"save": "key"` to collect step output in the returned `saved` object.

```bash
chrome-cdp run '[
  {"open": "https://example.com"},
  {"expect": {"text": "Example", "selector": "h1", "count": 1}},
  {"text": {"selector": "h1", "save": "heading"}}
]'
```

`expect` checks `text`, `selector`, `gone`, `url` (regex), `title`, `js`, `console_errors=false`, and `net_failed=false`. Use `count`, `visible`, or `value` with a `selector`. The check runs once by default. Set `timeout` in seconds to retry while the page updates.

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

`chrome-cdp mcp` serves newline-delimited JSON-RPC 2.0 over stdio in three modes.

- `--native` runs the built-in Python server with 12 tools (`browser_open`, `browser_snap`, `browser_act`, `browser_text`, `browser_eval`, `browser_wait`, `browser_shot`, `browser_tabs`, `browser_run`, `browser_handoff`, `browser_console`, `browser_net`). `browser_handoff` opens a temporary loopback viewer when possible and waits for Done or timeout.
- `--slim` exposes four tools (`browser_open`, `browser_snap`, `browser_act`, `browser_run`). It omits parameter descriptions and uses a compact `browser_run` schema. The server still rejects unknown step options. Use the CLI `handoff` for human help with slim clients.
- `--devtools` starts or reuses Chrome before launching `chrome-devtools-mcp` via `CHROME_CDP_MCP_BIN` or `npx`. Usage statistics and CrUX lookups are off by default. Use `--usage-statistics` or `--performance-crux` to enable them, `--mcp-package` to select the npm package, and `-- <args>` to pass arguments upstream.

In both built-in modes, `browser_open` returns a snapshot by default. Set `snap: false` to skip it. `browser_open` and `browser_run` accept `isolated: true`. In native mode, `browser_tabs` also accepts it for `new` and `prune`.

For `browser_act`, use `form` to inspect fields or `fill_form` with a `values` object to fill them. `download` accepts `out` and `timeout`. `drag` takes a destination (`to_ref`, `to_selector`, or `to_xy`) and optional `steps`, `duration_ms`, and `button`. `drag` and `scroll` accept `touch: true`. For repeated scrolling, use `until_end`, `max_steps`, or `load_more`.

`browser_run` accepts the same steps as [CLI pipelines](#run-pipelines). Use `artifacts` for failure reports and `stop_on_error: false` to keep going after a failed step. Request mocking (`run --mock`) is CLI-only.

`browser_snap`, the `form` and `fill_form` actions, and the corresponding pipeline steps accept `redact`. In native mode, `browser_wait` accepts `stable` and `stable_ms`, and `browser_net` accepts `body`, `out`, and `max_chars`.

Both built-in modes include a short workflow in `initialize.instructions`. Use `resources/read` with `chrome-cdp://guide/core` or `prompts/get` with `chrome_cdp_workflow` for the full text of `chrome-cdp guide`.

With no mode flag, `chrome-cdp mcp` selects `--devtools` if `CHROME_CDP_MCP_BIN` or `npx` is available, and falls back to `--native` otherwise.

Use `--print-config CLIENT` (`opencode`, `claude`, `codex`, `claude-desktop`, `cursor`, `json`) or `--install CLIENT` (`opencode`, `claude`, `codex`, optionally with `--dry-run`) to generate or run a client registration command with the resolved absolute path to `chrome-cdp` and an explicit mode flag (`--native` by default). Explicit launch flags (`--name`, `--port`, `--auto-restart`, `--attach`, etc.) are forwarded into the generated server command.

The built-in servers start Chrome on the first tool call that needs a browser. Later calls reuse the instance. Pass `--supervise`, `--auto-restart`, or `--max-memory` to start a detached supervisor. `--attach` requires an existing browser.

In native mode, `tools/list` includes `outputSchema` for `browser_snap`, `browser_tabs`, `browser_run`, `browser_console`, and `browser_net`. With protocol `2025-06-18`, these tools return `structuredContent` alongside `content`. Clients using `2025-03-26` or `--slim` get text results only.

Client configs for Claude Code, Cursor, OpenCode, and Codex, along with Playwright, Puppeteer, SSH forwarding, and OS service examples, are in [integration.md](integration.md).
