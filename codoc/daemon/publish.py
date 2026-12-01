"""The derived files an applier writes after a turn: tree.codoc, projection.json,
history.json, realize.md and status.json (docs/model.md, 8. Derived views).

None is read back by the calculus. ``status.json`` also holds the realizing lease, the
one input the store does not hold. ``Publisher`` memoizes views on the cache keys of
docs/model.md (Cache keys): a cold and a warm publish write the same bytes."""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from codoc.calculus.derive import (
    block_entry, editors, export_markdown, export_spec, feature_claims, offered_plans, phase, projection, queued,
)
from codoc.calculus.doc import HEADING
from codoc.calculus.store import Store
from codoc.calculus.window import history_window
from codoc.daemon.pidfile import pid_alive
from codoc.doclang import workspace_doc_language
from codoc.loops.realize import write_queue
from codoc.workspace.inbox import local_actor
from codoc.workspace.layout import EXPORT, HISTORY, PROJECTION, REALIZE, STATUS, atomic_write

HISTORY_WINDOW = 200
REALIZING_LEASE_SECONDS = 300            # a lease that names no process lapses this long after its last renewal
# Capped even while the pid lives: a pass that died long ago may have left a pid another process now has.
REALIZING_PID_LEASE_SECONDS = 3600
# So the agent a realize pass starts does not take its own pass's lease for another's and stand down.
REALIZE_OWNER_ENV = "CODOC_REALIZE_OWNER"


@dataclass
class Publisher:
    """The derived files for one workspace, written incrementally."""
    codoc_dir: Path
    root_dir: str = "."
    _entries: dict[str, tuple] = field(default_factory=dict)    # bid -> (key, entry)
    _specs: dict[str, tuple] = field(default_factory=dict)      # bid -> (key, export spec)
    _phases: dict[str, tuple] = field(default_factory=dict)     # fid -> (key, (phase, editors))
    _claims: dict[str, tuple] = field(default_factory=dict)     # fid -> (key, claims)
    _written: tuple | None = None                               # (store.pos, lease fresh, language)

    @staticmethod
    def _entry_key(store: Store, bid: str) -> tuple:
        return (store.block_head.get(bid, 0),)

    @staticmethod
    def _spec_key(store: Store, bid: str) -> tuple:
        return (store.block_head.get(bid, 0), store.plans_head)

    @staticmethod
    def _feature_keys(store: Store, realizing: set[str]) -> dict[str, tuple]:
        """Every live feature's key (docs/model.md, Cache keys), in one walk over the order.

        Where a feature sits is not in its key: a move re-derives only the features whose body changed."""
        heads, removed = store.block_head, store.removed
        offered = tuple(sorted(p.id for p in offered_plans(store)))
        keys: dict[str, tuple] = {}
        h, ids, top = None, [], 0

        def close(next_level: int) -> None:
            gone = max((heads.get(i, 0) for i in removed.get(h.id, ())), default=0)
            keys[h.id] = (tuple(ids), top, gone, next_level > h.level, store.plans_head, offered, h.id in realizing)

        for b in store.ordered():
            if b.kind == HEADING:
                if h is not None:
                    close(b.level)
                h, ids, top = b, [b.id], heads.get(b.id, 0)
            elif h is not None:
                ids.append(b.id)
                top = max(top, heads.get(b.id, 0))
        if h is not None:
            close(0)
        return keys

    def _memo(self, cache: dict, key: tuple, ident: str, compute):
        hit = cache.get(ident)
        if hit is not None and hit[0] == key:
            return hit[1]
        value = compute()
        cache[ident] = (key, value)
        return value

    def _phase(self, store: Store, fid: str, key: tuple, realizing: set[str]) -> tuple[str, list[str]]:
        """``(phase, editors)``: phase reads editors, so they share a key."""
        def compute():
            who = editors(store, fid)
            return phase(store, fid, realizing, who), who
        return self._memo(self._phases, key, fid, compute)

    def phases(self, store: Store, realizing: set[str] = frozenset(), keys: dict[str, tuple] | None = None) -> dict[str, str]:
        keys = keys if keys is not None else self._feature_keys(store, realizing)
        return {fid: self._phase(store, fid, key, realizing)[0] for fid, key in keys.items()}

    def projection(self, store: Store, phases: dict[str, str], realizing: set[str] = frozenset(),
                   keys: dict[str, tuple] | None = None) -> dict:
        keys = keys if keys is not None else self._feature_keys(store, realizing)
        return projection(
            store, phases=phases,
            entry=lambda s, b: self._memo(self._entries, self._entry_key(s, b.id), b.id, lambda: block_entry(s, b)),
            claims=lambda s, fid: self._memo(self._claims, keys[fid], fid, lambda: feature_claims(s, fid)),
            editors_of=lambda s, fid: self._phase(s, fid, keys[fid], realizing)[1])

    def export(self, store: Store) -> str:
        return export_markdown(store, spec=lambda s, b: self._memo(
            self._specs, self._spec_key(s, b.id), b.id, lambda: export_spec(s, b)))

    def publish(self, store: Store, *, force: bool = False) -> dict:
        """Write every derived file and return the status; skipped when store, lease and language are unchanged.

        ``force``: a rebuild can change the tree without changing the op count."""
        fresh = realizing_is_fresh(self.codoc_dir)
        lang = workspace_doc_language(self.codoc_dir)
        stamp = (store.pos, fresh, lang.code)
        if not force and stamp == self._written:
            return read_status(self.codoc_dir)
        realizing = set(queued(store)) if fresh else set()
        keys = self._feature_keys(store, realizing)
        phases = self.phases(store, realizing, keys)
        atomic_write(self.codoc_dir / PROJECTION,
                     json.dumps(self.projection(store, phases, realizing, keys), ensure_ascii=False))
        atomic_write(self.codoc_dir / HISTORY,
                     json.dumps(history_window(store, HISTORY_WINDOW), ensure_ascii=False))
        text = self.export(store)
        path = self.codoc_dir / EXPORT
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            atomic_write(path, text)
        write_queue(self.codoc_dir, store, self.root_dir, lang)
        status = write_status(self.codoc_dir, store, phases=phases)
        self._written = stamp
        return status

    def invalidate(self) -> None:
        """Forget everything: a rebuild replaced the store."""
        self._entries.clear()
        self._specs.clear()
        self._phases.clear()
        self._claims.clear()
        self._written = None


