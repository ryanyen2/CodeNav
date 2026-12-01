"""Run the realize queue through the Claude Agent SDK, printing one line per agent action
and keeping the agent epoch and the realizing lease alive from its tool calls.

The SDK import is guarded and messages are duck-typed, so tests need no SDK."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from codoc.claude import autorealize
from codoc.daemon.publish import renew_realizing
from codoc.workspace.epoch import close_epoch, reopen_epoch, repo_relative, touch_epoch
from codoc.workspace.layout import CODOC_DIR, REALIZE

Printer = Callable[[str], None]

_WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
_READ_TOOLS = frozenset({"Read"})
_QUIET_TOOLS = frozenset({"TodoWrite", "Task", "Glob", "Grep", "AskUserQuestion"})

# Well under the lease, so a long directive never lets it lapse; coarse, so status.json is not rewritten per call.
_HEARTBEAT_INTERVAL_SECONDS = 60.0


def sdk_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("claude_agent_sdk") is not None


def resolve_engine(engine: str) -> str:
    """``auto`` → ``sdk`` when claude-agent-sdk is importable, else ``cli``."""
    if engine == "auto":
        return "sdk" if sdk_available() else "cli"
    return engine


def _dim(s: str, tty: bool) -> str:
    return f"\x1b[2m{s}\x1b[0m" if tty else s


class RealizeMonitor:
    """Streamed agent events to one terminal line each, plus the epoch and lease signals."""

    def __init__(self, root_dir: str, codoc_dir: str, *,
                 printer: Printer = print, tty: bool | None = None) -> None:
        self.root_dir = str(root_dir)
        self.codoc_dir = str(codoc_dir)
        self.printer = printer
        self.tty = sys.stdout.isatty() if tty is None else tty
        self.writes: set[str] = set()
        self.reflections = 0
        self.errored = False
        self.result_text = ""
        self.cost: float | None = None
        self._started = time.monotonic()
        self._last_heartbeat = 0.0
        # The pass's own epoch id, so only this pass closes it, and no other session's stop.
        self.session = f"realize-{os.getpid()}"

    def _line(self, glyph: str, verb: str, detail: str, *, quiet: bool = False) -> None:
        text = f"  {glyph} {verb:<8}{detail}"
        self.printer(_dim(text, self.tty) if quiet else text)

    def _maybe_heartbeat(self) -> None:
        """Renew a held realizing lease, at most once per ``_HEARTBEAT_INTERVAL_SECONDS``."""
        now = time.monotonic()
        if now - self._last_heartbeat < _HEARTBEAT_INTERVAL_SECONDS:
            return
        self._last_heartbeat = now
        try:
            renew_realizing(self.codoc_dir)
        except Exception:  # noqa: BLE001 (the heartbeat is advisory, never break realize)
            pass

    def _record_touch(self) -> None:
        """Open the epoch and renew it, as the pre-tool hook does: a tool-use block arrives before the tool writes."""
        try:
            reopen_epoch(self.codoc_dir, self.session)
            touch_epoch(self.codoc_dir)
        except Exception:  # noqa: BLE001 (signals never break the run)
            pass

    def on_tool_use(self, name: str, tool_input: dict | None) -> None:
        tool_input = tool_input or {}
        self._maybe_heartbeat()          # any tool call, quiet ones included, shows the pass is alive
        if name in _QUIET_TOOLS:
            return

        if name in _WRITE_TOOLS or name in _READ_TOOLS:
            path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
            rel = repo_relative(path, self.codoc_dir)
            if rel is None:
                return
            self._record_touch()
            if name in _WRITE_TOOLS:
                self.writes.add(rel)
                self._line("●", "edit", rel)
            else:
                self._line("◦", "read", rel, quiet=True)
            return

        if name.startswith("mcp__codoc__"):
            self.reflections += 1
            caused = tool_input.get("caused_by") or ""
            tail = f"  ⟨{caused}⟩" if caused else ""
            self._line("⊙", "reflect", name.removeprefix("mcp__codoc__") + tail)
            return

        if name == "WebFetch":
            self._line("⇣", "fetch", tool_input.get("url") or "")
            return

        if name == "Bash":
            desc = tool_input.get("description") or (tool_input.get("command") or "")[:60]
            self._line("$", "run", desc, quiet=True)
            return

    def handle_message(self, msg: Any) -> None:
        """Duck-typed: a tool-use block has ``name`` and ``input``; ResultMessage carries the outcome."""
        content = getattr(msg, "content", None)
        if isinstance(content, list):
            for block in content:
                name = getattr(block, "name", None)
                if isinstance(name, str):
                    inp = getattr(block, "input", None)
                    self.on_tool_use(name, inp if isinstance(inp, dict) else {})
        if type(msg).__name__ == "ResultMessage":
            self.errored = bool(getattr(msg, "is_error", False))
            self.result_text = str(getattr(msg, "result", "") or "")
            self.cost = getattr(msg, "total_cost_usd", None)

    def summary(self) -> str:
        done = f"{len(self.writes)} file(s) written · {self.reflections} reflection(s)"
        return autorealize.summary(not self.errored, time.monotonic() - self._started, self.cost,
                                   self.result_text if self.errored else done)


async def consume_stream(monitor: RealizeMonitor, stream: Any) -> None:
    """Drain the SDK stream into the monitor; an exception mid-stream marks the run failed."""
    try:
        async for msg in stream:
            monitor.handle_message(msg)
    except Exception as exc:  # noqa: BLE001 (the queue file survives; report it)
        monitor.errored = True
        monitor.result_text = monitor.result_text or f"{type(exc).__name__}: {exc}"


async def _run(root_dir: str, codoc_dir: str, *, permission_mode: str,
               printer: Printer) -> int:
    from claude_agent_sdk import ClaudeAgentOptions, query

    options = ClaudeAgentOptions(
        cwd=root_dir,
        permission_mode=permission_mode,
        # The SDK loads no filesystem settings unless asked: the MCP server, hooks and command live there.
        setting_sources=["user", "project", "local"],
    )

    monitor = RealizeMonitor(root_dir, codoc_dir, printer=printer)
    printer("codoc realize · /codoc:realize · claude-agent-sdk")
    try:
        await consume_stream(monitor, query(prompt="/codoc:realize", options=options))
    except Exception:  # noqa: BLE001 (a synchronous raise from query(): invalid options, auth)
        monitor.errored = True
    close_epoch(codoc_dir, f"ep-{monitor.session}")    # the pass's own epoch, when no hook opened one
    printer(monitor.summary())
    return 1 if monitor.errored else 0


def run_sdk_realize(root_dir: str, *, permission_mode: str = "acceptEdits", printer: Printer = print) -> int:
    """Build the queued ``realize.md`` through the SDK; exit code 0 ok, 1 failed, 2 unavailable."""
    import asyncio

    codoc = str(Path(root_dir) / CODOC_DIR)
    if not (Path(codoc) / REALIZE).exists():
        printer("codoc realize · nothing queued (.codoc/realize.md absent)")
        return 0
    if not sdk_available():
        printer("codoc realize · claude-agent-sdk not installed "
                "(pip install 'codoc[sdk]'). The caller decides whether to fall back.")
        return 2
    return asyncio.run(_run(root_dir, codoc, permission_mode=permission_mode,
                            printer=printer))


def main(argv: list[str] | None = None) -> int:
    """``python -m codoc.claude.sdk_realize [<root> [<permission mode>]]``."""
    args = list(sys.argv[1:] if argv is None else argv)
    root = args[0] if args else "."
    code = run_sdk_realize(root, permission_mode=args[1] if len(args) > 1 else "acceptEdits")
    return autorealize.record_end(Path(root) / CODOC_DIR, code)


if __name__ == "__main__":
    raise SystemExit(main())
