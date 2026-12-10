# chrome-cdp

[![CI](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml/badge.svg)](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![Python versions](https://img.shields.io/pypi/pyversions/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/ethandong16/chrome-cdp/blob/master/LICENSE)

`chrome-cdp` runs and supervises local Chrome instances over the Chrome DevTools Protocol (CDP), and exposes them as a browser CLI and a stdio MCP server for agents and scripts.

It is pure Python: the WebSocket client, CDP client, and MCP server are all built on the Python 3.10+ standard library, so a run needs no Node.js, Playwright, or extra packages.

**Why it is different**

- **No runtime dependencies.** The RFC 6455 WebSocket client, CDP client, and stdio MCP server ship in the package and use only the standard library.
- **Small LLM payloads.** On the 30-row synthetic dashboard benchmark, a compressed snapshot is 3,168 characters against 237,810 for raw `getFullAXTree` JSON, and a fill diff is 77 characters. On the larger local fixture page, a snapshot is 14.5% of raw HTML and a click diff is 1.4% of a full snapshot. The 4-tool `--slim` MCP schema is 3,335 characters. All three numbers come from scripts in `benchmarks/`.
- **Sessions survive the headless switch.** `chrome-cdp login` opens a visible window on the same profile for SSO, 2FA, or CAPTCHAs, captures session-only cookies in memory, and resumes headless when the window closes.
- **Built for long-running agents.** Named instances, crash auto-restart with backoff, an RSS watchdog, and loopback-only defaults keep a browser available across many tool calls.

![chrome-cdp demo](https://raw.githubusercontent.com/ethandong16/chrome-cdp/master/docs/demo.gif)

## Quick start

Requires Python 3.10+ and an installed Chrome, Chromium, Brave, or Microsoft Edge binary on Linux or macOS.

```bash
uv tool install chrome-cdp
```

`pipx install chrome-cdp` works as an alternative. Then drive a browser:

```bash
chrome-cdp start
chrome-cdp open https://example.com --snap
chrome-cdp click e1 --stats
chrome-cdp text --markdown
```

`open --snap` prints a compressed accessibility (AX) tree with `[eN]` refs instead of raw HTML:

```text
@ http://127.0.0.1:37265/ | Playground
h1 "Playground Title"
[e1] textbox "Name" val="old-value"
[e2] combobox "Role" val="Developer" collapsed
  [e3] option "Developer" selected
  [e4] option "Operator"
[e5] checkbox "Accept terms"
[e6] button "Save Profile"
"idle"
! vision: [c1] <canvas> 322x182 @(8,195) center=(169,286) "Game Canvas"
```

### Other install methods

From source:

```bash
git clone https://github.com/ethandong16/chrome-cdp.git
cd chrome-cdp
uv tool install --editable .
```

## How it compares

| Capability | chrome-cdp | chrome-devtools-mcp | Playwright MCP | Puppeteer |
| --- | --- | --- | --- | --- |
| Runtime dependencies | none (stdlib) | Node.js | Node.js, Playwright browsers | Node.js, Chrome download |
| MCP tool schema size | 3,335 chars (4 tools), 15,005 chars (11 tools) | not measured here | not measured here | no MCP server |
| Compressed AX snapshot with diffs | yes, compressed tree plus incremental diffs | partial, snapshot without diffs | partial, aria snapshot without diffs | no |
| Headed SSO login takeover | yes, `login` resumes headless | no | partial, headed browser with persistent profile | no |
| Multi-instance with crash supervisor | yes, named instances, auto-restart, RSS watchdog | no | no | no |
| Network and console diagnostics | yes, `net` and `console` commands | yes, full DevTools access | partial, request list and console messages | partial, through page events in code |
| Cross-browser support | no, Chromium only | no, Chrome | yes, Chromium, Firefox, WebKit | yes, Chrome and Firefox |
| Request interception and mocking | yes, `run --mock rules.json` (CDP `Fetch`) | no | yes, route handlers | yes, `setRequestInterception` |

Schema sizes for `chrome-cdp` come from `benchmarks/compare.py`. Cells for other tools describe their documented feature sets at the time of writing; check their own docs before relying on a cell.

A Playwright or Puppeteer script can still drive the same browser through `connect_over_cdp` (Playwright) or `connect` (Puppeteer) while `chrome-cdp` supervises it.

### Known boundaries

- `chrome-cdp` is not an anti-bot bypass tool. For sites behind strict bot checks or 2FA, sign in once with `chrome-cdp login` and reuse the profile. Login captures session-only cookies (such as CAS SSO) in memory and restores them after the headless restart. If a site still drops the session because it binds auth to browser memory, window state, or headed fingerprints, resume with `chrome-cdp login --keep-headed` (or run `chrome-cdp start --headed`). For a browser you started yourself, use `chrome-cdp start --attach http://127.0.0.1:9222` instead of pointing `--profile` at your daily profile.
- Chrome dismisses open JavaScript dialogs (`alert`, `confirm`, `prompt`) when a standalone CLI WebSocket connection closes. Handle expected dialogs inline with `click --on-dialog accept|dismiss`.
- Closed shadow roots are not pierced. `snap`, `text`, and `>>>` selectors traverse open shadow roots only; components that attach a `closed` shadow root stay opaque to the accessibility tree.
- Child frames are stitched up to 24 frames and 4 levels of nesting. Out-of-process (cross-origin) iframes are attached as separate targets, so very deeply nested or heavily framed pages may drop the deepest subtrees from a snapshot.
- Linux and macOS only (relies on `flock`, POSIX process groups, and `/proc` or `ps`). Windows is not supported.
- Closed Shadow DOM is not pierced. Selectors support `host >>> inner` for open shadow roots only.

## How snapshots and diffs work

Opening a page with `--snap` prints a compressed accessibility (AX) tree with `[eN]` refs instead of raw HTML or full DevTools JSON:

```text
@ http://127.0.0.1:37265/ | Playground
h1 "Playground Title"
[e1] textbox "Name" val="old-value"
[e2] combobox "Role" val="Developer" collapsed
  [e3] option "Developer" selected
  [e4] option "Operator"
[e5] checkbox "Accept terms"
[e6] button "Save Profile"
"idle"
! vision: [c1] <canvas> 322x182 @(8,195) center=(169,286) "Game Canvas"
```

Subsequent actions print only what changed relative to the stored full-tree baseline:

```text
$ chrome-cdp fill e1 "Alice" --stats
filled [e1] textbox "Name"
~ [e1] textbox "Name" val="Alice" focused  (was: val:"old-value", +focused)
# diff +0 -0 ~1 (77 vs 489 chars, -84%)
```

Filtered snapshots (`snap -i`, `snap --selector`, `snap --max-depth`) update the ref map for targeting without overwriting the full diff baseline. When a large portion of the page changes at once (such as a full navigation), the diff falls back to printing a full snapshot.

Snapshots stitch both same-origin and out-of-process child iframe AX subtrees under their parent `<iframe>` node, so content inside cross-origin iframes appears in snapshots and diffs. Snapshots also inspect computed `cursor: pointer` styles so clickable non-ARIA `<div>` and `<span>` elements receive `[eN] clickable` refs.

## Design goals

- Reuse one running browser across shell scripts, Playwright or Puppeteer connections, and AI agents instead of cold-starting Chrome for each run.
- Keep authenticated sessions isolated per instance. Run `chrome-cdp login https://...` to open a visible window on the same profile for SSO, 2FA, or CAPTCHAs, then return to headless mode when the window closes. Session-only cookies created during login are captured in memory and restored after the restart; `--keep-headed` resumes in a visible window for sites that bind sessions to browser memory or headed fingerprints.
- Reduce prompt and tool payload size via compressed AX trees, incremental diffs, sequential JSON `run` batches, and a `--slim` MCP mode. Measured with `benchmarks/compare.py`, the 4-tool slim schema is 3,335 characters and the 11-tool native schema is 15,005 characters.
- Ship without Node.js. A pure-Python RFC 6455 WebSocket client, CDP client, and stdio MCP server are built in, while `chrome-cdp mcp --devtools` still bridges upstream `chrome-devtools-mcp` when preferred.
- Enforce safe local defaults: bind to `127.0.0.1`, keep Chrome's sandbox on, store state under `0700` directories and `0600` files, serialize state changes with blocking `flock`, bypass `HTTP_PROXY` and `ALL_PROXY` for local CDP probes, and verify exact `--user-data-dir=` boundaries before signaling a PID.

## CLI reference

### Process lifecycle and multi-instance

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
chrome-cdp login [url] [--no-resume] [--keep-headed]  # Open headed login, restore session cookies, then resume
chrome-cdp start --attach http://127.0.0.1:9222       # Reuse a Chrome you started yourself
```

`ls` also accepts the alias `list`. `rm` refuses to delete the `default` instance.

`start --console` runs the supervisor loop in the foreground and owns the Chrome process. It cannot be combined with `--attach`, because an attached browser is already running outside this process. `chrome-cdp start --console --attach URL` exits with status 1 and asks you to drop `--console`.

### Exit codes

Commands exit with status 0 on success and status 1 when the requested state or check fails:

- `status` returns 1 when the instance is stopped, the state is stale (the recorded PID is gone), or an attached endpoint is unreachable. With `--json`, the output still describes the state (`{"running": false, "state": "stopped"}`, `"stale"`, or `"unreachable"`).
- `url` returns 1 and writes `not running` to stderr when the instance is not live.
- `doctor` returns 1 when any check fails, including a missing browser binary, a port already in use, a state directory without `0700`, a state file without `0600`, or an unusable MCP backend. With `--json`, the report is printed before the non-zero exit.
- Other command failures, such as an invalid `--attach` URL or a refused operation, print an actionable message to stderr and return 1.
- Invalid command-line usage handled by `argparse` returns 2.

`doctor` reports the browser binary, port binding, state directory mode, and each state file mode. It expects `0700` on the state directory and `0600` on `state.json`, `lock`, `chrome.log`, `supervisor.log`, and `active_target`, and warns when a file is readable by group or others. It also checks the MCP backends: `CHROME_CDP_MCP_BIN` must point to an executable file, and the built-in native server reports whether `npx` is available for `--devtools`. Missing `npx` does not fail the check because the native server needs no Node.js.

These exit codes make the commands usable in shell conditions, for example `chrome-cdp status --json >/dev/null || chrome-cdp start`.

### Launch flags and environment variables

Run flags apply to `start`, `restart`, `login`, `mcp`, and `doctor` (CLI flags override environment variables):

| Flag | Env var | Description |
| --- | --- | --- |
| `--name NAME` | `CHROME_CDP_NAME` | Instance name (default `default`) |
| `--port N` | `CHROME_CDP_PORT` | CDP port (default `9222`; `0` lets Chrome pick a free port) |
| `--bind ADDR` | `CHROME_CDP_BIND` | Listen address (default `127.0.0.1`; supports IPv6) |
| `--headed` / `--headless` | - | Show or hide the browser window (`restart` keeps prior mode unless set) |
| `--profile DIR` | `CHROME_CDP_PROFILE` | Chrome `--user-data-dir` path |
| `--attach [URL]` | - | Attach to an existing CDP endpoint instead of launching Chrome (default `http://127.0.0.1:<port>`) |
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
| - | `CHROME_CDP_HOME` | Root state directory (default `$XDG_STATE_HOME/chrome-cdp`) |
| - | `CHROME_CDP_LOG_MAX_BYTES` | Log rotation threshold in bytes (default `5242880`, `0` disables) |
| - | `CHROME_CDP_DEBUG` | Set to `1` to print non-fatal CDP fallback diagnostics to stderr |
| - | `CHROME_CDP_MCP_BIN` | Executable path for upstream `chrome-devtools-mcp` |
| - | `CHROME_CDP_MCP_PACKAGE` | npm package spec for `npx` (default `chrome-devtools-mcp@1.15.0`) |

### Tabs

```bash
chrome-cdp tabs [ls] [--all] [--json]
chrome-cdp tabs new [url] [--json]
chrome-cdp tabs focus <index|id|substring>
chrome-cdp tabs close <target...>
chrome-cdp tabs prune [--keep N] [--blank-only] [--duplicates] [--match REGEX] [--dry-run]
```

### Page interaction

Every page command accepts `--name` and `--target` (tab index, target ID prefix, or URL/title substring). Action commands dispatch real CDP mouse or keyboard input and print an incremental diff (`--no-diff` to skip, `--full` for a full snapshot, `--stats` for size stats, `--json` for structured output). Selectors support `host >>> inner` to pierce open Shadow DOM.

```bash
chrome-cdp open https://example.com --snap       # Auto-starts Chrome if stopped
chrome-cdp snap [-i] [--all-refs] [--diff] [--selector CSS] [--max-depth N] [--urls] [--stats]
chrome-cdp click e4 [--double] [--right] [--on-dialog accept|dismiss] [--dialog-prompt TEXT]
chrome-cdp click --selector "#host >>> #shadow-btn"
chrome-cdp click --xy 420,310
chrome-cdp hover e4 [--no-diff] [--full] [--stats]   # Move the pointer without clicking
chrome-cdp hover --selector "#menu"
chrome-cdp hover --xy 420,310
chrome-cdp fill e2 "hello world" [--submit]
chrome-cdp fill --selector "#email" "a@b.com"
chrome-cdp fill --append "more text" [--delay-ms 20]  # Appends without clearing (uses focus if untargeted)
chrome-cdp press Control+a
chrome-cdp select e3 --value ops                 # Or --label / --index
chrome-cdp scroll down 600                       # Or into-view --ref e8
chrome-cdp wait --text "Results" [--gone] [--timeout 15]
chrome-cdp eval "document.title" [--no-await]
chrome-cdp text [--markdown] [--selector main]
chrome-cdp shot page.png [--som] [--full-page] [--selector CSS] [--format png|jpeg|webp]
chrome-cdp console [-n 50] [--wait-ms 500]       # Console messages and page errors
chrome-cdp net [--failed] [-n 50] [--wait-ms 500] # Resource timings and fetch/XHR requests
```

`hover` dispatches a real `mouseMoved` event over a ref, selector, or viewport point, so CSS hover menus and tooltips open before the next action. `console` merges `console.*` calls, page exceptions, and log entries; `net` merges resource timings with live fetch/XHR events. Both accept `-n` to limit the most recent entries and `--wait-ms` to collect live events before printing. Use `--json` for the raw entry list.

`open` and `snap` append a single `! auth-required (confidence): reason` line when the page looks like a login gate: an HTTP 401/403 main document, a login/SSO redirect, or a visible password or one-time-code form on a short page. Public pages with a login modal are not flagged.

`snap` flags `<canvas>`, WebGL, complex `<svg>`, and cross-origin `<iframe>` elements with `[cN]` coordinate hints. `shot out.png --som` injects temporary numbered bounding boxes (`[mN]` for interactive controls including open Shadow DOM and same-origin iframes, `[cN]` for canvas/vision regions), takes the screenshot, and removes the overlay in a `finally` block. Both `click m3` and `click c1` read from the cached coordinates.

To batch multiple actions in one command, pass a JSON array to `run` (inline JSON, a `.json` file path, or `-` for stdin). Supported step keys are `open`, `snap`, `click`, `hover`, `fill`, `press`, `select`, `scroll`, `wait`, `eval`, `text`, and `shot`. Attach `"save": "key"` to collect step output into the returned `saved` object:

```bash
chrome-cdp run '[
  {"open": "https://example.com"},
  {"click": {"selector": "a"}},
  {"wait": {"text": "Example"}},
  {"text": {"selector": "h1", "save": "heading"}}
]'
```

Pass `--diff` to include AX diffs on each action step, or `--continue-on-error` to keep running after a step fails.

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

### MCP server

`chrome-cdp mcp` serves newline-delimited JSON-RPC 2.0 over stdio in three modes:

- `--native`: built-in pure-Python server with 11 tools (`browser_open`, `browser_snap`, `browser_act`, `browser_text`, `browser_eval`, `browser_wait`, `browser_shot`, `browser_tabs`, `browser_run`, `browser_console`, `browser_net`).
- `--slim`: built-in pure-Python server with 4 tools (`browser_open`, `browser_snap`, `browser_act`, `browser_run`). It uses a compact `browser_run` step schema and omits per-parameter descriptions, so its tool list stays small; the server still rejects unknown step options at run time.
- `--devtools`: bridges upstream `chrome-devtools-mcp` via `CHROME_CDP_MCP_BIN` or `npx` (disabling telemetry by default; pass `--usage-statistics`, `--performance-crux`, `--mcp-package`, or `-- <args>` to override).

With no mode flag, `chrome-cdp mcp` selects `--devtools` if `CHROME_CDP_MCP_BIN` or `npx` is available, and falls back to `--native` otherwise.

When the built-in `--native` or `--slim` server starts, it does not launch Chrome immediately. The first tool call that needs a browser starts the configured instance, and later calls reuse it. If the MCP launch flags request supervision (`--supervise`, `--auto-restart`, or `--max-memory`), `chrome-cdp mcp` routes them to a detached supervisor instead of starting a bare Chrome process; otherwise it starts Chrome directly. `--attach` is respected and never launches a new browser. When a `--native` client negotiates MCP protocol `2025-06-18` or later (falling back to `2025-03-26`), `browser_snap`, `browser_tabs`, `browser_run`, `browser_console`, and `browser_net` return `outputSchema` and `structuredContent` alongside `content`; `--slim` omits them to keep its schema minimal.

Client configs for Claude Code, Cursor, OpenCode, and Codex, along with Playwright, Puppeteer, SSH forwarding, and OS service examples, are in [docs/integration.md](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md).

## Benchmarks

Every number in this section comes from one of the three scripts below, and each subsection states the command that produces its table. Numbers are medians from a single Linux machine, so treat them as relative size and latency comparisons rather than universal figures. Reproduce them on your hardware before quoting them.

### Synthetic dashboard (`benchmarks/compare.py`, 30 rows)

Run `uv run python benchmarks/compare.py`. It checks for a Chrome, Chromium, Brave, or Edge binary first and prints an actionable error if none is found. `--rounds` (default 1) and `--warmup` control repetition and report the median of measured rounds.

The latency numbers include Python process startup and module imports for each CLI call, so they measure the real command overhead rather than only CDP round-trip time.

Measured locally on Linux with Chrome 158.0.8127.107 against a synthetic 30-row dashboard page using `uv run python benchmarks/compare.py`:

| Payload | Chars | vs raw AX | vs full snap |
| --- | ---: | ---: | ---: |
| CDP `getFullAXTree` JSON | 237,814 | baseline | - |
| Raw HTML | 12,177 | -94.9% | - |
| `snap` (full compressed) | 3,168 | -98.7% | baseline |
| `snap -i` (interactive only) | 1,370 | -99.4% | -56.8% |
| `fill` diff (right after `snap -i`) | 77 | -100.0% | -97.6% |
| `click` diff (form submit) | 142 | -99.9% | -95.5% |

- Cold start (`--port 0`): `177.5 ms`; warm `open`: `92.0 ms`
- 4 sequential CLI calls vs single `run` pipeline: `566.8 ms` vs `366.4 ms`
- MCP schema size: `--native` 11 tools (`15,005` chars), `--slim` 4 tools (`3,335` chars)

This synthetic page runs over loopback and has a small, predictable DOM. Pages where most of the tree changes at once trigger a full-snapshot fallback instead of a short diff.

### Local fixtures (`benchmarks/local_fixtures.py`, larger pages)

The fixture pages under `benchmarks/fixtures/` are self-contained HTML with inline CSS and JavaScript and no external requests. The script serves them over loopback, starts an isolated Chrome instance in a temporary `CHROME_CDP_HOME`, and measures payload sizes per fixture. It clears the ref cache before every fixture so ref ids and output sizes do not depend on earlier navigations.

```bash
uv run python benchmarks/local_fixtures.py
uv run python benchmarks/local_fixtures.py --check
```

`--rounds` (default 3) repeats the measurements and reports the median. `--json PATH` writes the aggregated result. `--check` exits nonzero when the dashboard snapshot-to-raw ratio exceeds `0.25` or the dashboard click diff exceeds 10 percent of the full snapshot. It uses those two dashboard thresholds because a single text change is a much larger fraction of the smaller shadow, frame, and canvas pages.

Measured on Linux with Chrome 158.0.8127.107 using `uv run python benchmarks/local_fixtures.py` (3 rounds, median, 2026-12-09):

| Fixture | Raw HTML | `open --snap --stats` | snap/raw | `snap -i` | `text --markdown` | click diff | diff/full |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dashboard | 53,888 | 7,820 | 14.5% | 2,032 | 4,269 | 108 | 1.4% |
| shadow | 3,173 | 611 | 19.3% | 311 | 287 | 78 | 14.1% |
| frames | 1,338 | 764 | 57.1% | 474 | 259 | 111 | 15.6% |
| canvas | 5,803 | 642 | 11.1% | 378 | 143 | 120 | 32.9% |

The fixture pages are static, so these sizes should stay stable across machines. Latency is not measured here. Use `benchmarks/compare.py` for CLI latency and the `run` pipeline comparison.

### Public websites (`benchmarks/real_sites.py`)

Start the dedicated instance before running the script:

```bash
chrome-cdp start bench-pub --port 0
uv run python benchmarks/real_sites.py --instance bench-pub --rounds 3
```

The script connects to an already running instance and exits with status 2 with a startup hint if `bench-pub` is not running. It clears the instance snapshot cache between rounds so each round starts from a clean ref map, and `--json` prints the full results to stdout. Network access to the public test sites is required.

Measured on Linux with Chrome 158 (`1280x800`, 3 rounds median p50, 2026-12-07) using `uv run python benchmarks/real_sites.py`. These numbers depend on live third-party sites and can change as those sites change their markup, scripts, or network behavior:

| Site | Pass | Raw AX JSON | HTML | `snap` (vs AX) | `snap -i` | Action diff | `snap` p50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Hacker News (page 1 to 2) | 3/3 | 636,248 | 32,903 | 11,143 (-98.2%) | 5,879 | 11,068 (fallback) | 29 ms |
| Playwright TodoMVC (Unicode) | 3/3 | 15,046 | 963 | 317 (-97.9%) | 181 | 139 | 6 ms |
| SauceDemo (login, sort, cart) | 3/3 | 96,788 | 18,563 | 2,327 (-97.6%) | 1,186 | 134 | 11 ms |
| MDN `IntersectionObserver` | 3/3 | 1,335,623 | 73,060 | 31,717 (-97.6%) | 17,813 | 248 (search) | 62 ms |
| GitHub `astral-sh/ruff` Issues | 3/3 | 708,504 | 327,017 | 14,337 (-98.0%) | 7,871 | 3,487 | 55 ms |
| Excalidraw Canvas + MDN Shadow | 3/3 | 92,359 | 61,604 | 1,902 (-97.9%) | 1,307 | 467 | 9 ms |

`benchmarks/real_sites.py` also includes a 7th scenario checking canvas and `shot --som` detection inside the ECharts editor's blank-`src` iframe.

## State files and security

Default instance state lives in `~/.local/state/chrome-cdp/` (mode `0700`); named instances live in `~/.local/state/chrome-cdp/instances/<name>/` (mode `0700`):

- `state.json` (`0600`): PID, supervisor PID, port, bind address, WebSocket URL, launch flags, profile path, and log path.
- `lock` (`0600`): exclusive `flock` coordination file.
- `active_target` (`0600`): remembered active tab target ID.
- `chrome.log` (`0600`): browser stdout/stderr, rotated to `chrome.log.1` at 5 MiB.
- `supervisor.log` (`0600`): supervisor crash-restart and memory watchdog log.
- `chrome-profile/`: isolated Chrome `--user-data-dir`.
- `cache/` (`0700` dir, `0600` files): per-tab ref cache (`<target>.json`) and full diff baseline (`<target>.baseline.json`).

Session-only cookie snapshots used by `login`, `restart`, and supervisor restarts live only in process memory; `chrome-cdp` never writes cookie values to disk. `login` and `restart` capture immediately before shutdown; a supervised process refreshes its snapshot every 30 seconds, so a hard crash can lose session changes made in the last interval. An attached instance (`--attach`) records the external endpoint in `state.json` and never signals or stops the external browser.

CDP itself has no authentication. Any local process able to reach the port can drive the browser, evaluate JavaScript, and read cookies in the active profile. Keep the default `127.0.0.1` bind and tunnel over SSH when accessing a remote host. See [SECURITY.md](https://github.com/ethandong16/chrome-cdp/blob/master/SECURITY.md) for details.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
for f in src/chrome_cdp/js/*.js; do node --check "$f"; done
CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v
uv build
```

## License

[MIT](https://github.com/ethandong16/chrome-cdp/blob/master/LICENSE)
