"""HTTP transport with fixed-origin guards, no redirects and bounded retries.

Every service client owns an HttpClient restricted to that service's origin,
so a bearer token can only ever be attached to a request for that origin.
"""

import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from .errors import HttpError, SafetyError, TransportError
from .redact import redact

DEFAULT_TIMEOUT = 120
MAX_RESPONSE_BYTES = 128 * 1024 * 1024
RETRYABLE_STATUS = (429, 500, 502, 503, 504)
IMDS_ORIGIN = "http://169.254.169.254"


class Response:
    def __init__(self, status, headers=None, body=b""):
        self.status = int(status)
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        self.body = body or b""

    def header(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def json(self):
        if not self.body:
            return None
        try:
            return json.loads(self.body.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            return None


def origin_of(url):
    parts = urllib.parse.urlsplit(url)
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if not scheme or not host:
        raise SafetyError("URL has no scheme or host")
    if parts.username or parts.password:
        raise SafetyError("URLs with embedded credentials are refused")
    port = parts.port
    default = {"https": 443, "http": 80}.get(scheme)
    if port and port != default:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def normalize_origin(origin):
    o = origin_of(origin)
    if o.startswith("http://") and o != IMDS_ORIGIN:
        raise SafetyError("Only HTTPS origins are allowed")
    return o


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibTransport:
    """Real network transport (stdlib only). Redirects are never followed."""

    def __init__(self, timeout=DEFAULT_TIMEOUT, max_bytes=MAX_RESPONSE_BYTES):
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._opener = urllib.request.build_opener(_NoRedirect())
        # The link-local metadata endpoint must never be reached through HTTP(S)_PROXY.
        self._imds_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def opener_for(self, url):
        return self._imds_opener if origin_of(url) == IMDS_ORIGIN else self._opener

    def _read(self, fp):
        data = fp.read(self.max_bytes + 1)
        if len(data) > self.max_bytes:
            raise SafetyError("Response exceeded the maximum allowed size")
        return data

    def request(self, method, url, headers=None, body=None, timeout=None):
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with self.opener_for(url).open(req, timeout=timeout or self.timeout) as resp:
                return Response(resp.status, dict(resp.headers.items()), self._read(resp))
        except urllib.error.HTTPError as exc:
            try:
                data = self._read(exc) if exc.fp else b""
            except Exception:  # noqa: BLE001 - body of an error response is best effort
                data = b""
            return Response(exc.code, dict(exc.headers.items()) if exc.headers else {}, data)
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise TransportError(f"Network error calling {origin_of(url)}: {redact(type(reason).__name__)}") from None


class OfflineTransport:
    """Transport that refuses all network use (demo and dry-run paths)."""

    def request(self, method, url, headers=None, body=None, timeout=None):
        raise SafetyError("Network access is disabled in this mode")


def parse_retry_after(value, default, maximum):
    if value is None:
        return default
    try:
        seconds = float(str(value).strip())
    except ValueError:
        return default
    if seconds != seconds or seconds < 0:
        return default
    return max(0.0, min(seconds, maximum))


_SAFE_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,79}$")
_SAFE_REQUEST_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_AADSTS_RE = re.compile(r"\bAADSTS\d{4,7}\b")

STATUS_GUIDANCE = {
    400: "the request was rejected; check configuration values and names",
    401: "authentication failed; check tenant, client ID, secret/managed identity and token audience",
    403: "access denied; check the identity's role assignment, API permission or tenant setting",
    404: "not found; check IDs and that the identity can see the resource",
    409: "conflict; the resource may already exist or be busy",
    429: "throttled; retry later",
}


def status_guidance(status):
    if status in STATUS_GUIDANCE:
        return STATUS_GUIDANCE[status]
    if 500 <= status < 600:
        return "service error; retry later"
    return ""


def extract_error(body_json):
    """Return (code, guidance, request_id) without reflecting free-text API messages.

    Error messages from Log Analytics, Kusto or Graph can contain query text or object IDs, so only a
    syntactically safe error code, an AADSTS number and a GUID-like request ID are surfaced.
    """
    if not isinstance(body_json, dict):
        return "", "", ""
    code = ""
    err = body_json.get("error")
    detail = ""
    if isinstance(err, dict):
        code = str(err.get("code") or "")
    elif isinstance(err, str):
        code = err
        match = _AADSTS_RE.search(str(body_json.get("error_description") or ""))
        detail = match.group(0) if match else ""
    if not code and body_json.get("errorCode"):
        code = str(body_json.get("errorCode"))
    code = code if _SAFE_CODE_RE.match(code or "") else ("UnrecognizedErrorCode" if code else "")
    request_id = str(body_json.get("requestId") or "")
    request_id = request_id if _SAFE_REQUEST_ID_RE.match(request_id) else ""
    return code, detail, request_id


class HttpClient:
    """Origin-restricted HTTP helper shared by service clients."""

    def __init__(self, transport, service, allowed_origins, sleep=time.sleep,
                 max_retries=4, max_retry_after=60.0, default_backoff=2.0):
        self.transport = transport
        self.service = service
        self.allowed = {normalize_origin(o) for o in allowed_origins}
        self.sleep = sleep
        self.max_retries = max_retries
        self.max_retry_after = max_retry_after
        self.default_backoff = default_backoff

    def check_url(self, url):
        origin = origin_of(url)
        if origin not in self.allowed:
            raise SafetyError(f"{self.service}: refusing request to non-allowed origin {origin}")
        if origin.startswith("http://") and origin != IMDS_ORIGIN:
            raise SafetyError(f"{self.service}: plain HTTP refused")
        return origin

    def request(self, method, url, headers=None, json_body=None, data=None, safe_retry=False, timeout=None):
        self.check_url(url)
        hdrs = dict(headers or {})
        body = data
        if json_body is not None:
            body = json.dumps(json_body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
        hdrs.setdefault("Accept", "application/json")
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = self.transport.request(method, url, headers=hdrs, body=body, timeout=timeout)
            except TransportError:
                if safe_retry and attempt <= self.max_retries:
                    self.sleep(min(self.default_backoff * attempt, self.max_retry_after))
                    continue
                raise
            if 300 <= resp.status < 400:
                raise SafetyError(f"{self.service}: unexpected redirect (HTTP {resp.status}) was not followed")
            if safe_retry and resp.status in RETRYABLE_STATUS and attempt <= self.max_retries:
                wait = parse_retry_after(resp.header("Retry-After"), self.default_backoff * attempt, self.max_retry_after)
                self.sleep(wait)
                continue
            return resp

    def raise_for_status(self, resp, ok=(200,)):
        if resp.status in ok:
            return resp
        code, detail, request_id = extract_error(resp.json())
        message = "; ".join(x for x in (detail, status_guidance(resp.status)) if x)
        raise HttpError(self.service, resp.status, code, message, request_id)

    def json_or_raise(self, resp, ok=(200,)):
        self.raise_for_status(resp, ok)
        payload = resp.json()
        if payload is None:
            raise HttpError(self.service, resp.status, "InvalidJson", "response was not valid JSON")
        return payload
