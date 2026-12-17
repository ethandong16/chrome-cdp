# Integrating chrome-cdp

## Prerequisites

Playwright and Puppeteer need a running browser. Start the default instance on `http://127.0.0.1:9222` and check its status.

```bash
chrome-cdp start
chrome-cdp status
```

With `--port 0`, use `url` to read the port Chrome picked. Add `--ws` for the browser WebSocket URL.

```bash
chrome-cdp start work --port 0
chrome-cdp url work
chrome-cdp url work --ws
chrome-cdp status work --json
```

## When no browser is listening

`chrome-cdp status` and `chrome-cdp url` exit 1 when the instance is stopped, stale, or unreachable. Use `chrome-cdp ls` to check the instance name and `chrome-cdp status --json` to distinguish these states.

- For a managed instance, run `chrome-cdp start` or `chrome-cdp open URL` before retrying `snap`, `click`, `fill`, `text`, `view`, or `handoff`. `open`, `run`, and `tabs new` start Chrome automatically.
- For a named instance, use the same name throughout, e.g. `chrome-cdp start work --port 0` followed by `chrome-cdp snap --name work`.
- With `--attach`, start the external browser or restore the SSH tunnel. Check the endpoint with `chrome-cdp doctor --attach URL`, then retry `chrome-cdp start --attach URL`.
- If the supervisor is restarting Chrome, wait for `status` to return 0 and retry. `chrome-cdp logs -n 100` shows recent Chrome output.

