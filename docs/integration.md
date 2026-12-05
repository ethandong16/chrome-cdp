# Integrating chrome-cdp

## Prerequisites

Clients connect to `http://127.0.0.1:9222` by default. Start the server first:

```bash
chrome-cdp start
chrome-cdp status
```

`chrome-cdp mcp` starts Chrome on demand. Other clients expect the server to be running already.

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

`browser.contexts[0]` is the default context shared by every client. For concurrent tasks that need separate cookies and localStorage, call `browser.new_context()`.

## Playwright (Python, async)

```python
import asyncio
from playwright.async_api import async_playwright


async def main():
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
})();
```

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

`puppeteer-core` connects over CDP without downloading its own Chromium binary.

## MCP clients

Standard stdio config (Claude, Cursor, OpenCode, Codex, and similar clients):

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "command": "chrome-cdp",
      "args": ["mcp"]
    }
  }
}
```

Forwarding extra arguments to `chrome-devtools-mcp`:

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "command": "chrome-cdp",
      "args": ["mcp", "--", "--viewport", "1280x800"]
    }
  }
}
```

Running offline with a local `chrome-devtools-mcp` binary instead of `npx`:

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "command": "chrome-cdp",
      "args": ["mcp"],
      "env": {
        "CHROME_CDP_MCP_BIN": "/usr/local/bin/chrome-devtools-mcp"
      }
    }
  }
}
```

## Remote access

Keep `chrome-cdp` bound to `127.0.0.1` and forward the port over SSH:

```bash
ssh -N -L 9222:127.0.0.1:9222 user@host
```

Local clients then connect to `http://127.0.0.1:9222` as usual. Use `--bind 0.0.0.0` only behind a firewall and an authenticating reverse proxy.

## Running as a service

### Linux (systemd user service)

Create `~/.config/systemd/user/chrome-cdp.service`:

```ini
[Unit]
Description=chrome-cdp headless Chrome
After=graphical-session.target

[Service]
Type=simple
ExecStart=%h/.local/bin/chrome-cdp start --console
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

Enable and start it:

```bash
systemctl --user daemon-reload
systemctl --user enable --now chrome-cdp
```

When stopping the unit, `systemd` sends `SIGTERM`. `chrome-cdp start --console` catches it, stops Chrome's process group, and removes `state.json`. Launcher output goes to `journalctl --user -u chrome-cdp -f`; Chrome output is in `chrome-cdp logs -f`.

### macOS (`launchd` LaunchAgent)

Create `~/Library/LaunchAgents/com.chrome-cdp.server.plist`:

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

## Multiple instances

Give each instance its own `CHROME_CDP_HOME` and port:

```bash
CHROME_CDP_HOME=~/.local/state/chrome-cdp-b chrome-cdp start --port 9223
CHROME_CDP_HOME=~/.local/state/chrome-cdp-b chrome-cdp url
```

Each `CHROME_CDP_HOME` has its own `state.json`, `lock`, `chrome.log`, and `chrome-profile/`.

## Troubleshooting

Run `chrome-cdp doctor` first to check Chrome discovery, port availability, state directory permissions, and `npx`.

If the port is already in use, check `chrome-cdp status` and run `chrome-cdp stop`, or see what holds the socket with `ss -ltnp | grep 9222` (Linux) or `lsof -iTCP:9222 -sTCP:LISTEN` (macOS).

If Chrome fails to start, read the log with `chrome-cdp logs -n 100`.

If Chrome exits with `Multiple targets are not supported in headless mode`, check `CHROME_CDP_ARGS`: Chrome expects `--switch=value`, and treats a space-separated value as a second target.

If Chrome complains that the profile is in use, another Chrome process already holds that `--user-data-dir`. Pass a different `--profile` or stop the other process.

If Chrome fails inside a container without user namespaces, set `CHROME_CDP_ARGS=--no-sandbox`. Leave the sandbox on everywhere else.
