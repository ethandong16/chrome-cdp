# Integrating chrome-cdp

## Prerequisites

Start the default instance (listens on `http://127.0.0.1:9222`):

```bash
chrome-cdp start
chrome-cdp status
```

`chrome-cdp open`, `chrome-cdp run`, `chrome-cdp tabs new`, and `chrome-cdp mcp` start Chrome automatically if it is not running. `chrome-cdp mcp` is lazy: its native and slim servers launch Chrome on the first tool call that needs a browser, not when the stdio server process starts. External clients such as Playwright and Puppeteer expect the browser to be listening already.

`status` and `url` are suitable for readiness checks. Both return status 1 when the instance is stopped, stale, or unreachable (`url` also prints `not running` to stderr). `doctor` returns 1 when any check fails. In shell scripts:

```bash
until chrome-cdp status >/dev/null 2>&1; do sleep 0.2; done
```

`start --console` runs the supervisor in the foreground and cannot be combined with `--attach`, because the external browser owns its own process. That combination exits with status 1. Run `chrome-cdp start --attach URL` without `--console` instead.

When using `--port 0` for an OS-assigned port, read the allocated endpoint dynamically:

```bash
chrome-cdp start work --port 0
chrome-cdp url work
chrome-cdp url work --ws
chrome-cdp status work --json
```

## When no browser is listening

- `open`, `run`, `tabs new`, and MCP tool calls start Chrome automatically when the configured instance is not running. The built-in MCP servers are lazy: they start Chrome on the first tool call that needs a browser, not when the stdio server starts.
- `view`, `handoff`, and page commands such as `snap`, `click`, `fill`, and `text` require an already running instance. They exit 1 with a message to run `chrome-cdp start` or `chrome-cdp open URL` first.
- `status` and `url` exit 1 when the instance is stopped, stale, or unreachable (`url` prints `not running` to stderr). `ls` shows all known instances and their states.
- `--attach` never launches Chrome; it fails when the external endpoint is unreachable and never signals that browser.
- `chrome-cdp doctor` checks Chrome discovery, port availability, state permissions, and MCP tooling. `chrome-cdp guide` prints the full agent workflow without needing a browser.
- If a supervised instance is restarting, wait for the supervisor and retry; `logs -n 100` shows Chrome output.

```bash
chrome-cdp status >/dev/null 2>&1 || chrome-cdp open https://example.com --snap
```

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

Note that `browser.close()` on a `connectOverCDP` client disconnects Playwright without terminating the supervised Chrome process.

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

The native and slim servers include a non-secret `! login-detected` reminder in `browser_open` and `browser_snap` output when an isolated login is pending user confirmation; promote it from the CLI with `chrome-cdp login --save` after the user agrees.

`chrome-cdp mcp` serves stdio JSON-RPC in three modes:

- `--native`: built-in pure-Python server (12 tools, no Node.js required)
- `--slim`: built-in pure-Python server (4 tools, smallest schema size)
- `--devtools`: upstream `chrome-devtools-mcp` via `CHROME_CDP_MCP_BIN` or `npx`

If none of those three flags is passed, `chrome-cdp mcp` uses `--devtools` when `CHROME_CDP_MCP_BIN` or `npx` is present and falls back to `--native` otherwise.

The native and slim servers start the configured Chrome instance on the first tool call that needs it and reuse that instance afterward. Launch flags such as `--port`, `--bind`, `--profile`, and `--attach` apply to that lazy launch. When `--supervise`, `--auto-restart`, or `--max-memory` is passed, `chrome-cdp mcp` routes the launch through a detached supervisor so crash recovery and memory limits stay active; without those flags it starts Chrome directly. `--attach` never launches a browser. In `--native` mode, clients negotiating MCP `2025-06-18` or later receive `outputSchema` and `structuredContent` alongside `content` for `browser_snap`, `browser_tabs`, `browser_run`, `browser_console`, and `browser_net`; `--slim` omits `outputSchema` and `structuredContent` to stay compact. Both built-in modes expose the workflow guide as resource `chrome-cdp://guide/core` and prompt `chrome_cdp_workflow`, plus a short `initialize.instructions` hint. Native mode also adds `browser_handoff`: it writes the message, starts a temporary loopback viewer (opening it in the default browser when possible), and blocks until a person presses Done or the timeout expires. Slim mode keeps its four tools; use CLI `chrome-cdp handoff` for human help.

Replace `chrome-cdp` with its full path (for example `~/.local/bin/chrome-cdp`) if your client GUI does not inherit your shell `PATH`.

