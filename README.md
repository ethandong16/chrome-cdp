# chrome-cdp

Run and supervise local Chrome instances over the Chrome DevTools Protocol (CDP), with a pure-Python browser CLI and stdio MCP server.

Uses only the Python 3.10+ standard library. No Node.js, Playwright, or Pillow required.

```bash
chrome-cdp start                     # Launch Chrome on 127.0.0.1:9222
chrome-cdp open https://example.com --snap
chrome-cdp click e1                  # Real CDP mouse input + incremental AX diff
chrome-cdp ls                        # PID, endpoint, mode, RSS memory, tabs, uptime
```

## Example output

Opening a page with `--snap` prints a compressed accessibility tree with `[eN]` refs instead of raw HTML or full DevTools JSON:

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

Subsequent actions print only what changed against the full-tree baseline:

```text
$ chrome-cdp fill e1 "Alice" --stats
filled [e1] textbox "Name"
~ [e1] textbox "Name" val="Alice" focused  (was: val:"old-value", +focused)
# diff +0 -0 ~1 (77 vs 489 chars, -84%)
```

Filtered snapshots (`snap -i`, `snap --selector`, `snap --max-depth`) update the ref map without overwriting the full diff baseline.

## Why use it

- **Share one warm browser**: keep Chrome alive across scripts, Playwright connections, and AI coding agents instead of cold-starting a new browser every run.
- **Keep sessions logged in**: run `chrome-cdp login https://...` to temporarily open a visible window for SSO, 2FA, or CAPTCHAs, then automatically return to headless mode when you close the window.
- **Smaller agent context**: compressed AX trees, incremental diffs after actions, sequential JSON `run` batches, and a `--slim` MCP mode with 4 tools (4,648 chars of schema).
- **No Node.js required**: includes an RFC 6455 WebSocket + CDP client and stdio MCP server in pure Python, while still supporting upstream `chrome-devtools-mcp` via `--devtools`.
- **Safe defaults**: binds to `127.0.0.1`, keeps the Chrome sandbox enabled, stores state under `0700`/`0600` permissions, uses blocking `flock` locks, bypasses `HTTP_PROXY`/`ALL_PROXY` for local CDP probes, and checks exact `--user-data-dir=` boundaries before signaling a PID.

## Installation

Requires Python 3.10+ and an installed Chrome, Chromium, Brave, or Edge binary on Linux or macOS.

```bash
uv tool install chrome-cdp
```

From source:

```bash
git clone https://github.com/ethandong16/chrome-cdp.git
cd chrome-cdp
uv tool install --editable .
```

## Commands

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
chrome-cdp doctor [name] [--json]    # Check Chrome binary, port, state permissions, and MCP
chrome-cdp login [url] [--no-resume] # Open headed window for manual login, then resume headless
```

Run flags (`start`, `restart`, `login`, `mcp`, `doctor`):

| Flag | Env var | Description |
| --- | --- | --- |
| `--name NAME` | `CHROME_CDP_NAME` | Instance name (default `default`) |
| `--port N` | `CHROME_CDP_PORT` | CDP port (default `9222`; `0` lets Chrome pick a free port) |
| `--bind ADDR` | `CHROME_CDP_BIND` | Listen address (default `127.0.0.1`; supports IPv6) |
| `--headed` / `--headless` | — | Show or hide window (`--headless` flips back on `restart`) |
| `--profile DIR` | `CHROME_CDP_PROFILE` | Chrome `--user-data-dir` path |
| `--chrome PATH` | `CHROME_CDP_CHROME` / `CHROME_PATH` | Browser binary path |
| `--gpu` / `--no-gpu` | `CHROME_CDP_GPU` | Explicitly enable or disable GPU acceleration |
| `--extension DIR` | `CHROME_CDP_EXTENSIONS` | Load unpacked extension directory (repeatable) |
| `--proxy URL` | `CHROME_CDP_PROXY` | Proxy server URL (`http://...`, `socks5://...`) |
| `--viewport WxH` | `CHROME_CDP_VIEWPORT` | Window size (e.g. `1280x800`) |
| `--user-agent UA` | `CHROME_CDP_USER_AGENT` | Override User-Agent header |
| `--extra-arg FLAG` | `CHROME_CDP_ARGS` | Extra Chrome flag in `--switch=value` form |
| `--supervise` | — | Run a detached supervisor daemon |
| `--auto-restart` | `CHROME_CDP_AUTO_RESTART` | Restart Chrome with exponential backoff on crash |
| `--max-memory MB` | `CHROME_CDP_MAX_MEMORY` | Restart Chrome after two consecutive RSS breaches over `MB` |
| — | `CHROME_CDP_HOME` | Root state directory (default `$XDG_STATE_HOME/chrome-cdp`) |
| — | `CHROME_CDP_LOG_MAX_BYTES` | Log rotation threshold in bytes (default `5242880`) |
| — | `CHROME_CDP_DEBUG` | Set to `1` to log non-fatal CDP fallback notes to stderr |

