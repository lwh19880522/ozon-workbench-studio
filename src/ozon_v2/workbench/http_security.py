from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from urllib.parse import urlsplit

_DEFAULT_HTTP_PORT = 80
_HOST_RE = re.compile(
    r"(?P<host>127\.0\.0\.1|[lL][oO][cC][aA][lL][hH][oO][sS][tT]|\[::1\])"
    r"(?::(?P<port>[1-9][0-9]{0,4}))?",
    re.ASCII,
)
_ORIGIN_RE = re.compile(
    r"http://(?P<host>127\.0\.0\.1|[lL][oO][cC][aA][lL][hH][oO][sS][tT]|\[::1\])"
    r"(?::(?P<port>[1-9][0-9]{0,4}))?",
    re.ASCII,
)

_GET_COLLECTION_RE = re.compile(
    r"(?:/api/browser-task/active|/api/batches/wb-[0-9a-f]{12}/browser-task)",
    re.ASCII,
)
_POST_COLLECTION_RE = re.compile(
    r"(?:/api/browser-bridge/heartbeat"
    r"|/api/batches/wb-[0-9a-f]{12}/(?:"
    r"attribute-template"
    r"|ozon-collection"
    r"|ozon-collection-progress"
    r"|supplier-collection-progress"
    r"|supplier-collection-result"
    r"|supplier-selection/capture"
    r"|supplier-review/reject"
    r"|runner/stop"
    r"))",
    re.ASCII,
)

def derive_extension_id(public_key_b64: str) -> str:
    """Derive the canonical Chromium extension ID from a manifest base64 public key."""
    if not isinstance(public_key_b64, str) or not public_key_b64.strip():
        raise ValueError("public_key_b64 must be a non-empty base64 string")
    try:
        der_bytes = base64.b64decode(public_key_b64.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("public_key_b64 is not valid base64") from exc
    if not der_bytes:
        raise ValueError("public_key_b64 decoded to empty bytes")
    digest = hashlib.sha256(der_bytes).digest()[:16]
    chars: list[str] = []
    for byte in digest:
        chars.append(chr(ord("a") + (byte >> 4)))
        chars.append(chr(ord("a") + (byte & 0x0F)))
    return "".join(chars)


def _is_valid_port(port: object) -> bool:
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def _parse_local_authority(value: str | None, pattern: re.Pattern[str], port: int) -> tuple[str, int] | None:
    if not _is_valid_port(port) or not isinstance(value, str) or not value:
        return None
    match = pattern.fullmatch(value)
    if match is None:
        return None
    port_text = match.group("port")
    parsed_port = _DEFAULT_HTTP_PORT if port_text is None else int(port_text)
    if parsed_port != port:
        return None
    return match.group("host").lower(), parsed_port

def _constant_time_equals(candidate: str | None, expected: str) -> bool:
    if not isinstance(candidate, str) or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


class WorkbenchAccess:
    def __init__(self, extension_id: str | None):
        self.extension_origin = f"chrome-extension://{extension_id}" if extension_id else None
        self.admin_token = secrets.token_urlsafe(32)
        self.bridge_token = secrets.token_urlsafe(32)

    @staticmethod
    def allow_host(host: str, port: int) -> bool:
        return _parse_local_authority(host, _HOST_RE, port) is not None

    @staticmethod
    def allowed_collection_path(method: str, path: str) -> bool:
        if method == "GET":
            return _GET_COLLECTION_RE.fullmatch(path) is not None
        return method == "POST" and _POST_COLLECTION_RE.fullmatch(path) is not None

    @staticmethod
    def collection_site(origin: str | None) -> bool:
        if not origin:
            return False
        try:
            url = urlsplit(origin)
            hostname = url.hostname or ""
            if origin != f"https://{hostname}":
                return False
            return hostname in {"ozon.ru", "www.ozon.ru", "1688.com", "login.taobao.com"} or hostname.endswith(".1688.com")
        except ValueError:
            return False

    def preflight(self, host: str, origin: str | None, port: int, method: str, path: str) -> bool:
        if not self.allow_host(host, port) or method not in {"GET", "POST"} or origin == "null":
            return False
        if origin is None or _parse_local_authority(origin, _ORIGIN_RE, port) == _parse_local_authority(host, _HOST_RE, port):
            return True
        if self.extension_origin is not None and origin == self.extension_origin:
            return (method == "GET" and path == "/api/session/bridge-token") or self.allowed_collection_path(method, path)
        return self.collection_site(origin) and self.allowed_collection_path(method, path)

    def permits_bridge(self, host: str, port: int, method: str, path: str, token: str) -> bool:
        return self.allow_host(host, port) and self.allowed_collection_path(method, path) and _constant_time_equals(token, self.bridge_token)

    def permits(self, host: str, origin: str | None, port: int, method: str, path: str, token: str) -> bool:
        if not self.preflight(host, origin, port, method, path):
            return False
        if self.collection_site(origin):
            return self.permits_bridge(host, port, method, path, token)
        if self.extension_origin is not None and origin == self.extension_origin:
            return (method == "GET" and path == "/api/session/bridge-token") or self.permits_bridge(host, port, method, path, token)
        if method == "GET":
            return True
        return _constant_time_equals(token, self.admin_token) or self.permits_bridge(host, port, method, path, token)


_SESSION_FETCH = """<script>
(() => {
  const nativeFetch = window.fetch.bind(window);
  let token = '__LISTENER_TOKEN__';
  let refreshing = null;
  function refresh() {
    if (!refreshing) refreshing = nativeFetch('/api/session/admin-token', {
      headers: {'X-Ozon-Client': 'admin'}, cache: 'no-store', redirect: 'error',
    }).then(async response => {
      if (!response.ok) throw new Error('工作台会话已失效，请刷新页面。');
      return (await response.json()).token;
    }).finally(() => { refreshing = null; });
    return refreshing;
  }
  window.fetch = async (input, options = {}) => {
    const request = input instanceof Request ? input : null;
    const url = new URL(request ? request.url : input, location.href);
    const method = String(options.method || (request && request.method) || 'GET').toUpperCase();
    if (url.origin !== location.origin || method !== 'POST') return nativeFetch(input, options);
    const original = new Request(input, options);
    const send = () => {
      const headers = new Headers(original.headers);
      headers.set('X-Ozon-Token', token);
      return nativeFetch(new Request(original.clone(), { headers, redirect: 'error' }));
    };
    let response = await send();
    if (response.status === 403 && response.headers.get('X-Ozon-Challenge') === 'token') {
      token = await refresh();
      response = await send();
    }
    return response;
  };
})();
</script>"""


def inject_session_fetch(page: str, token: str) -> str:
    return page.replace("<head>", "<head>" + _SESSION_FETCH.replace("__LISTENER_TOKEN__", token), 1)
