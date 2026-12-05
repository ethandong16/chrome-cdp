# Security policy

## Security model

The Chrome DevTools Protocol (CDP) has no authentication. Any process that can connect to the CDP port can control the browser, run JavaScript, and read cookies or storage in the active profile.

Defaults that limit exposure:

- Binds to `127.0.0.1` (loopback only).
- Keeps the Chrome sandbox on (never passes `--no-sandbox` by default).
- Sets `~/.local/state/chrome-cdp` to `0700` and `state.json`, `lock`, and `chrome.log` to `0600`.
- Passes `--no-usage-statistics` and `--no-performance-crux` to `chrome-devtools-mcp`.

### Recommendations

- Do not expose the CDP port to untrusted networks. Forward it with SSH (`ssh -N -L 9222:127.0.0.1:9222 user@host`) when working remotely.
- Do not point `--profile` at your daily browser profile when automated scripts or AI agents control Chrome.
- Use `CHROME_CDP_ARGS=--no-sandbox` only inside isolated containers that lack kernel user namespaces.

## Reporting a vulnerability

Do not open a public issue for security bugs. Report them privately through GitHub Security Advisories or email `yimingdong16@gmail.com`.
