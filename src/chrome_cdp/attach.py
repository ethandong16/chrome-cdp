"""External browser attachment over HTTP CDP discovery or browser-level WebSockets.

Supports three external Chrome DevTools Protocol endpoints:
1. Plain HTTP discovery (``--remote-debugging-port`` exposing ``/json/version``).
2. Chrome 144+ ``chrome://inspect/#remote-debugging`` (where ``/json/version`` answers
   HTTP 404 and connections multiplex over ``ws://127.0.0.1:PORT/devtools/browser``).
3. Direct ``ws://`` or ``wss://`` browser WebSocket endpoints (including profile
   directories containing ``DevToolsActivePort`` and remote TLS browser services).
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import socket
import sys
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import cdp, server, state

AUTH_TOKEN_FILE = "devtools-auth.json"
AUTH_HEADER = "x-devtools-auth-token"
APPROVAL_TIMEOUT = 60.0
_MAX_AUTH_TOKEN_LEN = 256


def is_loopback_host(host: str) -> bool:
    """Return True for loopback IP literals and the ``localhost`` family."""
    cleaned = host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    lowered = cleaned.rstrip(".").lower()
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def redact_url(url: str) -> str:
    """Mask userinfo and query strings before printing an attach URL."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return "<invalid URL>"
    if not parsed.scheme or not parsed.netloc:
        return url
    netloc = parsed.netloc
    if "@" in netloc:
        _, hostpart = netloc.rsplit("@", 1)
        netloc = f"***@{hostpart}"
    query = "<redacted>" if parsed.query else ""
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))


def _looks_like_fs_path(raw: str) -> bool:
    if "://" in raw:
        return False
    if raw.startswith(("/", "~", "./", "../", ".\\", "..\\", "\\\\")):
        return True
    if len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("/", "\\"):
        return True
    candidate = Path(raw).expanduser()
    try:
        if candidate.is_dir():
            return True
        if candidate.is_file() and candidate.name == "DevToolsActivePort":
            return True
    except OSError:
        return False
    return False


def _resolve_devtools_active_port_url(raw: str) -> str:
    path = Path(raw).expanduser()
    profile_dir = path.parent if (path.is_file() and path.name == "DevToolsActivePort") else path
    active = server.read_devtools_active_port(profile_dir)
    if active is None:
        raise server.ServerError(
            f"could not read DevToolsActivePort from {path}; enable remote debugging in "
            "Chrome or pass a port or URL to --attach"
        )
    port, ws_path = active
    if ws_path:
        rel = ws_path if ws_path.startswith("/") else f"/{ws_path}"
        return f"ws://127.0.0.1:{port}{rel}"
    return f"http://127.0.0.1:{port}"


def _validate_port(port: int) -> int:
    if not (1 <= port <= 65535):
        raise server.ServerError(
            f"invalid --attach port {port}: expected 1..65535 (do not attach with --port 0)"
        )
    return port


def normalize_attach_url(raw: str, port: int = 9222, *, default_bind: str = "127.0.0.1") -> str:
    """Return a canonical ``http://``, ``ws://``, or ``wss://`` URL for ``--attach``."""
    cleaned = raw.strip()
    if not cleaned:
        _validate_port(port)
        return f"http://{default_bind}:{port}"
    if cleaned.isascii() and cleaned.isdigit():
        parsed_port = _validate_port(int(cleaned))
        return f"http://{default_bind}:{parsed_port}"
    if _looks_like_fs_path(cleaned):
        return _resolve_devtools_active_port_url(cleaned)

    has_scheme = "://" in cleaned
    candidate = cleaned if has_scheme else f"http://{cleaned}"
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError as exc:
        raise server.ServerError("invalid --attach URL: check the host and port") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "ws", "wss"):
        raise server.ServerError(
            f"unsupported --attach scheme {parsed.scheme!r}: use http://, ws://, or wss://"
        )
    if not parsed.netloc or not parsed.hostname:
        raise server.ServerError("invalid --attach URL: missing host")
    try:
        explicit_port = parsed.port
    except ValueError as exc:
        msg = str(exc)
        bad_port = candidate.rsplit(":", 1)[-1].split("/", 1)[0]
        if bad_port.isdigit():
            _validate_port(int(bad_port))
        raise server.ServerError(f"invalid --attach URL: {msg}") from exc
    if explicit_port is not None:
        _validate_port(explicit_port)

    if scheme == "http":
        return urllib.parse.urlunsplit(("http", parsed.netloc, "", "", ""))

    if scheme == "ws" and parsed.path.startswith("/devtools/page/") and not parsed.query:
        return urllib.parse.urlunsplit(("http", parsed.netloc, "", "", ""))

    return urllib.parse.urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, ""))


