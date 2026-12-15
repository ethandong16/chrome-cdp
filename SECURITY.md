# Security policy

## Security model

The Chrome DevTools Protocol (CDP) has no authentication. Any process that can reach the CDP port can drive the browser, evaluate JavaScript in pages (`eval` or `browser_eval`), take screenshots, and read cookies or storage in the active profile.

Defaults that limit exposure:

- Binds to `127.0.0.1` (loopback only).
- Keeps Chrome's sandbox enabled (never passes `--no-sandbox` by default).
- Bypasses `HTTP_PROXY` and `ALL_PROXY` for local CDP HTTP probes via `urllib.request.ProxyHandler({})` so loopback traffic does not route through an external proxy.
- Creates state and cache directories with mode `0700` and writes `state.json`, `lock`, `chrome.log`, `chrome.log.1`, `supervisor.log`, `active_target`, `pending-login.json`, `session-cookies.json`, `handoff.json`, and snapshot `cache/*.json` files with mode `0600` on Linux and macOS. On Windows (experimental), state defaults to `%LOCALAPPDATA%\chrome-cdp` (inheriting user-profile NTFS ACLs) and exclusive state locking uses `msvcrt.locking`.
- Verifies exact `--user-data-dir=` argument boundaries (and supervisor `--name` arguments) before signaling a PID.
- Executes only fixed JSON step schemas in `run` pipelines (`open`, `snap`, `click`, `fill`, `press`, `select`, `scroll`, `wait`, `eval`, `text`, `shot`) and never evaluates local scripts with Python `exec` or `eval`.
- Applies `run --mock` request interception and response mocking only through CDP `Fetch` on the driven browser page session (disabled in a `finally` block when `run` finishes). It never installs a system-wide proxy, modifies OS certificates, or intercepts traffic outside the driven page.
- Isolates temporary runs (`run --isolated`, `open --isolated`, `tabs new --isolated`) in disposable CDP `BrowserContext` instances with separate cookies, storage, and caches from the persistent default profile. `run --isolated` sets `disposeOnDetach: true`, explicitly disposes the context in `finally`, and removes its temporary snapshot cache files. Note that CDP itself still has access to every context in the connected browser process.
- Passes `--no-usage-statistics` and `--no-performance-crux` by default when bridging upstream `chrome-devtools-mcp`.
- Launches Chrome lazily from the stdio MCP server. The first browser tool call starts the instance with the same loopback bind, sandbox, state permissions, and launch flags as the CLI. With `--attach`, the MCP server discovers the endpoint over HTTP on the specified host and port, never launches or substitutes a local Chrome, and never signals or stops the external browser.
- Serves the optional live viewer (`view` / `handoff` / MCP `browser_handoff`) only on `127.0.0.1` with a random per-process token required on every route, rejects cross-origin browser requests, and sends restrictive CSP/frame headers. The token is printed in the viewer URL and is a credential; do not expose it on a network. Handoff state is a transient private `0600` file (`handoff.json`) removed when the handoff finishes or times out.

### Sensitive data on disk

- `chrome-profile/` stores browser cookies, session tokens, history, and local storage for logged-in sessions.
- `cache/*.json` stores compressed accessibility tree snapshots (`<target>.json` and `<target>.baseline.json`) containing visible page text, URLs, and non-password input values for ref resolution and incremental diffing.
- `chrome.log` and `supervisor.log` capture browser and supervisor stdout/stderr.
- Screenshot files written by `shot PATH` go exactly to the path the caller supplies, which may be outside the state directory and may overwrite an existing file. Screenshots can contain authenticated page content. Choose the output path deliberately and treat the file as sensitive.
- `pending-login.json` stores cookies and per-origin localStorage/sessionStorage/IndexedDB snapshots from an isolated `login --isolated` session until the user confirms `login --save` or declines; `session-cookies.json` stores explicitly promoted session-only cookies for restoration at startup. Both use private state file permissions (`0600` on POSIX, user-profile ACLs on Windows), and prompts/notices show only counts and domains, never cookie or storage values.
- `handoff.json` stores the pending handoff message and target ID for the loopback viewer until Done, timeout, or replacement; it is transient and removed on completion. The viewer token is kept in process memory only.
- Session-only cookie snapshots used by normal `login`, `restart`, and supervisor restarts are held in process memory only. `login --isolated` keeps the default profile untouched; `login --save` requires user confirmation (`[y/N]`, or `--yes` only after the user agrees), merges cookies through CDP rather than copying profile directories, and rolls back target cookies if a partial write fails. `--attach` records an external endpoint in `state.json` but does not copy or read the external profile.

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
