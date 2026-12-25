"""Shared CLI settings, instance state helpers, and launch/stop primitives."""

from __future__ import annotations

import argparse
import ipaddress
import os
import shlex
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from .. import profile_auth, server, session, state

DEFAULT_PORT = 9222
DEFAULT_BIND = "127.0.0.1"
DEFAULT_MCP_PACKAGE = "chrome-devtools-mcp@1.15.0"


@dataclass(frozen=True)
class RunSettings:
    port: int
    bind: str
    headless: bool
    profile: Path | None
    chrome: str | None
    extra: list[str]
    name: str = state.DEFAULT_INSTANCE
    gpu: bool | None = None
    extensions: list[str] = field(default_factory=list)
    proxy: str | None = None
    viewport: str | None = None
    user_agent: str | None = None
    auto_restart: bool = False
    max_memory_mb: int | None = None
    supervise: bool = False
    explicit_port: int | None = None
    explicit_bind: str | None = None
    explicit_headed: bool = False
    explicit_headless: bool = False
    explicit_profile: Path | None = None
    explicit_chrome: str | None = None
    explicit_gpu: bool | None = None
    explicit_extensions: bool = False
    explicit_proxy: str | None = None
    explicit_viewport: str | None = None
    explicit_user_agent: str | None = None
    explicit_auto_restart: bool = False
    explicit_max_memory_mb: int | None = None
    explicit_extra: bool = False
    attach_url: str | None = None

    @property
    def needs_supervisor(self) -> bool:
        return bool(self.supervise or self.auto_restart or self.max_memory_mb is not None)


def normalize_attach_url(raw: str, port: int = DEFAULT_PORT) -> str:
    """Return the HTTP CDP base URL for ``--attach``.

    Accepts ``http://host:port``, ``ws://host:port/...``, ``host:port``, or a
    digits-only port number (mapped to loopback); an empty value uses the
    configured port on loopback. TLS is intentionally unsupported because CDP
    endpoints are normally plain HTTP behind a local tunnel.
    """
    cleaned = raw.strip()
    if not cleaned:
        return f"http://{DEFAULT_BIND}:{port}"
    if cleaned.isascii() and cleaned.isdigit():
        parsed_port = int(cleaned)
        if not (1 <= parsed_port <= 65535):
            raise server.ServerError(
                f"invalid --attach port {parsed_port}: expected 1..65535 "
                "(do not attach with --port 0)"
            )
        return f"http://{DEFAULT_BIND}:{parsed_port}"
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError as exc:
        raise server.ServerError(f"invalid --attach URL {raw!r}: {exc}") from exc
    scheme = parsed.scheme.lower()
    if scheme == "ws":
        scheme = "http"
    elif scheme != "http":
        raise server.ServerError(
            f"unsupported --attach scheme {parsed.scheme!r}: use http:// or ws:// "
            "(terminate TLS in a local tunnel)"
        )
    if not parsed.netloc:
        raise server.ServerError(f"invalid --attach URL {raw!r}: missing host")
    return urllib.parse.urlunsplit((scheme, parsed.netloc, "", "", ""))


def _is_loopback_host(host: str) -> bool:
    """Return True for loopback IP literals and the ``localhost`` family."""
    if host == "localhost" or host.endswith(".localhost"):
        return True
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def warn_if_remote_attach(attach_url: str) -> None:
    """Warn on stderr when ``--attach`` targets a non-loopback CDP endpoint.

    CDP has no authentication, so an attached endpoint grants full control of that
    browser and its profile, and plain HTTP sends every command in clear text.
    """
    host, _port = attach_endpoint(attach_url)
    if _is_loopback_host(host):
        return
    print(
        f"warning: --attach {attach_url} is not a loopback address; CDP has no "
        "authentication, so any network peer that can reach it can drive that "
        "browser, read its cookies, and evaluate JavaScript. Tunnel remote CDP "
        "over SSH instead of attaching across an untrusted network.",
        file=sys.stderr,
    )


