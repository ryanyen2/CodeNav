"""The names of the files under ``.codoc/`` and the file primitives every writer shares
(docs/concurrency.md, Files). Only ``config.json``, ``log/`` and ``media/`` are tracked."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

CODOC_DIR = ".codoc"

# Tracked.
CONFIG = "config.json"
LOG_DIR = "log"
ARCHIVE_DIR = "archive"           # under log/: sessions a snapshot folded
SNAPSHOT_PREFIX = "snapshot-"
MEDIA_DIR = "media"

# Channels into the applier.
INBOX_DIR = "inbox"
OFFSETS = "offsets.json"          # under inbox/
ACTIVITY = "activity.json"

# Derived files the applier publishes.
EXPORT = "tree.codoc"
PROJECTION = "projection.json"
HISTORY = "history.json"
STATUS = "status.json"
REALIZE = "realize.md"
GRAPH_CACHE = "cache/graph.json"
PENDING = "cache/pending.json"    # the change set of a reflect pass that has not finished

# Other local state.
HUB_PRS = "cache/hub-prs.json"    # hand-off → pull-request branch, kept by the hub
PIDFILE = "watch.pid"
APPLIER_LOCK = "applier.lock"
SERVE_LOCK = "serve.lock"


GITIGNORE = ("# codoc writes this file. The log, the config and the media blocks reference\n"
             "# travel with the repo; the export, caches, channels and local state do not.\n"
             "*\n!.gitignore\n!config.json\n!log/\n!log/**\n!media/\n!media/**\n")


def write_gitignore(codoc_dir: str | Path) -> None:
    """Write ``.codoc/.gitignore`` at ``codoc init``; once committed it is the repository's to change."""
    atomic_write(Path(codoc_dir) / ".gitignore", GITIGNORE)


def find_codoc_dir(cwd: str) -> str | None:
    """The ``.codoc`` of *cwd* or its nearest ancestor that has one."""
    p = Path(cwd).resolve()
    for candidate in [p, *p.parents]:
        if (candidate / CODOC_DIR).is_dir():
            return str(candidate / CODOC_DIR)
    return None


def atomic_write(dest: str | Path, text: str) -> None:
    """Write through a tmp file and ``os.replace``, so a reader never sees half a file.

    The tmp name is unique per writer: with a shared one, two writers race and the second rename fails.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(dest: str | Path, payload: Any) -> None:
    # Not ASCII-escaped: these files carry authored prose a person reads in a diff.
    atomic_write(dest, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def read_json(path: str | Path, default: Any = None) -> Any:
    """A JSON file, or *default* when missing or corrupt.

    A corrupt non-empty file, or one whose top-level type differs from a non-None *default*, is first
    renamed to ``<name>.corrupt-<ns>``: the next writer merges over what this returns and would otherwise
    overwrite what it held.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except (OSError, UnicodeDecodeError) as exc:
        _log.warning("unreadable control file %s (%s); treating as empty", path, exc)
        return default
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        if text.strip():
            _quarantine(path, str(exc))
        return default
    if default is not None and not isinstance(parsed, type(default)):
        _quarantine(path, f"top-level {type(parsed).__name__}, expected {type(default).__name__}")
        return default
    return parsed


def _quarantine(path: Path, why: str) -> None:
    try:
        quarantine = path.with_name(f"{path.name}.corrupt-{time.time_ns()}")
        os.replace(path, quarantine)
        _log.warning("corrupt control file %s (%s); quarantined to %s and treating "
                     "as empty", path, why, quarantine.name)
    except OSError:
        _log.warning("corrupt control file %s (%s); treating as empty", path, why)


@contextmanager
def locked(path: str | Path, timeout: float | None = None):
    """An exclusive ``flock`` on *path* for the block; the OS releases it if the holder dies."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        take_flock(fd, path, timeout)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def hold_lock(path: str | Path) -> int | None:
    """Take an exclusive ``flock`` on *path*, write this pid into it for a person to read, and return the
    descriptor that holds it; None when another process holds it. Liveness is the lock, never the pid."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        take_flock(fd, path, timeout=1)
    except TimeoutError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    return fd


def take_flock(fd: int, path: str | Path, timeout: float | None = None) -> None:
    """Exclusive ``flock`` on *fd*; with a *timeout*, ``TimeoutError`` instead of waiting past it."""
    if timeout is None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"could not lock {path} within {timeout}s") from None
            time.sleep(0.01)
