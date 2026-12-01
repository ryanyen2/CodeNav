"""The daemon (``codoc watch``), the only applier: per batch it follows the logs on
disk, drains the inboxes, reads the agent epoch, reflects, settles and publishes
(docs/concurrency.md, 1. Processes)."""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from codoc.daemon.pidfile import hold_pidfile
from codoc.daemon.publish import Publisher
from codoc.doclang import workspace_doc_language
from codoc.index.git import handoffs_landed, head
from codoc.index.graph import Graph
from codoc.loops.realize import settle_if_idle
from codoc.workspace import Roles, Workspace
from codoc.workspace import inbox as I
from codoc.workspace import log as L
from codoc.workspace.epoch import EPOCH_STALE_SECONDS, close_epoch, epoch_age, note_reflected, read_activity
from codoc.workspace.layout import (
    ACTIVITY, APPLIER_LOCK, CODOC_DIR, CONFIG, GRAPH_CACHE, PENDING, atomic_write, locked, read_json, write_json,
)

DEBOUNCE_MS = 600
# An empty batch this long after the last one: in a quiet repository nothing else
# would close a stale epoch or retry a realize pass whose back-off ran out.
TICK_MS = 30_000


@dataclass
class DaemonState:
    epoch_open: bool = False
    reflected: str | None = None                       # the `ended_at` of the last epoch close reflected