The built-in [MCP servers](#mcp-clients) start Chrome on the first tool call that needs it. `chrome-cdp guide` works without a running browser.

## Playwright (Python, sync)

```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    context = browser.contexts[0]
    page = context.new_page()
    page.goto("https://example.com")
    print(page.title())
    page.close()
```

`browser.contexts[0]` shares cookies and storage across callers. Call `browser.new_context()` when you need an isolated session inside the same browser process.

## Playwright (Python, async)

```python
import asyncio
from playwright.async_api import async_playwright


async def main() -> None:
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        page = await browser.contexts[0].new_page()
        await page.goto("https://example.com")
        print(await page.title())
        await page.close()


asyncio.run(main())
```

## Playwright (Node.js)

```js
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.connectOverCDP("http://127.0.0.1:9222");
  const context = browser.contexts()[0];
  const page = context.pages()[0] ?? (await context.newPage());
  await page.goto("https://example.com");
  console.log(await page.title());
  await browser.close();
})();
```

`browser.close()` on a `connectOverCDP` client disconnects Playwright without terminating the supervised Chrome process.

## Puppeteer

```js
const puppeteer = require("puppeteer-core");

(async () => {
  const browser = await puppeteer.connect({ browserURL: "http://127.0.0.1:9222" });
  const page = await browser.newPage();
  await page.goto("https://example.com");
  console.log(await page.title());
  await browser.disconnect();
})();
```

## MCP clients

`chrome-cdp mcp` serves JSON-RPC over stdio in three modes.

- `--native` runs the built-in Python server with 12 tools.
- `--slim` exposes only `browser_open`, `browser_snap`, `browser_act`, and `browser_run`.
- `--devtools` starts or reuses Chrome before launching `chrome-devtools-mcp` via `CHROME_CDP_MCP_BIN` or `npx`.

If none of those three flags is passed, `chrome-cdp mcp` uses `--devtools` when `CHROME_CDP_MCP_BIN` or `npx` is present and falls back to `--native` otherwise.

Both built-in modes reuse the configured instance. Pass `--port`, `--bind`, or `--profile` to control startup. `--supervise`, `--auto-restart`, and `--max-memory` enable a detached supervisor. `--attach` requires an existing browser.

The resource `chrome-cdp://guide/core` and prompt `chrome_cdp_workflow` return the same text as `chrome-cdp guide`. See the [MCP reference](cli-reference.md#mcp-server) for tool parameters and structured output.

For a task that needs a person, call `browser_handoff` in native mode with a `message`. You can specify a tab with `target` and a `timeout` in seconds (default 300). The server prints the temporary viewer URL to stderr and tries to open it in the default browser. Set the client's tool timeout long enough for the handoff. With `--slim`, run `chrome-cdp handoff` against the same instance.

If `browser_open` or `browser_snap` reports `! login-detected`, an isolated login is pending. Run `chrome-cdp login --save` to review it. Include `--name NAME` if the login came from a named instance.

Background services and GUI MCP clients (such as Linux `systemd --user` services like OpenCode and macOS `launchd` GUI apps like Claude Desktop or Cursor) often start with a minimal `PATH` that excludes `~/.local/bin` and `/opt/homebrew/bin`. Use `--install` or `--print-config` to register `chrome-cdp` with its resolved absolute path and an explicit mode flag:

```bash
chrome-cdp mcp --native --install opencode    # or claude, codex
chrome-cdp mcp --native --install opencode --dry-run
chrome-cdp mcp --native --print-config claude-desktop
```

`--print-config` accepts `opencode`, `claude`, `codex`, `claude-desktop`, `cursor`, and `json`. To run through `uvx` without a persistent install, set `command` to `uvx` and `args` to `["chrome-cdp", "mcp", "--native"]` in clients with separate `command` and `args` fields.

### Claude Code / Claude Desktop / Cursor

For Claude Code, register with the resolved CLI path:

```bash
chrome-cdp mcp --native --install claude
# Or pass the resolved path directly:
claude mcp add --scope user chrome-cdp -- "$(command -v chrome-cdp)" mcp --native
```

For Claude Desktop and Cursor, generate the JSON block with `chrome-cdp mcp --native --print-config claude-desktop` (or `cursor`):

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "command": "/home/YOUR_USER/.local/bin/chrome-cdp",
      "args": ["mcp", "--native"]
    }
  }
}
```

### OpenCode

Register the server globally using the resolved absolute path:

```bash
chrome-cdp mcp --slim --install opencode
opencode mcp list
```

To inspect the command first or pass it to `opencode` manually:

```bash
chrome-cdp mcp --slim --print-config opencode
opencode mcp add --global chrome-cdp -- "$(command -v chrome-cdp)" mcp --slim
```

Delegating to `opencode mcp add` avoids config schema differences across OpenCode versions and preserves JSONC formatting. Use `--native` instead of `--slim` for the full 12-tool set. If you edit OpenCode's config file by hand, put the absolute path to `chrome-cdp` as the first element of `command` because OpenCode's background service does not inherit your shell `PATH`.

### Codex

Register via `chrome-cdp mcp --native --install codex`, or inspect `~/.codex/config.toml` / the CLI command with `--print-config codex`:

```bash
chrome-cdp mcp --native --install codex
# Or directly:
codex mcp add chrome-cdp -- "$(command -v chrome-cdp)" mcp --native
```

```toml
[mcp_servers.chrome-cdp]
command = "/home/YOUR_USER/.local/bin/chrome-cdp"
args = ["mcp", "--native"]
```

To bind an MCP client to a dedicated named instance, append `"--name", "work", "--port", "0"` to `args` (or pass `--name work --port 0` before `--install` / `--print-config`). When using `--devtools`, you can forward flags to `chrome-devtools-mcp` after `--`.

## Multiple instances

Each named instance has its own profile, logs, cache, and lock under the [state directory](state-files.md). Use `--port 0` to avoid port conflicts.

```bash
chrome-cdp start work --port 0 --auto-restart
chrome-cdp start personal --port 0
chrome-cdp ls
chrome-cdp open https://example.com --name work --snap
chrome-cdp stop --all
chrome-cdp rm personal
```

Export `CHROME_CDP_NAME=work` to target a named instance without repeating `--name`.

## Attach to an existing Chrome

Start Chrome with a dedicated profile and a loopback CDP port. Leave it running and use a second terminal for the `chrome-cdp` commands. The port and instance name must be free before you start.

```bash
google-chrome --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 \
  --user-data-dir="$HOME/.cache/chrome-agent"
