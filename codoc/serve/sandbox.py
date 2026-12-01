"""The sandbox policy for a realize run the hub starts, as pure functions. The run uses the
maintainer's keys, so its tools and files are enforced in code, not asked for in the prompt.

No Bash. Every path a tool names stays inside the worktree (a Read of ``~/.config/gh/hosts.yml``
is one hop from the token that opens the PR). Reads refuse secret-looking paths. Edits go
only to the directive's bound files and never to the denylist, the paths a malicious
suggestion would use to persist past review (CI, hook and MCP registration, manifests)."""
from __future__ import annotations

import fnmatch
import os

# No Bash. WebFetch is allowed only through the Consult gate (``realize_agent``).
ALLOWED_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep")

_DENY_EDIT_DIRS = (".github", ".claude", ".codoc")
_DENY_EDIT_FILES = frozenset({
    ".mcp.json", "pyproject.toml", "setup.py", "setup.cfg",
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "poetry.lock", "uv.lock", "Cargo.lock", "Gemfile.lock",
    # Run on someone else's machine after review, or decide what the build installs.
    "conftest.py", "noxfile.py", "tox.ini", "Makefile", "Dockerfile",
    ".pre-commit-config.yaml", ".gitlab-ci.yml", ".gitmodules", ".gitattributes",
    ".npmrc", ".yarnrc", ".yarnrc.yml", "requirements.txt", "requirements-dev.txt",
})

# Names secrets have, not substrings (`tokenizer.py` must stay readable). This list is for
# the repo's own secrets; ``under_root`` keeps the machine's out of reach.
_SECRET_GLOBS = (".env", ".env.*", "*.pem", "*.key", "*.keystore", "id_rsa", "id_ed25519",
                 "hosts.yml", ".netrc", ".npmrc", ".pypirc", ".pgpass", ".htpasswd",
                 "credentials", "credentials.*", "secrets", "secrets.*", "*.secrets",
                 "token", "token.*", "*.token", "*.jks", "*.p12", "service-account*.json")
# `.codoc` holds the token caches; `codoc` without the dot is source the agent may edit.
_SECRET_DIRS = (".codoc",)


def _segments(path: str) -> list[str]:
    return [s for s in str(path).replace("\\", "/").split("/") if s and s != "."]


def _posix(path: str, root: str | None = None) -> str:
    """Repo-relative, as the scope names it; the agent's tools send absolute paths, so ``root`` is stripped."""
    segs = _segments(path)
    if root:
        r = _segments(root)
        if segs[:len(r)] == r:
            segs = segs[len(r):]
    return "/".join(segs)


def _static_prefix(pattern: str) -> str:
    """The directory a glob is certainly rooted at: ``/Users/*/.ssh/*`` asks about ``/Users``."""
    head = pattern.split("*")[0].split("?")[0].split("[")[0]
    return head if head.endswith("/") else head.rsplit("/", 1)[0] + "/"


def under_root(path: str, root: str | None) -> bool:
    """Whether ``path`` resolves inside ``root``, symlinks followed; nothing is inside no root."""
    if not root or not path:
        return False
    try:
        base = os.path.realpath(root)
        target = os.path.realpath(path if os.path.isabs(path) else os.path.join(base, path))
    except (OSError, ValueError):
        return False
    return target == base or target.startswith(base + os.sep)


def is_secret_path(path: str, root: str | None = None) -> bool:
    """Whether ``path`` looks like a secret. Repo-relative: the worktree itself sits under ``.codoc/``."""
    segs = _segments(_posix(path, root))
    base = segs[-1].lower() if segs else ""
    if any(fnmatch.fnmatch(base, g) for g in _SECRET_GLOBS):
        return True
    return any(d in segs for d in _SECRET_DIRS)  # exact segment, dots kept


def is_denied_edit(path: str, root: str | None = None) -> bool:
    """Whether ``path`` is never editable: CI, settings, manifests, secrets."""
    segs = _segments(_posix(path, root))
    base = segs[-1] if segs else ""
    if base in _DENY_EDIT_FILES:
        return True
    if any(d in segs for d in _DENY_EDIT_DIRS):  # exact segment, dots kept
        return True
    return is_secret_path(path, root)


def edit_allowed(path: str, scope: list[str] | None = None, root: str | None = None) -> bool:
    """Whether the agent may Edit/Write ``path``: not denied, and one of ``scope``, the feature's bound files."""
    if is_denied_edit(path, root):
        return False
    return _posix(path, root) in {_posix(s) for s in (scope or ())}


def out_of_scope_changes(changed: list[str], scope: list[str] | None = None, root: str | None = None) -> list[str]:
    """Post-run gate: changed files outside what was permitted; any fails the PR."""
    return [c for c in changed if not edit_allowed(c, scope, root)]


def can_use_tool(tool_name: str, tool_input: dict | None, *,
                 scope: list[str] | None = None, root: str | None = None) -> tuple[bool, str]:
    """The PreToolUse/canUseTool decision: (allowed, reason)."""
    if tool_name not in ALLOWED_TOOLS:
        return False, f"tool '{tool_name}' is not permitted for remote-originated realization"
    target = ""
    if tool_input:
        # A Glob pattern naming a place (absolute, or climbing with `..`) lists names anywhere:
        # check its static prefix. A Grep's `pattern` is a regex, not a path.
        target = tool_input.get("file_path") or tool_input.get("path") or ""
        if not target and tool_name == "Glob":
            pat = str(tool_input.get("pattern") or "")
            if pat.startswith("/") or pat.startswith("~") or pat.startswith("../") or "/../" in pat:
                target = _static_prefix(pat)
    # A tool that names no path runs from the worktree, the boundary itself.
    if target and not under_root(target, root):
        return False, f"{tool_name} outside the worktree is not permitted"
    # Grep returns lines and Glob names, so they refuse the secrets Read refuses.
    if tool_name in ("Read", "Grep", "Glob"):
        if target and is_secret_path(target, root):
            return False, "reading secrets is not permitted"
        return True, ""
    if tool_name in ("Edit", "Write"):
        if not edit_allowed(target, scope, root):
            return False, f"editing {target!r} is out of the directive's scope"
    return True, ""


def tool_policy(scope: list[str] | None = None, root: str | None = None):
    """A scope-bound ``can_use_tool`` for the SDK hook."""
    def predicate(tool_name: str, tool_input: dict | None) -> tuple[bool, str]:
        return can_use_tool(tool_name, tool_input, scope=scope, root=root)

    return predicate
