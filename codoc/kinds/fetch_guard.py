"""The SSRF-guarded fetch a kind's ``lift`` uses, and the address test every outbound fetch shares.

It runs only in the maintainer's daemon, never for the hub, so the DNS check-then-connect
(TOCTOU) gap is accepted; pin the connection to the checked IP before using it for untrusted input.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_MAX_REDIRECTS = 5
_DEFAULT_MAX_BYTES = 2_000_000
_DEFAULT_TIMEOUT = 8.0
_USER_AGENT = "codoc-block-fetch/1.0"
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def blocked_ip(ip: str) -> bool:
    """Whether a fetch must not reach ``ip``: anything not a public, routable host, or unparsable."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    if (addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_multicast or addr.is_reserved or addr.is_unspecified):
        return True
    return addr.version == 4 and addr in _CGNAT


def _host_is_safe(hostname: str) -> bool:
    """Every resolved address, not the name: a public name may resolve to an internal host."""
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError:
        return False
    if not infos:
        return False
    return all(not blocked_ip(info[4][0]) for info in infos)


def _url_is_safe(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.hostname:
        return False
    return _host_is_safe(parsed.hostname)


def safe_get(
    url: str,
    *,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    timeout: float = _DEFAULT_TIMEOUT,
) -> bytes | None:
    """Up to ``max_bytes`` of ``url``'s body, or None when it (or a redirect hop, each re-checked)
    fails the guard, times out or errors, or ``httpx`` (the ``media`` extra) is missing."""
    try:
        import httpx
    except ImportError:
        return None

    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        if not _url_is_safe(current):
            return None
        try:
            with httpx.Client(
                follow_redirects=False, timeout=timeout,
                headers={"User-Agent": _USER_AGENT},
            ) as client:
                with client.stream("GET", current) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            return None
                        current = str(httpx.URL(current).join(location))
                        continue
                    if resp.status_code >= 400:
                        return None
                    chunks = bytearray()
                    for chunk in resp.iter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) >= max_bytes:
                            break
                    return bytes(chunks[:max_bytes])
        except httpx.HTTPError:
            return None
    return None  # too many redirect hops
