# chrome-cdp

<!-- mcp-name: io.github.ethandong16/chrome-cdp -->

[![CI](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml/badge.svg)](https://github.com/ethandong16/chrome-cdp/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/ethandong16/chrome-cdp/badge)](https://scorecard.dev/viewer/?uri=github.com/ethandong16/chrome-cdp)
[![PyPI version](https://img.shields.io/pypi/v/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![Python versions](https://img.shields.io/pypi/pyversions/chrome-cdp)](https://pypi.org/project/chrome-cdp/)
[![MIT license](https://img.shields.io/badge/license-MIT-blue)](https://github.com/ethandong16/chrome-cdp/blob/master/LICENSE)
[![Listed in ToolIndex](https://toolindex.org/badges/chrome-cdp-e27db267.svg)](https://toolindex.org/tools/chrome-cdp-e27db267/)

Use `chrome-cdp` to control a local Chrome browser from the command line or an AI agent. Open a page, choose a control from an accessibility snapshot, and see what changes when you use it. Chrome stays open between commands, so you can continue in the same tab.

The command-line interface (CLI) and both built-in Model Context Protocol (MCP) servers use the Python standard library to communicate with Chrome over the Chrome DevTools Protocol (CDP).

![Chrome and the terminal side by side. The CLI finds the Name field and Save button, changes Guest to Alice, and reports that the profile was saved.](https://raw.githubusercontent.com/ethandong16/chrome-cdp/master/docs/demo.gif)

## Quick start

You need Python 3.10 or later on Linux, macOS, or Windows and an installed copy of Google Chrome, Chromium, Brave, or Microsoft Edge.

1. Install `chrome-cdp` with [uv](https://docs.astral.sh/uv/).

   ```bash
   uv tool install chrome-cdp
   ```

2. Open a page and take a snapshot.

   ```bash
   chrome-cdp open https://example.com --snap
   ```

   The first command that opens a page starts Chrome in the background. In the snapshot, look for a line that begins with a reference such as `[e1]` and the word `link`.

3. Follow the link. Replace `e1` with the reference in your snapshot, omitting the brackets.

   ```bash
   chrome-cdp click e1 --stats
   chrome-cdp snap
   ```

   The first command shows what changed. The second gives you the references for the new page. Each tab has its own references.

4. Read the page as Markdown, then stop Chrome when you finish.

   ```bash
   chrome-cdp text --markdown
   chrome-cdp stop
   ```

To try a single command without installing the CLI permanently, run `uvx chrome-cdp open https://example.com --snap`. You can also [install from source or verify a release](#install-or-update-chrome-cdp).

On Windows, run `chrome-cdp doctor` to check the browser version and [state folder permissions](https://github.com/ethandong16/chrome-cdp/blob/master/SECURITY.md#check-windows-permissions). The CLI searches `PATH` first, then checks system and per-user installations in browser preference order. To select a specific browser, pass its full path to `start --chrome`. Put paths that contain spaces in double quotes. To start Chrome at sign-in, [set up Task Scheduler](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md#windows).

## Connect an AI agent

The [MCP Registry manifest](https://github.com/ethandong16/chrome-cdp/blob/master/server.json) uses the name `io.github.ethandong16/chrome-cdp` and starts the native server over standard input and output.

Choose a mode for your MCP client. Both built-in servers start Chrome the first time a tool needs it. They include tool annotations so clients can identify read-only tools and flag actions that may discard or overwrite data.

| Command | Use it to |
| --- | --- |
| `chrome-cdp mcp --native` | Use all 12 tools, including screenshots, network inspection, and human handoff. |
| `chrome-cdp mcp --slim` | Give the client four tools to open a page, take a snapshot, perform an action, and run a sequence of steps. |
| `chrome-cdp mcp --devtools` | Run `chrome-devtools-mcp` through `npx` or the executable you specify in `CHROME_CDP_MCP_BIN`. |

To preview the setup command for OpenCode, run `chrome-cdp mcp --native --print-config opencode`. To register the server, run `chrome-cdp mcp --native --install opencode`. Both commands use the full path to the CLI so the client can find it when it starts in the background.

See [Set up an MCP client](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md#mcp-clients) for other clients and modes. To read the agent workflow, run `chrome-cdp guide` or open `chrome-cdp://guide/core` in your MCP client.

## Read a snapshot and check your changes

A snapshot lists the text and controls on a page. This excerpt comes from the profile form in the [end-to-end tests](https://github.com/ethandong16/chrome-cdp/blob/master/tests/test_e2e.py).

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

To change the name, use the reference for the Name field. The line that begins with `~` shows the new value and the previous value. The last line compares the size of the change report (the *diff*) with the size of a full snapshot.

```text
$ chrome-cdp fill e1 "Alice" --stats
filled [e1] textbox "Name"
~ [e1] textbox "Name" val="Alice" focused  (was: val:"old-value", +focused)
# diff +0 -0 ~1 (75 vs 499 chars, -85%)
```

To inspect a single form on a long page, run `chrome-cdp snap --selector 'form'`. To find a control by name, run `chrome-cdp snap --find "Save Profile"`. To see only interactive controls, run `chrome-cdp snap -i`. Filtered snapshots refresh references and preserve the last full snapshot for comparison. If most of the page changes, the command returns a full snapshot.

### Investigate a failed request

If a form fails to save, run `chrome-cdp net --failed --type fetch` to see which fetch request failed. In this example, the local demo server rejects the form’s `POST /save` request with HTTP 501.

![The form shows Save failed. The terminal identifies the failed POST request and its HTTP status.](https://raw.githubusercontent.com/ethandong16/chrome-cdp/master/docs/network.gif)

## Choose where to keep your session

By default, `chrome-cdp` uses a dedicated profile and listens on `127.0.0.1:9222`. The CLI, MCP clients, Playwright, and Puppeteer can share the same browser. **Keep the port on loopback.** Anyone who can reach the CDP port can control the browser and read its cookies.

| If you want to | Run |
| --- | --- |
| Start Chrome before opening a page | `chrome-cdp start` |
| Keep a separate profile for work | `chrome-cdp start work --port 0`, then add `--name work` to page commands. |
| [Connect to a running browser](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md#attach-to-an-existing-chrome) | `chrome-cdp start --attach 9222`. Run `chrome-cdp stop` to disconnect and leave Chrome open. |
| Open a tab with separate cookies and storage | `chrome-cdp open https://example.com --isolated --snap` |
| Close all isolated tabs in this instance | `chrome-cdp tabs prune --isolated` |
| Discard a temporary session when a sequence finishes | `chrome-cdp run steps.json --isolated` |

To restart Chrome after a crash, start the instance with `--auto-restart`. Add `--max-memory 2048` to restart it if memory use exceeds 2 GiB on two consecutive checks.

### Sign in and review what to save

For single sign-on or two-factor authentication, run `chrome-cdp login` with the sign-in URL. Chrome opens a window for the current profile. If you want to review the sign-in data before you save it, use an isolated session.

1. Replace the example URL with the sign-in page for your site.

   ```bash
   chrome-cdp login https://example.com --isolated
   ```

2. Sign in, then close the window. Run `chrome-cdp login --save` to review the domains and the number of cookies and site storage entries.
3. Enter `y` to merge the data into the `default` profile, or `n` to discard it. Use `--yes` in a script only after the user agrees.

Chrome restores explicitly saved session cookies from `session-cookies.json` at startup. If the site signs you out when Chrome resumes in the background, try `chrome-cdp login --keep-headed`. See [Sign in to a website](https://github.com/ethandong16/chrome-cdp/blob/master/docs/cli-reference.md#sign-in-to-a-website) for details about storage and named instances.

### Let someone complete a step

To watch or control a running tab, run `chrome-cdp view --open`. Keep the viewer URL private. Its token grants control of the tab. Press Control-C in the terminal to stop the viewer.

To pause a script while someone signs in, use `handoff`. It starts its own viewer and waits up to 300 seconds by default.

```bash
chrome-cdp handoff "Sign in, then click Done." --open
chrome-cdp snap
```

When you click **Done** in the temporary viewer, it stops updating and tells you that you can close the window. A viewer you started with `chrome-cdp view` stays live for the next handoff.

Check the snapshot to confirm that the site accepted the sign-in. In native MCP mode, use `browser_handoff`. In slim mode, use the CLI.

In this recording, a second browser acts as the reviewer. It changes the role to Designer in the viewer and clicks Done. The CLI then saves the profile. The recording redirects the private viewer URL to a temporary file.

![The terminal waits while the reviewer changes the role in the viewer. After Done, the terminal shows the updated role and the save confirmation.](https://raw.githubusercontent.com/ethandong16/chrome-cdp/master/docs/handoff.gif)

## Compare browser tools

| Tool | Runtime and interfaces | Connect to a running browser | Page and session controls |
| --- | --- | --- | --- |
| `chrome-cdp` | Python 3.10 or later, standard library only. CLI and stdio MCP | `--attach` with a port, HTTP endpoint, profile directory, or browser WebSocket URL | Accessibility snapshots and action diffs, named instances, isolated tabs, sign-in handoff, and crash recovery |
| [Chrome DevTools MCP and CLI](https://github.com/ChromeDevTools/chrome-devtools-mcp) | Node.js. Stdio MCP and the `chrome-devtools` CLI | `--autoConnect`, `--browserUrl`, or `--wsEndpoint` | Accessibility snapshots, DevTools inspection, performance traces, and isolated profiles |
| [aeroxy/chrome-devtools-cli](https://github.com/aeroxy/chrome-devtools-cli) | Rust binary. CLI and local daemon | Automatic discovery with `DevToolsActivePort`, a debug port, or a WebSocket URL | Accessibility snapshots, Markdown extraction, and a daemon for each browser |
| [Bladebro](https://github.com/dondai44423/bladebro) | Rust binary. CLI and stdio MCP | `rb on` with an attached browser or a copy of a profile | DOM snapshots, action deltas, and manual pause and resume |
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) | Node.js. MCP server | `--cdp-endpoint` | Accessibility snapshots and persistent or isolated browser contexts |

To compare the two built-in `chrome-cdp` MCP modes, run [`benchmarks/compare.py`](https://github.com/ethandong16/chrome-cdp/blob/master/benchmarks/compare.py). The JSON tool definitions, including annotations, use 4,891 characters for the four tools in `--slim` and 27,782 for the 12 tools in `--native`.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| A command reports that Chrome isn’t running. | Run `chrome-cdp start`, then try again. `open`, `run`, and `tabs new` start Chrome automatically. For an external browser, [check the connection](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md#when-no-browser-is-listening). |
| Chrome won’t start. | Run `chrome-cdp doctor` and check `chrome-cdp logs -n 100`. |
| The page is narrower than the size you set. | `--viewport` sets the window size. Run `chrome-cdp eval '[innerWidth, innerHeight]'` to check the page size. |
| A request failed before a successful retry. | Run `chrome-cdp net --failed --body --json` to inspect each failed attempt. |
| A pipeline fails a console check. | Run the pipeline with `--artifacts results` and open `results/console.json` to see the messages the check received. |

## Install or update chrome-cdp

If you installed the CLI with uv, run `uv tool upgrade chrome-cdp` to update it. Version 0.11.0 supports Windows, with Task Scheduler guidance and native process management. If you use pipx, install the CLI with `pipx install chrome-cdp`.

To run the CLI from a local copy of the source code, install it in editable mode.

```bash
git clone https://github.com/ethandong16/chrome-cdp.git
cd chrome-cdp
uv tool install --editable .
```

To check the publisher of a [PyPI release](https://pypi.org/project/chrome-cdp/#files), open the file details. Under **Provenance**, check that PyPI verified the `release.yml` workflow in `ethandong16/chrome-cdp`.

To verify a [GitHub release](https://github.com/ethandong16/chrome-cdp/releases), download the wheel, the `.tar.gz` source archive, and `SHA256SUMS` to the same directory. In that directory, run `sha256sum -c SHA256SUMS` on Linux or `shasum -a 256 -c SHA256SUMS` on macOS. Check that both files pass.

## Documentation

- [CLI reference](https://github.com/ethandong16/chrome-cdp/blob/master/docs/cli-reference.md) covers commands, options, page controls, and JSON pipelines.
- [Integration guide](https://github.com/ethandong16/chrome-cdp/blob/master/docs/integration.md) explains how to connect clients, attach to Chrome, forward a port over SSH, and run a background service.
- [State files](https://github.com/ethandong16/chrome-cdp/blob/master/docs/state-files.md) lists the files each instance creates and their permissions.
- [Security policy](https://github.com/ethandong16/chrome-cdp/blob/master/SECURITY.md) explains how to protect browser data and report a vulnerability.
- [Benchmarks](https://github.com/ethandong16/chrome-cdp/blob/master/docs/benchmarks.md) shows how to reproduce the measurements.
- [Contributing](https://github.com/ethandong16/chrome-cdp/blob/master/CONTRIBUTING.md) explains how to set up the project, run tests, and build a release.
- [Changelog](https://github.com/ethandong16/chrome-cdp/blob/master/CHANGELOG.md) lists changes by version.

## License

`chrome-cdp` is available under the [MIT License](https://github.com/ethandong16/chrome-cdp/blob/master/LICENSE).
