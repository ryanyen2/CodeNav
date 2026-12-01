"""Whether a daemon owns a checkout: its ``flock`` on ``.codoc/watch.pid`` (docs/concurrency.md, 1. Processes).

The pid in the file is for a person; liveness is the lock. The file is never removed: a
daemon removing it at exit could leave one starting then locking a file no longer at the path."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path

from codoc.workspace.layout import PIDFILE, hold_lock


def pid_alive(pid: int) -> bool:
    """Whether a process with this pid exists (signal 0 probes without signalling)."""
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def hold_pidfile(codoc_dir: str | Path) -> bool:
    """Take the daemon's lock until exit; False when another daemon holds it.

    A writer asking ``daemon_running`` holds the lock for an instant; ``hold_lock`` waits a second."""
    return hold_lock(Path(codoc_dir) / PIDFILE) is not None   # the descriptor stays open: closing it would release the lock


def daemon_running(codoc_dir: str | Path) -> bool:
    """Whether a daemon holds the lock on watch.pid."""
    try:
        fd = os.open(Path(codoc_dir) / PIDFILE, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)                             # and with it the shared lock, if taken
