# CLI reference

Run `chrome-cdp --help` to list commands. For help with a command, add `--help` after its name. For example, `chrome-cdp tabs prune --help` lists the options for closing several tabs at once.

| To | See |
| --- | --- |
| Start Chrome, select an instance, or check its status | [Manage browser instances](#manage-browser-instances) · [Exit codes](#exit-codes) |
| Change how Chrome starts | [Launch flags and environment variables](#launch-flags-and-environment-variables) |
| Keep site data separate or save a session | [Tabs](#tabs) · [Sign in to a website](#sign-in-to-a-website) |
| Watch a tab or ask someone to complete a step | [Live viewer, handoff, and guide](#live-viewer-handoff-and-guide) |
| Read a page, fill out a form, or take a screenshot | [Page interaction](#page-interaction) |
| Check a page or investigate a failure | [Wait for a change](#wait-for-a-change) · [Inspect console messages and network requests](#inspect-console-messages-and-network-requests) |
| Automate a task | [Run pipelines](#run-pipelines) · [MCP server](#mcp-server) |

In command syntax, brackets enclose optional arguments. Replace placeholders such as `NAME`, `URL`, and `DIR` with your own values. Omit the brackets when you enter a command. Shell examples use Bash quoting.

## Manage browser instances

An *instance* is a browser that `chrome-cdp` manages or connects to by name. The `default` instance uses `127.0.0.1:9222` and a dedicated profile. To create a separate profile, give the instance a name. Use `--port 0` to let Chrome choose a free port.

```bash
chrome-cdp start work --port 0
chrome-cdp url work
chrome-cdp open https://example.com --name work --snap
chrome-cdp stop work
```

| Command | Result |
| --- | --- |
| `chrome-cdp start [NAME]` | Starts Chrome in the background or reuses a running instance. |
| `chrome-cdp start --console` | Runs the supervisor in the foreground. Use this mode for a [system service](integration.md#running-as-an-os-service). |
| `chrome-cdp restart [NAME]` | Restarts Chrome with the previous settings unless you override them. |
| `chrome-cdp ls [--json]` | Lists instance names, process IDs, endpoints, modes, memory use, tab counts, and uptime. `list` is an alias for `ls`. |
| `chrome-cdp status [NAME] [--json]` | Shows the state of one instance. |
| `chrome-cdp url [NAME] [--ws]` | Prints the HTTP endpoint. Add `--ws` to get the browser WebSocket URL. |
| `chrome-cdp logs [NAME] [-n 50] [-f]` | Shows the last 50 lines of the Chrome log. Use `-n` to change the count and `-f` to follow new entries across rotations and truncations. |
| `chrome-cdp doctor [NAME] [--json]` | Checks the installation, connection settings, [state files](state-files.md), and MCP tools. |
| `chrome-cdp stop [NAME]` | Stops a managed browser or disconnects from an external browser. A stale or reused process ID gets a separate status. |
| `chrome-cdp stop --all` | Stops or disconnects all known instances. |
| `chrome-cdp rm NAME [--force]` | Deletes the named instance directory, including its local profile and downloads. `--force` stops the instance first. You can’t remove `default` with `rm`. |

### When no browser is listening

`open`, `run`, and `tabs new` start Chrome automatically. Before you use `snap`, `click`, `view`, or `handoff`, run `chrome-cdp start` or open a page. For a named instance, use the same name on each command. For an external browser, [check the endpoint or SSH tunnel](integration.md#when-no-browser-is-listening).

### Connect to a running browser

Use `chrome-cdp start --attach 9222` to connect to `http://127.0.0.1:9222` (or `ws://127.0.0.1:9222/devtools/browser` when Chrome’s `chrome://inspect/#remote-debugging` server answers HTTP 404). You can also specify `host:port`, `http://host:port`, `ws://host:port/path`, `wss://host:port/path`, or a local profile directory containing `DevToolsActivePort`. Browser `ws://` and `wss://` URLs preserve their path and query string. The CLI removes fragments. If you omit the value after `--attach`, the command uses the configured port on loopback.

Use a port from 1 through 65535. You can’t combine `--attach` with `--console`, `--supervise`, `--auto-restart`, or `--max-memory`. See [Attach to an existing Chrome](integration.md#attach-to-an-existing-chrome) for `chrome://inspect` approval prompts, TLS endpoints, and tab selection.

## Exit codes

Use the exit status to decide what to do next in a script. For example, `chrome-cdp status --json >/dev/null || chrome-cdp start` starts a managed instance if the status check fails.

| Status | Meaning |
| --- | --- |
| `0` | The command succeeded. |
| `1` | The operation failed, a required check failed, or the requested browser isn’t available. |
| `2` | The command-line parser rejected the arguments. |

`status --json` reports `"running": false` and a `state` of `stopped`, `stale`, or `unreachable` when the instance isn’t available. `url` writes `not running` to standard error. Both commands exit with status 1 in these cases.

`doctor --json` prints its report even if a check fails. The report includes the CLI path, whether a background service can find it on its default `PATH`, and whether the path points to a temporary cache. By default, `doctor` checks the browser executable and port. With `--attach`, it checks the external endpoint. It also checks state permissions and any executable you specify in `CHROME_CDP_MCP_BIN`. A missing `npx` alone doesn’t fail the check.

`run` exits with status 1 if any step fails, even with `--continue-on-error`. Check the JSON report for the step and error message. If `mcp --install` runs a client command that fails, it returns the client’s exit status.

## Launch flags and environment variables

`start`, `restart`, `login`, `mcp`, and `doctor` accept launch options. An explicit option takes precedence over the corresponding environment variable. `--extra-arg` appends to `CHROME_CDP_ARGS`. To change the settings of a running managed instance, use `restart`.

| Option | Environment variable | What it controls |
| --- | --- | --- |
| `--name NAME` | `CHROME_CDP_NAME` | Select an instance. The default name is `default`. |
| `--port N` | `CHROME_CDP_PORT` | Set the CDP port. The default is `9222`. Use `0` at launch to read the port Chrome assigns from `DevToolsActivePort`. |
| `--bind ADDR` | `CHROME_CDP_BIND` | Set the IPv4 or IPv6 address. Keep the default `127.0.0.1` for local access. |
| `--attach [URL]` | None | Connect to a browser you started separately. |
| `--headed`, `--headless` | None | Show or hide the window. Chrome starts without a window by default. |
| `--profile DIR` | `CHROME_CDP_PROFILE` | Set Chrome’s `--user-data-dir`. Use a dedicated profile for automation. |
| `--chrome PATH` | `CHROME_CDP_CHROME`, then `CHROME_PATH` | Specify the browser executable. |
| `--gpu`, `--no-gpu` | `CHROME_CDP_GPU` | Turn GPU acceleration on or off. |
| `--extension DIR` | `CHROME_CDP_EXTENSIONS` | Load an unpacked extension. Repeat the option or separate paths in the variable with commas. Some Google Chrome builds ignore `--load-extension`. If the extension doesn’t run, try Chromium or Brave. |
| `--proxy URL` | `CHROME_CDP_PROXY` | Set a browser proxy, such as `http://127.0.0.1:7890` or `socks5://127.0.0.1:1080`. |
| `--viewport WxH` | `CHROME_CDP_VIEWPORT` | Set the window size, such as `1280x800`. Check the page size with `chrome-cdp eval '[innerWidth, innerHeight]'`. |
| `--user-agent UA` | `CHROME_CDP_USER_AGENT` | Override the `User-Agent` header. |
| `--extra-arg=FLAG` | `CHROME_CDP_ARGS` | Pass a Chrome flag, such as `--extra-arg=--lang=en-US`. Repeat the option or use shell quoting in the variable. |
| `--supervise` | None | Run a supervisor in the background. |
| `--auto-restart` | `CHROME_CDP_AUTO_RESTART` | Restart Chrome after a crash. The supervisor increases the delay between repeated attempts. |
| `--max-memory MB` | `CHROME_CDP_MAX_MEMORY` | Restart Chrome if the process group’s resident memory exceeds the limit in MiB on two consecutive checks. |

`--auto-restart` and `--max-memory` enable supervision. For example, `chrome-cdp start work --port 0 --auto-restart --max-memory 2048` sets a 2 GiB threshold for the `work` instance.

| Additional setting | Effect |
| --- | --- |
| `CHROME_CDP_HOME` | Sets the [state directory](state-files.md) for all instances. |
| `CHROME_CDP_DOWNLOAD_DIR` | Changes the default download directory for page actions. |
| `CHROME_CDP_LOG_MAX_BYTES` | Sets the log rotation threshold in bytes. The default is `5242880` (5 MiB). Set it to `0` to turn off rotation. |
| `CHROME_CDP_DEBUG` | Set it to `1` to print additional CDP diagnostics to standard error. |
| `CHROME_CDP_MCP_BIN` | Specifies the path to a local `chrome-devtools-mcp` executable. |
| `CHROME_CDP_MCP_PACKAGE` | Sets the npm package for `mcp --devtools` with `npx`. The default is `chrome-devtools-mcp@1.15.0`. Override it with `--mcp-package SPEC`. |

## Tabs

Run `chrome-cdp tabs` or `chrome-cdp tabs ls` to list tabs, most recent first. An asterisk marks the active tab. A new tab takes index `0`, so use its target ID when you need to select it again after opening more tabs.

| Command | What it does |
| --- | --- |
| `chrome-cdp tabs ls [--all] [--json]` | Lists page tabs. Add `--all` to include other CDP targets. |
| `chrome-cdp tabs new [URL] [--isolated] [--json]` | Opens a tab and selects it. For a nonblank URL, the command waits for Chrome to commit the initial navigation. |
| `chrome-cdp tabs focus TARGET` | Selects a tab by index, target ID prefix, or part of its title or URL. |
| `chrome-cdp tabs close TARGET [TARGET ...]` | Closes the specified tabs. |
| `chrome-cdp tabs prune --dry-run` | Shows which tabs the command would close. By default, it selects blank tabs and duplicates. |

Use `--blank-only`, `--duplicates`, `--isolated`, or `--match REGEX` to choose tabs to close. These options add matches to the selection. `--keep N` limits how many tabs remain. Preview the result with `--dry-run` and omit it to close the selected tabs.

`tabs new --isolated` and `open --isolated` create a browser context with separate cookies, storage, and caches. The tab list shows `[isolated]`. JSON output includes `isolated` and `browserContextId`. When you close the last tab in an isolated context with `tabs close` or `tabs prune`, `chrome-cdp` removes the context and its snapshot cache. `tabs prune --isolated` also removes empty isolated contexts.

## Sign in to a website

Run `chrome-cdp login` with an optional URL to open a window for the current profile. If the instance is running, `login` restarts it, so finish any work in open tabs first. After you sign in, close the window to resume the instance. Use `--keep-headed` to keep the window visible after the restart or `--no-resume` to leave Chrome stopped. For an attached browser, sign in directly in that browser.

To review a session before adding it to the managed `default` profile, follow these steps.

1. Run `chrome-cdp login https://example.com --isolated`, replacing the URL with your sign-in page. A new isolated sign-in clears any previous pending sign-in for this instance.
2. Sign in and close the window. If the command captures cookies or site storage, it saves them in `pending-login.json`. The `! login-detected` message includes the command to review them.
3. Run `chrome-cdp login --save`. Check the URL, domains, and counts. If you signed in on `work`, use `chrome-cdp login --name work --save`. The name selects the source. The destination is always the managed `default` profile.
4. Enter `y` to save the session. Enter `n` or press Return to discard it. Use `--yes` for a noninteractive save only after the user agrees. Omit the URL and `--isolated` when you use `--save`.

The command merges cookies through CDP and opens a temporary tab for each origin to restore site storage. `localStorage` and IndexedDB persist in the profile. `sessionStorage` lasts only until the temporary tab closes. The default instance restores explicitly saved session cookies from `session-cookies.json` at startup. See [Sensitive data on disk](../SECURITY.md#sensitive-data-on-disk).

## Live viewer, handoff, and guide

To watch and control a tab, run `chrome-cdp view --open`. To pause a script until someone clicks Done, use `handoff`. Both commands require a running instance and accept `--name NAME`, `--target TARGET`, and `--open`.

```bash
chrome-cdp handoff "Review the form, then click Done." --open --timeout 300
chrome-cdp snap
```

Each command starts a viewer on `127.0.0.1` and prints a private URL. **Anyone with the URL and access to the viewer can control the tab.** `--open` opens the URL in a detached standalone browser window when a display is available.

- `view` streams live frames over HTTP with screenshot polling as a fallback, and forwards clicks, drags, scrolls, keyboard shortcuts, and pasted text. Press Control-C to stop it. `--port` selects the viewer port separately from the CDP port. The default, `0`, selects a free port. `--json` prints `url`, `port`, `instance`, `target`, and `page_url` on one line.
- `handoff` displays the message in its own viewer and other viewers for the instance. A new request replaces the pending one. Clicking Done prints `handoff completed` and returns status 0. A timeout (300 seconds by default), cancellation, or replacement returns status 1. Check the page afterward to verify the result.
- `chrome-cdp guide` prints the agent workflow even when Chrome is stopped. Both built-in MCP servers provide the same guide as the `chrome-cdp://guide/core` resource and the `chrome_cdp_workflow` prompt.

## Page interaction

Page commands use the active tab. To work in another tab, add `--target` and a tab index, a target ID prefix, or part of a title or URL. Use `--name` to select the instance. `open --isolated` and `run --isolated` create their own tabs and reject `--target`.

### Open a page and read its contents

```bash
chrome-cdp open https://example.com --new-tab --snap
chrome-cdp text --markdown
chrome-cdp eval 'document.title'
```

`open` uses the current tab unless you specify `--new-tab` or `--isolated`. It waits for `load` by default, with a 30-second timeout. Use `--wait none`, `--wait domcontentloaded`, or `--wait networkidle` to choose a different point to continue. Use `--timeout` to set the limit in seconds.

`text` prints visible text. Add `--markdown` to preserve structure or `--selector main` to read a section. `eval` evaluates JavaScript in the page. Add `--no-await` to return without waiting for a promise to resolve.

| Message | Meaning |
| --- | --- |
| `! http-status` | The main document returned an HTTP status in the 400 or 500 range. Check the code and URL. |
| `! auth-required` | `open` or `snap` detected a possible sign-in requirement. Check the confidence and reason. Signals include a 401 or 403 response, a sign-in redirect, or a short page with a password or verification code field. A sign-in dialog on a public page alone doesn’t qualify. |
| `! login-detected` | An isolated sign-in is pending. [Review it before saving](#sign-in-to-a-website). |

### Find a control in a snapshot

`open --snap` and `snap` show a compact accessibility tree. In a line like `[e4] button "Save"`, `e4` is the reference (ref) you pass to `chrome-cdp click e4`. If a single-page app replaces a DOM node on the same URL without changing its role or accessible name, actions re-resolve the reference automatically (or list candidate references when more than one control matches). When a sticky bar covers the center of a control or an inline link wraps across lines, hit testing falls back to an uncovered part of the same control. Take a new snapshot after navigating to another URL.

| Command | Result |
| --- | --- |
| `chrome-cdp snap -i` | Shows only interactive elements. |
| `chrome-cdp snap --find 'save\|submit'` | Finds matches regardless of case, marks them with `>`, and shows two lines on each side. `...` separates distant matches. |
| `chrome-cdp snap --selector main --max-depth 4` | Limits the snapshot to a subtree and sets a depth limit. You can also use these options and `-i` with `open --snap`. |
| `chrome-cdp snap --all-refs` | Assigns references to all nodes. |
| `chrome-cdp snap --urls --max-text 200` | Includes link URLs and increases the text limit from 120 to 200 characters. |
| `chrome-cdp snap --diff --stats` | Shows changes since the previous snapshot of the same scope and reports the output size. |
| `chrome-cdp snap --json` | Returns the snapshot as JSON. |

`--find` searches the rendered snapshot and refreshes the references. You can’t combine it with `--diff` or `--json`. `-i`, `--all-refs`, `--selector`, and `--max-depth` refresh references without replacing the full snapshot used to compare changes. An unfiltered `snap --find` updates that full snapshot.

Snapshots include elements with `cursor: pointer`, even when a `<div>` or `<span>` has no accessible role. They also include child frames under their parent `<iframe>`, including frames that run in separate processes. The frame traversal limits are 24 frames and 4 levels of nesting. If a page exceeds those limits, some content may be missing.

Most actions return a diff. If the page changes substantially, you get a full snapshot. Where available, use `--no-diff` to skip the diff, `--full` to request a full snapshot, `--stats` to compare sizes, and `--json` for structured output. For `scroll` and `download`, add `--diff` to request changes.

### Choose how to locate an element

Use one method per target. The references, labels, and coordinates in the examples depend on the page. Replace them with values from your tab.

| Method | Example |
| --- | --- |
| Reference from the current tab | `chrome-cdp click e4` |
| CSS selector | `chrome-cdp hover --selector '#menu'` |
| Selector inside an open shadow root | `chrome-cdp click --selector '#host >>> #save'` |
| Role and accessible name | `chrome-cdp click --role button --text 'Save Profile'` |
| Text | `chrome-cdp click --text Next` |
| Point in the viewport | `chrome-cdp click --xy 420,310` |

`click`, `fill`, `hover`, `select`, `download`, and the source of a `drag` accept `--role` and `--text`. The command checks a fresh accessibility tree and prefers exact names and interactive elements. If the match is missing or ambiguous, check `snap -i` for a reference. `>>>` works only with open shadow roots.

`hover` moves the pointer over a control to reveal a menu or tooltip. For a secondary click, use `click --right`. For a double-click, use `click --double`. A decorative icon inside a control’s label allows a primary click to reach the control. A nested link or button can block it.

### Fill out a form

Run `chrome-cdp form` to see field types, labels, values, and flags. `chrome-cdp form --json` also shows names, IDs, options, and validation messages.

| To | Example |
| --- | --- |
| Replace a value | `chrome-cdp fill e1 'Alice'` |
| Enter an email address and press Enter | `chrome-cdp fill --selector '#email' 'alice@example.com' --submit` |
| Add text to the focused field | `chrome-cdp fill --append ' Smith' --delay-ms 20` |
| Choose an option by value, label, or zero-based index | `chrome-cdp select e2 --value ops`, `chrome-cdp select e2 --label Operator`, or `chrome-cdp select e2 --index 1` |
| Press a key or keyboard shortcut | `chrome-cdp press Enter` or `chrome-cdp press Control+a` |

To fill several fields at once, use `fill_form`. Match each field by its label, name, ID, or placeholder.

```bash
chrome-cdp fill_form '{"Name":"Alice","Role":"Developer","Accept terms":true}'
```

You can pass JSON directly, specify a file, or use `-` for standard input. The command also accepts an object with a `values` key. It sends `input` and `change` events. If you see `! form-invalid`, run `chrome-cdp form --json` to read the validation messages.

Snapshots, diffs, and form results show `***` for likely credentials by default. With `open --snap`, `snap`, `form`, and `fill_form`, choose `--redact all` to hide all field values or `--redact off` to show them. [Cached snapshots](../SECURITY.md#sensitive-data-on-disk) can still contain the original values.

`click`, `fill`, and `press` dismiss unexpected JavaScript dialogs. For an expected dialog, use `--on-dialog accept` or `--on-dialog dismiss`. Add `--dialog-prompt TEXT` to answer a prompt. `open` accepts dialogs during navigation by default.

### Upload or download files

| To | Example |
| --- | --- |
| Select a file for a file input | `chrome-cdp upload e5 avatar.png` |
| Select multiple files, including for a hidden input | `chrome-cdp upload --selector '#files' a.png b.png` |
| Supply files when a click opens a file picker | `chrome-cdp click e4 --upload a.png b.png` |
| Click a control and wait for a download | `chrome-cdp download e5 --out ./downloads --timeout 30` |

`download` waits up to 15 seconds by default. Page actions save downloads in the instance’s `downloads/` directory unless you set `CHROME_CDP_DOWNLOAD_DIR` or specify `download --out DIR`. The `! downloaded` message includes the filename and path. The file stays on disk.

### Drag and scroll

```bash
chrome-cdp drag e4 e5
chrome-cdp drag e4 --to-xy 420,310
chrome-cdp drag --selector '#slider' --to-xy 240,40 --touch
chrome-cdp scroll down 600
chrome-cdp scroll left 300 --ref e4 --touch
chrome-cdp scroll into-view --text 'Results'
```

For `drag`, choose the starting point with a reference, `--selector`, `--xy`, or a role or name. Choose the destination with a second reference, `--to-selector`, or `--to-xy`. A drag uses 10 moves over 250 milliseconds by default. Adjust the path with `--steps` and `--duration-ms`. Use `--button` to select a mouse button or `--touch` to send touch events.

`scroll` moves down 500 pixels by default. Use `into-view` with `--ref`, `--selector`, or `--text` to center an element. `--touch` sends a swipe in the direction opposite the scroll. You can’t combine it with `into-view` or `--text`.

For a page that loads more items as you scroll, use `chrome-cdp scroll down --until-end`. For a page with a Load More button, use `chrome-cdp scroll down --load-more 'Load more'`. Choose one method. The command stops when the scroll position and size stop changing, the button disappears, or it reaches `--max-steps` (20 by default).

### Wait for a change

Choose a condition that indicates when the page is ready. The default timeout for `wait` is 15 seconds. For content that appears on a timer, wait for the text or element itself.

| Command | When it continues |
| --- | --- |
| `chrome-cdp wait --text Results --timeout 30` | The page contains “Results.” |
| `chrome-cdp wait --selector '#spinner' --gone` | The selector stops matching. |
| `chrome-cdp wait --url '/results'` | The URL matches the regular expression. |
| `chrome-cdp wait --js 'document.readyState === "complete"'` | The JavaScript expression evaluates to a true value. |
| `chrome-cdp wait --network-idle` | Requests tracked through CDP, `fetch`, and `XMLHttpRequest` settle. |
| `chrome-cdp wait --stable --stable-ms 500` | The element count, text and HTML lengths, and scroll dimensions stay the same for 500 milliseconds (the default). |
| `chrome-cdp wait --ms 250` | The specified number of milliseconds elapses. |

### Take a screenshot

```bash
chrome-cdp shot page.png --full-page
chrome-cdp shot card.webp --ref e4 --quality 80
chrome-cdp shot heading.webp --selector h1
chrome-cdp shot controls.png --som
```

`shot` saves `chrome-cdp-shot.png` in the current directory by default. When you provide a path ending in `.png`, `.jpg`, `.jpeg`, or `.webp`, `shot` selects the matching format unless you override it with `--format png`, `jpeg`, `jpg`, or `webp`. Use `--quality` (`0` through `100`) for JPEG or WebP, and `--ref` or `--selector` to capture a single element. `--base64` prints the encoded image and skips the default file. An explicit path can overwrite an existing file.

`snap` shows `[cN]` coordinate hints for canvas, WebGL, complex SVG, and cross-origin frames. To hide them, use `--no-vision-hints`. `shot --som` temporarily numbers controls (`[mN]`) and visual regions (`[cN]`), including controls in open shadow roots and same-origin frames. It removes the overlay after capture. Use `--max-marks` to change the limit of 120. `chrome-cdp click m3` and `chrome-cdp click c1` use saved coordinates, so take a new screenshot if the page moves.

### Inspect console messages and network requests

```bash
chrome-cdp console -n 20 --wait-ms 1000
chrome-cdp net --failed --type fetch,xhr --body --json
chrome-cdp net --match '/api/' --out ./net-bodies --max-chars 0
```

`console` lists console messages, exceptions, and log entries. `net` shows navigation and resource timings, failed loads, and requests. Both commands collect live events for 500 milliseconds and show up to 50 recent entries by default. Use `--wait-ms` and `-n` to change those limits or `--json` to get the entry list.

`net` keeps each attempt at a URL separate. Use `--failed` to find earlier failures even if a retry succeeds. Repeat `--type` or separate types with commas. `--match` filters URLs with a regular expression.

`--body` includes captured response bodies from page hooks and live CDP events. The preview limit is 2,000 characters per entry. `--out DIR` writes the captured bodies to disk and reports their paths. Set `--max-chars 0` to omit previews from JSON. Page hooks retain up to 1,048,576 characters per body.

## Run pipelines

Use `run` to perform several steps in order and get one JSON report. This example opens a page, checks its heading, and saves the heading text in `saved.heading`.

```bash
chrome-cdp run '[
  {"open": "https://example.com"},
  {"expect": {"selector": "h1", "count": 1, "text": "Example"}},
  {"text": {"selector": "h1"}, "save": "heading"}
]'
```

You can also save the array in `steps.json` and run `chrome-cdp run steps.json`, or use `chrome-cdp run -` to read standard input. Each step has one action key and an optional `save` key. Unknown options cause an error.

| Task | Action keys |
| --- | --- |
| Open or read a page | `open`, `snap`, `text`, `eval`, `shot` |
| Use controls and forms | `click`, `hover`, `drag`, `scroll`, `press`, `form`, `fill_form`, `fill`, `select` |
| Transfer files | `upload`, `download` |
| Wait for or check a result | `wait`, `expect` |

`expect` checks `text`, `selector`, `gone`, `url` (a regular expression), `title`, or `js`. With `selector`, you can check `count`, `visible`, or `value`. Set `console_errors` or `net_failed` to `false` to check for errors or failed requests. By default, `expect` checks once. Add `timeout` in seconds to retry while the page changes.

| Option | Effect |
| --- | --- |
| `--diff` | Includes a diff for each action that supports it. |
| `--continue-on-error` | Runs the remaining steps after a failure. The command still exits with status 1. |
| `--isolated` | Uses a temporary browser context with separate site data. The active tab stays selected. The command removes the context and its snapshot cache on exit. |
| `--artifacts DIR` | Saves diagnostic files if the pipeline fails and reports their paths. A successful run leaves the directory uncreated. |
| `--mock PATH` | Applies JSON rules to requests in the current page session for this run. |

If a pipeline fails, open `report.json` to identify the step. Check `failure.png` and `failure.snap.txt` for the page state at capture time. `console.json` includes messages seen during a failed assertion. `net.json` lists network activity. These files can contain [private page data](../SECURITY.md#sensitive-data-on-disk).

### Test a page with mock responses

Save rules in `rules.json`, then run `chrome-cdp run steps.json --mock rules.json`. You can use an array of rules or an object that maps URL patterns to rules. This example returns JSON for an API request, changes a response header, and blocks a request.

```json
[
  {
    "url": "https://api.example.com/v1/*",
    "phase": "request",
    "status": 200,
    "headers": {"X-Mock": "1"},
    "body_json": {"ok": true}
  },
  {
    "url": "regex:^https://cdn\\.example\\.com/.*\\.css$",
    "phase": "response",
    "headers": {"Cache-Control": "no-store"}
  },
  {
    "url": "*://tracker.example.com/*",
    "phase": "fail",
    "error_reason": "BlockedByClient"
  }
]
```

Use `*` and `?` as wildcards or prefix a regular expression with `regex:`. Narrow a match with `method` or `resource_type`. Choose one of `body`, `body_json`, or `body_base64` to supply a response. To modify an outgoing request, use `request_headers`, `override_url`, or `override_method` in the `request` phase. The runner turns off CDP `Fetch` interception when it exits.

## MCP server

`chrome-cdp mcp` exchanges newline-delimited JSON-RPC 2.0 messages over standard input and output. Specify a mode for predictable startup. With no mode flag, the command selects `--devtools` if `CHROME_CDP_MCP_BIN` is set or `npx` is available. Otherwise, it selects `--native`.

### Built-in tools

`--native` provides all 12 tools. `--slim` provides the first four, omits parameter descriptions, and uses a shorter schema for `browser_run`. Both modes validate step options and start Chrome on the first call that needs it. With `--attach`, the external browser must already be running.

| Tool | How to use it |
| --- | --- |
| `browser_open` | Supply `url`. The result includes a snapshot by default. Set `snap` to `false` to skip it or `isolated` to `true` to use a separate context. |
| `browser_snap` | Refresh references, request a `diff`, or control which field values to hide with `redact`. |
| `browser_act` | Set `action` and specify a control. For `fill`, put the input in `value`. For `fill_form`, pass a `values` object. `form` and `fill_form` accept `redact`. |
| `browser_run` | Pass a [pipeline](#run-pipelines) in `steps`. Set `isolated` for a temporary context, `artifacts` for failure reports, or `stop_on_error` to `false` to continue. Request mocking requires the CLI. |
| `browser_text` | Extract visible text, optionally as Markdown. |
| `browser_eval` | Evaluate a JavaScript expression in the page. |
| `browser_wait` | Wait for a condition. Use `stable` and `stable_ms` to wait for the page to settle. |
| `browser_shot` | Capture an image. Set `ref` or `selector` to capture one element, or `som` to mark controls. Use `quality` from 0 through 100 for JPEG or WebP. |
| `browser_tabs` | List, open, select, close, or prune tabs. `new` and `prune` accept `isolated`. |
| `browser_handoff` | Show a message and wait for someone to click Done. In slim mode, use the CLI `handoff` command. |
| `browser_console` | Read console messages and page errors. |
| `browser_net` | Inspect requests and response bodies with `failed`, `body`, `out`, and `max_chars`. |

For `browser_act`, `download` accepts `out` and `timeout`. For `drag`, specify `to_ref`, `to_selector`, or `to_xy`. Adjust the drag with `steps`, `duration_ms`, and `button`. Both `drag` and `scroll` accept `touch`. For repeated scrolling, use `until_end` or `load_more` with `max_steps`.

In native mode, `tools/list` includes `outputSchema` for `browser_snap`, `browser_tabs`, `browser_run`, `browser_console`, and `browser_net`. With protocol `2025-06-18`, those tools return `structuredContent` alongside `content`. With `2025-03-26` or slim mode, those results contain text only.

Both modes include a summary in `initialize.instructions`. To read the full guide, use `resources/read` with `chrome-cdp://guide/core` or `prompts/get` with `chrome_cdp_workflow`.

### DevTools bridge

`--devtools` starts or reuses Chrome, then launches `chrome-devtools-mcp` through `CHROME_CDP_MCP_BIN` or `npx`. Usage statistics and Chrome UX Report lookups are off by default. Use `--usage-statistics` or `--performance-crux` to turn them on. Use `--mcp-package` to choose an npm package. Place additional arguments after `--` to forward them to the server.

### Register a client

`--print-config CLIENT` prints a registration command for `opencode`, `claude`, or `codex`, or a JSON configuration for `claude-desktop`, `cursor`, or `json`. `--install CLIENT` runs the registration command for the first three clients. Add `--dry-run` to preview it.

Both setup options use an absolute path and include a mode flag, `--native` by default. They forward explicit launch options such as `--name`, `--port`, `--auto-restart`, and `--attach`. See [MCP clients](integration.md#mcp-clients) for examples.
