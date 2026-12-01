"""The handler Claude Code's hooks run (``python -m codoc.claude.hook <event>``, payload on stdin):
keeps the agent epoch and tells the session when hand-offs are queued (docs/architecture.md, 2).

It never raises and always exits 0, since a failing hook blocks the agent, and it reads
published files only, never the workspace."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from subprocess import DEVNULL, Popen
from typing import Any

from codoc.daemon.pidfile import daemon_running
from codoc.workspace import epoch
from codoc.workspace.layout import REALIZE, find_codoc_dir


def queued_ids(codoc_dir: str) -> list[str]:
    """The hand-off ids ``realize.md``'s ``### ⟨d:<id>⟩`` headings name."""
    try:
        text = (Path(codoc_dir) / REALIZE).read_text(encoding="utf-8")
    except OSError:
        return []
    return re.findall(r"^### ⟨d:([^⟩]+)⟩", text, re.M)


def handle_session_start(payload: dict[str, Any], codoc_dir: str) -> None:
    epoch.open_epoch(codoc_dir, payload.get("session_id"))


def handle_user_prompt(payload: dict[str, Any], codoc_dir: str) -> None:
    """Reopen the epoch and announce queued hand-offs; the size noted keeps the
    turn's first tool call from announcing them again as growth."""
    n = len(queued_ids(codoc_dir))
    try:
        epoch.reopen_epoch(codoc_dir, payload.get("session_id"))
        epoch.note_queue_size(codoc_dir, n)
    except Exception:  # noqa: BLE001 (epoch upkeep must never break the turn)
        pass
    if not (Path(codoc_dir) / REALIZE).exists():
        return
    count = f"{n} hand-off(s)" if n else "hand-offs"
    msg = (
        f"codoc: {count} queued in .codoc/realize.md. "
        "Run /codoc:realize to build them: read the file, build each hand-off "
        "(never touching .codoc/), and call codoc_reflect with caused_by=<the "
        "hand-off's d: id> to bind the code. That citation reports the hand-off; never "
        "delete the queue files yourself. It settles when your turn ends."
    )
    out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}
    print(json.dumps(out, ensure_ascii=False))


def handle_pre_tool(payload: dict[str, Any], codoc_dir: str) -> None:
    """Reopen the epoch before the tool writes, so the daemon sees it open no later than the change it defers."""
    epoch.reopen_epoch(codoc_dir, payload.get("session_id"))
    _touch(payload, codoc_dir)


def handle_post_tool(payload: dict[str, Any], codoc_dir: str) -> None:
    """Renew the epoch and announce a grown queue: the person may hand off mid-turn,
    and the next prompt is too late to learn of it."""
    _touch(payload, codoc_dir)
    try:
        n = len(queued_ids(codoc_dir))
        if not epoch.note_queue_size(codoc_dir, n):
            return
    except Exception:  # noqa: BLE001 (a nudge must never break the turn)
        return
    msg = (
        f"codoc: the realize queue grew: {n} hand-off(s) now queued in "
        ".codoc/realize.md (the user handed off or accepted tree edits while you "
        "work). Read the file and build each hand-off, then codoc_reflect with "
        "caused_by=<its d: id>; that reports it. Never delete the queue files. "
        "It settles when your turn ends."
    )
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}},
                     ensure_ascii=False))


def handle_stop(payload: dict[str, Any], codoc_dir: str) -> None:
    """Close the epoch, but first block once when the turn cited some queued hand-offs and not all.

    Otherwise an item built but not reported would stay queued with nothing to say why."""
    if not payload.get("stop_hook_active"):
        queued = queued_ids(codoc_dir)
        cited = set(epoch.read_activity(codoc_dir).get("cited") or [])
        left = [d for d in queued if d not in cited] if cited.intersection(queued) else []
        if left:
            ids = ", ".join(f"d:{d}" for d in left)
            print(json.dumps({"decision": "block", "reason": (
                f"codoc: {len(left)} queued hand-off(s) in .codoc/realize.md have no codoc_reflect "
                f"citing them: {ids}. For each one you built, call codoc_reflect with that id as "
                "caused_by; for one you did not build, say why.")}, ensure_ascii=False))
            return
    _close(payload, codoc_dir)


def handle_session_end(payload: dict[str, Any], codoc_dir: str) -> None:
    """The backstop for exits that skip the stop hook (Esc mid-turn, a closed terminal)."""
    _close(payload, codoc_dir)


def _touch(payload: dict[str, Any], codoc_dir: str) -> None:
    file_path = (payload.get("tool_input") or {}).get("file_path")
    if file_path and epoch.repo_relative(file_path, codoc_dir) is not None:
        epoch.touch_epoch(codoc_dir)


def _close(payload: dict[str, Any], codoc_dir: str) -> None:
    """Close this session's epoch, only if it opened it (a session end can fire after a newer session took over).

    With no daemon nothing settled the turn's writes, so start ``client.settle_closed_epoch`` detached."""
    sid = payload.get("session_id")
    if (epoch.close_epoch(codoc_dir, f"ep-{sid}" if sid else "") and queued_ids(codoc_dir)
            and not daemon_running(codoc_dir)):
        Popen([sys.executable, "-m", "codoc.daemon.client", str(Path(codoc_dir).resolve())],
              stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, start_new_session=True)


_HANDLERS = {
    "session-start": handle_session_start,
    "user-prompt": handle_user_prompt,
    "pre-tool": handle_pre_tool,
    "post-tool": handle_post_tool,
    "stop": handle_stop,
    "session-end": handle_session_end,
}


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    handler = _HANDLERS.get(args[0]) if args else None
    if handler is None:
        return 0                    # no event, or one codoc does not handle
    try:
        payload = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, OSError):
        return 0
    codoc_dir = find_codoc_dir(payload.get("cwd") or os.getcwd())
    if codoc_dir is None:
        return 0                    # not a codoc repository: stay out of the way
    try:
        handler(payload, codoc_dir)
    except Exception:  # noqa: BLE001 (never block the agent)
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
