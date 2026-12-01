"""What git knows: the commit and branch at HEAD, the hand-offs new commits name, and what recent
commits said about a file (a model asked for a reason with only code in front of it invents one).
Everything fails soft to ``""`` or ``[]``."""
from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

_GIT_TIMEOUT_S = 5


def _git(root_dir: str | Path, *args: str) -> str:
    """One git invocation, or ``""`` for any failure: the daemon's batch and settle call it. Every exception
    is caught, since a wrapped ``Popen`` raises ``AttributeError`` and a decoding failure neither."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root_dir), *args],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, errors="replace",
        )
    except Exception:  # noqa: BLE001 (advisory read; see the docstring)
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def head(root_dir: str | Path) -> tuple[str, str]:
    """The sha at ``HEAD`` and its branch (``""`` when detached), from one git call so a checkout cannot
    pair one commit with another branch; both ``""`` without a commit."""
    sha, _, branch = _git(root_dir, "rev-parse", "HEAD", "--abbrev-ref", "HEAD").partition("\n")
    # Some git versions print an unborn branch's ref name back instead of failing.
    if len(sha) == 40 and all(c in "0123456789abcdef" for c in sha):
        return sha, "" if branch == "HEAD" else branch
    return "", ""


def head_sha(root_dir: str | Path) -> str:
    """The commit at ``HEAD``, or ``""``."""
    return head(root_dir)[0]


# The hand-off a commit realizes, and the branch its pull request targets: the hub worker writes both.
HANDOFF_TRAILER = "Codoc-Handoff"
BASE_TRAILER = "Codoc-Base"


def handoffs_landed(root_dir: str | Path, old: str, new: str, branch: str) -> frozenset[str]:
    """The ``Codoc-Handoff`` ids named by commits in ``old..new`` whose ``Codoc-Base`` is ``branch``, so
    reaching the base counts a commit and checking out the pull request's own branch does not."""
    if not old or not new or not branch:
        return frozenset()
    out = _git(root_dir, "log", f"--format=%x1e%(trailers:key={HANDOFF_TRAILER},key={BASE_TRAILER})", f"{old}..{new}")
    found: set[str] = set()
    for commit in out.split("\x1e"):
        pairs = [(k.strip().lower(), v.strip()) for k, _, v in (line.partition(":") for line in commit.splitlines())]
        if (BASE_TRAILER.lower(), branch) in pairs:
            found.update(v for k, v in pairs if k == HANDOFF_TRAILER.lower() and v)
    return frozenset(found)


_LOG_SCAN_COMMITS = 600     # older rationale is not why the code looks as it does today
_LOG_MAX_CHARS = 4_000_000  # hard stop on a pathological log payload
_LOG_TTL_S = 120.0          # a pass every few seconds must not re-shell out
_PER_FILE_COMMITS = 3       # per file: the newest few explain the shape
_MAX_COMMITS = 8            # across one call
# Character counts for Latin prose; the caller's ``rescale`` ports them to the text's script.
_SUBJECT_CHARS = 140
_BODY_CHARS = 320
_MIN_SUBJECT_CHARS = 12     # shorter cannot state a reason ("fix bug", "update")

# Subjects that describe the edit, not its reason; they would teach the model this evidence is noise.
_NOISE_SUBJECT = re.compile(
    r"^\s*(wip\b|fixup!|squash!|revert\s+\"|merge\s+(branch|pull|remote)\b"
    r"|bump\b|release\s+v?\d|version\s+v?\d"
    r"|(fix(es|ed)?\s+)?(typo|lint(ing)?|format(ting)?|whitespace|indentation|spelling)\b"
    r"|(update|upgrade|bump)\s+(deps|dependencies|lock ?file|submodules?)\b"
    r"|(update|add)\s+changelog\b"
    r"|clean\s?up\.?$|cleanup\b|tidy\b|nit\b|minor\b|misc\b|small\s+fix)",
    re.IGNORECASE,
)

