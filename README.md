# chrome-cdp

[![CI](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml/badge.svg)](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![Python versions](https://img.shields.io/pypi/pyversions/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/ethandong16/chrome-cdp/blob/master/LICENSE)

`chrome-cdp` runs and supervises local Chrome instances over the Chrome DevTools Protocol (CDP). It provides a CLI and a stdio MCP server for agents and scripts.

The CLI and built-in MCP servers (`--native` and `--slim`) use only the Python standard library. The optional `--devtools` bridge runs `chrome-devtools-mcp` via `npx` or `CHROME_CDP_MCP_BIN`.

![chrome-cdp demo](https://raw.githubusercontent.com/ethandong16/chrome-cdp/master/docs/demo.gif)

## Quick start

Requires Python 3.10+ and an installed Chrome, Chromium, Brave, or Microsoft Edge binary on Linux, macOS, or Windows (experimental).

```bash
uv tool install chrome-cdp
```

You can also install with `pipx install chrome-cdp`. To run a command without installing the CLI permanently, use `uvx chrome-cdp open https://example.com --snap`.

```bash
chrome-cdp start
chrome-cdp open https://example.com --snap
chrome-cdp text --markdown
```

`open --snap` prints a compressed accessibility (AX) tree. If the link has ref `[e1]`, run `chrome-cdp click e1 --stats` to follow it. Run `chrome-cdp snap` after navigation to get the new refs. `chrome-cdp stop` stops the instance.

For MCP clients, use `chrome-cdp mcp --native` for all 12 built-in tools or `chrome-cdp mcp --slim` for the four core tools. Run `chrome-cdp mcp --native --install opencode` (or `--print-config CLIENT`) to register the resolved absolute CLI path in background clients, and see the [client configurations](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md#mcp-clients).

The v0.9.0 release predates `view`, `handoff`, `guide`, and the `browser_handoff` tool. If you use that release, [install from source](https://github.com/ethandong16/chrome-cdp/blob/master/README.md#other-install-methods) to try these commands.

### Saving an isolated login

`chrome-cdp login URL` opens a visible window on the current profile for SSO or 2FA. To review a login before saving it to the default profile, use `--isolated`. Replace the example URL with your sign-in page.

```bash
chrome-cdp login https://example.com --isolated
chrome-cdp login --save
```

After you close the login window, `login --save` shows a summary of the captured cookies and site storage. Answer `y` to merge them into the `default` profile or `n` to discard the pending login. Use `--yes` only after the user has confirmed. The default instance restores saved session-only cookies from `session-cookies.json` on startup.

### Human handoff and live viewer

`chrome-cdp view --open` opens a local viewer for the running tab. Press Ctrl-C in the terminal to stop the viewer. The URL contains a random token that grants control of the tab. Keep it private.

To pause a script while someone uses the page, run `handoff` on its own. It prints a temporary viewer URL and waits up to 300 seconds by default.

```bash
chrome-cdp handoff "Finish the login, then press Done" --timeout 300
chrome-cdp snap
```

Pressing Done resumes the script. Check the new snapshot to see whether the login succeeded. Native MCP clients can call `browser_handoff`. With `--slim`, use the CLI command.

### When no browser is listening

If `snap`, `click`, `view`, or `handoff` reports that the instance is stopped, run `chrome-cdp start` or `chrome-cdp open URL` and retry. `open`, `run`, and `tabs new` start Chrome automatically. With `--attach`, start the external browser yourself. If startup fails, run `chrome-cdp doctor` and check the [integration guide](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md#when-no-browser-is-listening).

### Diagnosing failures

Use `chrome-cdp net --failed --body --json` to inspect failed attempts even after a successful retry at the same URL. For a failed `expect` step, `run --artifacts DIR` saves the console messages observed by the assertion in `DIR/console.json`.

### Other install methods

To install from source, clone the repository and run `uv tool install` from the checkout.

```bash
git clone https://github.com/ethandong16/chrome-cdp.git
cd chrome-cdp
uv tool install --editable .
```

To verify a [GitHub release](https://github.com/ethandong16/chrome-cdp/releases), download the wheel, the `.tar.gz` source distribution, and `SHA256SUMS` into the same directory. Run the command for your platform there.

```bash
sha256sum -c SHA256SUMS       # Linux
shasum -a 256 -c SHA256SUMS   # macOS
```

## Known boundaries

- `start --viewport WxH` sets the Chrome window size. For narrow layouts, check the actual page size with `chrome-cdp eval '[innerWidth, innerHeight]'`.
- `login` captures session-only cookies in memory and restores them after the headless restart. If a site still drops the session, try `chrome-cdp login --keep-headed` or `chrome-cdp start --headed`.
- `start --attach` uses HTTP CDP discovery. It treats a digits-only argument (such as `--attach 9222`) as a port on the loopback bind (`http://127.0.0.1:<port>`), and a `ws://` address as shorthand for discovery at the same host and port. A hosted browser usually exposes only a browser-level `wss://` URL, often with a token in the path; pass that URL whole to a direct CDP client such as Playwright, because `--attach` does not speak TLS.
- `click`, `fill`, and `press` dismiss unexpected JavaScript dialogs (`alert`, `confirm`, `prompt`). Use `--on-dialog accept|dismiss` to handle an expected dialog.
- The `>>>` selector traverses open shadow roots only.
- Child frames are stitched up to 24 frames and 4 levels of nesting. Out-of-process (cross-origin) iframes are attached as separate targets, so very deeply nested or heavily framed pages may drop the deepest subtrees from a snapshot.
- Windows support is experimental. Process lifecycle uses `msvcrt.locking`, Win32 `OpenProcess` / PowerShell CIM (`Get-CimInstance Win32_Process`), and `taskkill /T`, and state lives under `%LOCALAPPDATA%\chrome-cdp` using user-profile NTFS ACLs instead of POSIX `0700`/`0600` mode bits. Log rotation skips renaming an actively open file while `logs -f` follows copy-truncate resets.

## How snapshots and diffs work

`open --snap` assigns refs to interactive controls. This excerpt shows the form on the test page in `tests/test_e2e.py`.

```text
"Name"
[e1] textbox "Name" val="old-value"
"Role"
[e2] combobox "Role" val="Developer" collapsed
  [e3] option "Developer" selected
  [e4] option "Operator"
[e5] checkbox "Accept terms"
[e6] button "Save Profile"
```

`fill` reports what changed since the last full snapshot.

```text
$ chrome-cdp fill e1 "Alice" --stats
filled [e1] textbox "Name"
~ [e1] textbox "Name" val="Alice" focused  (was: val:"old-value", +focused)
# diff +0 -0 ~1 (75 vs 499 chars, -85%)
```

Filtered snapshots (`snap -i`, `snap --all-refs`, `snap --selector`, `snap --max-depth`) update the ref map without overwriting the full diff baseline. When much of the page changes at once, the diff falls back to a full snapshot. `snap --find REGEX` prints matching lines with two lines of context on each side. The search is case-insensitive.

Snapshots stitch both same-origin and out-of-process child iframe AX subtrees under their parent `<iframe>` node, so content inside cross-origin iframes appears in snapshots and diffs. Snapshots also inspect computed `cursor: pointer` styles so clickable non-ARIA `<div>` and `<span>` elements receive `[eN] clickable` refs.

## Browser instances

The default instance listens on `127.0.0.1:9222` and uses a dedicated profile. Shell scripts, MCP clients, Playwright, and Puppeteer can share it. CDP has no authentication, so keep the port on loopback.

- `chrome-cdp start work --port 0` creates a named instance on a free port. Use `--name work` on subsequent commands. Add `--auto-restart` for crash recovery or `--max-memory 2048` to restart Chrome after two consecutive memory checks above 2 GiB.
- `open --isolated` and `tabs new --isolated` create tabs with separate cookies and storage. Close them with `tabs prune --isolated`. `run --isolated` disposes of its temporary context when the pipeline ends.

## Documentation

Run `chrome-cdp guide` for the agent workflow. MCP clients can read the same guide at `chrome-cdp://guide/core`.

- [CLI reference](https://github.com/ethandong16/chrome-cdp/blob/master/docs/cli-reference.md)
- [Integration guide](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md) for Playwright, Puppeteer, MCP clients, SSH, and OS services
- [Benchmarks](https://github.com/ethandong16/chrome-cdp/blob/master/docs/benchmarks.md)
- [State files and permissions](https://github.com/ethandong16/chrome-cdp/blob/master/docs/state-files.md)
- [Security policy](https://github.com/ethandong16/chrome-cdp/blob/master/SECURITY.md)

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
for f in src/chrome_cdp/js/*.js; do node --check "$f"; done
CHROME_CDP_E2E=1 uv run pytest tests/test_e2e.py -v
uv build
```

## License

[MIT](https://github.com/ethandong16/chrome-cdp/blob/master/LICENSE)
