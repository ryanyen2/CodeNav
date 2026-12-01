"""The agent epoch, ``.codoc/activity.json`` (docs/concurrency.md, A submission's path): while an
agent's turn is open the daemon defers reflecting; when it closes, one pass covers everything changed since.

Schema (version 1)::

    {"version": 1,
     "epoch": {"id": "ep-<session_id>", "open": true, "started_at": "<iso>", "ended_at": null},
     "cited": ["s-3f9a:12"],     # hand-offs this turn's MCP calls cited; reset when the epoch opens
     "realize_seen": 2,          # realize-queue size the hooks last announced
     "reflected": "<iso>"}       # ended_at of the last close a daemon reflected

``open`` is a lease, not a flag: a hard-killed session never clears it, so it counts only while the file
keeps being written (``epoch_alive``). Every write is a read-modify-write under one lock. The file is not
intent and is safe to delete.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timezone
from pathlib import Path

from codoc.workspace.layout import ACTIVITY, locked, read_json, write_json

# Hooks renew the file only on tool calls that name a file, so a live session in a long Bash or
# inference stretch is silent for minutes; the lease has to outlast that.
EPOCH_STALE_SECONDS = 900


def activity_path(codoc_dir: str | Path) -> Path:
    return Path(codoc_dir) / ACTIVITY


def _lock(codoc_dir: str | Path):
    return locked(Path(codoc_dir) / (ACTIVITY + ".lock"), timeout=5)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fresh(session_id: str | None) -> dict:
    return {"version": 1,
            "epoch": {"id": f"ep-{session_id or int(_time.time())}", "open": True, "started_at": _now_iso(),
                      "ended_at": None},
            "cited": []}


def read_activity(codoc_dir: str | Path) -> dict:
    """The parsed activity.json, or a closed empty epoch when absent or corrupt."""
    data = read_json(activity_path(codoc_dir))
    if isinstance(data, dict):
        return data
    return {"version": 1, "epoch": {"id": "", "open": False, "started_at": None, "ended_at": None}}


def epoch_age(codoc_dir: str | Path, now: float | None = None) -> float:
    """Seconds since activity.json was last written; infinite when it is absent."""
    try:
        mtime = activity_path(codoc_dir).stat().st_mtime
    except OSError:
        return float("inf")
    return (_time.time() if now is None else now) - mtime


def epoch_alive(codoc_dir: str | Path, *, now: float | None = None) -> bool:
    """``epoch.open`` and written within ``EPOCH_STALE_SECONDS``."""
    return bool((read_activity(codoc_dir).get("epoch") or {}).get("open")) \
        and epoch_age(codoc_dir, now) <= EPOCH_STALE_SECONDS


def repo_relative(path: str, codoc_dir: str | Path) -> str | None:
    """``path`` relative to the repository ``codoc_dir`` belongs to; None outside it."""
    try:
        return str(Path(path).resolve().relative_to(Path(codoc_dir).resolve().parent))
    except ValueError:
        return None


def write_activity(codoc_dir: str | Path, data: dict) -> None:
    with _lock(codoc_dir):
        write_json(activity_path(codoc_dir), data)


def open_epoch(codoc_dir: str | Path, session_id: str | None) -> None:
    """A session starts: a new open epoch replaces whatever was there."""
    write_activity(codoc_dir, _fresh(session_id))


def reopen_epoch(codoc_dir: str | Path, session_id: str | None) -> None:
    """A turn starts: reopen this session's closed epoch (any closed one when no session is named) with
    nothing cited; another session's or a missing epoch is replaced, so every epoch has an id. An open
    epoch is left alone."""
    with _lock(codoc_dir):
        data = read_activity(codoc_dir)
        ep = data.get("epoch") or {}
        if ep.get("open"):
            return
        mine = f"ep-{session_id}" if session_id else ""
        if ep.get("id") and ep["id"] == (mine or ep["id"]):
            data["epoch"] = {**ep, "open": True, "ended_at": None, "started_at": ep.get("started_at") or _now_iso()}
            data["cited"] = []
        else:
            data = _fresh(session_id)
        write_json(activity_path(codoc_dir), data)


def touch_epoch(codoc_dir: str | Path) -> None:
    """Renew the lease by rewriting the file as it is."""
    with _lock(codoc_dir):
        write_json(activity_path(codoc_dir), read_activity(codoc_dir))


def note_cited(codoc_dir: str | Path, handoff: str) -> None:
    """Record on the open epoch that this turn cited ``handoff``, for the Stop hook."""
    with _lock(codoc_dir):
        data = read_activity(codoc_dir)
        cited = list(data.get("cited") or [])
        if (data.get("epoch") or {}).get("open") and handoff not in cited:
            write_json(activity_path(codoc_dir), {**data, "cited": [*cited, handoff]})


def note_queue_size(codoc_dir: str | Path, n: int) -> bool:
    """Record that the session knows the realize queue holds ``n``; True when the queue grew. A drained
    queue is recorded smaller, so a hand-off added after it is announced."""
    with _lock(codoc_dir):
        data = read_activity(codoc_dir)
        seen = int(data.get("realize_seen") or 0)
        if n != seen:
            write_json(activity_path(codoc_dir), {**data, "realize_seen": n})
        return n > seen


def note_reflected(codoc_dir: str | Path, ended_at: str) -> None:
    """Record that a daemon reflected the close ``ended_at``, only if it is still the file's close, so the
    write does not renew a reopened turn's lease."""
    with _lock(codoc_dir):
        data = read_activity(codoc_dir)
        if ended_at and (data.get("epoch") or {}).get("ended_at") == ended_at:
            write_json(activity_path(codoc_dir), {**data, "reflected": ended_at})


def close_epoch(codoc_dir: str | Path, expected_id: str, *,
                now: float | None = None, stale_after: float | None = None) -> bool:
    """Close the open epoch; True iff it closed one.

    Nothing changes when the file names another epoch than ``expected_id`` (a newer session took the slot;
    empty matches any) or, with ``stale_after``, when it was written more recently. All checks run under
    the lock so a lagging close never overwrites a session start. Never raises: closing is best-effort.
    """
    try:
        with _lock(codoc_dir):
            data = read_activity(codoc_dir)
            ep = data.get("epoch") or {}
            if expected_id and ep.get("id") != expected_id:
                return False
            if stale_after is not None and epoch_age(codoc_dir, now) <= stale_after:
                return False
            if not ep.get("open"):
                return False
            data["epoch"] = {**ep, "open": False, "ended_at": _now_iso()}
            write_json(activity_path(codoc_dir), data)
            return True
    except Exception:  # noqa: BLE001 (closing is best-effort; never break the caller)
        return False
