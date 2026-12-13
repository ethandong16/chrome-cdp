"""Authentication-gate detection heuristics for navigated browser pages."""

from __future__ import annotations

import urllib.parse
from typing import Any

_AUTH_PATH_TOKENS = frozenset(
    {
        "login",
        "log-in",
        "signin",
        "sign-in",
        "signon",
        "logon",
        "sso",
        "saml",
        "auth",
        "cas",
        "idp",
        "oauth",
        "oauth2",
        "adfs",
    }
)
_AUTH_QUERY_KEYS = (
    "samlrequest",
    "samlresponse",
    "redirect_uri",
    "return_to",
    "returnurl",
    "service",
    "client_id",
)
_AUTH_HOST_PREFIXES = ("login.", "sso.", "idp.", "cas.", "auth.")


def auth_url_hint(url: str) -> str | None:
    """Return a short reason when ``url`` looks like a login or SSO endpoint."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    host = (parsed.hostname or "").lower()
    for prefix in _AUTH_HOST_PREFIXES:
        if host.startswith(prefix):
            return f"auth host {host}"
    segments = [seg.lower() for seg in parsed.path.split("/") if seg]
    for index, segment in enumerate(segments):
        token = segment.split(";")[0].split(".")[0]
        if token in _AUTH_PATH_TOKENS:
            joined = "/".join(segments[max(0, index - 1) : index + 1])
            return f"auth path /{joined}"
    try:
        query_keys = {
            key.lower() for key in urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        }
    except ValueError:
        query_keys = set()
    for key in _AUTH_QUERY_KEYS:
        if key in query_keys:
            return f"redirect parameter {key}"
    return None


def same_url(left: str, right: str) -> bool:
    """Compare two URLs after normalizing scheme, host case, and trailing slash."""

    def _normalize(value: str) -> str:
        parsed = urllib.parse.urlsplit(value)
        path = parsed.path.rstrip("/") or "/"
        return urllib.parse.urlunsplit(
            (parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, "")
        )

    return _normalize(left) == _normalize(right)


def is_benign_redirect(requested: str, final: str) -> bool:
    """Return True for an http->https upgrade at the same canonical location."""
    try:
        old = urllib.parse.urlsplit(requested)
        new = urllib.parse.urlsplit(final)
    except ValueError:
        return False
    if old.scheme != "http" or new.scheme != "https":
        return False
    if old.netloc.lower() != new.netloc.lower():
        return False
    old_path = old.path.rstrip("/") or "/"
    new_path = new.path.rstrip("/") or "/"
    return old_path == new_path and old.query == new.query


def format_auth_notice(auth: dict[str, Any] | None) -> str:
    """Format a one-line auth status hint for CLI and MCP output."""
    if not auth or not auth.get("required"):
        return ""
    confidence = str(auth.get("confidence") or "medium")
    reason = str(auth.get("reason") or "login page detected")
    return f"! auth-required ({confidence}): {reason}"


def classify_auth_gate(
    url: str,
    signals: dict[str, Any],
    *,
    status: int | None = None,
    status_url: str = "",
    requested_url: str | None = None,
) -> dict[str, Any] | None:
    """Decide whether page URL, status, and form signals represent an auth gate."""
    hint = auth_url_hint(url)
    redirected = (
        bool(requested_url)
        and not same_url(str(requested_url), url)
        and not is_benign_redirect(str(requested_url), url)
    )
    password_fields = int(signals.get("password_fields") or 0)
    otp_fields = int(signals.get("otp_fields") or 0)
    text_length = int(signals.get("text_length") or 0)
    form_in_viewport = bool(signals.get("form_in_viewport"))

    status_for_url = status
    if status is not None and status_url and not same_url(status_url, url):
        status_for_url = None

    confidence: str | None = None
    reason = ""
    if status_for_url in (401, 403):
        confidence = "high"
        reason = f"HTTP {status_for_url}"
    elif password_fields and (hint or redirected or (form_in_viewport and text_length < 5000)):
        confidence = "high" if (hint or redirected or otp_fields) else "medium"
        reason = "visible password form"
        if hint:
            reason += f" ({hint})"
    elif otp_fields and (hint or redirected or text_length < 2500):
        confidence = "medium"
        reason = "visible one-time-code form"
    elif hint and redirected and text_length < 8000:
        confidence = "medium"
        reason = f"redirected to {hint}"
    if confidence is None:
        return None
    return {
        "required": True,
        "confidence": confidence,
        "reason": reason,
        "url": url,
        "http_status": status_for_url,
        "password_fields": password_fields,
        "otp_fields": otp_fields,
    }