### Tabs

```bash
chrome-cdp tabs [ls] [--all] [--json]
chrome-cdp tabs new [url]
chrome-cdp tabs focus <index|id|substring>
chrome-cdp tabs close <target...>
chrome-cdp tabs prune [--keep N] [--blank-only] [--duplicates] [--match REGEX] [--dry-run]
```

### Page interaction

Every action dispatches real CDP mouse or keyboard input and prints an incremental diff (`--no-diff` to skip, `--full` for a full snapshot, `--stats` for size stats). Selectors support `host >>> inner` to pierce open Shadow DOM.

```bash
chrome-cdp open https://example.com --snap       # Auto-starts Chrome if stopped
chrome-cdp snap [-i] [--diff] [--selector CSS] [--urls] [--stats]
chrome-cdp click e4 [--double] [--right] [--on-dialog accept|dismiss] [--dialog-prompt TEXT]
chrome-cdp click --selector "#host >>> #shadow-btn"
chrome-cdp click --xy 420,310
chrome-cdp fill e2 "hello world" [--submit]
chrome-cdp fill --selector "#email" "a@b.com"
chrome-cdp fill --append "more text" [--delay-ms 20]  # Appends without clearing (types into focus)
chrome-cdp press Control+a
chrome-cdp select e3 --value ops                 # Or --label / --index
chrome-cdp scroll down 600                       # Or into-view --ref e8
chrome-cdp wait --text "Results" [--gone] [--timeout 15]
chrome-cdp text [--markdown] [--selector main]
chrome-cdp eval "document.title"
chrome-cdp shot page.png [--som] [--full-page] [--selector CSS]
```

**Set-of-Marks (`shot --som`)**: `snap` flags `<canvas>`, WebGL, complex `<svg>`, and cross-origin `<iframe>` elements with `[cN]` coordinate hints. `shot out.png --som` injects temporary numbered bounding boxes (`[mN]` for interactive controls including open Shadow DOM, `[cN]` for canvases), captures the image, and removes the overlay in a `finally` block. Both `click m3` and `click c1` read from the cached coordinates.

**Batching steps (`run`)**: execute a sequential JSON array of steps in one command (inline JSON, a `.json` file, or `-` for stdin). Attach `"save": "key"` to collect outputs:

```bash
chrome-cdp run '[
  {"open": "https://example.com"},
  {"click": {"selector": "a"}},
  {"wait": {"text": "Example"}},
  {"text": {"selector": "h1", "save": "heading"}}
]'
```

### MCP server

`chrome-cdp mcp` serves stdio JSON-RPC in three modes:

- `--native`: built-in pure-Python server with 9 tools (`browser_open`, `browser_snap`, `browser_act`, `browser_text`, `browser_eval`, `browser_wait`, `browser_shot`, `browser_tabs`, `browser_run`).
- `--slim`: built-in pure-Python server with 4 tools (`browser_open`, `browser_snap`, `browser_act`, `browser_run`).
- `--devtools`: bridges upstream `chrome-devtools-mcp` via `CHROME_CDP_MCP_BIN` or `npx`.

With no flag, `chrome-cdp mcp` uses `--devtools` if `CHROME_CDP_MCP_BIN` or `npx` is available, and falls back to `--native` otherwise.

Copy-paste configurations for Claude Code, Cursor, OpenCode, and Codex, plus Playwright, Puppeteer, SSH forwarding, and systemd/launchd templates are in [docs/integration.md](docs/integration.md).

## Benchmark

Measured locally on Linux with Chrome 158 against a synthetic 30-row dashboard page using `uv run python benchmarks/compare.py`:

| Payload | Chars | vs raw AX | vs full snap |
| --- | ---: | ---: | ---: |
| CDP `getFullAXTree` JSON | 237,814 | baseline | — |
| Raw HTML | 12,177 | -94.9% | — |
| `snap` (full compressed) | 3,168 | -98.7% | baseline |
| `snap -i` (interactive only) | 1,370 | -99.4% | -56.8% |
| `fill` diff (right after `snap -i`) | 77 | -100.0% | -97.6% |
| `click` diff (form submit) | 142 | -99.9% | -95.5% |