class Daemon:
    def __init__(self, root_dir: str | Path, codoc_dir: str | Path | None = None, *,
                 changeset=None, propose=None, printer=print, after_batch=None) -> None:
        self.root = Path(root_dir)
        self.codoc_dir = Path(codoc_dir or self.root / CODOC_DIR)
        self.ws = Workspace(self.codoc_dir)
        self.ws.head = head(self.root)
        # Cut a torn last line (a crash mid-write) so every later rebuild agrees with this one.
        for f in self.ws.torn:
            if L.truncate_torn(f):
                printer(f"▸ cut a torn last line off {f.path.name}")
        for p in self.ws.problems:
            printer(f"▸ log problem: {p.path}:{p.line}: {p.reason}")
        self.graph = Graph.load(self.codoc_dir / GRAPH_CACHE)
        # A close an earlier daemon reflected is not a close again; one that ended
        # while no daemon ran is (the Stop hook reflects no code).
        self.state = DaemonState(reflected=read_activity(self.codoc_dir).get("reflected"))
        self.say = printer
        self.after_batch = after_batch
        self._changeset = changeset
        self._propose = propose
        self._unknown: set[str] = set()
        self.publisher = Publisher(self.codoc_dir, str(self.root))

    def identity(self, client: str, codoc_dir: Path) -> str | None:
        """The actor an inbox file writes as; warns once about a file that maps to none."""
        actor = I.actor_for(client, codoc_dir)
        if actor is None and client not in self._unknown:
            self._unknown.add(client)
            self.say(f"▸ not draining {I.inbox_dir(codoc_dir) / client}.jsonl: no actor has that name. "
                     "An older codoc MCP server wrote it; restart the agent so it runs the current one.")
        return actor

    @cached_property
    def _source(self):
        # Lazy: importing the index takes seconds. Limit: a .gitignore edited while
        # the daemon runs counts from its next start.
        from codoc.index.app import source_matcher
        return source_matcher(self.root)

    def code_path(self, path: str) -> str | None:
        """``path`` as the index names it when the index reads it (a removed file counts), else None."""
        from codoc.index.app import canonical_file, why_not_indexed
        rel = canonical_file(self.root, path)
        return rel if rel is not None and why_not_indexed(self.root, rel, self._source) is None else None

    def wakes(self, _change, path: str) -> bool:
        """Whether a filesystem event starts a batch.

        The daemon's own writes (session appends, acks, offsets, tmp files) never do,
        or every batch would start the next; its own session file does when git took
        or replaced it. ``activity.json`` always does, so recording a reflected close
        there costs one extra, empty batch."""
        rp = Path(path).resolve()
        if rp in ((self.codoc_dir / ACTIVITY).resolve(), (self.codoc_dir / CONFIG).resolve()):
            return True
        if rp.suffix == ".jsonl" and rp.parent == I.inbox_dir(self.codoc_dir).resolve():
            return not rp.name.endswith(".ack.jsonl")
        if rp.suffix == ".jsonl" and rp.parent == L.log_dir(self.codoc_dir).resolve():
            return rp.name != f"{self.ws.session}.jsonl" or not self.ws.writer.intact()
        return self.code_path(path) is not None

    def batch(self, paths: list[str]) -> None:
        """One batch as ``run`` runs it: note printed, error printed not raised, then ``after_batch``."""
        try:
            note = self.process_batch(paths)
        except Exception as e:  # noqa: BLE001 (a bad batch must not kill the daemon)
            note = f"error: {e}"
        if note:
            self.say(f"▸ {note}")
        if self.after_batch:
            self.after_batch(self)

    def process_batch(self, paths: list[str], *, now: float | None = None, whole: bool = False) -> str:
        """Run one batch and say what it did. ``whole`` (``codoc sync``) reflects even
        when no code changed and rebuilds the graph, unless an agent session is open."""
        now = now if now is not None else time.time()
        code = {rel for p in paths if (rel := self.code_path(p)) is not None}
        notes: list[str] = []
        # 1. The logs on disk.
        was = self.ws.head
        sha, branch = head(self.root)
        landed: frozenset[str] = frozenset()
        rebuilt = self.ws.follow_disk(sha, branch)
        if rebuilt:
            # Limit: a trailer is read only by the batch that sees HEAD move; a merge
            # an earlier batch reflected (conflicted, committed later) cites nothing,
            # and `codoc done` settles it.
            landed = handoffs_landed(self.root, was[0], sha, branch) if was and was[0] != sha else frozenset()
            self.publisher.invalidate()
            notes.append("rebuilt from the logs on disk")
        # 2. Client ops, under the roles config.json names now (the hub adds them at
        # sign-in). Every batch drains, from saved offsets, so startup and `codoc sync`
        # pick up what clients wrote while no daemon ran.
        self.ws.roles.table = Roles.load(self.codoc_dir).table
        done = self.ws.drain_inbox(self.identity)
        if done:
            notes.append(f"{len(done)} client op(s)")
        # 3. The agent epoch, read every batch so a daemon started mid-turn waits for it.
        under_epoch = False
        ep = read_activity(self.codoc_dir).get("epoch") or {}
        # A session killed without its hooks: close it, as its Stop hook would.
        stale = (ep.get("open") and epoch_age(self.codoc_dir, now) > EPOCH_STALE_SECONDS
                 and close_epoch(self.codoc_dir, ep.get("id", ""), now=now, stale_after=EPOCH_STALE_SECONDS))
        if stale:
            ep = read_activity(self.codoc_dir).get("epoch") or {}
        if ep.get("open"):
            if not self.state.epoch_open:
                self.state = DaemonState(epoch_open=True, reflected=self.state.reflected)
                notes.append("agent session opened")
        elif self.state.epoch_open or ep.get("ended_at") not in (None, self.state.reflected):
            # Also a close this daemon never saw open: a turn can open and close
            # within one batch, or while no daemon ran.
            self.state = DaemonState(reflected=ep.get("ended_at"))
            under_epoch = True
            notes.append("recovered a dead agent session" if stale else "agent session closed")
        # 4. Reflect. The pass reads what changed from the index, not from `code`: a
        # turn that changed code through a shell names no file.
        if self.state.epoch_open:
            if code:
                notes.append(f"deferring {len(code)} file(s) for the open session")
            if whole:
                notes.append("code not reflected: an agent session is open, and the first pass after it ends reflects it")
        elif code or whole or under_epoch or (self.codoc_dir / PENDING).exists():
            notes.append(self.reflect(whole=whole, under_epoch=under_epoch, landed=landed))
        if under_epoch:
            note_reflected(self.codoc_dir, self.state.reflected)
        # 5. Settle, then 6. publish.
        settle_if_idle(self.ws, sha=sha, now=now)
        self.publisher.publish(self.ws.store, force=rebuilt)
        return "; ".join(notes)

    def reflect(self, *, whole: bool = False, under_epoch: bool = False, landed: frozenset[str] = frozenset()) -> str:
        """One reflect pass over what changed since the index was last updated, plus what a stopped pass left."""
        from codoc.kinds.lift import lift_pass
        from codoc.loops.reflect import reflect
        pending = self.codoc_dir / PENDING
        cs, landed = with_pending(pending, index_code(self.root, self.codoc_dir, self.graph, whole=whole,
                                                      bindings=self.ws.store.bindings, changeset=self._changeset),
                                  landed)
        try:
            res = reflect(self.ws, cs, self.graph, propose=self._propose or _propose(),
                          doc_language=workspace_doc_language(self.codoc_dir), under_epoch=under_epoch, landed=landed)
        except Exception:
            # Not retried: a change set that breaks the pass would break every later pass.
            pending.unlink(missing_ok=True)
            raise
        pending.unlink(missing_ok=True)
        settle_if_idle(self.ws, res, sha=head(self.root)[0])
        lifted = lift_pass(self.ws, self.graph, str(self.codoc_dir))
        return f"reflect: {res.summary()}" + (f" · {lifted} block(s) lifted" if lifted else "")

    @classmethod
    def start(cls, root_dir: str | Path, codoc_dir: str | Path | None = None, **kw) -> "Daemon | None":
        """The daemon, or None (nothing written) when another one holds watch.pid.

        The workspace opens under the applier lock, so a daemonless writer applying
        now finishes first and its log is read."""
        cd = Path(codoc_dir or Path(root_dir) / CODOC_DIR)
        if not hold_pidfile(cd):
            return None
        with locked(cd / APPLIER_LOCK):
            return cls(root_dir, cd, **kw)

    def run(self, *, debounce_ms: int = DEBOUNCE_MS) -> None:
        """Watch the root until stopped: a batch per waking event, and one per quiet ``TICK_MS``."""
        import atexit
        import signal
        import watchfiles
        atexit.register(self.ws.close)
        # SIGTERM (how the hub and the editor stop it) skips atexit by default.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        self.say(f"codoc watching {self.root} (session {self.ws.session})")
        self.batch([])           # what clients wrote while no daemon ran
        last = time.monotonic()
        # Filter here, not in watch_filter: a dropped event restarts watchfiles'
        # timeout, so files that never wake the daemon would hold the tick off.
        for changes in watchfiles.watch(str(self.root), debounce=debounce_ms, watch_filter=None,
                                        rust_timeout=TICK_MS, yield_on_timeout=True):
            paths = [p for c, p in changes if self.wakes(c, p)]
            if paths or time.monotonic() - last >= TICK_MS / 1000:
                self.batch(paths)
                last = time.monotonic()


