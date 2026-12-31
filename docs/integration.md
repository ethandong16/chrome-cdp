# Integration guide

Connect `chrome-cdp` to Playwright, Puppeteer, Model Context Protocol (MCP) clients, remote Chrome instances, and system services.

## Prerequisites

Playwright and Puppeteer connect to a running browser. Start the default instance on `http://127.0.0.1:9222` and check its status.

```bash
chrome-cdp start
chrome-cdp status
```

If you start Chrome with `--port 0`, run `chrome-cdp url` to read the port Chrome assigns. Add `--ws` to print the browser WebSocket URL.

```bash
chrome-cdp start work --port 0
chrome-cdp url work
chrome-cdp url work --ws
chrome-cdp status work --json
```

## When no browser is listening

`chrome-cdp status` and `chrome-cdp url` exit with status 1 when an instance is stopped, stale, or unreachable. Run `chrome-cdp ls` to check the instance name and `chrome-cdp status --json` to see its state.

- For a managed instance, run `chrome-cdp start` or `chrome-cdp open URL`, then try `snap`, `click`, `fill`, `text`, `view`, or `handoff` again. `open`, `run`, and `tabs new` start Chrome automatically.
- For a named instance, pass the same name to every command, such as `chrome-cdp start work --port 0` followed by `chrome-cdp snap --name work`.
- For an attached browser, start the external browser or restore the SSH tunnel. Check the endpoint with `chrome-cdp doctor --attach URL`, then run `chrome-cdp start --attach URL` again.
- If the supervisor is restarting Chrome, wait until `chrome-cdp status` returns status 0 and try again. Run `chrome-cdp logs -n 100` to view recent Chrome output.

