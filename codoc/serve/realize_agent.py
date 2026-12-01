"""The sandboxed agent that builds a hand-off on the hub: the ``sandbox`` and ``consult``
policies run as the Agent SDK's PreToolUse hook, with no shell and every GitHub token
scrubbed from its environment. When the sandbox cannot be installed nothing runs; there
is never an unsandboxed fallback."""
from __future__ import annotations

import os
import subprocess
from typing import Callable

from codoc.llm.prompt import load_prompt
from codoc.serve import sandbox
from codoc.serve.consult import consult_url_allowed

# WebFetch is not in sandbox.ALLOWED_TOOLS: it goes through the consult gate below.
HUB_ALLOWED_TOOLS = (*sandbox.ALLOWED_TOOLS, "WebFetch")
# Named so the model is never offered them (the hook refuses them anyway). `Task` is the
# subagent tool's name in an older `claude` CLI.
DENIED_TOOLS = ("Bash", "BashOutput", "KillShell", "Agent", "Task", "NotebookEdit", "TodoWrite",
                "WebSearch", "SlashCommand", "ExitPlanMode")


def realize_tool_policy(scope, *, consult_allowlist, resolve, root=None) -> Callable[[str, dict | None], "tuple[bool, str]"]:
    """(allowed, reason) for one tool call: the sandbox policy plus the consult gate.

    The single enforcement point for a remote run; ``root`` is the worktree the agent runs in."""
    base = sandbox.tool_policy(scope, root)

    def predicate(tool_name: str, tool_input: dict | None) -> "tuple[bool, str]":
        if tool_name == "WebFetch":
            url = (tool_input or {}).get("url") or ""
            ok, reason = consult_url_allowed(url, consult_allowlist, resolve=resolve)
            return (True, "") if ok else (False, f"consult blocked: {reason}")
        return base(tool_name, tool_input)

    return predicate


def consult_allowlist_from_env() -> frozenset:
    """``CODOC_CONSULT_ALLOWLIST``'s hosts; empty by default, which denies every WebFetch."""
    raw = os.environ.get("CODOC_CONSULT_ALLOWLIST", "")
    return frozenset(h.strip().lower() for h in raw.split(",") if h.strip())


_GH_TOKEN_KEYS = ("CODOC_GITHUB_TOKEN", "CODOC_GITHUB_CLIENT_SECRET", "GITHUB_TOKEN", "GH_TOKEN",
                  "GITHUB_APP_PRIVATE_KEY")


def changed_files(worktree_path: str) -> list[str]:
    """Repo-relative paths ``git status --porcelain`` reports in ``worktree_path``."""
    out = subprocess.run(["git", "status", "--porcelain"], cwd=worktree_path, capture_output=True, text=True,
                         check=False).stdout or ""
    files: list[str] = []
    for line in out.splitlines():
        line = line.rstrip("\n")
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:  # a rename: "old -> new"; take the destination
            path = path.split(" -> ", 1)[1]
        files.append(path.strip().strip('"'))
    return files


def reading_a_handoff() -> str:
    """The "Reading a hand-off" section of realize.txt, the only part of it the hub's agent sees."""
    t = load_prompt("realize")
    start = t.index("## Reading a hand-off")
    return t[start:t.index("\n## ", start)].strip()


def build_directive_prompt(directive: dict, scope) -> str:
    """How to read a hand-off, the directive, and the files it may edit (the tool policy enforces the same)."""
    text = (directive.get("text") or "").strip() or "Implement the requested change."
    lines = [reading_a_handoff(), "", "## Hand-off", "", text, ""]
    if scope:
        lines.append("Edit only these files: " + ", ".join(scope) + ".")
    lines.append("You may not run shell commands, read secrets, or edit CI/settings/"
                 "manifest files; those tools are blocked.")
    return "\n".join(lines)


def make_sandboxed_agent():
    """An ``agent(directive, worktree_path, scope)`` for ``worker.realize_one``, returning the files it changed.

    Fail-safe: when the sandbox cannot be enforced it returns None, never an unsandboxed
    run and never ``[]``, which reads as "ran, changed nothing" and would refuse every hand-off."""
    allowlist = consult_allowlist_from_env()

    def agent(directive: dict, worktree_path: str, scope=None) -> list[str] | None:
        policy = realize_tool_policy(scope, consult_allowlist=allowlist, resolve=_default_resolve, root=worktree_path)
        ran = _run_sandboxed_sdk(
            prompt=build_directive_prompt(directive, scope),
            worktree_path=worktree_path,
            policy=policy,
        )
        if not ran:
            return None  # fail-safe: the sandbox is not enforceable, so nothing ran
        return changed_files(worktree_path)

    return agent


def _default_resolve(host: str) -> list[str]:
    import socket

    return [ai[4][0] for ai in socket.getaddrinfo(host, None)]


def _run_sandboxed_sdk(*, prompt: str, worktree_path: str, policy) -> bool:
    """Run one directive with the sandbox as a PreToolUse hook; False when it could not be installed.

    A hook, not ``can_use_tool``: an ``allowed_tools`` entry auto-approves its tool before
    the permission callback runs, and ``allowed_tools`` stays so a headless run never prompts."""
    try:
        from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, query
    except Exception:  # noqa: BLE001 (SDK not installed → cannot sandbox → refuse)
        return False

    async def can_use_tool(tool_name, tool_input, *_a, **_k):
        allowed, reason = policy(tool_name, tool_input if isinstance(tool_input, dict) else {})
        return _permission_result(allowed, reason)

    async def pre_tool_use(payload, _tool_use_id, _ctx):
        name = (payload or {}).get("tool_name", "")
        got = (payload or {}).get("tool_input")
        allowed, reason = policy(name, got if isinstance(got, dict) else {})
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow" if allowed else "deny",
            "permissionDecisionReason": reason or "permitted by the codoc realize sandbox",
        }}

    try:
        options = ClaudeAgentOptions(
            cwd=worktree_path,
            allowed_tools=list(HUB_ALLOWED_TOOLS),
            disallowed_tools=list(DENIED_TOOLS),
            permission_mode="default",
            can_use_tool=can_use_tool,        # for a build whose hooks do not fire
            hooks={"PreToolUse": [HookMatcher(hooks=[pre_tool_use])]},
        )
    except TypeError:            # this SDK build takes no hook: refuse rather than run unsandboxed
        return False
    if not getattr(options, "hooks", None):
        return False

    import asyncio

    async def _drive() -> None:
        async for _msg in query(prompt=prompt, options=options):
            pass

    # Scrub GitHub credentials from the env the agent inherits, so it cannot push as the
    # maintainer; restored after, for the worker's own `gh` calls.
    saved = {k: os.environ.pop(k) for k in _GH_TOKEN_KEYS if k in os.environ}
    try:
        asyncio.run(_drive())
    except Exception:  # noqa: BLE001 (a failed run leaves no changes or partial ones,
        pass           # and the post-run out-of-scope gate and git diff still decide the PR)
    finally:
        os.environ.update(saved)
    return True


def _permission_result(allowed: bool, reason: str):
    """(allowed, reason) as the installed SDK's permission result, else a duck-typed one."""
    try:
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        return PermissionResultAllow() if allowed else PermissionResultDeny(message=reason)
    except Exception:  # noqa: BLE001 (older/newer SDK: return a duck-typed decision)
        class _Result:
            def __init__(self, allow: bool, message: str):
                self.allow = allow
                self.behavior = "allow" if allow else "deny"
                self.message = message

            def __bool__(self):
                return self.allow

        return _Result(allowed, reason)
