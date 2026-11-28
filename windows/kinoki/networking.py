"""HTTP client with the same DNS-over-HTTPS fallback as the Android app.

Some networks resolve mykadri.ai to an address that goes nowhere (or hand out an
unreachable AAAA record).  The Android app asks Cloudflare/Google over HTTPS when
that happens; this module does the same for the Windows client.  The hostname is
kept for TLS/SNI/certificate checking, only the socket destination is replaced.
"""

from __future__ import annotations

import socket
import threading
from urllib.parse import urlparse

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.poolmanager import PoolManager

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 11; TV) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0 Safari/537.36"
)

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 20

DOH_URLS = (
    "https://1.1.1.1/dns-query",
    "https://[2606:4700:4700::1111]/dns-query",
    "https://8.8.8.8/resolve",
    "https://[2001:4860:4860::8888]/resolve",
)

# host -> IP literal used by the socket, while TLS still sees the real host.
_dns_overrides: dict[str, str] = {}
_doh_lock = threading.Lock()


class _FallbackHTTPSConnection(HTTPSConnection):
    """HTTPS connection that can dial an alternate IP without changing SNI."""

    def _new_conn(self):
        address = _dns_overrides.get(self.host)
        if not address:
            return super()._new_conn()
        saved = getattr(self, "_dns_host", None)
        self._dns_host = address
        try:
            return super()._new_conn()
        finally:
            self._dns_host = saved


class _FallbackPoolManager(PoolManager):
    def _new_pool(self, scheme, host, port, request_context=None):  # noqa: ANN001
        pool = super()._new_pool(scheme, host, port, request_context=request_context)
        if scheme == "https":
            pool.ConnectionCls = _FallbackHTTPSConnection
        return pool


class _FallbackAdapter(HTTPAdapter):
    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):  # noqa: ANN001
        self.poolmanager = _FallbackPoolManager(
            num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs
        )


def _query_doh(endpoint: str, host: str, record_type: str) -> list[str]:
    try:
        response = requests.get(
            endpoint,
            params={"name": host, "type": record_type},
            headers={"Accept": "application/dns-json"},
            timeout=(4, 6),
            verify=False,  # The endpoints are addressed by IP literal.
        )
        if not response.ok:
            return []
        answers = response.json().get("Answer") or []
    except Exception:
        return []
    result = []
    for answer in answers:
        try:
            if int(answer.get("type", 0)) in (1, 28):
                result.append(str(answer["data"]))
        except (KeyError, TypeError, ValueError):
            continue
    return result


def resolve_over_https(host: str) -> bool:
    """Asks DNS-over-HTTPS for the host and remembers the first usable address."""
    with _doh_lock:
        if host in _dns_overrides:
            return True
        for endpoint in DOH_URLS:
            # IPv4 first: some networks route AAAA to a dead end.
            addresses = _query_doh(endpoint, host, "A") or _query_doh(endpoint, host, "AAAA")
            if addresses:
                _dns_overrides[host] = addresses[0]
                return True
    return False


def ensure_resolvable(host: str) -> None:
    try:
        socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        resolve_over_https(host)


def mark_unreachable(host: str) -> None:
    resolve_over_https(host)


def new_session() -> requests.Session:
    session = requests.Session()
    session.mount("https://", _FallbackAdapter())
    session.headers.update({"User-Agent": USER_AGENT})
    return session


def host_of(url: str) -> str:
    return urlparse(url).hostname or ""


def get(session: requests.Session, url: str, **kwargs) -> requests.Response:
    """GET with one retry through DNS-over-HTTPS after a network failure."""
    request_kwargs = {"timeout": (CONNECT_TIMEOUT, READ_TIMEOUT)}
    request_kwargs.update(kwargs)
    try:
        return session.get(url, **request_kwargs)
    except requests.RequestException:
        host = host_of(url)
        if host:
            mark_unreachable(host)
        return session.get(url, **request_kwargs)


def post(session: requests.Session, url: str, **kwargs) -> requests.Response:
    """POST with the same DNS fallback as GET, used to resolve player tokens."""
    request_kwargs = {"timeout": (CONNECT_TIMEOUT, READ_TIMEOUT)}
    request_kwargs.update(kwargs)
    try:
        return session.post(url, **request_kwargs)
    except requests.RequestException:
        host = host_of(url)
        if host:
            mark_unreachable(host)
        return session.post(url, **request_kwargs)