def attach_endpoint(attach_url: str) -> tuple[str, int]:
    """Return ``(host, port)`` for an attach URL."""
    parsed = urllib.parse.urlsplit(attach_url)
    host = parsed.hostname
    if not host:
        raise server.ServerError("invalid --attach URL: missing host")
    default_port = 443 if parsed.scheme.lower() == "wss" else 80
    try:
        raw_port = parsed.port
    except ValueError as exc:
        raise server.ServerError(f"invalid --attach port in {redact_url(attach_url)!r}") from exc
    port = raw_port if raw_port is not None else default_port
    _validate_port(port)
    return host, port


def warn_if_remote_attach(attach_url: str) -> None:
    """Warn on stderr when ``--attach`` targets a non-loopback CDP endpoint."""
    host, _port = attach_endpoint(attach_url)
    if is_loopback_host(host):
        return
    safe_url = redact_url(attach_url)
    scheme = urllib.parse.urlsplit(attach_url).scheme.lower()
    if scheme == "wss":
        print(
            f"warning: --attach {safe_url} is not a loopback address; CDP grants full "
            "control of the remote browser, its cookies, and JavaScript execution. "
            "Keep any token in the URL private and connect only to an endpoint you trust.",
            file=sys.stderr,
        )
        return
    print(
        f"warning: --attach {safe_url} is not a loopback address; CDP has no "
        "authentication, so any network peer that can reach it can drive that "
        "browser, read its cookies, and evaluate JavaScript. Tunnel remote CDP "
        "over SSH instead of attaching across an untrusted network.",
        file=sys.stderr,
    )


def _eligible_auth_port(ws_url: str) -> int | None:
    """Return the local port eligible for Chrome 162+ ``x-devtools-auth-token`` reuse."""
    try:
        parsed = urllib.parse.urlsplit(ws_url)
    except ValueError:
        return None
    if parsed.scheme.lower() != "ws" or parsed.query or parsed.username or parsed.password:
        return None
    host = parsed.hostname
    # Never rely on name resolution when deciding where to send a cached token.
    if host not in ("127.0.0.1", "::1"):
        return None
    path = parsed.path or ""
    if path != "/devtools/browser" and not path.startswith("/devtools/browser/"):
        return None
    try:
        port = parsed.port if parsed.port is not None else 80
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


def _is_valid_auth_token(token: str) -> bool:
    if not (1 <= len(token) <= _MAX_AUTH_TOKEN_LEN):
        return False
    if "\r" in token or "\n" in token or not token.isascii():
        return False
    return all(32 <= ord(ch) <= 126 for ch in token)


def load_auth_token(instance_dir: Path | None, ws_url: str) -> str | None:
    """Read a cached loopback ``x-devtools-auth-token`` matching ``ws_url``'s port."""
    if instance_dir is None:
        return None
    port = _eligible_auth_port(ws_url)
    if port is None:
        return None
    path = instance_dir / AUTH_TOKEN_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or raw.get("port") != port:
        return None
    token = raw.get("token")
    if not isinstance(token, str) or not _is_valid_auth_token(token):
        return None
    return token


def save_auth_token(instance_dir: Path | None, ws_url: str, token: str) -> None:
    """Persist a loopback ``x-devtools-auth-token`` in a ``0600`` state file."""
    if instance_dir is None:
        return
    port = _eligible_auth_port(ws_url)
    if port is None or not _is_valid_auth_token(token):
        return
    payload = json.dumps({"port": port, "token": token}, indent=2) + "\n"
    try:
        state.write_private_text(instance_dir / AUTH_TOKEN_FILE, payload)
    except OSError as exc:
        print(f"warning: could not save Chrome approval in {instance_dir}: {exc}", file=sys.stderr)


def clear_auth_token(instance_dir: Path | None) -> None:
    """Remove any cached ``x-devtools-auth-token`` when detaching an instance."""
    if instance_dir is None:
        return
    try:
        (instance_dir / AUTH_TOKEN_FILE).unlink(missing_ok=True)
    except OSError as exc:
        raise server.ServerError(
            f"cannot remove {instance_dir / AUTH_TOKEN_FILE}: {exc}. Check file permissions."
        ) from exc


def inspect_ws_url(host: str, port: int) -> str:
    """Return the browser WebSocket URL for Chrome's ``chrome://inspect`` server."""
    clean = server.probe_host(host)
    netloc = f"[{clean}]:{port}" if ":" in clean else f"{clean}:{port}"
    return f"ws://{netloc}/devtools/browser"


