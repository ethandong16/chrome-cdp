# State files and security


Default instance state lives in `~/.local/state/chrome-cdp/` (mode `0700` on Linux/macOS) or `%LOCALAPPDATA%\chrome-cdp\` (user-profile NTFS ACLs on Windows, experimental); named instances live under `<state-dir>/instances/<name>/`:

- `state.json` (`0600` on POSIX): PID, supervisor PID, port, bind address, WebSocket URL, launch flags, profile path, and log path.
- `lock` (`0600` on POSIX): exclusive coordination lock (`flock` on POSIX, `msvcrt.locking` on Windows).
- `active_target` (`0600`): remembered active tab target ID.
- `pending-login.json` (`0600`, created only by `login --isolated`): unsaved isolated login URL plus cookie values and per-origin localStorage/sessionStorage/IndexedDB snapshots until the user confirms `login --save` or declines.
- `session-cookies.json` (`0600`, created only by `login --save`): explicitly saved session-only cookies restored when the instance starts.
- `handoff.json` (`0600`, created only while a handoff is pending): message, target ID, timestamp, and status for the live viewer. It is removed when the handoff completes, times out, or is superseded.
- `chrome.log` (`0600`): browser stdout/stderr, rotated to `chrome.log.1` at 5 MiB.
- `supervisor.log` (`0600`): supervisor crash-restart and memory watchdog log.
- `chrome-profile/`: isolated Chrome `--user-data-dir`.
- `cache/` (`0700` dir, `0600` files): per-tab ref cache (`<target>.json`) and full diff baseline (`<target>.baseline.json`).

Transient session-only cookie snapshots used by `login`, `restart`, and supervisor restarts live only in process memory. Explicitly promoted logins are different: `login --isolated` writes a private pending snapshot, and `login --save` merges cookies through CDP into the global `default` profile and stores session-only cookies in `session-cookies.json` (both `0600` on POSIX and user-profile ACLs on Windows). `login` and `restart` capture immediately before shutdown; a supervised process refreshes its in-memory snapshot every 30 seconds, so a hard crash can lose transient session changes made in the last interval. An attached instance (`--attach`) records the external endpoint in `state.json` and never signals or stops the external browser.

The loopback viewer (`view` / `handoff`) keeps its random per-process token in memory and prints it in the viewer URL; it does not write a token or viewer configuration to disk. A handoff message is stored in `handoff.json` only while pending and removed when the viewer reports Done, the timeout expires, or a new handoff replaces it.

CDP itself has no authentication. Any local process able to reach the port can drive the browser, evaluate JavaScript, and read cookies in the active profile. Keep the default `127.0.0.1` bind and tunnel over SSH when accessing a remote host. See [the security policy](../SECURITY.md) for details.
