# chrome-cdp

Headless Chrome exposed over the Chrome DevTools Protocol (CDP), so any
Playwright, Puppeteer, or `chrome-devtools-mcp` client can attach to the same
browser:

```python
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
```

The CLI supervises one detached Chrome instance and remembers its state, so
starting twice is a no-op and `stop` really stops Chrome and its children.

## Install

```bash
cd ~/Projects/chrome-cdp
uv tool install --editable .   # puts `chrome-cdp` in ~/.local/bin
```

`uv sync` alone is enough for development (`uv run chrome-cdp ...`).

## Use

```bash
chrome-cdp start              # detached headless Chrome on 127.0.0.1:9222
chrome-cdp status             # pid, browser version, profile, log
chrome-cdp url                # prints http://127.0.0.1:9222 (or nothing)
chrome-cdp stop               # SIGTERM the process group, then SIGKILL
chrome-cdp start --console    # run in the foreground, Ctrl-C to stop
```

Options: `--port 0` picks a free port, `--bind 0.0.0.0` listens on all
interfaces, `--headed` shows a window, `--profile DIR` reuses an existing
Chrome profile, `--chrome PATH` picks the binary.

Every flag has an environment override: `CHROME_CDP_PORT`, `CHROME_CDP_BIND`,
`CHROME_CDP_PROFILE`, `CHROME_CDP_CHROME`, `CHROME_CDP_ARGS` (extra Chrome
switches), `CHROME_CDP_HOME` (state directory).

State lives in `~/.local/state/chrome-cdp/` (state.json, chrome.log, the
throwaway profile).

## Security

CDP has no authentication: anything that can reach the port fully controls
the browser, including the profile's cookies. Keep the default `127.0.0.1`
bind unless you put an authenticating proxy in front of it.

## Verify

```bash
uv run scripts/smoke_test.py            # connects with Playwright, screenshots example.com
uv run --with pytest pytest -q tests
```

## Using it from an MCP client

`chrome-devtools-mcp` attaches to the running instance:

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "type": "stdio",
      "command": "npx",
      "args": ["-y", "chrome-devtools-mcp@latest", "--browserUrl", "http://127.0.0.1:9222"]
    }
  }
}
```

## A note on the repo this replaces

The snippet this was built from (`byoklive/byok-browser-core`,
`node scripts/byok_cdp_server.js`) points at a repository that does not
exist, so nothing was cloned from it. This project is the working
equivalent: a supervised headless Chrome with a CDP port.