chrome-cdp start --attach http://127.0.0.1:9222
chrome-cdp open https://example.com --snap
chrome-cdp stop   # clears state only; the external Chrome keeps running
```

`--attach` cannot be combined with `--console`, `--supervise`, `--auto-restart`, or `--max-memory`. Use a dedicated profile and sign in through the external browser. `login` cannot open a window on an attached browser.

`--attach` discovers the browser and its tabs over HTTP. A digits-only argument such as `--attach 9222` is shorthand for `http://127.0.0.1:9222` (ports outside 1..65535 are rejected). A plain `ws://` argument is normalized to an HTTP base URL at the same host and port, using port 80 when the port is omitted, and dropping the path, query, and fragment. A page-level URL such as `ws://127.0.0.1:9222/devtools/page/<id>` therefore becomes browser-level discovery, so select the tab with `chrome-cdp tabs focus <id>` or per command with `--target` instead of encoding it in the URL.

`--attach` does not support TLS. If a hosted browser provides a `wss://` URL, pass the full URL, including its path and query, to a TLS client such as Playwright's `chromium.connectOverCDP()` (JavaScript) or `chromium.connect_over_cdp()` (Python). Treat the URL as a credential.

## Remote Chrome over SSH

Keep Chrome bound to `127.0.0.1` on the remote host and forward the port with OpenSSH:

```bash
# On the remote host:
chrome-cdp start --port 9222

# On your local machine:
ssh -N -T -o ExitOnForwardFailure=yes -L 9222:127.0.0.1:9222 user@remote-host
```

Leave the tunnel open and attach to the forwarded port from a second local terminal. Playwright and Puppeteer reach the same address.

```bash
chrome-cdp start --attach http://127.0.0.1:9222
chrome-cdp tabs
```

## Running as an OS service

### Linux (`systemd` user unit)

Save to `~/.config/systemd/user/chrome-cdp.service`:

```ini
[Unit]
Description=chrome-cdp headless Chrome
After=network.target

[Service]
Type=simple
ExecStart=%h/.local/bin/chrome-cdp start --console --auto-restart --max-memory 2048
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
```

Enable and start:

```bash
systemctl --user daemon-reload
systemctl --user enable --now chrome-cdp.service
```

### macOS (`launchd` LaunchAgent)

Save to `~/Library/LaunchAgents/com.chrome-cdp.server.plist` (replace `YOUR_USER` with your macOS username):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.chrome-cdp.server</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOUR_USER/.local/bin/chrome-cdp</string>
    <string>start</string>
    <string>--console</string>
    <string>--auto-restart</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
</dict>
</plist>
```

Load it:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.chrome-cdp.server.plist
```

## Troubleshooting

- `browser_net` can return multiple entries for one URL. Keep each attempt when processing results. Use `failed: true` to select failures and `body: true` to inspect their responses.
- If `browser_run` fails on `console_errors: false`, inspect `console.json` in the requested artifacts directory. Chrome may deliver a policy error only once.
- Run `chrome-cdp doctor` to check Chrome discovery, resolved `cli` path vs. default OS service `PATH`, port availability, [state permissions](state-files.md), and MCP tooling. `doctor --json` prints the report even when a check fails and the command exits 1.
- For shared repository MCP configs on Linux where a bare `chrome-cdp` command name cannot be replaced with `$HOME`, add `~/.local/bin` to the `systemd --user` environment in `~/.config/environment.d/10-local-bin.conf` (`PATH=$HOME/.local/bin:$PATH`) and run `systemctl --user daemon-reload`.
- `view` and `handoff` bind only to `127.0.0.1`. For remote viewing, forward the viewer port over SSH using the same local and remote port number. Open the printed URL unchanged so the browser's origin matches the viewer. Keep the token private.
- If a port is in use, check `chrome-cdp ls` or inspect listeners with `ss -ltnp | grep 9222` (Linux) or `lsof -iTCP:9222 -sTCP:LISTEN` (macOS).
- If Chrome fails to start, inspect logs with `chrome-cdp logs -n 100`.
- Set `CHROME_CDP_DEBUG=1` to print non-fatal CDP fallback diagnostics to stderr.
- If Chrome exits with `Multiple targets are not supported in headless mode`, check `CHROME_CDP_ARGS` or `--extra-arg`. Chrome expects `--switch=value`, not space-separated values.
- If Chrome fails inside a container without kernel user namespaces, pass `--extra-arg=--no-sandbox` (or `CHROME_CDP_ARGS=--no-sandbox`). Keep the sandbox enabled everywhere else.
