"""CDP Fetch request interception and response mocking helpers."""

from __future__ import annotations

import base64
import contextlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import cdp

_ALLOWED_PHASES = frozenset({"request", "response", "fail"})
_ALLOWED_RULE_KEYS = frozenset(
    {
        "url",
        "method",
        "resource_type",
        "phase",
        "status",
        "headers",
        "body",
        "body_json",
        "body_base64",
        "error_reason",
        "request_headers",
        "override_url",
        "override_method",
    }
)
_RESPONSE_CONTENT_KEYS = ("body", "body_json", "body_base64")
_REQUEST_MUTATION_KEYS = ("request_headers", "override_url", "override_method")
_STRIPPED_RESPONSE_HEADERS = frozenset({"content-length", "content-encoding", "transfer-encoding"})

_RESOURCE_TYPES: dict[str, str] = {
    "document": "Document",
    "stylesheet": "Stylesheet",
    "image": "Image",
    "media": "Media",
    "font": "Font",
    "script": "Script",
    "texttrack": "TextTrack",
    "xhr": "XHR",
    "fetch": "Fetch",
    "prefetch": "Prefetch",
    "eventsource": "EventSource",
    "websocket": "WebSocket",
    "manifest": "Manifest",
    "signedexchange": "SignedExchange",
    "ping": "Ping",
    "cspviolationreport": "CSPViolationReport",
    "preflight": "Preflight",
    "other": "Other",
}

_ERROR_REASONS: dict[str, str] = {
    "failed": "Failed",
    "aborted": "Aborted",
    "timedout": "TimedOut",
    "accessdenied": "AccessDenied",
    "connectionclosed": "ConnectionClosed",
    "connectionreset": "ConnectionReset",
    "connectionrefused": "ConnectionRefused",
    "connectionaborted": "ConnectionAborted",
    "connectionfailed": "ConnectionFailed",
    "namenotresolved": "NameNotResolved",
    "internetdisconnected": "InternetDisconnected",
    "addressunreachable": "AddressUnreachable",
    "blockedbyclient": "BlockedByClient",
    "blockedbyresponse": "BlockedByResponse",
}


class MockError(ValueError):
    """Raised when mock rule files or definitions are invalid."""


@dataclass(frozen=True)
class MockRule:
    """Validated request interception / response mocking rule."""

    url: str
    matcher: re.Pattern[str]
    is_regex: bool = False
    phase: str = "request"
    method: str | None = None
    resource_type: str | None = None
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body_bytes: bytes | None = None
    default_content_type: str | None = None
    error_reason: str | None = None
    request_headers: dict[str, str] = field(default_factory=dict)
    override_url: str | None = None
    override_method: str | None = None

    @property
    def cdp_stage(self) -> str:
        return "Response" if self.phase == "response" else "Request"

    @property
    def modifies_request(self) -> bool:
        return bool(
            self.request_headers
            or self.override_url is not None
            or self.override_method is not None
        )

    def matches(self, *, url: str, method: str, resource_type: str, stage: str) -> bool:
        if self.cdp_stage != stage:
            return False
        if self.method is not None and method.upper() != self.method:
            return False
        if self.resource_type is not None and resource_type.lower() != self.resource_type.lower():
            return False
        return bool(self.matcher.search(url))


@dataclass
class MockStats:
    """Counters summarizing intercepted CDP Fetch requests during a pipeline run."""

    rules: int
    matched: int = 0
    fulfilled: int = 0
    continued_request: int = 0
    continued_response: int = 0
    failed: int = 0
    passthrough: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    out = ["^"]
    idx = 0
    while idx < len(pattern):
        ch = pattern[idx]
        if ch == "\\" and idx + 1 < len(pattern) and pattern[idx + 1] in ("*", "?", "\\"):
            out.append(re.escape(pattern[idx + 1]))
            idx += 2
        elif ch == "*":
            out.append(".*")
            idx += 1
        elif ch == "?":
            out.append(".")
            idx += 1
        else:
            out.append(re.escape(ch))
            idx += 1
    out.append("$")
    return re.compile("".join(out), re.DOTALL)


def _compile_url_pattern(raw_url: str, label: str) -> tuple[re.Pattern[str], bool]:
    if raw_url.startswith("regex:"):
        expr = raw_url[6:]
        if not expr:
            raise MockError(f"{label}: empty regex after 'regex:'")
        try:
            return re.compile(expr), True
        except re.error as exc:
            raise MockError(f"{label}: invalid URL regex {expr!r}: {exc}") from exc
    return _glob_to_regex(raw_url), False