### Claude Code / Claude Desktop / Cursor

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "command": "chrome-cdp",
      "args": ["mcp", "--native"]
    }
  }
}
```

### OpenCode

Add the server to the global config:

```bash
opencode mcp add chrome-cdp --global -- chrome-cdp mcp --slim
opencode mcp list
```

Or configure it by hand (`~/.config/opencode/opencode.json`):

```json
{
  "mcp": {
    "servers": {
      "chrome-cdp": {
        "type": "local",
        "command": ["chrome-cdp", "mcp", "--slim"]
      }
    }
  }
}
```

Use `--native` instead of `--slim` for the full 12-tool set. OpenCode's background service does not always inherit your shell `PATH`, so if `opencode mcp list` reports a spawn failure, replace `chrome-cdp` in `command` with its absolute path.

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.chrome-cdp]
command = "chrome-cdp"
args = ["mcp", "--native"]
```

To bind an MCP client to a dedicated named instance, append `"--name", "work"` to `args`. When using `--devtools`, you can also forward flags to `chrome-devtools-mcp` after `--` (for example `["mcp", "--devtools", "--", "--isolated"]`).

## Multiple instances

Use named instances so each profile, port, log, cache, and lock stays isolated under `~/.local/state/chrome-cdp/instances/<name>/`:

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

If you already run Chrome yourself, expose its CDP port and attach without copying or reading its profile:

```bash
google-chrome --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 \
  --user-data-dir="$HOME/.cache/chrome-agent"
chrome-cdp start --attach http://127.0.0.1:9222
chrome-cdp open https://example.com --snap
chrome-cdp stop   # clears state only; the external Chrome keeps running
```

`--attach` cannot be combined with `--supervise`, `--auto-restart`, or `--max-memory`, and `login` cannot open a window on an attached browser. Use a dedicated profile rather than your daily browser profile.

`--attach` discovers the browser and its tabs over HTTP. A digits-only argument such as `--attach 9222` is shorthand for `http://127.0.0.1:9222` (ports outside 1..65535 are rejected). A plain `ws://` argument is normalized to an HTTP base URL at the same host and port, using port 80 when the port is omitted, and dropping the path, query, and fragment. A page-level URL such as `ws://127.0.0.1:9222/devtools/page/<id>` therefore becomes browser-level discovery, so select the tab with `chrome-cdp tabs focus <id>` or per command with `--target` instead of encoding it in the URL.

`--attach` does not speak TLS. A hosted browser usually exposes only a browser-level `wss://` URL, which belongs to a client that supports TLS, such as Playwright's `chromium.connectOverCDP()` (JavaScript) or `chromium.connect_over_cdp()` (Python). Pass that URL whole, keep any path and query intact, and treat it as a credential. To drive a TLS endpoint through `chrome-cdp`, terminate TLS locally, for example by forwarding a plain-HTTP port over SSH as shown below.

## Remote Chrome over SSH

Keep Chrome bound to `127.0.0.1` on the remote host and forward the port with OpenSSH:

```bash
# On the remote host:
chrome-cdp start --port 9222

# On your local machine:
ssh -N -T -o ExitOnForwardFailure=yes -L 9222:127.0.0.1:9222 user@remote-host
```

Attach to the forwarded port from your local machine. Playwright and Puppeteer reach the same address.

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

- Run `chrome-cdp doctor` to check Chrome discovery, port availability, state directory permissions, state file modes, and MCP tooling. It expects `0700` on the state directory and `0600` on `state.json`, `lock`, `chrome.log`, `supervisor.log`, `active_target`, `pending-login.json`, `session-cookies.json`, and `handoff.json`. It also verifies that `CHROME_CDP_MCP_BIN` is executable and reports whether `npx` is available for `--devtools`. The command exits with status 1 if a required check fails. Add `--json` for machine-readable output; the report is printed before the non-zero exit.
- If a command reports that no browser is listening, run `chrome-cdp start` or `chrome-cdp open URL` first; `view`, `handoff`, and page actions require a running instance while `open`, `run`, `tabs new`, and MCP tool calls start Chrome lazily. `--attach` never launches a browser.
- `view` and `handoff` bind only to `127.0.0.1` and print a URL containing a random token. Keep that URL local; do not expose it on a network. For remote viewing, use an SSH tunnel to the loopback port.
- If a port is in use, check `chrome-cdp ls` or inspect listeners with `ss -ltnp | grep 9222` (Linux) or `lsof -iTCP:9222 -sTCP:LISTEN` (macOS).
- If Chrome fails to start, inspect logs with `chrome-cdp logs -n 100`.
- Set `CHROME_CDP_DEBUG=1` to print non-fatal CDP fallback diagnostics to stderr.
- If Chrome exits with `Multiple targets are not supported in headless mode`, check `CHROME_CDP_ARGS` or `--extra-arg`. Chrome expects `--switch=value`, not space-separated values.
- If Chrome fails inside a container without kernel user namespaces, pass `--extra-arg=--no-sandbox` (or `CHROME_CDP_ARGS=--no-sandbox`). Keep the sandbox enabled everywhere else.
