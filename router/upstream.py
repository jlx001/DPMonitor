"""Upstream endpoint parsing — no vendor host is hardcoded here.

A base URL carries scheme, host, port and an optional path prefix, so a
relay such as ``https://relay.example.com/api/v1`` works the same way as
``https://api.deepseek.com``.
"""
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_BALANCE_PATH = "/user/balance"
DEFAULT_PLATFORM_BASE_URL = "https://platform.deepseek.com/api/v0"
DEFAULT_PROVIDER_NAME = "deepseek"


@dataclass(frozen=True)
class Endpoint:
    """One resolvable upstream target."""

    scheme: str
    host: str
    port: int
    base_path: str = ""

    @property
    def key(self):
        return (self.scheme, self.host, self.port)

    def describe(self):
        port = "" if (self.scheme, self.port) in (
            ("https", 443), ("http", 80)) else ":{}".format(self.port)
        return "{}://{}{}{}".format(
            self.scheme, self.host, port, self.base_path)


def parse_base_url(base_url) -> Endpoint:
    """Turn a configured base URL into an endpoint.

    Accepts a bare host (``api.deepseek.com``) and adds https implicitly.
    Raises ValueError for anything the gateway could not connect to.
    """
    text = str(base_url or "").strip()
    if not text:
        raise ValueError("empty base url")
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("unsupported scheme: {}".format(scheme))
    host = parts.hostname
    if not host:
        raise ValueError("missing host in base url")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("invalid port in base url")
    if port is None:
        port = 443 if scheme == "https" else 80
    base_path = (parts.path or "").rstrip("/")
    return Endpoint(scheme=scheme, host=host, port=int(port),
                    base_path=base_path)


def join_path(base_path: str, request_path: str) -> str:
    """Prefix an inbound request path with the endpoint's own path."""
    path = request_path or "/"
    if not path.startswith("/"):
        path = "/" + path
    prefix = (base_path or "").rstrip("/")
    if prefix:
        return prefix + path
    return path


def normalize_base_url(base_url, fallback=DEFAULT_BASE_URL) -> str:
    """Return a stored form without a trailing slash; blank falls back."""
    text = str(base_url or "").strip()
    if not text:
        text = fallback
    if "://" not in text:
        text = "https://" + text
    parse_base_url(text)  # validate early so bad input never reaches a request
    return text.rstrip("/")


def join_url(base_url, path, fallback_base=DEFAULT_BASE_URL,
             fallback_path=DEFAULT_BALANCE_PATH) -> str:
    """Absolute URL for a one-shot request (balance query, platform API)."""
    base = normalize_base_url(base_url, fallback=fallback_base)
    suffix = str(path or fallback_path).strip()
    if not suffix.startswith("/"):
        suffix = "/" + suffix
    return base + suffix