Both built-in [MCP servers](#mcp-clients) start Chrome the first time a tool needs it. `chrome-cdp guide` works even when Chrome isn’t running.

## Connect Playwright

Connect Playwright to the running instance’s Chrome DevTools Protocol (CDP) endpoint. `browser.contexts[0]` shares cookies and storage across callers. Call `browser.new_context()` (Python) or `browser.newContext()` (JavaScript) when you need an isolated session in the same browser process.

### Python (synchronous)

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

### Python (asynchronous)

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

### Node.js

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

Calling `browser.close()` on a `connectOverCDP` client disconnects Playwright without stopping Chrome.

## Connect Puppeteer

Connect `puppeteer-core` to the same HTTP endpoint. Calling `browser.disconnect()` disconnects Puppeteer without stopping Chrome.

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

In clients that support the [official MCP Registry](https://registry.modelcontextprotocol.io/), search for `io.github.ethandong16/chrome-cdp`. Check that the package is `chrome-cdp` on PyPI and the arguments are `mcp --native`. The client runs the server locally with `uvx`. Install Chrome or another supported browser on the same computer. If the entry isn’t available, use the manual setup below.

`chrome-cdp mcp` exchanges JSON-RPC messages over standard input and output in three modes:

- `--native` runs the built-in Python server with 12 tools.
- `--slim` provides four tools: `browser_open`, `browser_snap`, `browser_act`, and `browser_run`.
- `--devtools` starts or reuses Chrome, then launches `chrome-devtools-mcp` using `CHROME_CDP_MCP_BIN` or `npx`.

Specify a mode flag for predictable startup. If you run `chrome-cdp mcp` directly without a mode flag, it selects `--devtools` when `CHROME_CDP_MCP_BIN` is set or `npx` is available on `PATH`, and falls back to `--native` otherwise. By contrast, `--print-config` and `--install` always include an explicit mode flag and default to `--native`.

Both built-in servers reuse the configured instance. Pass `--port`, `--bind`, or `--profile` to customize startup. Use `--supervise`, `--auto-restart`, or `--max-memory` to run a background supervisor. With `--attach`, the external browser must already be running.

In both built-in modes, `tools/list` includes four boolean annotations per tool. All tools set `openWorldHint` to `true` because pages can come from any site. Only `browser_snap`, `browser_text`, and `browser_console` set `readOnlyHint` and `idempotentHint` to `true`. The remaining tools set `destructiveHint` to `true` except for `browser_handoff`, which asks a person to take over.

Each annotation covers all supported arguments. For example, `browser_open` can discard unsaved edits, `browser_wait` can run JavaScript, and `browser_shot` and `browser_net` can overwrite files.

The `chrome-cdp://guide/core` resource and the `chrome_cdp_workflow` prompt return the same text as `chrome-cdp guide`. See [MCP server](cli-reference.md#mcp-server) for tool parameters and structured output.

When a task needs human input, call `browser_handoff` in native mode with a `message`. You can specify a tab with `target` and a `timeout` in seconds (150 by default). The server prints the temporary viewer URL to standard error, opens it in a detached browser window when a display is available, and sends a desktop notification without the token URL. The server also emits MCP progress notifications and stops waiting immediately if the client cancels the request. In slim mode, run `chrome-cdp handoff` against the same instance.

After you click **Done**, the temporary viewer stops updating and keeps the completion message visible. To keep watching the tab across handoffs, run `chrome-cdp view` for the same instance.

If `browser_open` or `browser_snap` reports `! login-detected`, an isolated sign-in is pending. Run `chrome-cdp login --save` to review it, adding `--name NAME` if you signed in on a named instance.

Background services and GUI MCP clients (such as Linux `systemd --user` services like OpenCode and macOS `launchd` apps like Claude Desktop or Cursor) often run with a minimal `PATH` that omits `~/.local/bin` and `/opt/homebrew/bin`. Use `--install` or `--print-config` to register `chrome-cdp` with its absolute path and an explicit mode flag.

```bash
chrome-cdp mcp --native --install opencode
chrome-cdp mcp --native --install opencode --dry-run
chrome-cdp mcp --native --print-config claude-desktop
```

`--print-config` accepts `opencode`, `claude`, `codex`, `claude-desktop`, `cursor`, and `json`. `--install` accepts `opencode`, `claude`, and `codex`. To run through `uvx` without installing `chrome-cdp` permanently, set `command` to `uvx` and `args` to `["chrome-cdp", "mcp", "--native"]` in clients that configure `command` and `args` separately.

On Windows, use `uv tool install chrome-cdp` for a stable path to `chrome-cdp.exe`. If `uvx` runs the CLI from a temporary cache, check the warning before you save the configuration. For Claude Desktop and Cursor, copy the JSON from `--print-config` into the client’s MCP settings. Keep the escaped backslashes in Windows paths. The built-in modes use Python directly. For `--devtools`, make sure the client can find `npx.cmd` or set `CHROME_CDP_MCP_BIN` to the full path of the server executable.

### Claude Code, Claude Desktop, and Cursor

To register the server in Claude Code, run:

```bash
chrome-cdp mcp --native --install claude
```

You can also pass the resolved path to `claude mcp add` directly:

```bash
claude mcp add --scope user chrome-cdp -- "$(command -v chrome-cdp)" mcp --native
```

For Claude Desktop and Cursor, generate the JSON configuration with `chrome-cdp mcp --native --print-config claude-desktop` or `chrome-cdp mcp --native --print-config cursor`. Replace `USERNAME` with your username if you write the block by hand.

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "command": "/home/USERNAME/.local/bin/chrome-cdp",
      "args": ["mcp", "--native"]
    }
  }
}
```

### OpenCode

Register the server globally with its resolved path and verify the entry:

```bash
chrome-cdp mcp --slim --install opencode
opencode mcp list
```

To inspect the command first or run `opencode mcp add` yourself:

```bash
chrome-cdp mcp --slim --print-config opencode
opencode mcp add --global chrome-cdp -- "$(command -v chrome-cdp)" mcp --slim
```

Registration uses `opencode mcp add --global`, which requires OpenCode 2. If the command rejects `--global`, check `opencode --version`. Substitute `--native` for `--slim` to expose all 12 tools.

On Windows, OpenCode 2.6.7 can show `No MCP servers configured` while the service starts. Wait a few seconds, then run `opencode mcp list` again without `--standalone`. Look for `chrome-cdp` with the status `connected`. If the list stays empty, run `opencode debug config` and check `mcp.servers.chrome-cdp`. Use the absolute path to `chrome-cdp` as the first element of `command` in [OpenCode’s configuration](https://opencode.ai/docs/mcp-servers) so the background service can find it.

### Codex

Register the server with `chrome-cdp mcp --native --install codex`, or inspect the registration command with `--print-config codex`:

```bash
chrome-cdp mcp --native --install codex
```

You can also call `codex mcp add` directly or add the entry to `~/.codex/config.toml` (replacing `USERNAME` with your username):

```bash
codex mcp add chrome-cdp -- "$(command -v chrome-cdp)" mcp --native
```

```toml
[mcp_servers.chrome-cdp]
command = "/home/USERNAME/.local/bin/chrome-cdp"
args = ["mcp", "--native"]
```

To bind an MCP client to a dedicated named instance, pass `--name work --port 0` before `--install` or `--print-config`, or append `"--name", "work", "--port", "0"` to `args`. In `--devtools` mode, place additional arguments after `--` to forward them to `chrome-devtools-mcp`.

## Multiple instances

Each named instance keeps its own profile, logs, cache, and lock under the [state directory](state-files.md). Use `--port 0` to avoid port conflicts.

```bash
chrome-cdp start work --port 0 --auto-restart
chrome-cdp start personal --port 0
chrome-cdp ls
chrome-cdp open https://example.com --name work --snap
chrome-cdp stop --all
chrome-cdp rm personal
```

Export `CHROME_CDP_NAME=work` to target a named instance without repeating `--name` on each command.

## Attach to an existing Chrome

Use `--attach` to control a browser you already started. Choose an unused instance name and a browser you trust. Run `chrome-cdp stop` to remove the saved connection and any cached approval token. The external browser stays open.

### Connect through Chrome settings

[Chrome 136 and later](https://developer.chrome.com/blog/remote-debugging-port) ignore `--remote-debugging-port` for the default user data directory. In [Chrome 144 and later](https://developer.chrome.com/blog/chrome-devtools-mcp-debug-your-browser-session), you can approve connections in the browser.

1. Open `chrome://inspect/#remote-debugging` and turn on remote debugging.
2. Run `chrome-cdp start --attach 9222`. Replace `9222` with the port shown in Chrome.
3. If Chrome asks for permission, click **Allow** within 60 seconds.
4. Run `chrome-cdp tabs` to list tabs. Use `chrome-cdp tabs focus ID` to select one.

