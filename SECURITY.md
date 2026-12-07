# Security policy

## Security model

The Chrome DevTools Protocol (CDP) has no authentication. Any process that can reach the CDP port can control the browser, execute arbitrary JavaScript in pages (`eval` / `browser_eval`), take screenshots, and read cookies or storage in the active profile.

Defaults that limit exposure:

- Binds to `127.0.0.1` (loopback only).
- Keeps the Chrome sandbox on (never passes `--no-sandbox` by default).
- Bypasses `HTTP_PROXY` and `ALL_PROXY` for local CDP HTTP probes so loopback traffic is not forwarded through an external proxy.
- Creates state directories with mode `0700` and writes `state.json`, `lock`, `chrome.log`, `supervisor.log`, `active_target`, and snapshot `cache/*.json` files with mode `0600`.
- Verifies exact `--user-data-dir=` argument boundaries (and supervisor `--name` arguments) before signaling a PID.
- Does not execute local code from `run` pipelines (only fixed JSON browser step schemas).
- Passes `--no-usage-statistics` and `--no-performance-crux` when bridging upstream `chrome-devtools-mcp`.

### Sensitive data on disk

- `chrome-profile/` holds browser cookies, tokens, and local storage for logged-in sessions.
- `cache/*.json` stores compressed accessibility tree snapshots of visited pages (visible text, URLs, and non-password input values) for ref resolution and incremental diffing.

### Recommendations

- Do not expose the CDP port (`--bind 0.0.0.0`) on untrusted networks. Forward it with SSH (`ssh -N -L 9222:127.0.0.1:9222 user@host`) when working remotely.
- Do not point `--profile` at your daily personal browser profile when AI agents or scripts drive Chrome.
- Treat web page text returned by `snap` / `text` / `eval` as untrusted data when feeding it into an LLM (prompt injection).
- Use `--extra-arg=--no-sandbox` only inside isolated containers that lack kernel user namespaces.

## Reporting a vulnerability

Do not open a public issue for security bugs. Report them privately through GitHub Security Advisories or email `yimingdong16@gmail.com`.