# Metadata lines. The colon is required: "Fixes: #412" is a trailer, "Fixes applied from the review:" is not.
_TRAILER = re.compile(
    r"^\s*(?:"
    r"(?:co-authored-by|signed-off-by|claude-session|claude-code|reviewed-by"
    r"|acked-by|tested-by|cc|refs?|closes|fixes|resolves|see also|change-id)"
    r"\s*:"
    r"|🤖\s*generated with"      # no colon in the marker git-tools emit
    r")",
    re.IGNORECASE,
)

# Resolved root → (monotonic time, parsed log).
_log_cache: dict[str, tuple[float, list[tuple[str, str, list[str]]]]] = {}


def _run_git_log(root_dir: str | Path) -> str:
    """One repo-wide ``git log`` over the recent window, or "". RS/US separators keep a multi-line body from
    reading as the ``--name-only`` file list."""
    try:
        proc = subprocess.run(
            [
                "git", "-C", str(root_dir), "log", "--no-merges",
                f"-n{_LOG_SCAN_COMMITS}", "--date-order",
                "--format=%x1e%H%x1f%s%x1f%b%x1f", "--name-only",
            ],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S,
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "")[:_LOG_MAX_CHARS]


def _parse_log(out: str) -> list[tuple[str, str, list[str]]]:
    """``(subject, body, files)`` per commit, newest first."""
    records: list[tuple[str, str, list[str]]] = []
    for rec in out.split("\x1e"):
        if not rec.strip():
            continue
        parts = rec.split("\x1f")
        if len(parts) < 4:
            continue
        subject = parts[1].strip()
        body = parts[2]
        files = [ln.strip() for ln in parts[3].splitlines() if ln.strip()]
        if subject:
            records.append((subject, body, files))
    return records


def _repo_log(root_dir: str | Path) -> list[tuple[str, str, list[str]]]:
    """The cached, parsed commit window for ``root_dir`` (newest first)."""
    key = str(Path(root_dir).resolve()) if root_dir else ""
    if not key:
        return []
    hit = _log_cache.get(key)
    now = time.monotonic()
    if hit and now - hit[0] <= _LOG_TTL_S:
        return hit[1]
    records = _parse_log(_run_git_log(root_dir))
    _log_cache[key] = (now, records)
    return records


def _body_gist(body: str) -> str:
    """A commit body's first paragraph, where its reasoning nearly always is, trailers stripped."""
    kept: list[str] = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        if _TRAILER.match(line):
            break
        if not line:
            if kept:
                break
            continue
        kept.append(line)
    return " ".join(kept).strip()


def commit_rationales(root_dir: str | Path, files: set[str] | list[str], *,
                      rescale: Callable[[int, str], int] = lambda chars, _text: chars) -> list[dict]:
    """Recent commits that touched ``files``, newest first, noise filtered, as ``{files, subject, why?}``.
    ``rescale(chars, text)`` ports a Latin character count to ``text``'s script (``doclang.char_budget``)."""
    wanted = {str(f) for f in files}
    if not wanted:
        return []
    budget = dict.fromkeys(wanted, _PER_FILE_COMMITS)
    out: list[dict] = []
    for subject, body, touched in _repo_log(root_dir):
        if len(out) >= _MAX_COMMITS:
            break
        hits = [f for f in touched if f in wanted and budget.get(f, 0) > 0]
        if not hits:
            continue
        # A noisy commit still spends the budget, or one file's old history would crowd out the rest.
        for f in hits:
            budget[f] -= 1
        if len(subject) < rescale(_MIN_SUBJECT_CHARS, subject) or _NOISE_SUBJECT.match(subject):
            continue
        entry: dict = {"files": sorted(hits), "subject": subject[:rescale(_SUBJECT_CHARS, subject)]}
        gist = _body_gist(body)
        if gist:
            entry["why"] = gist[:rescale(_BODY_CHARS, gist)].rstrip()
        out.append(entry)
    return out