When `/json/version` returns HTTP 404, the CLI tries the browser WebSocket at `/devtools/browser` on the same host and port. You can also pass a profile directory or the path to its `DevToolsActivePort` file. The CLI reads only the path you specify.

In `mcp --native` and `mcp --slim`, page and tab tools share the approved WebSocket. Separate CLI commands reconnect. If Chrome returns an `x-devtools-auth-token` header, the CLI saves the token in [`devtools-auth.json`](state-files.md) for the same loopback port. Chrome can ask again if the token expires or the browser restarts.

### Connect through a dedicated debug port

Start Chrome with a separate user data directory and keep the debug port on loopback.

```bash
google-chrome --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 \
  --user-data-dir="$HOME/.cache/chrome-agent"
```

In a second terminal, connect to the browser and open a page.

```bash
chrome-cdp start --attach http://127.0.0.1:9222
chrome-cdp open https://example.com --snap
chrome-cdp stop
```

You can’t combine `--attach` with `--console`, `--supervise`, `--auto-restart`, or `--max-memory`. Sign in directly in the external browser. The `login` command can’t open a window in attach mode.

### Connect with a WebSocket URL

Pass the full browser endpoint to `--attach`. Both `ws://` and `wss://` preserve the path and query string. For a page URL such as `ws://127.0.0.1:9222/devtools/page/ID` without a query string, the CLI uses HTTP discovery on the same host and port. Use `--target` to select a tab.

Treat the full URL as a credential. The `status`, `ls`, and `doctor` commands mask user information and query strings, including in JSON output. The `url` command, saved state, and generated MCP configuration include the full endpoint. To avoid triggering approval prompts, `status` checks TCP reachability for browser WebSockets. Run `chrome-cdp tabs` to verify access.

## Remote Chrome over SSH

Keep Chrome bound to `127.0.0.1` on the remote host and forward the port with OpenSSH.

1. On the remote host, start Chrome on loopback.

   ```bash
   chrome-cdp start --port 9222
   ```

2. On your local machine, open an SSH port forward and leave it running.

   ```bash
   ssh -N -T -o ExitOnForwardFailure=yes -L 9222:127.0.0.1:9222 user@remote-host
   ```

3. In a second local terminal, attach to the forwarded port. Playwright and Puppeteer can connect to the same address.

   ```bash
   chrome-cdp start --attach http://127.0.0.1:9222
   chrome-cdp tabs
   ```

## Running as an OS service

Use `chrome-cdp start --console` so the service manager supervises the process in the foreground.

### Linux (`systemd` user unit)

1. Save the following unit file to `~/.config/systemd/user/chrome-cdp.service`:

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