def attach_endpoint(attach_url: str) -> tuple[str, int]:
    """Return ``(host, port)`` for an attach base URL."""
    parsed = urllib.parse.urlsplit(attach_url)
    host = parsed.hostname
    if not host:
        raise server.ServerError(f"invalid --attach URL {attach_url!r}: missing host")
    port = parsed.port if parsed.port is not None else 80
    if not (1 <= port <= 65535):
        raise server.ServerError(
            f"invalid --attach port {port}: expected 1..65535 (do not attach with --port 0)"
        )
    return host, port


def _parse_bool_env(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise server.ServerError(f"invalid boolean value for {name}: {raw!r}")


def resolve_name(args: argparse.Namespace) -> str:
    """Resolve instance name from global flag, subcommand flag, or positional arg."""
    chosen = [
        val
        for val in (
            getattr(args, "global_name", None),
            getattr(args, "name", None),
            getattr(args, "instance", None),
        )
        if val
    ]
    if len(set(chosen)) > 1:
        raise server.ServerError(f"conflicting instance names specified: {', '.join(chosen)}")
    raw = chosen[0] if chosen else None
    try:
        return state.resolve_instance_name(raw)
    except ValueError as exc:
        raise server.ServerError(str(exc)) from exc


def state_paths(name: str | None = None) -> tuple[Path, Path, Path]:
    """Return ``(instance_dir, state_json_path, chrome_log_path)``."""
    directory = state.state_dir(name)
    return directory, directory / "state.json", directory / "chrome.log"


def resolve_settings(args: argparse.Namespace) -> RunSettings:
    """Resolve CLI flags against ``CHROME_CDP_*`` environment variables."""
    env = os.environ
    name = resolve_name(args)

    arg_port = getattr(args, "port", None)
    env_port = env.get("CHROME_CDP_PORT")
    if arg_port is not None:
        port = int(arg_port)
    elif env_port:
        try:
            port = int(env_port)
        except ValueError as exc:
            raise server.ServerError(f"invalid CHROME_CDP_PORT: {env_port!r}") from exc
    else:
        port = DEFAULT_PORT
    if not (0 <= port <= 65535):
        raise server.ServerError(f"port out of range (0..65535): {port}")

    arg_bind = getattr(args, "bind", None)
    bind = arg_bind or env.get("CHROME_CDP_BIND") or DEFAULT_BIND

    arg_profile = getattr(args, "profile", None)
    raw_profile = arg_profile or env.get("CHROME_CDP_PROFILE")
    profile = Path(raw_profile).expanduser().resolve() if raw_profile else None

    arg_chrome = getattr(args, "chrome", None)
    chrome = arg_chrome or env.get("CHROME_CDP_CHROME")

    env_extra_raw = env.get("CHROME_CDP_ARGS", "")
    # The parent has already included the environment in the supervisor argv.
    internal = getattr(args, "command", None) == "_supervise"
    extra = shlex.split(env_extra_raw) if env_extra_raw and not internal else []
    arg_extra = list(getattr(args, "extra_arg", None) or [])
    if arg_extra:
        extra.extend(arg_extra)

    headed = bool(getattr(args, "headed", False))
    explicit_headless = bool(getattr(args, "headless", False))
    if headed and explicit_headless:
        raise server.ServerError("cannot pass both --headed and --headless")
    headless = not headed

    arg_gpu = getattr(args, "gpu", None)
    env_gpu = _parse_bool_env("CHROME_CDP_GPU")
    gpu = arg_gpu if arg_gpu is not None else env_gpu

    arg_exts = list(getattr(args, "extension", None) or [])
    env_exts_raw = env.get("CHROME_CDP_EXTENSIONS", "").strip()
    env_exts = [item.strip() for item in env_exts_raw.split(",") if item.strip()]
    extensions = arg_exts if arg_exts else env_exts

    arg_proxy = getattr(args, "proxy", None)
    proxy = arg_proxy or env.get("CHROME_CDP_PROXY") or None

    arg_viewport = getattr(args, "viewport", None)
    viewport = arg_viewport or env.get("CHROME_CDP_VIEWPORT") or None
    if viewport:
        server.parse_viewport(viewport)

    arg_ua = getattr(args, "user_agent", None)
    user_agent = arg_ua or env.get("CHROME_CDP_USER_AGENT") or None

    raw_attach = getattr(args, "attach", None)
    attach_url = normalize_attach_url(raw_attach, port) if raw_attach is not None else None

    arg_auto_restart = bool(getattr(args, "auto_restart", False))
    env_auto_restart = bool(_parse_bool_env("CHROME_CDP_AUTO_RESTART"))
    auto_restart = arg_auto_restart or env_auto_restart

    arg_max_mem = getattr(args, "max_memory", None)
    env_max_mem = env.get("CHROME_CDP_MAX_MEMORY")
    max_memory_mb: int | None = None
    if arg_max_mem is not None:
        max_memory_mb = int(arg_max_mem)
    elif env_max_mem:
        try:
            max_memory_mb = int(env_max_mem)
        except ValueError as exc:
            raise server.ServerError(f"invalid CHROME_CDP_MAX_MEMORY: {env_max_mem!r}") from exc
    if max_memory_mb is not None and max_memory_mb <= 0:
        raise server.ServerError(f"--max-memory must be positive: {max_memory_mb}")

    supervise = bool(getattr(args, "supervise", False))
    if attach_url and (supervise or auto_restart or max_memory_mb is not None):
        raise server.ServerError(
            "--attach cannot be combined with --supervise, --auto-restart, or --max-memory"
        )

    return RunSettings(
        port=port,
        bind=bind,
        headless=headless,
        profile=profile,
        chrome=chrome,
        extra=extra,
        name=name,
        gpu=gpu,
        extensions=extensions,
        proxy=proxy,
        viewport=viewport,
        user_agent=user_agent,
        auto_restart=auto_restart,
        max_memory_mb=max_memory_mb,
        supervise=supervise,
        attach_url=attach_url,
        explicit_port=int(arg_port) if arg_port is not None else None,
        explicit_bind=arg_bind,
        explicit_headed=headed,
        explicit_headless=explicit_headless,
        explicit_profile=(Path(arg_profile).expanduser().resolve() if arg_profile else None),
        explicit_chrome=arg_chrome,
        explicit_gpu=arg_gpu,
        explicit_extensions=bool(arg_exts),
        explicit_proxy=arg_proxy,
        explicit_viewport=arg_viewport,
        explicit_user_agent=arg_ua,
        explicit_auto_restart=arg_auto_restart,
        explicit_max_memory_mb=int(arg_max_mem) if arg_max_mem is not None else None,
        explicit_extra=bool(arg_extra),
    )


def merge_previous_state(previous: state.State, settings: RunSettings) -> RunSettings:
    """Carry forward prior launch options on ``restart`` unless explicitly overridden."""
    if settings.explicit_headed:
        headless = False
    elif settings.explicit_headless:
        headless = True
    else:
        headless = previous.headless

    return RunSettings(
        port=settings.explicit_port if settings.explicit_port is not None else previous.port,
        bind=settings.explicit_bind if settings.explicit_bind is not None else previous.bind,
        headless=headless,
        profile=(
            settings.explicit_profile
            if settings.explicit_profile is not None
            else Path(previous.user_data_dir)
        ),
        chrome=settings.explicit_chrome
        if settings.explicit_chrome is not None
        else previous.chrome,
        extra=settings.extra if settings.explicit_extra else list(previous.extra_args),
        name=settings.name,
        gpu=settings.explicit_gpu if settings.explicit_gpu is not None else previous.gpu,
        extensions=(
            settings.extensions if settings.explicit_extensions else list(previous.extensions)
        ),
        proxy=settings.explicit_proxy if settings.explicit_proxy is not None else previous.proxy,
        viewport=(
            settings.explicit_viewport
            if settings.explicit_viewport is not None
            else previous.viewport
        ),
        user_agent=(
            settings.explicit_user_agent
            if settings.explicit_user_agent is not None
            else previous.user_agent
        ),
        auto_restart=(
            True
            if settings.explicit_auto_restart
            else (settings.auto_restart or previous.auto_restart)
        ),
        max_memory_mb=(
            settings.explicit_max_memory_mb
            if settings.explicit_max_memory_mb is not None
            else previous.max_memory_mb
        ),
        supervise=settings.supervise or (previous.supervisor_pid is not None),
        attach_url=(
            settings.attach_url if settings.attach_url is not None else previous.attach_url
        ),
        explicit_port=settings.explicit_port,
        explicit_bind=settings.explicit_bind,
        explicit_headed=settings.explicit_headed,
        explicit_headless=settings.explicit_headless,
        explicit_profile=settings.explicit_profile,
        explicit_chrome=settings.explicit_chrome,
        explicit_gpu=settings.explicit_gpu,
        explicit_extensions=settings.explicit_extensions,
        explicit_proxy=settings.explicit_proxy,
        explicit_viewport=settings.explicit_viewport,
        explicit_user_agent=settings.explicit_user_agent,
        explicit_auto_restart=settings.explicit_auto_restart,
        explicit_max_memory_mb=settings.explicit_max_memory_mb,
        explicit_extra=settings.explicit_extra,
    )


def _norm_path(path_or_str: Path | str) -> str:
    return str(Path(path_or_str).expanduser().resolve(strict=False))


def warn_if_mismatched(current: state.State, settings: RunSettings) -> None:
    """Warn on stderr when explicit flags differ from a reused running instance."""
    diffs: list[str] = []
    if (
        settings.explicit_port is not None
        and settings.explicit_port != 0
        and settings.explicit_port != current.port
    ):
        diffs.append(f"--port {settings.explicit_port} (running: {current.port})")
    if settings.explicit_bind is not None and settings.explicit_bind != current.bind:
        diffs.append(f"--bind {settings.explicit_bind} (running: {current.bind})")
    if settings.explicit_headed and current.headless:
        diffs.append("--headed (running: headless)")
    if settings.explicit_headless and not current.headless:
        diffs.append("--headless (running: headed)")
    if settings.explicit_profile is not None and (
        _norm_path(settings.explicit_profile) != _norm_path(current.user_data_dir)
    ):
        diffs.append(f"--profile {settings.explicit_profile} (running: {current.user_data_dir})")
    if settings.explicit_chrome is not None and (
        _norm_path(settings.explicit_chrome) != _norm_path(current.chrome)
    ):
        diffs.append(f"--chrome {settings.explicit_chrome} (running: {current.chrome})")
    if settings.explicit_gpu is not None and settings.explicit_gpu != current.gpu:
        diffs.append(f"--gpu={settings.explicit_gpu} (running: {current.gpu})")
    if settings.explicit_proxy is not None and settings.explicit_proxy != current.proxy:
        diffs.append(f"--proxy {settings.explicit_proxy} (running: {current.proxy or 'none'})")
    if settings.explicit_viewport is not None and settings.explicit_viewport != current.viewport:
        diffs.append(
            f"--viewport {settings.explicit_viewport} (running: {current.viewport or 'default'})"
        )
    if (
        settings.explicit_user_agent is not None
        and settings.explicit_user_agent != current.user_agent
    ):
        diffs.append(
            f"--user-agent {settings.explicit_user_agent!r} "
            f"(running: {current.user_agent or 'default'})"
        )
    if settings.explicit_extensions and (
        [_norm_path(ext) for ext in settings.extensions]
        != [_norm_path(ext) for ext in current.extensions]
    ):
        diffs.append("--extension (differs from running instance)")
    if settings.explicit_extra and settings.extra != current.extra_args:
        diffs.append("--extra-arg (differs from running instance)")
    if settings.explicit_auto_restart and not current.auto_restart:
        diffs.append("--auto-restart (running: disabled)")
    if (
        settings.explicit_max_memory_mb is not None
        and settings.explicit_max_memory_mb != current.max_memory_mb
    ):
        diffs.append(
            f"--max-memory {settings.explicit_max_memory_mb} "
            f"(running: {current.max_memory_mb or 'none'})"
        )
    if settings.supervise and current.supervisor_pid is None:
        diffs.append("--supervise (running: unsupervised)")
    if settings.attach_url is not None and settings.attach_url != current.attach_url:
        diffs.append(f"--attach {settings.attach_url} (running: {current.attach_url or 'managed'})")
    if diffs:
        joined = ", ".join(diffs)
        print(
            f"warning: reusing existing instance; ignoring {joined}. "
            "Run `chrome-cdp restart` with the desired flags to apply them.",
            file=sys.stderr,
        )


def is_live(current: state.State | None) -> tuple[bool, dict[str, str] | None]:
    """Check whether recorded state points to a live, responsive Chrome endpoint."""
    if not current or not current.alive():
        return False, None
    info = server.endpoint_alive(current.port, bind=current.bind)
    if not info:
        return False, None
    return True, info


def wait_for_port_release(current: state.State) -> None:
    if current.port > 0 and not server.wait_port_available(current.port, current.bind, timeout=5.0):
        raise server.ServerError(
            f"port {current.port} on {current.bind} is still in use after shutdown, "
            "check the listener before restarting Chrome"
        )


def stop_recorded_browser(current: state.State) -> str:
    """Stop only the recorded browser, leaving external or reused PIDs alone."""
    if current.attached:
        return "detached"
    if not current.alive():
        if sys.platform == "win32":
            # Renderers can still hold profile files after the browser exits.
            server.wait_windows_tree(current.pid)
        return "stale_dead"
    if not server.owns_process(current.pid, current.user_data_dir):
        return "stale_reused"
    server.stop(current.pid, profile=current.user_data_dir)
    return "stopped"


def cleanup_dead_or_hung(current: state.State) -> None:
    """Stop a hung Chrome process we still own before replacing it."""
    if stop_recorded_browser(current) == "stopped":
        wait_for_port_release(current)


def launch_and_record(
    settings: RunSettings,
    directory: Path,
    state_path: Path,
    log_path: Path,
    *,
    initial_url: str = "about:blank",
    supervisor_pid: int | None = None,
    restart_count: int = 0,
) -> tuple[state.State, dict[str, str]]:
    """Launch Chrome, wait for CDP readiness, and persist ``state.json``."""
    chrome = server.find_chrome(settings.chrome)
    profile = settings.profile or (directory / "chrome-profile")
    profile = profile.expanduser()
    profile.mkdir(parents=True, exist_ok=True, mode=state.DIR_MODE)

    if settings.port != 0 and not server.port_available(settings.port, settings.bind):
        raise server.ServerError(
            f"port {settings.port} on {settings.bind} is already in use; "
            "pick another with --port or run `chrome-cdp stop`"
        )

    if settings.port == 0:
        server.clear_devtools_active_port(profile)

    flags = server.compose_flags(
        chrome=chrome,
        port=settings.port,
        bind=settings.bind,
        user_data_dir=profile,
        headless=settings.headless,
        extra_args=settings.extra,
        gpu=settings.gpu,
        extensions=settings.extensions,
        proxy=settings.proxy,
        viewport=settings.viewport,
        user_agent=settings.user_agent,
        initial_url=initial_url,
    )
    enable_gpu = (
        any(a == "--enable-gpu" or a.startswith("--enable-gpu=") for a in settings.extra)
        if settings.gpu is None
        else settings.gpu
    )
    max_log_bytes = server.max_log_bytes_from_env()
    pid = server.launch(flags, log_path, max_log_bytes=max_log_bytes)
    try:
        actual_port, info = server.wait_ready_with_port(
            settings.port,
            pid,
            bind=settings.bind,
            user_data_dir=profile,
        )
        if not server.alive(pid):
            # The CDP port may have been answered by a foreign process after
            # our Chrome died; never persist state for a process we do not own.
            raise server.ServerError(
                f"Chrome (pid {pid}) exited after reporting CDP readiness; see {log_path}"
            )
        record = state.State(
            pid=pid,
            port=actual_port,
            bind=settings.bind,
            endpoint=info.get("webSocketDebuggerUrl", ""),
            user_data_dir=str(profile),
            log_path=str(log_path),
            chrome=chrome,
            headless=settings.headless,
            extra_args=list(settings.extra),
            name=settings.name,
            started_at=time.time(),
            supervisor_pid=supervisor_pid,
            restart_count=restart_count,
            gpu=enable_gpu,
            extensions=list(settings.extensions),
            proxy=settings.proxy,
            viewport=settings.viewport,
            user_agent=settings.user_agent,
            auto_restart=settings.auto_restart,
            max_memory_mb=settings.max_memory_mb,
        )
        try:
            record.save(state_path)
        except OSError as exc:
            raise server.ServerError(
                f"cannot save {state_path}: {exc}. Close open files and check folder permissions."
            ) from exc
    except BaseException:
        if server.alive(pid) and server.owns_process(pid, str(profile)):
            server.stop(pid, profile=str(profile))
        raise
    try:
        restored = profile_auth.reinject_saved_session_cookies(
            directory,
            record.port,
            record.bind,
        )
    except session.SessionCookieError as exc:
        print(f"warning: could not restore saved session-only cookies: {exc}", file=sys.stderr)
    else:
        if restored:
            print(f"restored {restored} saved session-only cookie(s)")
    return record, info


def ensure_attached(
    settings: RunSettings, *, warn_mismatch: bool = True
) -> tuple[state.State, dict[str, str], bool]:
    """Attach to an already running external Chrome instead of launching one."""
    attach_url = settings.attach_url or ""
    warn_if_remote_attach(attach_url)
    host, port = attach_endpoint(attach_url)
    info = server.endpoint_alive(port, bind=host)
    if not info:
        raise server.ServerError(
            f"no live CDP endpoint at {attach_url}; start Chrome with "
            f"--remote-debugging-port={port} or check the URL"
        )
    directory, state_path, _ = state_paths(settings.name)
    with state.locked(directory) as acquired:
        if not acquired:
            raise server.ServerError("timed out waiting for chrome-cdp instance lock")
        current = state.State.load(state_path)
        live, current_info = is_live(current)
        if live and current is not None and current_info is not None:
            if not current.attached:
                raise server.ServerError(
                    f"instance {settings.name!r} is already managed by chrome-cdp; "
                    "stop it before attaching to an external browser"
                )
            if warn_mismatch:
                warn_if_mismatched(current, settings)
            return current, current_info, True
        if current is not None:
            cleanup_dead_or_hung(current)
        state_path.unlink(missing_ok=True)
        record = state.State(
            pid=0,
            port=port,
            bind=host,
            endpoint=str(info.get("webSocketDebuggerUrl", "")),
            user_data_dir="",
            log_path="",
            chrome=str(info.get("Browser", "")),
            headless=False,
            name=settings.name,
            started_at=time.time(),
            attached=True,
            attach_url=attach_url,
        )
        record.save(state_path)
        return record, info, False


def ensure_detached(
    settings: RunSettings, *, warn_mismatch: bool = True
) -> tuple[state.State, dict[str, str], bool]:
    """Ensure the named instance is running; returns ``(state, info, reused)``."""
    if settings.attach_url:
        return ensure_attached(settings, warn_mismatch=warn_mismatch)
    directory, state_path, log_path = state_paths(settings.name)
    with state.locked(directory) as acquired:
        if not acquired:
            raise server.ServerError("timed out waiting for chrome-cdp instance lock")
        current = state.State.load(state_path)
        live, info = is_live(current)
        if live and current is not None and info is not None:
            if warn_mismatch:
                warn_if_mismatched(current, settings)
            return current, info, True
        if current is not None:
            cleanup_dead_or_hung(current)
            state_path.unlink(missing_ok=True)
        record, fresh_info = launch_and_record(settings, directory, state_path, log_path)
        return record, fresh_info, False


def stop_instance(name: str) -> tuple[str, state.State | None]:
    """Stop ``name`` and return ``(outcome, previous_state)``.

    Outcomes: ``not_running``, ``stopped``, ``stale_dead``, ``stale_reused``.
    """
    directory, state_path, _ = state_paths(name)
    if not directory.exists() and not state_path.exists():
        return "not_running", None
    with state.locked(directory) as acquired:
        if not acquired:
            raise server.ServerError(f"timed out waiting for lock on instance {name!r}")
        current = state.State.load(state_path)
        if not current:
            state_path.unlink(missing_ok=True)
            return "not_running", None

        stopped_supervisor = False
        if (
            not current.attached
            and current.supervisor_pid is not None
            and server.alive(current.supervisor_pid)
            and server.owns_supervisor_process(current.supervisor_pid, current.name)
        ):
            server.stop(current.supervisor_pid, supervisor_name=current.name)
            stopped_supervisor = True

        outcome = stop_recorded_browser(current)
        if stopped_supervisor or outcome == "stopped":
            wait_for_port_release(current)
            outcome = "stopped"

        state_path.unlink(missing_ok=True)
        state.set_active_target(directory, None)
        return outcome, current


def format_stop_message(outcome: str, prev: state.State | None) -> str:
    """Format a user-facing status line for ``stop``."""
    pid = prev.pid if prev else 0
    if outcome == "stopped":
        return "stopped"
    if outcome == "detached":
        return "detached (external browser left running)"
    if outcome == "stale_dead":
        return f"cleaned stale state (pid {pid} already exited)"
    if outcome == "stale_reused":
        return f"cleaned stale state (pid {pid} belongs to another process; not killed)"
    return "not running"


def tail_to_stream(log_path: Path, lines: int = 15, stream: TextIO | None = None) -> None:
    """Print the last ``lines`` lines of ``log_path`` to ``stream`` (default stderr)."""
    out = stream if stream is not None else sys.stderr
    try:
        recent = server.tail_lines(log_path, lines=lines)
    except OSError:
        return
    if recent:
        out.write("\n".join(recent) + "\n")
        out.flush()


def print_running_summary(
    record: state.State,
    info: dict[str, str],
    *,
    reused: bool = False,
) -> None:
    if record.attached:
        label = "attached (reused)" if reused else "attached"
    else:
        label = "running (reused)" if reused else "listening"
    print(f"{label:<16} {record.endpoint_url}")
    browser_ver = info.get("Browser")
    if browser_ver:
        print(f"{'browser':<16} {browser_ver}")


def require_running(
    args: argparse.Namespace, *, auto_start: bool = False
) -> tuple[state.State, Path]:
    """Return ``(live_state, instance_dir)``, optionally starting Chrome on demand."""
    name = resolve_name(args)
    directory, state_path, _ = state_paths(name)
    current = state.State.load(state_path)
    live, _ = is_live(current)
    if live and current is not None:
        return current, directory
    if not auto_start:
        if (
            current is not None
            and current.supervisor_pid is not None
            and server.alive(current.supervisor_pid)
            and server.owns_supervisor_process(current.supervisor_pid, current.name)
        ):
            raise server.ServerError(
                f"instance {name!r} is restarting under supervisor "
                f"(pid {current.supervisor_pid}); wait a moment and retry"
            )
        suffix = f" {name}" if name != state.DEFAULT_INSTANCE else ""
        named_flag = f" --name {name}" if name != state.DEFAULT_INSTANCE else ""
        raise server.ServerError(
            f"instance {name!r} is not running; run `chrome-cdp start{suffix}` or "
            f"`chrome-cdp open URL{named_flag}` first (see `chrome-cdp guide`)"
        )
    settings = resolve_settings(args)
    record, _, _ = ensure_detached(settings)
    return record, directory
