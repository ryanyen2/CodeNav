"""The Consult-URL gate for a realize run the hub starts.

Anyone with suggest access may have written a feature's links, so a fetch needs https, a
host in the allowlist (empty by default) and only public resolved IPs: no loopback,
link-local/metadata, RFC1918, CGNAT or reserved range. The caller must also disable
redirects or re-validate each hop."""
from __future__ import annotations

from urllib.parse import urlparse

from codoc.kinds.fetch_guard import blocked_ip


def consult_url_allowed(url: str, allowlist, *, resolve) -> tuple[bool, str]:
    """(allowed, reason) for fetching ``url``; every IP ``resolve(host)`` returns must be public."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False, "unparseable url"
    if parsed.scheme != "https":
        return False, "only https is permitted"
    host = parsed.hostname
    if not host:
        return False, "missing host"
    if host not in set(allowlist or ()):
        return False, "host is not in the consult allowlist"
    try:
        ips = list(resolve(host))
    except Exception:
        return False, "dns resolution failed"
    if not ips:
        return False, "host did not resolve"
    for ip in ips:
        if blocked_ip(ip):
            return False, f"host resolves to a blocked address ({ip})"
    return True, ""