def read_status(codoc_dir: str | Path) -> dict:
    try:
        return json.loads((Path(codoc_dir) / STATUS).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def realizing_is_fresh(codoc_dir: str | Path, now: float | None = None) -> bool:
    """Whether another realize pass holds a live lease (this process's own pass, ``REALIZE_OWNER_ENV``, does not)."""
    path = Path(codoc_dir) / STATUS
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if d.get("state") != "realizing" or not (Path(codoc_dir) / REALIZE).exists():
            return False
        if d.get("owner") and os.environ.get(REALIZE_OWNER_ENV) == d["owner"]:
            return False
        renewed = d.get("renewed")
        age = (now or time.time()) - (renewed if isinstance(renewed, (int, float)) else 0)
        if isinstance(d.get("pid"), int):
            return pid_alive(d["pid"]) and age < REALIZING_PID_LEASE_SECONDS
        return age < REALIZING_LEASE_SECONDS
    except (OSError, json.JSONDecodeError):
        return False


def write_realizing(codoc_dir: str | Path, *, pending: int | None = None, detail: str | None = None,
                    owner: str | None = None, pid: int | None = None) -> dict:
    """Take or renew the realizing lease in ``status.json``, leaving fields not named as they are.

    With ``pid`` the lease holds while that process lives; without one, only renewing keeps it."""
    d = read_status(codoc_dir)
    d["state"] = "realizing"
    d["renewed"] = time.time()
    for key, value in (("pending", pending), ("detail", detail), ("owner", owner), ("pid", pid)):
        if value is not None:
            d[key] = value
    atomic_write(Path(codoc_dir) / STATUS, json.dumps(d))
    return d


def renew_realizing(codoc_dir: str | Path) -> bool:
    """Renew the lease if one is held; never takes it. True when it renewed."""
    if read_status(codoc_dir).get("state") != "realizing":
        return False
    write_realizing(codoc_dir)
    return True


def store_state(store: Store, phases: dict[str, str]) -> tuple[str, int, str]:
    """``(state, pending, detail)``: queued hand-offs first, then unsent edits, then plans awaiting a verdict."""
    q = queued(store)
    edited = sum(1 for p in phases.values() if p == "edited")
    plans = len(offered_plans(store))
    if q:
        return "queued", len(q), f"{len(q)} hand-off(s) ready to build. Run /codoc:realize or codoc realize"
    if edited:
        return "edited", edited, f"{edited} feature(s) with unsent edits. Hand off to build"
    if plans:
        return "proposed", plans, f"{plans} plan(s) awaiting your verdict"
    return "synced", len(phases), ""


def write_status(codoc_dir: str | Path, store: Store, *, phases: dict[str, str] | None = None,
                 detail: str = "") -> dict:
    """Derive the workspace state and write it.

    A fresh realizing lease is kept but for a changed language, and ``renewed`` is never
    touched here, so a dead pass's lease lapses however often anything publishes."""
    path = Path(codoc_dir) / STATUS
    if realizing_is_fresh(codoc_dir):
        d = read_status(codoc_dir)
        lang = workspace_doc_language(codoc_dir).code
        if d.get("doc_language") != lang:
            d["doc_language"] = lang
            atomic_write(path, json.dumps(d))
        return d
    phases = phases if phases is not None else {h.id: phase(store, h.id) for h in store.headings()}
    state, pending, said = store_state(store, phases)
    d = {"version": 2, "state": state, "pending": pending, "detail": detail or said, "head": store.pos,
         "features": len(phases), "at": time.time(), "actor": local_actor(Path(codoc_dir).parent),
         "doc_language": workspace_doc_language(codoc_dir).code}
    atomic_write(path, json.dumps(d))
    return d


def publish(codoc_dir: str | Path, store: Store, *, root_dir: str = ".") -> dict:
    """One-shot publish for a process that holds no ``Publisher``."""
    return Publisher(Path(codoc_dir), root_dir).publish(store, force=True)