def _parse_headers(raw: Any, label: str, field_name: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise MockError(f"{label}: {field_name!r} must be an object")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise MockError(f"{label}: {field_name!r} keys must be non-empty strings")
        if value is None or isinstance(value, (dict, list)):
            raise MockError(f"{label}: header {key!r} value must be a scalar")
        out[key.strip()] = str(value)
    return out


def _parse_rule(raw: Any, label: str, *, fallback_url: str | None = None) -> MockRule:
    if not isinstance(raw, dict):
        raise MockError(f"{label}: expected a JSON object")

    unknown = sorted(set(raw) - _ALLOWED_RULE_KEYS)
    if unknown:
        names = ", ".join(repr(name) for name in unknown)
        raise MockError(f"{label}: unknown rule option(s) {names}")

    raw_url = raw.get("url", fallback_url)
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise MockError(f"{label}: 'url' must be a non-empty string")
    url = raw_url.strip()
    if fallback_url is not None and "url" in raw and raw["url"].strip() != fallback_url.strip():
        raise MockError(f"{label}: 'url' ({url!r}) does not match map key ({fallback_url!r})")

    raw_phase = raw.get("phase", "request")
    if not isinstance(raw_phase, str) or raw_phase.strip().lower() not in _ALLOWED_PHASES:
        raise MockError(
            f"{label}: invalid phase {raw_phase!r} (expected 'request', 'response', or 'fail')"
        )
    phase = raw_phase.strip().lower()

    method: str | None = None
    if raw.get("method") is not None:
        raw_method = raw["method"]
        if not isinstance(raw_method, str) or not raw_method.strip():
            raise MockError(f"{label}: 'method' must be a non-empty string")
        method = raw_method.strip().upper()

    resource_type: str | None = None
    if raw.get("resource_type") is not None:
        raw_rt = raw["resource_type"]
        if not isinstance(raw_rt, str) or raw_rt.strip().lower() not in _RESOURCE_TYPES:
            raise MockError(f"{label}: unknown resource_type {raw_rt!r}")
        resource_type = _RESOURCE_TYPES[raw_rt.strip().lower()]

    body_keys = [key for key in _RESPONSE_CONTENT_KEYS if key in raw and raw[key] is not None]
    if len(body_keys) > 1:
        raise MockError(f"{label}: specify at most one of 'body', 'body_json', or 'body_base64'")

    body_bytes: bytes | None = None
    default_content_type: str | None = None
    if "body" in body_keys:
        if not isinstance(raw["body"], str):
            raise MockError(f"{label}: 'body' must be a string")
        body_bytes = raw["body"].encode("utf-8")
    elif "body_json" in body_keys:
        try:
            body_bytes = json.dumps(raw["body_json"], ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise MockError(f"{label}: 'body_json' is not JSON-serializable: {exc}") from exc
        default_content_type = "application/json; charset=utf-8"
    elif "body_base64" in body_keys:
        raw_b64 = raw["body_base64"]
        if not isinstance(raw_b64, str):
            raise MockError(f"{label}: 'body_base64' must be a base64 string")
        try:
            body_bytes = base64.b64decode(raw_b64.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError) as exc:
            raise MockError(f"{label}: invalid 'body_base64' payload: {exc}") from exc

    status: int | None = None
    if raw.get("status") is not None:
        raw_status = raw["status"]
        if isinstance(raw_status, bool) or not isinstance(raw_status, int):
            raise MockError(f"{label}: 'status' must be an integer")
        if not (100 <= raw_status <= 599):
            raise MockError(f"{label}: 'status' {raw_status} out of range (100..599)")
        status = raw_status

    headers = _parse_headers(raw.get("headers"), label, "headers")
    request_headers = _parse_headers(raw.get("request_headers"), label, "request_headers")

    override_url: str | None = None
    if raw.get("override_url") is not None:
        raw_ourl = raw["override_url"]
        if not isinstance(raw_ourl, str) or not raw_ourl.strip():
            raise MockError(f"{label}: 'override_url' must be a non-empty string")
        override_url = raw_ourl.strip()

    override_method: str | None = None
    if raw.get("override_method") is not None:
        raw_om = raw["override_method"]
        if not isinstance(raw_om, str) or not raw_om.strip():
            raise MockError(f"{label}: 'override_method' must be a non-empty string")
        override_method = raw_om.strip().upper()

    error_reason: str | None = None
    if raw.get("error_reason") is not None:
        raw_err = raw["error_reason"]
        if not isinstance(raw_err, str) or raw_err.strip().lower() not in _ERROR_REASONS:
            raise MockError(f"{label}: unknown error_reason {raw_err!r}")
        error_reason = _ERROR_REASONS[raw_err.strip().lower()]

    has_req_mutations = bool(
        request_headers or override_url is not None or override_method is not None
    )
    if phase == "fail":
        if status is not None or headers or body_bytes is not None or has_req_mutations:
            raise MockError(
                f"{label}: phase 'fail' cannot be combined with response or request overrides"
            )
    else:
        if error_reason is not None:
            raise MockError(f"{label}: 'error_reason' is only valid when phase is 'fail'")
        if phase == "response" and has_req_mutations:
            raise MockError(
                f"{label}: request overrides ({', '.join(_REQUEST_MUTATION_KEYS)}) "
                "are only valid when phase is 'request'"
            )
        if (
            phase == "request"
            and has_req_mutations
            and (status is not None or headers or body_bytes is not None)
        ):
            raise MockError(
                f"{label}: request overrides cannot be combined with mocked response fields"
            )

    matcher, is_regex = _compile_url_pattern(url, label)
    return MockRule(
        url=url,
        matcher=matcher,
        is_regex=is_regex,
        phase=phase,
        method=method,
        resource_type=resource_type,
        status=status,
        headers=headers,
        body_bytes=body_bytes,
        default_content_type=default_content_type,
        error_reason=error_reason,
        request_headers=request_headers,
        override_url=override_url,
        override_method=override_method,
    )


def parse_mock_rules(data: Any) -> list[MockRule]:
    """Parse either a list of rule objects or a ``{url_pattern: rule_spec}`` map."""
    if isinstance(data, list):
        return [_parse_rule(item, f"rule {idx}") for idx, item in enumerate(data)]
    if isinstance(data, dict):
        rules: list[MockRule] = []
        for raw_pattern, spec in data.items():
            if not isinstance(raw_pattern, str) or not raw_pattern.strip():
                raise MockError("mock map keys must be non-empty URL patterns")
            pattern = raw_pattern.strip()
            rules.append(_parse_rule(spec, f"rule {pattern!r}", fallback_url=pattern))
        return rules
    raise MockError("mock rules must be a JSON array of rules or an object mapping URLs to rules")


def load_mock_rules(source: str | Path) -> list[MockRule]:
    """Load and validate mock rules from a JSON file path."""
    path = Path(source).expanduser()
    if not path.is_file():
        raise MockError(f"mock rules file not found: {path}")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise MockError(f"cannot read mock rules file {path}: {exc}") from exc
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MockError(f"invalid JSON in mock rules file {path}: {exc}") from exc
    return parse_mock_rules(parsed)


def fetch_patterns(rules: list[MockRule]) -> list[dict[str, str]]:
    """Build deduplicated CDP ``Fetch.RequestPattern`` entries for ``Fetch.enable``."""
    patterns: list[dict[str, str]] = []
    seen: set[tuple[str, str | None, str]] = set()
    for rule in rules:
        url_pattern = "*" if rule.is_regex else rule.url
        key = (url_pattern, rule.resource_type, rule.cdp_stage)
        if key in seen:
            continue
        seen.add(key)
        entry: dict[str, str] = {
            "urlPattern": url_pattern,
            "requestStage": rule.cdp_stage,
        }
        if rule.resource_type is not None:
            entry["resourceType"] = rule.resource_type
        patterns.append(entry)
    return patterns


def _merge_headers(
    existing: Any,
    overrides: dict[str, str],
    *,
    default_content_type: str | None = None,
    strip_transport: bool = False,
) -> list[dict[str, str]]:
    """Merge CDP header entries or request header dicts with case-insensitive overrides."""
    items: list[tuple[str, str]] = []
    if isinstance(existing, list):
        for entry in existing:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                items.append((entry["name"], str(entry.get("value", ""))))
    elif isinstance(existing, dict):
        for key, value in existing.items():
            if isinstance(key, str):
                items.append((key, str(value)))

    override_lower = {k.lower() for k in overrides}
    merged: list[tuple[str, str]] = []
    for name, value in items:
        lower = name.lower()
        if lower in override_lower:
            continue
        if strip_transport and lower in _STRIPPED_RESPONSE_HEADERS:
            continue
        merged.append((name, value))

    for name, value in overrides.items():
        merged.append((name, value))

    if default_content_type is not None and not any(
        name.lower() == "content-type" for name, _ in merged
    ):
        merged.append(("content-type", default_content_type))

    return [{"name": name, "value": value} for name, value in merged]


class FetchInterceptor:
    """Handle ``Fetch.requestPaused`` events synchronously using ``send_nowait``."""

    def __init__(self, client: Any, rules: list[MockRule]) -> None:
        self.client = client
        self.rules = list(rules)
        self.stats = MockStats(rules=len(rules))

    def _send(self, method: str, params: dict[str, Any]) -> None:
        with contextlib.suppress(cdp.CDPConnectionClosed, OSError):
            self.client.send_nowait(method, params, discard_response=True)

    def handle_paused(self, event: dict[str, Any]) -> None:
        params = event.get("params")
        if not isinstance(params, dict):
            return
        request_id = params.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            return

        req = params.get("request")
        req_dict = req if isinstance(req, dict) else {}
        url = str(req_dict.get("url") or "")
        method = str(req_dict.get("method") or "GET")
        resource_type = str(params.get("resourceType") or "")
        is_response = ("responseStatusCode" in params) or ("responseErrorReason" in params)
        stage = "Response" if is_response else "Request"

        matched: MockRule | None = None
        for rule in self.rules:
            if rule.matches(url=url, method=method, resource_type=resource_type, stage=stage):
                matched = rule
                break

        if matched is None:
            self.stats.passthrough += 1
            if is_response:
                self._send("Fetch.continueResponse", {"requestId": request_id})
            else:
                self._send("Fetch.continueRequest", {"requestId": request_id})
            return

        self.stats.matched += 1
        if matched.phase == "fail":
            self.stats.failed += 1
            self._send(
                "Fetch.failRequest",
                {"requestId": request_id, "errorReason": matched.error_reason or "Failed"},
            )
            return

        if matched.phase == "request":
            if matched.modifies_request:
                self.stats.continued_request += 1
                cont: dict[str, Any] = {"requestId": request_id}
                if matched.override_url is not None:
                    cont["url"] = matched.override_url
                if matched.override_method is not None:
                    cont["method"] = matched.override_method
                if matched.request_headers:
                    cont["headers"] = _merge_headers(
                        req_dict.get("headers"),
                        matched.request_headers,
                    )
                self._send("Fetch.continueRequest", cont)
                return

            self.stats.fulfilled += 1
            body = matched.body_bytes if matched.body_bytes is not None else b""
            fulfill: dict[str, Any] = {
                "requestId": request_id,
                "responseCode": matched.status if matched.status is not None else 200,
                "body": base64.b64encode(body).decode("ascii"),
            }
            resp_headers = _merge_headers(
                None,
                matched.headers,
                default_content_type=matched.default_content_type,
            )
            if resp_headers:
                fulfill["responseHeaders"] = resp_headers
            self._send("Fetch.fulfillRequest", fulfill)
            return

        # Response phase: replace body with fulfillRequest, or alter headers via continueResponse.
        if matched.body_bytes is not None:
            self.stats.fulfilled += 1
            raw_code = params.get("responseStatusCode")
            fallback_code = raw_code if isinstance(raw_code, int) and raw_code > 0 else 200
            code = matched.status if matched.status is not None else fallback_code
            merged_headers = _merge_headers(
                params.get("responseHeaders"),
                matched.headers,
                default_content_type=matched.default_content_type,
                strip_transport=True,
            )
            fulfill_resp: dict[str, Any] = {
                "requestId": request_id,
                "responseCode": code,
                "body": base64.b64encode(matched.body_bytes).decode("ascii"),
            }
            if merged_headers:
                fulfill_resp["responseHeaders"] = merged_headers
            self._send("Fetch.fulfillRequest", fulfill_resp)
            return

        self.stats.continued_response += 1
        cont_resp: dict[str, Any] = {"requestId": request_id}
        if matched.status is not None:
            cont_resp["responseCode"] = matched.status
        if matched.headers:
            cont_resp["responseHeaders"] = _merge_headers(
                params.get("responseHeaders"),
                matched.headers,
            )
        self._send("Fetch.continueResponse", cont_resp)
