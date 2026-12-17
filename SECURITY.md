# Security policy

## Security model

The Chrome DevTools Protocol (CDP) has no authentication. Any process that can reach the CDP port can drive the browser, evaluate JavaScript in pages (`eval` or `browser_eval`), take screenshots, and read cookies or storage in the active profile.

Defaults that limit exposure:

- Binds to `127.0.0.1` (loopback only).
- Keeps Chrome's sandbox enabled (never passes `--no-sandbox` by default).
- Bypasses `HTTP_PROXY` and `ALL_PROXY` for local CDP HTTP probes via `urllib.request.ProxyHandler({})` so loopback traffic does not route through an external proxy.
- Creates state and cache directories with mode `0700` and writes `state.json`, `lock`, `chrome.log`, `chrome.log.1`, `supervisor.log`, `active_target`, `pending-login.json`, `session-cookies.json`, `handoff.json`, and snapshot `cache/*.json` files with mode `0600` on Linux and macOS. On Windows (experimental), state defaults to `%LOCALAPPDATA%\chrome-cdp` (inheriting user-profile NTFS ACLs) and exclusive state locking uses `msvcrt.locking`.
- Verifies exact `--user-data-dir=` argument boundaries (and supervisor `--name` arguments) before signaling a PID.
- Accepts only [defined JSON steps](docs/cli-reference.md#run-pipelines) in `run` pipelines. The `eval` step runs JavaScript in the page. The runner never executes local Python scripts.
- Applies `run --mock` request interception and response mocking only through CDP `Fetch` on the driven browser page session (disabled in a `finally` block when `run` finishes). It never installs a system-wide proxy, modifies OS certificates, or intercepts traffic outside the driven page.
- Isolates temporary runs (`run --isolated`, `open --isolated`, `tabs new --isolated`) in disposable CDP `BrowserContext` instances with separate cookies, storage, and caches from the persistent default profile. `run --isolated` sets `disposeOnDetach: true`, explicitly disposes the context in `finally`, and removes its temporary snapshot cache files. Note that CDP itself still has access to every context in the connected browser process.
- Passes `--no-usage-statistics` and `--no-performance-crux` by default when bridging upstream `chrome-devtools-mcp`.
- Uses the CLI's loopback bind, sandbox, and state permissions for MCP launches. With `--attach`, the server connects to the specified endpoint over HTTP and leaves the external browser running when it disconnects.
- Serves the viewer (`view`, `handoff`, or MCP `browser_handoff`) only on `127.0.0.1`. Each viewer requires a random token on every route, rejects requests with a mismatched `Origin`, and blocks framing.

### Sensitive data on disk

- `chrome-profile/` stores browser cookies, session tokens, history, and local storage for logged-in sessions.
- `cache/*.json` stores accessibility snapshots for ref resolution and diffs. `--redact` controls displayed values. The cache can still contain unredacted field values, page text, and URLs.
- `chrome.log` and `supervisor.log` capture browser and supervisor stdout/stderr.
- Screenshots, downloads, `net --out` response bodies, and `run --artifacts` reports can contain private page data. Each retry can produce a separate body file. `console.json` can include messages from a failed assertion even after the page changes. Output paths can be outside the state directory. `shot PATH` can overwrite an existing file.
- `pending-login.json` stores the login URL, cookies, and per-origin `localStorage`, `sessionStorage`, and IndexedDB snapshots from `login --isolated`. The confirmation prompt and `! login-detected` reminder show the URL, domains, and counts without cookie or storage values.
- `login --save` merges cookies and site storage into the managed `default` profile after confirmation. Declining discards the pending login. If a cookie write fails, the command attempts to roll it back. A later storage error can leave the cookies in place.
- Explicitly saved session-only cookies persist in `session-cookies.json`. Ordinary `login`, `restart`, and supervisor restarts keep session cookie snapshots in memory.
- `handoff.json` stores the pending message and target ID until completion, timeout, cancellation, or replacement. The viewer token is part of the URL and can appear in browser history, MCP output, and debug logs.

### Operational recommendations

- Do not bind the CDP port to a public interface (`--bind 0.0.0.0`) on untrusted networks. Forward the loopback port over SSH (`ssh -N -L 9222:127.0.0.1:9222 user@host`) for remote access.
- Do not point `--profile` at your daily personal browser profile when AI agents or scripts drive Chrome. To reuse an already running browser, pass its explicit CDP endpoint with `--attach` and keep that port on loopback or behind an SSH tunnel.
- `--attach` trusts the remote CDP endpoint completely. Only attach to a browser and endpoint you started yourself; never expose the attached port to an untrusted network. Plain HTTP is the only supported transport, so an attach across a network sends every CDP command in clear text. `chrome-cdp` prints a warning on stderr when `--attach` resolves to a non-loopback host.
- Treat page content returned by `snap`, `text`, or `eval` as untrusted input when passing it to an LLM (prompt injection).
- Use `--extra-arg=--no-sandbox` only inside isolated containers that lack kernel user namespaces.
- Verify downloaded release artifacts against the published `SHA256SUMS` before installing (`sha256sum -c SHA256SUMS` on Linux, `shasum -a 256 -c SHA256SUMS` on macOS).
- Treat the viewer URL and its token as credentials. Keep viewer ports on loopback and use an SSH tunnel for remote viewing; never expose the viewer on an untrusted network.

## Reporting a vulnerability

Do not open a public issue for security bugs. Report them privately through GitHub Security Advisories or email `yimingdong16@gmail.com`.
