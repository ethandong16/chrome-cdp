# Security policy

This document describes the `chrome-cdp` security model, what private data it writes to disk, how to reduce exposure, and how to report a vulnerability.

## Security model

The Chrome DevTools Protocol (CDP) has no authentication. Any process that can reach the CDP port can control the browser, evaluate JavaScript in pages (`eval` or `browser_eval`), take screenshots, and read cookies or site storage in the active profile.

By default, `chrome-cdp` limits exposure in the following ways:

- Binds to `127.0.0.1` (loopback only).
- Keeps Chrome’s sandbox enabled and never passes `--no-sandbox` by default.
- Bypasses `HTTP_PROXY` and `ALL_PROXY` for local CDP HTTP probes using `urllib.request.ProxyHandler({})` so loopback traffic doesn’t route through an external proxy.
- Creates state and cache directories with mode `0700` and writes `state.json`, `lock`, `chrome.log`, `chrome.log.1`, `supervisor.log`, `supervisor.log.1`, `active_target`, `pending-login.json`, `session-cookies.json`, `handoff.json`, `devtools-auth.json`, and `cache/*.json` with mode `0600` on Linux and macOS. On Windows, state files inherit NTFS permissions. The default directory is `%LOCALAPPDATA%\chrome-cdp`. Exclusive locking uses `msvcrt.locking`.
- Verifies exact `--user-data-dir=` argument boundaries (and supervisor `--name` arguments) before signaling a process ID (PID).
- Accepts only [defined JSON steps](docs/cli-reference.md#run-pipelines) in `run` pipelines. The `eval` step runs JavaScript in the page. The runner never executes local Python scripts.
- Applies `run --mock` request interception and response mocking only through CDP `Fetch` on the driven page session, and turns it off in a `finally` block when `run` exits. It never installs a system-wide proxy, modifies operating system certificates, or intercepts traffic outside the driven page.
- Runs `run --isolated`, `open --isolated`, and `tabs new --isolated` in disposable CDP `BrowserContext` instances with separate cookies, storage, and caches from the persistent default profile. `run --isolated` sets `disposeOnDetach: true`, disposes the context in a `finally` block, and removes its temporary snapshot cache files. CDP itself still has access to every context in the connected browser process.
- Passes `--no-usage-statistics` and `--no-performance-crux` by default when bridging `chrome-devtools-mcp`.
- Uses the CLI’s loopback bind, sandbox, and state permissions for Model Context Protocol (MCP) launches. With `--attach`, the server connects to the external HTTP, `ws://`, or `wss://` endpoint and leaves the external browser running when it disconnects.
- Serves the live viewer (`view`, `handoff`, or MCP `browser_handoff`) only on `127.0.0.1`. Each viewer requires a random token on every route, rejects requests with a mismatched `Origin` header, and blocks framing.

### Check Windows permissions

Keep `CHROME_CDP_HOME` in a private NTFS folder. Run `chrome-cdp doctor` after starting an instance, especially if you move its state outside your user profile. Use `--name NAME` to check a named instance. The command uses PowerShell to inspect explicit and inherited access control entries on the instance directory, its state files, logs, and cache directory. It warns about grants to other accounts or groups, including Everyone, Users, and Authenticated Users. It also exits with status 1 if it can’t read the permissions.

If `doctor` can’t read the permissions, check that PowerShell can load `Get-Acl` from its default module search path. The check leaves your shell’s `PSModulePath` unchanged.

If other accounts have access, open the folder’s **Properties**, select **Security**, and review **Advanced** permissions, including inherited grants. Restrict access to your account, SYSTEM, and Administrators. Check the reported files individually and run `doctor` again. The command doesn’t change permissions or calculate effective access after deny rules. It doesn’t inspect every file inside `cache` or `chrome-profile`, custom browser profiles, or exported files.

### Sensitive data on disk

- `chrome-profile/` stores browser cookies, session tokens, history, and local storage for signed-in sessions.
- `cache/*.json` stores accessibility snapshots for reference resolution and diffs. `--redact` controls displayed values, but the cache can still contain unredacted field values, page text, and URLs.
- `chrome.log` and `supervisor.log` capture browser and supervisor standard output and standard error.
- Screenshots, downloads, `net --out` response bodies, and `run --artifacts` reports can contain private page data. Each retry can produce a separate body file, and `console.json` can include messages from a failed assertion even after the page changes. Output paths can be outside the state directory, and `shot PATH` can overwrite an existing file.
- `pending-login.json` stores the sign-in URL, cookies, and per-origin `localStorage`, `sessionStorage`, and IndexedDB snapshots from `login --isolated`. The confirmation prompt and `! login-detected` reminder display only the URL, domains, and counts without cookie or storage values.
- `login --save` merges cookies and site storage into the managed `default` profile after confirmation. Declining discards the pending sign-in. If a cookie write fails, the command attempts to roll it back; a later storage error can leave the cookies in place.
- Explicitly saved session-only cookies persist in `session-cookies.json`. Ordinary `login`, `restart`, and supervisor restarts keep session-cookie snapshots in memory.
- `handoff.json` stores the pending message and target ID until completion, timeout, cancellation, or replacement. The viewer token is part of the URL and can appear in browser history, MCP output, and debug logs.
- If Chrome issues an `x-devtools-auth-token`, `devtools-auth.json` stores the token and port. The CLI reuses it only for a `ws://` browser endpoint on `127.0.0.1` or `[::1]` at the same port, without user information or a query string. Running `stop` removes the file.
- `status`, `ls`, `doctor`, and connection warnings mask user information and query strings. The URL path remains visible. The `url` command, `state.json`, process arguments, and MCP configuration can contain the full attachment URL. Keep these private.

### Operational recommendations

- Don’t bind the CDP port to a public interface (`--bind 0.0.0.0`) on untrusted networks. Forward the loopback port over SSH (`ssh -N -L 9222:127.0.0.1:9222 user@host`) for remote access.
- Don’t point `--profile` at your daily personal browser profile when AI agents or scripts drive Chrome. To reuse a running browser, enable `chrome://inspect/#remote-debugging` or pass an explicit CDP endpoint with `--attach`, keeping local ports on loopback or behind an SSH tunnel.
- Attach only to a browser and endpoint you trust, and never expose an unauthenticated CDP port on an untrusted network. `--attach` trusts the remote CDP endpoint completely. Plain `http://` and `ws://` connections send every CDP command in clear text. Use an SSH tunnel or a TLS `wss://` endpoint across networks, and treat any `wss://` URL or query token as a credential. `chrome-cdp` prints a warning to standard error when `--attach` resolves to a non-loopback host.
- Treat page content returned by `snap`, `text`, or `eval` as untrusted input when passing it to a large language model (LLM) to reduce prompt-injection risk.
- MCP tool annotations describe possible effects. They don’t enforce permissions. Review the tool arguments and keep approval checks in place for sensitive actions.
- Use `--extra-arg=--no-sandbox` only inside isolated containers that lack kernel user namespaces.
- Verify downloaded release artifacts against the published `SHA256SUMS` file before installing (`sha256sum -c SHA256SUMS` on Linux or `shasum -a 256 -c SHA256SUMS` on macOS).
- Treat the viewer URL and its token as credentials. Keep viewer ports on loopback, use an SSH tunnel for remote viewing, and never expose the viewer on an untrusted network.

## Check the supply chain

- Review [OpenSSF Scorecard](https://scorecard.dev/viewer/?uri=github.com/ethandong16/chrome-cdp) for automated checks of repository practices. The workflow publishes results on pushes to `master`, on branch protection changes, and weekly.
- Check the provenance of each [PyPI distribution](https://pypi.org/project/chrome-cdp/#files). The trusted publisher uses GitHub Actions in `ethandong16/chrome-cdp`, workflow `release.yml`, and environment `pypi`.
- The MCP Registry entry uses the name `io.github.ethandong16/chrome-cdp`. Review the [manifest](server.json) and browser access described above before you grant an agent access.

## Reporting a vulnerability

Don’t open a public issue for a security vulnerability. Report it privately through GitHub Security Advisories or send email to `yimingdong16@gmail.com`.
