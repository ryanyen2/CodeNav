"""Expose the hub over a Cloudflare tunnel: outbound only, so no inbound port and no public
IP. The tunnel and its Access policy are configured outside codoc (docs/serve-deployment.md);
the hub still checks the GitHub session and collaborator permission itself (``auth.py``)."""
from __future__ import annotations

import subprocess


def cloudflared_command(port: int, *, config: str | None = None) -> list[str]:
    """``cloudflared`` argv forwarding only the hub's port on 127.0.0.1.

    With a named-tunnel ``config`` (gated by Access) it runs ``tunnel run``; without one a
    quick ``--url`` tunnel, dev only: it has no Access policy."""
    if config:
        return ["cloudflared", "tunnel", "--config", config, "run"]
    return ["cloudflared", "tunnel", "--url", f"http://127.0.0.1:{port}"]


def launch_tunnel(port: int, *, config: str | None = None) -> subprocess.Popen:
    """Spawn ``cloudflared`` alongside the hub; the caller terminates it."""
    return subprocess.Popen(cloudflared_command(port, config=config))