def connect_browser_ws(
    ws_url: str,
    *,
    instance_dir: Path | None = None,
    timeout: float = 15.0,
    allow_prompt: bool = False,
    initial: bool = False,
) -> cdp.CDPClient:
    """Connect to a browser-level endpoint. The initial probe saves its token with state."""
    token = load_auth_token(instance_dir, ws_url)
    headers = {AUTH_HEADER: token} if token else None
    parsed = urllib.parse.urlsplit(ws_url)
    if (
        allow_prompt
        and parsed.scheme == "ws"
        and is_loopback_host(parsed.hostname or "")
        and parsed.path.startswith("/devtools/browser")
    ):
        timeout = max(timeout, APPROVAL_TIMEOUT)
        if not token:
            print(
                "waiting for Chrome remote-debugging approval (click Allow if prompted, up to 60s)",
                file=sys.stderr,
            )
    try:
        client = cdp.CDPClient.connect(ws_url, timeout=timeout, headers=headers)
    except OSError as exc:
        raise cdp.CDPConnectionClosed(
            f"cannot connect to {redact_url(ws_url)}: {exc}. Check the browser and endpoint."
        ) from exc
    returned = client.response_headers.get(AUTH_HEADER, "").strip()
    if (
        not initial
        and instance_dir is not None
        and returned
        and returned != token
        and _eligible_auth_port(ws_url) is not None
    ):
        # A concurrent stop may have detached this endpoint during the handshake.
        try:
            with state.locked(instance_dir) as acquired:
                current = load_ws_only_state(instance_dir)
                if acquired and current is not None and current.endpoint == ws_url:
                    save_auth_token(instance_dir, ws_url, returned)
        except OSError as exc:
            print(f"warning: could not lock Chrome approval cache: {exc}", file=sys.stderr)
    return client


def _query_browser_version(client: cdp.CDPClient, ws_url: str) -> dict[str, str]:
    try:
        res = client.send("Browser.getVersion", timeout=5.0)
        product = str(res.get("product") or res.get("Browser") or "Chromium")
        return {"Browser": product, "webSocketDebuggerUrl": ws_url}
    except cdp.CDPCommandError:
        client.send("Target.getTargets", timeout=5.0)
        return {"Browser": "remote-cdp", "webSocketDebuggerUrl": ws_url}


def probe_attach_target(
    attach_url: str,
    *,
    instance_dir: Path,
    timeout: float = 10.0,
) -> tuple[dict[str, str], cdp.CDPClient | None]:
    """Probe the endpoint, keeping the first approved connection open for MCP."""
    host, port = attach_endpoint(attach_url)
    ws_url = attach_url
    if urllib.parse.urlsplit(attach_url).scheme == "http":
        kind, info = server.probe_http_version(port, bind=host, timeout=min(timeout, 2.0))
        if kind == "ok" and info is not None:
            return info, None
        if kind != "not_found":
            raise server.ServerError(
                f"no live CDP endpoint at {redact_url(attach_url)}; start Chrome with "
                f"--remote-debugging-port={port}, enable chrome://inspect/#remote-debugging, "
                "or check the URL"
            )
        ws_url = inspect_ws_url(host, port)

    try:
        client = connect_browser_ws(
            ws_url, instance_dir=instance_dir, timeout=timeout, allow_prompt=True, initial=True
        )
        try:
            return _query_browser_version(client, ws_url), client
        except BaseException:
            client.close()
            raise
    except (cdp.CDPError, OSError) as exc:
        raise server.ServerError(
            f"cannot attach to {redact_url(ws_url)} ({exc}); check the WebSocket URL "
            "and approve the connection if Chrome prompts you"
        ) from exc


def is_ws_endpoint_live(
    current: state.State,
    *,
    timeout: float = 1.5,
) -> tuple[bool, dict[str, str] | None]:
    """Check TCP reachability for a ``ws_only`` attached instance without modal prompt spam."""
    if not current.endpoint:
        return False, None
    try:
        host, port = attach_endpoint(current.endpoint)
    except server.ServerError:
        host, port = current.probe_host, current.port
    probe = server.probe_host(host)
    try:
        with socket.create_connection((probe, port), timeout=timeout):
            pass
    except OSError:
        return False, None
    return True, {
        "Browser": current.chrome or "Chromium",
        "webSocketDebuggerUrl": current.endpoint,
    }


