# State files and security

Each `chrome-cdp` instance stores its runtime state, logs, caches, and profile in a private directory.

## State directory locations and permissions

The `default` instance stores files in `~/.local/state/chrome-cdp/` on Linux and macOS, or `%LOCALAPPDATA%\chrome-cdp\` on Windows. If `XDG_STATE_HOME` is set, the root directory is `$XDG_STATE_HOME/chrome-cdp/`. `CHROME_CDP_HOME` overrides both. Named instances live under `STATE_DIR/instances/NAME/`.

On Linux and macOS, state directories use mode `0700` and state files use mode `0600`. On Windows, files inherit the parent directory’s NTFS permissions. Run `chrome-cdp doctor` to [check Windows permissions](../SECURITY.md#check-windows-permissions).

| Path | Mode (Linux and macOS) | Contents |
| --- | --- | --- |
| `state.json` | `0600` | Process ID, supervisor process ID, port, bind address, WebSocket URL, launch flags, profile path, and log path. |
| `lock` | `0600` | Exclusive coordination lock (`flock` on Linux and macOS; `msvcrt.locking` on Windows). |
| `active_target` | `0600` | Target ID of the active tab. |
| `pending-login.json` | `0600` | Created only by `login --isolated`. Stores the sign-in URL, cookie values, and per-origin `localStorage`, `sessionStorage`, and IndexedDB snapshots until you save or discard them with `login --save`. |
| `session-cookies.json` | `0600` | Created only by `login --save`. Stores explicitly saved session-only cookies restored when the instance starts. |
| `handoff.json` | `0600` | Pending handoff ID, message, target ID, timestamp, and status. Each instance holds one pending handoff at a time. A new request replaces the previous one; completion, cancellation, or timeout clears it. |
| `devtools-auth.json` | `0600` | Stores the port and approval token when a local browser WebSocket returns `x-devtools-auth-token`. The CLI reuses the token only on the same loopback port. |
| `chrome.log`, `chrome.log.1` | `0600` | Browser standard output and standard error, rotated at 5 MiB by default. |
| `supervisor.log`, `supervisor.log.1` | `0600` | Supervisor crash-restart and memory watchdog log. |
| `chrome-profile/` | Inside `0700` state directory | Dedicated Chrome `--user-data-dir` profile. |
| `cache/` | `0700` directory, `0600` files | Per-tab reference cache (`TARGET.json`) and full diff baseline (`TARGET.baseline.json`). |
| `downloads/` | Inside `0700` state directory | Files downloaded by page actions. Override the location with `CHROME_CDP_DOWNLOAD_DIR` or `download --out DIR`. |

## Session persistence and attachments

Ordinary `login`, `restart`, and supervisor restarts keep session-only cookie snapshots in memory. The supervisor refreshes its snapshot every 30 seconds, so an unexpected crash can lose changes made after the last refresh. `login --save` always merges data into the managed `default` profile, even when the pending sign-in came from a named instance.

An attached instance (`--attach`) records the full external endpoint in `state.json`, including any query token. If Chrome issues a separate loopback approval token, the CLI saves it in `devtools-auth.json`. Running `chrome-cdp stop` removes both files and leaves the external browser running.

## Access control

A standard Chrome debugging port has no authentication. Any local process that can reach the CDP port can control the browser, evaluate JavaScript, and read cookies in the active profile. Keep the default `127.0.0.1` bind address and forward the port over SSH for remote access. See the [security policy](../SECURITY.md) for details.
