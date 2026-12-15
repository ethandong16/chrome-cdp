# chrome-cdp

[![CI](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml/badge.svg)](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![Python versions](https://img.shields.io/pypi/pyversions/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/ethandong16/chrome-cdp/blob/master/LICENSE)

`chrome-cdp` runs and supervises local Chrome instances over the Chrome DevTools Protocol (CDP), and exposes them as a browser CLI and a stdio MCP server for agents and scripts.

It is pure Python: the WebSocket client, CDP client, and MCP server are all built on the Python 3.10+ standard library, so a run needs no Node.js, Playwright, or extra packages.

**Why it is different**

- **No runtime dependencies.** The RFC 6455 WebSocket client, CDP client, and stdio MCP server ship in the package and use only the standard library.
- **Small LLM payloads.** On the 30-row synthetic dashboard benchmark, a compressed snapshot is 3,168 characters against 237,810 for raw `getFullAXTree` JSON, and a fill diff is 77 characters. On the larger local fixture page, a snapshot is 14.5% of raw HTML and a click diff is 1.4% of a full snapshot. The 4-tool `--slim` MCP schema is 4,594 characters and the 12-tool native schema is 26,400 characters. All of these numbers come from scripts in `benchmarks/`.
- **Sessions survive the headless switch.** `chrome-cdp login` opens a visible window on the same profile for SSO, 2FA, or CAPTCHAs, captures session-only cookies in memory, and resumes headless when the window closes. `login --isolated` keeps the default profile untouched and only promotes the cookies after the user confirms with `login --save`.
- **Built for long-running agents.** Named instances, crash auto-restart with backoff, an RSS watchdog, and loopback-only defaults keep a browser available across many tool calls.
- **Human handoff when a person is needed.** `chrome-cdp view` serves a loopback live viewer with a random token, and `chrome-cdp handoff "..."` (or MCP `browser_handoff`) blocks until a person presses Done or the timeout expires.

![chrome-cdp demo](https://raw.githubusercontent.com/ethandong16/chrome-cdp/master/docs/demo.gif)

## Quick start

Requires Python 3.10+ and an installed Chrome, Chromium, Brave, or Microsoft Edge binary on Linux, macOS, or Windows (experimental).

```bash
uv tool install chrome-cdp
```

`pipx install chrome-cdp` works as an alternative, and `uvx chrome-cdp` runs the CLI without a persistent install. Every feature uses only the Python standard library. Then drive a browser:

```bash
chrome-cdp start
chrome-cdp open https://example.com --snap
chrome-cdp click e1 --stats
chrome-cdp drag e1 e2 --steps 10 --duration-ms 250
chrome-cdp scroll down 400 --touch
chrome-cdp download --selector "a[download]" --out ./downloads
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

### Saving an isolated login

To sign in without modifying the default profile until the user approves:

```bash
chrome-cdp login https://example.com --isolated
# After the login window closes, Chrome-CDP prints a reminder and stores the
# cookies in a private pending file. After the user confirms:
chrome-cdp login --save --yes
```

`login --save` merges cookies only into the global `default` instance's profile through CDP, never by copying Chrome profile directories. `--save` without `--yes` asks for an interactive `[y/N]` confirmation. Session-only cookies are stored in a private `0600` state file (`session-cookies.json`) and restored when the default instance starts.

### Human handoff and live viewer

Watch or drive the running tab from any local browser, or pause an agent until a person finishes a login, CAPTCHA, or confirmation:

```bash
chrome-cdp view --open
chrome-cdp handoff "Finish the login, then press Done" --timeout 300
```

`view` serves a loopback-only live viewer at a printed `127.0.0.1` URL with a random per-process token. `handoff` also prints a viewer URL, shows the message with a Done button, and blocks until Done or timeout; snapshot again after it returns. MCP `--native` exposes `browser_handoff` with the same behavior and opens the temporary viewer in the default browser when possible. `--slim` keeps its four core tools; use the CLI `handoff` with slim clients. `chrome-cdp guide` prints the agent workflow, and MCP also serves it as resource `chrome-cdp://guide/core`.

### When no browser is listening

`chrome-cdp open URL`, `chrome-cdp run`, `chrome-cdp tabs new`, and MCP tool calls start Chrome automatically when it is not running. `chrome-cdp view`, `chrome-cdp handoff`, and page commands such as `snap` and `click` require an already running instance; they exit 1 with a message telling you to run `chrome-cdp start` or `chrome-cdp open URL`. `status` and `url` exit 1 when the instance is stopped, stale, or unreachable, while `doctor` checks Chrome discovery, the port, state permissions, and MCP tooling. `--attach` never launches Chrome and fails when its endpoint is unreachable. See the [integration guide](docs/integration.md#when-no-browser-is-listening).

### Other install methods

From source:

```bash
git clone https://github.com/ethandong16/chrome-cdp.git
cd chrome-cdp
uv tool install --editable .
```

Release wheels, source archives, and `SHA256SUMS` are attached to every GitHub release. Verify downloaded artifacts before installing:

```bash
sha256sum -c SHA256SUMS       # Linux
shasum -a 256 -c SHA256SUMS   # macOS
```

## How it compares

| Capability | chrome-cdp | chrome-devtools-mcp | Playwright MCP | Puppeteer |
| --- | --- | --- | --- | --- |
| Runtime dependencies | none (stdlib) | Node.js | Node.js, Playwright browsers | Node.js, Chrome download |
| MCP tool schema size | 4,594 chars (4 tools), 26,400 chars (12 tools) | not measured here | not measured here | no MCP server |
| Compressed AX snapshot with diffs | yes, compressed tree plus incremental diffs and `snap --find` search | partial, snapshot without diffs | partial, aria snapshot + `browser_find` search, without diffs | no |
| Headed SSO login takeover | yes, isolated-profile `login` resumes headless and restores session-only cookies | partial, `--autoConnect` attaches to your running Chrome (144+, remote debugging on); no isolated-profile login→headless flow | partial, headed browser with persistent profile | no |
| Multi-instance with crash supervisor | yes, named instances, auto-restart, RSS watchdog | no | no | no |
| Network and console diagnostics | yes, `net` and `console` commands | yes, full DevTools access | partial, request list and console messages | partial, through page events in code |
| Cross-browser support | no, Chromium only | no, Chrome | yes, Chromium, Firefox, WebKit | yes, Chrome and Firefox |
| Request interception and mocking | yes, `run --mock rules.json` (CDP `Fetch`) | partial, opt-in network mocks (`--categoryNetworkMocks`) | yes, route handlers | yes, `setRequestInterception` |

Schema sizes for `chrome-cdp` come from `benchmarks/compare.py`. Cells for other tools describe their documented feature sets at the time of writing; check their own docs before relying on a cell.

A Playwright or Puppeteer script can still drive the same browser through `connect_over_cdp` (Playwright) or `connect` (Puppeteer) while `chrome-cdp` supervises it.

### Known boundaries

- `chrome-cdp` is not an anti-bot bypass tool. For sites behind strict bot checks or 2FA, sign in once with `chrome-cdp login` and reuse the profile, or use `chrome-cdp login --isolated` and confirm `chrome-cdp login --save` to promote only that login's cookies into the global `default` profile. Login captures session-only cookies (such as CAS SSO) in memory and restores them after the headless restart. If a site still drops the session because it binds auth to browser memory, window state, or headed fingerprints, resume with `chrome-cdp login --keep-headed` (or run `chrome-cdp start --headed`). For a browser you started yourself, use `chrome-cdp start --attach http://127.0.0.1:9222` instead of pointing `--profile` at your daily profile.
- `start --attach` uses HTTP CDP discovery. It treats a digits-only argument (such as `--attach 9222`) as a port on the loopback bind (`http://127.0.0.1:<port>`), and a `ws://` address as shorthand for discovery at the same host and port. A hosted browser usually exposes only a browser-level `wss://` URL, often with a token in the path; pass that URL whole to a direct CDP client such as Playwright, because `--attach` does not speak TLS.
- Chrome dismisses open JavaScript dialogs (`alert`, `confirm`, `prompt`) when a standalone CLI WebSocket connection closes. Handle expected dialogs inline with `click --on-dialog accept|dismiss`.
- Closed shadow roots are not pierced. `snap`, `text`, and `>>>` selectors traverse open shadow roots only; components that attach a `closed` shadow root stay opaque to the accessibility tree.
- Child frames are stitched up to 24 frames and 4 levels of nesting. Out-of-process (cross-origin) iframes are attached as separate targets, so very deeply nested or heavily framed pages may drop the deepest subtrees from a snapshot.
- Windows support is experimental. Process lifecycle uses `msvcrt.locking`, Win32 `OpenProcess` / PowerShell CIM (`Get-CimInstance Win32_Process`), and `taskkill /T`, and state lives under `%LOCALAPPDATA%\chrome-cdp` using user-profile NTFS ACLs instead of POSIX `0700`/`0600` mode bits. Log rotation skips renaming an actively open file while `logs -f` follows copy-truncate resets.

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

Filtered snapshots (`snap -i`, `snap --selector`, `snap --max-depth`) update the ref map for targeting without overwriting the full diff baseline. When a large portion of the page changes at once (such as a full navigation), the diff falls back to printing a full snapshot. `snap --find REGEX` searches the compressed tree with a case-insensitive regular expression and prints only matching lines plus two lines of context around each match, while still updating cached refs and the full diff baseline.

Snapshots stitch both same-origin and out-of-process child iframe AX subtrees under their parent `<iframe>` node, so content inside cross-origin iframes appears in snapshots and diffs. Snapshots also inspect computed `cursor: pointer` styles so clickable non-ARIA `<div>` and `<span>` elements receive `[eN] clickable` refs.

## Design goals

- Reuse one running browser across shell scripts, Playwright or Puppeteer connections, and AI agents instead of cold-starting Chrome for each run.
- Keep authenticated sessions in a persistent profile while running clean, disposable tasks inside temporary CDP `BrowserContext` instances (`run --isolated`, `open --isolated`, `tabs new --isolated`, `tabs prune --isolated`, `login --isolated`, and MCP `isolated: true`). Run `chrome-cdp login https://...` to open a visible window on the same profile for SSO, 2FA, or CAPTCHAs, then return to headless mode when the window closes. Use `login --isolated` when the default profile must stay untouched until the user confirms saving with `login --save`; session-only cookies created during login are captured in memory and restored after the restart, and explicitly saved ones live in a private state file. `--keep-headed` resumes in a visible window for sites that bind sessions to browser memory or headed fingerprints.
- Reduce prompt and tool payload size via compressed AX trees, incremental diffs, sequential JSON `run` batches, and a `--slim` MCP mode. Measured with `benchmarks/compare.py`, the 4-tool slim schema is 4,594 characters and the 12-tool native schema is 26,400 characters. Mouse and touch drags plus touch scroll swipes use real CDP input events and report the usual compact AX diff.
- Ship without Node.js. A pure-Python RFC 6455 WebSocket client, CDP client, and stdio MCP server are built in, while `chrome-cdp mcp --devtools` still bridges upstream `chrome-devtools-mcp` when preferred.
- Enforce safe local defaults: bind to `127.0.0.1`, keep Chrome's sandbox on, store state under `0700` directories and `0600` files on POSIX (or `%LOCALAPPDATA%\chrome-cdp` user-profile ACLs on Windows), serialize state changes with blocking file locks (`flock` on POSIX, `msvcrt.locking` on Windows), bypass `HTTP_PROXY` and `ALL_PROXY` for local CDP probes, and verify exact `--user-data-dir=` boundaries before signaling a PID.

## Documentation

- [CLI reference](docs/cli-reference.md) — lifecycle, launch options, tabs, page actions, live viewer/handoff, and MCP modes.
- [Integration guide](docs/integration.md) — Playwright, Puppeteer, MCP clients, SSH, and OS services.
- [Benchmarks](docs/benchmarks.md) — methodology, reproducible commands, and measured results.
- [State files and security](docs/state-files.md) — state layout, permissions, and security considerations.
- [Security policy](SECURITY.md)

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