def check_endpoint_reachable(
    attach_url: str,
    *,
    timeout: float = 1.5,
) -> bool:
    """Non-intrusive reachability check for ``doctor --attach``."""
    scheme = urllib.parse.urlsplit(attach_url).scheme.lower()
    host, port = attach_endpoint(attach_url)
    if scheme == "http":
        kind, _ = server.probe_http_version(port, bind=host, timeout=timeout)
        return kind in ("ok", "not_found")
    probe = server.probe_host(host)
    try:
        with socket.create_connection((probe, port), timeout=timeout):
            return True
    except OSError:
        return False


def load_ws_only_state(instance_dir: Path | None) -> state.State | None:
    """Return the active ``State`` if ``instance_dir`` is attached in ``ws_only`` mode."""
    if instance_dir is None:
        return None
    current = state.State.load(instance_dir / "state.json")
    if current is not None and current.attached and current.ws_only and current.endpoint:
        return current
    return None


@contextlib.contextmanager
def borrow_browser_client(
    port: int,
    bind: str = "127.0.0.1",
    *,
    instance_dir: Path | None = None,
    browser_client: cdp.CDPClient | None = None,
    timeout: float = 15.0,
) -> Iterator[cdp.CDPClient]:
    """Yield an active browser-level ``CDPClient``, borrowing ``browser_client`` if supplied."""
    if browser_client is not None:
        yield browser_client
        return
    ws_state = load_ws_only_state(instance_dir)
    if ws_state is not None:
        client = connect_browser_ws(
            ws_state.endpoint,
            instance_dir=instance_dir,
            timeout=timeout,
            allow_prompt=True,
        )
        try:
            yield client
        finally:
            client.close()
        return
    info = server.endpoint_alive(port, bind=bind, timeout=min(timeout, 2.0))
    if not info or not info.get("webSocketDebuggerUrl"):
        endpoint = server.format_http_url(server.probe_host(bind), port)
        raise server.ServerError(f"no live CDP endpoint at {endpoint}")
    raw_ws = str(info["webSocketDebuggerUrl"])
    parsed = urllib.parse.urlparse(raw_ws)
    host = server.probe_host(bind)
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    rewritten = urllib.parse.urlunparse(
        (parsed.scheme or "ws", netloc, parsed.path, parsed.params, parsed.query, "")
    )
    client = cdp.CDPClient.connect(rewritten, timeout=timeout)
    try:
        yield client
    finally:
        client.close()


def list_targets_ws(client: cdp.CDPClient, *, timeout: float = 5.0) -> list[dict[str, Any]]:
    """List CDP targets via ``Target.getTargets`` in ``/json/list``-compatible format."""
    raw = client.send("Target.getTargets", timeout=timeout)
    infos = raw.get("targetInfos")
    if not isinstance(infos, list):
        return []
    items: list[dict[str, Any]] = []
    for info in infos:
        if not isinstance(info, dict):
            continue
        tid = str(info.get("targetId") or "")
        if not tid:
            continue
        entry: dict[str, Any] = {
            "id": tid,
            "type": str(info.get("type") or ""),
            "title": str(info.get("title") or ""),
            "url": str(info.get("url") or ""),
        }
        if info.get("browserContextId"):
            entry["browserContextId"] = str(info["browserContextId"])
        if info.get("openerId"):
            entry["openerId"] = str(info["openerId"])
        items.append(entry)
    return items


def new_target_ws(
    client: cdp.CDPClient,
    target_url: str = "about:blank",
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Create a page target via ``Target.createTarget`` over a browser WebSocket."""
    res = client.send("Target.createTarget", {"url": target_url}, timeout=timeout)
    tid = str(res.get("targetId") or "")
    if not tid:
        raise server.ServerError("Target.createTarget returned no targetId")
    return {
        "id": tid,
        "type": "page",
        "title": "",
        "url": target_url,
    }


def close_target_ws(client: cdp.CDPClient, target_id: str, *, timeout: float = 5.0) -> bool:
    """Close ``target_id`` via ``Target.closeTarget``."""
    try:
        res = client.send("Target.closeTarget", {"targetId": target_id}, timeout=timeout)
    except cdp.CDPError:
        return False
    success = res.get("success")
    return bool(success) if isinstance(success, bool) else True


def activate_target_ws(client: cdp.CDPClient, target_id: str, *, timeout: float = 5.0) -> bool:
    """Bring ``target_id`` to the front via ``Target.activateTarget``."""
    try:
        client.send("Target.activateTarget", {"targetId": target_id}, timeout=timeout)
    except cdp.CDPError:
        return False
    return True