- Cold start (`--port 0`): `184.2 ms`; warm `open`: `98.7 ms`
- 4 sequential CLI calls vs single `run` pipeline: `804.1 ms` vs `421.6 ms`
- MCP schema size: `--native` 9 tools (`7,580` chars), `--slim` 4 tools (`4,648` chars)

This is a small synthetic page served over loopback; real SPAs with dynamic frames or heavy updates will see smaller relative savings when most of the tree changes at once (in which case `diff` falls back to printing a full snapshot).

### Real public websites (`benchmarks/real_sites.py`)

Measured on Linux with Chrome 158 (`1280x800`, 3 rounds median p50, 2026-12-07) using `uv run python benchmarks/real_sites.py`:

| Site | Pass | Raw AX JSON | HTML | `snap` (vs AX) | `snap -i` | Action diff | `snap` p50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Hacker News (page 1 → 2) | 3/3 | 636,248 | 32,903 | 11,143 (-98.2%) | 5,879 | 11,068 *(fallback)* | 29 ms |
| Playwright TodoMVC (Unicode) | 3/3 | 15,046 | 963 | 317 (-97.9%) | 181 | 139 | 6 ms |
| SauceDemo (login + sort + cart) | 3/3 | 96,788 | 18,563 | 2,327 (-97.6%) | 1,186 | 134 | 11 ms |
| MDN `IntersectionObserver` | 3/3 | 1,335,623 | 73,060 | 31,717 (-97.6%) | 17,813 | 248 *(search)* | 62 ms |
| GitHub `astral-sh/ruff` Issues | 3/3 | 708,504 | 327,017 | 14,337 (-98.0%) | 7,871 | 3,487 | 55 ms |
| Excalidraw Canvas + MDN Shadow | 3/3 | 92,359 | 61,604 | 1,902 (-97.9%) | 1,307 | 467 | 9 ms |

In an end-to-end comparison with the same LLM (Gemini 4 Neon High, fresh sessions per task) across those 6 public sites, both `chrome-cdp` and `chrome-devtools-mcp` passed 6/6, while `chrome-cdp` reduced total tool output by **65.1%** (`105,121` vs `301,202` chars), wall time by **20.2%** (`405.9s` vs `508.5s`), and total API cost by **22.7%** (`$0.876` vs `$1.133`).

## Comparison and limitations

| Tool | Best for | Trade-offs vs `chrome-cdp` |
| --- | --- | --- |
| **Playwright** | Cross-browser E2E suites, network mocking, tracing, rich assertions | Heavier install; pairs well *on top of* `chrome-cdp` via `connect_over_cdp` |
| **`chrome-devtools-mcp`** | Full DevTools inspection (network, console, Lighthouse, performance traces) | Requires Node.js and exposes a larger tool surface; usable via `chrome-cdp mcp --devtools` |
| **`chrome-cdp`** | Persistent supervised Chrome, low-token page interaction without Node.js | Chromium-only; no built-in network interception, closed Shadow DOM piercing, or Firefox/WebKit support |

Known boundaries:

- Not an anti-bot bypass tool. For sites behind strict bot checks or 2FA, sign in interactively once with `chrome-cdp login` and reuse the profile (for sites issuing session-only cookies such as CAS SSO, keep Chrome running with `chrome-cdp start --headed` instead of restarting into headless).
- JavaScript dialogs (`alert`/`confirm`/`prompt`) are dismissed by Chrome when a standalone CLI connection closes; handle them inline with `click --on-dialog accept|dismiss`.
- Linux and macOS only (uses `flock`, process groups, and `/proc` or `ps`).

## State files

Default instance state lives in `~/.local/state/chrome-cdp/` (mode `0700`); named instances live in `~/.local/state/chrome-cdp/instances/<name>/`:

- `state.json` (`0600`): PID, supervisor PID, port, bind address, WebSocket URL, launch flags, profile path, and log path.
- `chrome.log` (`0600`): browser stdout/stderr, rotated to `chrome.log.1` at 5 MiB (on launch and periodically under supervision).
- `supervisor.log` (`0600`): supervisor crash-restart and memory watchdog log.
- `chrome-profile/`: isolated Chrome `--user-data-dir`.
- `cache/` (`0600`): per-tab AX/SoM ref cache (`<target>.json`) and full diff baseline (`<target>.baseline.json`).

## Security

CDP has no authentication. Any process able to reach the port can drive the browser, evaluate JavaScript, and read cookies in the active profile. Keep the default `127.0.0.1` bind and tunnel over SSH for remote hosts. See [SECURITY.md](SECURITY.md).

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v   # Live headless Chrome suite
```

## License

[MIT](LICENSE)
