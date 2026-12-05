# Changelog

Notable changes to `chrome-cdp`. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-12-06

### Added
- macOS support: Chrome, Chromium, Brave, and Edge `.app` bundle lookup, plus `ps` fallbacks for process ownership and zombie checks when `/proc` is absent.
- `restart`, `logs` (`-n`, `-f`), and `doctor` (`--json`) subcommands.
- `status --json` and `url --ws` options.
- MCP options: pinned `chrome-devtools-mcp@1.15.0` default, `--mcp-package` / `CHROME_CDP_MCP_PACKAGE`, offline `CHROME_CDP_MCP_BIN`, `--usage-statistics` / `--performance-crux`, and `--` argument forwarding.
- Log rotation (`chrome.log` to `chrome.log.1` at 5 MiB) and owner-only permissions (`0700` state directory, `0600` state, lock, and log files).
- MIT license, GitHub Actions CI and release workflows, `CONTRIBUTING.md`, `SECURITY.md`, and updated documentation.

### Changed
- Removed the unused `playwright` dependency; `chrome-cdp` now has zero runtime dependencies and supports Python 3.10+.
- Changed file locking from fail-fast non-blocking to blocking with a timeout, so concurrent `start` and `mcp` calls wait and share one browser.
- Made `--console` acquire the state lock and refuse to overwrite a running instance.
- Added a stderr warning when reusing an existing server whose settings differ from explicit CLI flags.

### Fixed
- Fixed health checks and `endpoint_url` formatting for custom `--bind` addresses, wildcard binds (`0.0.0.0`, `::`), and IPv6 literals.
- Aligned `status` output columns and removed an unused import.

## [0.2.0] - 2026-12-06

### Added
- `chrome-cdp mcp` stdio bridge for `chrome-devtools-mcp`.
- Integration guide for Playwright, Puppeteer, MCP, SSH tunnels, systemd, and multiple instances.

## [0.1.0] - 2026-12-05

### Added
- Initial release with `start`, `stop`, `status`, and `url` for a background headless Chrome over CDP.