def index_code(root: str | Path, codoc_dir: str | Path, graph: Graph, *, whole: bool = False,
               bindings: dict | None = None, changeset=None):
    """Update the chunk index, then the code graph from it, and cache the graph; returns the change set.

    ``whole`` or a baseline change set rebuilds the graph from every chunk."""
    cs = (changeset or _changeset)(str(root), str(codoc_dir), whole, bindings)
    if whole or cs.baseline:
        graph.rebuild(cs.rows)
    else:
        graph.update(cs.rows, cs.touched_files())
    atomic_write(Path(codoc_dir) / GRAPH_CACHE, graph.dumps())
    return cs


def with_pending(path: Path, cs, landed: frozenset[str] = frozenset()):
    """``(cs, landed)`` merged with what a stopped pass left at ``path``, written back before the pass runs.

    The index advances before the model call, so a pass killed after it would lose
    its change set; the pass deletes the file once applied. Per symbol the newer entry
    wins, but an added chunk modified since stays added (the model places only added
    chunks). An unreadable file counts as empty."""
    from codoc.index.changes import ChangeSet, ChunkRef
    kinds = ("added", "modified", "removed")
    left = read_json(path, {})
    try:
        entry: dict = {d["symbol"]: (k, ChunkRef(**d)) for k in kinds for d in left.get(k, [])}
        landed = landed | frozenset(left.get("landed", []))
    except (TypeError, KeyError, AttributeError):
        entry = {}
    unjudged = {s for s, (k, _) in entry.items() if k != "removed"}
    for k in kinds:
        for r in getattr(cs, k):
            added_before = entry.get(r.symbol, ("",))[0] == "added"
            entry[r.symbol] = ("added" if added_before and k == "modified" else k, r)
    out = ChangeSet(rows=cs.rows, baseline=cs.baseline, unjudged=unjudged)
    for s in sorted(entry):
        k, r = entry[s]
        getattr(out, k).append(r)
    if entry:
        write_json(path, {**{k: [vars(r) for r in getattr(out, k)] for k in kinds}, "landed": sorted(landed)})
    return out, landed


def _changeset(root: str, codoc_dir: str, whole: bool, bindings: dict | None):
    from codoc.index.changes import compute_changeset
    return compute_changeset(root, codoc_dir, all_sources=whole, bindings=bindings)


def _propose():
    from codoc.llm.passes import propose_tree_update_raw
    return propose_tree_update_raw