2. Reload `systemd`, enable the service, and start it.

   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now chrome-cdp.service
   ```

### macOS (`launchd` launch agent)

1. Save the following property list to `~/Library/LaunchAgents/com.chrome-cdp.server.plist`, replacing `USERNAME` with your macOS username:

   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
     <key>Label</key>
     <string>com.chrome-cdp.server</string>
     <key>ProgramArguments</key>
     <array>
       <string>/Users/USERNAME/.local/bin/chrome-cdp</string>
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

2. Load the launch agent.

   ```bash
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.chrome-cdp.server.plist
   ```

### Windows

Use Task Scheduler to start a headless instance when you sign in. The task runs as your Windows account while you’re signed in. A console window can appear. Use an installed copy of `chrome-cdp.exe` that your account can run without elevation.

1. Open Windows PowerShell. Choose an unused instance name and task name. Run the steps in the same window so PowerShell retains the variables.

   ```powershell
   $instance = 'worker'
   $task = "chrome-cdp-$instance"
   $cli = (Get-Command chrome-cdp.exe -ErrorAction Stop).Source
   $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
   ```

   Task Scheduler uses the full executable path. If you set `CHROME_CDP_HOME`, make sure the task and your shell use the same directory. A variable set only in this window won’t reach the scheduled task.

2. Register the task. `--port 0` lets Chrome choose a free port. The supervisor reuses that port after a crash. These settings let the task run on battery power and remove the time limit.

   ```powershell
   $action = New-ScheduledTaskAction -Execute $cli -Argument "start $instance --console --auto-restart --port 0"
   $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
   $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive
   $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
   Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $principal -Settings $settings
   ```

3. Start the task now. Wait a few seconds, then check the task, the browser endpoint, and the last 10 lines of the browser log.

   ```powershell
   Start-ScheduledTask -TaskName $task
   (Get-ScheduledTask -TaskName $task).State
   & $cli status $instance
   & $cli logs $instance -n 10
   ```

   The task should show `Running`. If it returns to `Ready` before Chrome starts, check the last result. Code `2147942405` means access denied. Check that the signed-in account can run the executable and access its parent directories.

   ```powershell
   (Get-ScheduledTaskInfo -TaskName $task).LastTaskResult
   ```

4. To stop the browser and supervisor, use `stop`. Ending the task directly can interrupt cleanup. After a clean shutdown, the task returns to `Ready` with a last result of `0`.

   ```powershell
   & $cli stop $instance
   ```

5. To prevent startup at the next sign-in, remove the stopped task. This keeps the browser profile.

   ```powershell
   Unregister-ScheduledTask -TaskName $task -Confirm:$false
   ```

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| The page navigated during a snapshot. | Wait for the destination to load, then run `browser_snap` or `chrome-cdp snap` again. Check the page before repeating an action that may have already succeeded. |
| `browser_net` returns more than one entry for a URL. | Keep each attempt when processing results. Set `failed` to `true` to list failures and `body` to `true` to inspect response bodies. |
| `browser_run` fails on `console_errors: false`. | Open `console.json` in the artifacts directory. Chrome may deliver a policy error only once. |
| Startup or client registration behaves unexpectedly. | Run `chrome-cdp doctor` to check browser discovery, the resolved CLI path compared with the default service `PATH`, port availability, [state permissions](state-files.md), and MCP tools. `doctor --json` prints its report even when it exits with status 1. |
| A shared Linux MCP configuration must use bare `chrome-cdp` instead of an absolute path. | Add `PATH=$HOME/.local/bin:$PATH` to `~/.config/environment.d/10-local-bin.conf` and run `systemctl --user daemon-reload`. |
| You need to open `view` or `handoff` for a remote browser. | Both commands bind only to `127.0.0.1`. Forward the viewer port over SSH using the same local and remote port number, then open the printed URL unchanged so the browser’s origin matches the viewer. Keep the token private. |
| The CDP port is already in use. | Run `chrome-cdp ls`, or check listening sockets with `ss -ltnp \| grep 9222` on Linux or `lsof -iTCP:9222 -sTCP:LISTEN` on macOS. |
| Chrome doesn’t start. | Inspect recent browser output with `chrome-cdp logs -n 100`. |
| You need more detail about CDP fallbacks. | Set `CHROME_CDP_DEBUG=1` to print nonfatal CDP diagnostics to standard error. |
| Chrome exits with `Multiple targets are not supported in headless mode`. | Check `CHROME_CDP_ARGS` and `--extra-arg`. Chrome expects `--switch=value`, not a space between the switch and its value. |
| Chrome fails to start inside a container without kernel user namespaces. | Pass `--extra-arg=--no-sandbox` or set `CHROME_CDP_ARGS=--no-sandbox`. Keep Chrome’s sandbox enabled everywhere else. |
