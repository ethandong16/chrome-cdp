# State files and security

The `default` instance uses `~/.local/state/chrome-cdp/` on Linux and macOS or `%LOCALAPPDATA%\chrome-cdp\` on Windows. If `XDG_STATE_HOME` is set, the root is `$XDG_STATE_HOME/chrome-cdp/`. `CHROME_CDP_HOME` overrides both. Named instances live under `<state-dir>/instances/<name>/`.

State directories use mode `0700` on Linux and macOS. The file modes below also apply on those systems. Windows uses the user profile's NTFS permissions.

- `state.json` (`0600` on POSIX): PID, supervisor PID, port, bind address, WebSocket URL, launch flags, profile path, and log path.
- `lock` (`0600` on POSIX): exclusive coordination lock (`flock` on POSIX, `msvcrt.locking` on Windows).
- `active_target` (`0600`): remembered active tab target ID.
- `pending-login.json` (`0600`, created only by `login --isolated`): unsaved isolated login URL plus cookie values and per-origin localStorage/sessionStorage/IndexedDB snapshots until the user confirms `login --save` or declines.
- `session-cookies.json` (`0600`, created only by `login --save`): explicitly saved session-only cookies restored when the instance starts.
- `handoff.json` (`0600`) holds the handoff ID, message, target ID, timestamp, and status. Each instance has one pending handoff at a time. A new request replaces the previous one. Completion, cancellation, or timeout clears the current request.
- `chrome.log` (`0600`): browser stdout/stderr, rotated to `chrome.log.1` at 5 MiB.
- `supervisor.log` (`0600`): supervisor crash-restart and memory watchdog log.
- `chrome-profile/`: isolated Chrome `--user-data-dir`.
- `cache/` (`0700` dir, `0600` files): per-tab ref cache (`<target>.json`) and full diff baseline (`<target>.baseline.json`).
- `downloads/` holds files downloaded by page actions. Override it with `CHROME_CDP_DOWNLOAD_DIR` or use `download --out DIR` for one download.

Ordinary `login`, `restart`, and supervisor restarts keep session-only cookie snapshots in memory. The supervisor refreshes its snapshot every 30 seconds, so a crash can lose changes made since the last capture. `login --save` always writes to the `default` profile, even when the pending login came from a named instance.

An attached instance (`--attach`) records the external endpoint in `state.json`. `stop` clears the attachment and leaves the external browser running.

CDP itself has no authentication. Any local process able to reach the port can drive the browser, evaluate JavaScript, and read cookies in the active profile. Keep the default `127.0.0.1` bind and tunnel over SSH when accessing a remote host. See [the security policy](../SECURITY.md) for details.
