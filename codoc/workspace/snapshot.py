"""Snapshots: fold the settled prefix of the log into one file (docs/concurrency.md, Snapshots).

A snapshot's header carries the frontier it folded; its ops rebuild the store there, dead blocks included
(a branch forked before the fold may still anchor to them). They carry no inverse: they re-express state
and are nobody's gesture, so no undo picks the fold's batch. The fold stops at the first op of open work,
since a verdict undoes its plan's ops by identity. ``state_fingerprint`` and every derived view are equal
across a fold; history loses the folded ops.
"""
from __future__ import annotations

import json
from pathlib import Path

from codoc.calculus import ops as K
from codoc.calculus.apply import replay_recorded
from codoc.calculus.derive import reads_its_ops
from codoc.calculus.doc import layout_entry
from codoc.calculus.ids import IMPORT, START
from codoc.calculus.ops import Op, frontier_union, in_frontier
from codoc.calculus.store import Store
from codoc.workspace import log as L
from codoc.workspace.clock import Clock
from codoc.workspace.epoch import epoch_alive
from codoc.workspace.layout import atomic_write


def settled_prefix(store: Store) -> int:
    """How many of ``store.ops`` may be folded: everything before the oldest op of a feature that still
    reads its ops (``derive.reads_its_ops``), an open plan, or a plan decided after the cut.

    Conservative: the cut lands at that feature's creation, not at the oldest op its verdict needs, which
    keeps this linear where testing each prefix by replay would be quadratic.
    """
    live: set[str] = set()
    for b in list(store.blocks.values()):
        if b.kind == "heading" and reads_its_ops(store, b.id):
            live.update(x.id for x in store.body(b.id))
            live.add(b.id)
    for p in store.open_plans.values():
        live.update(p.ops)
        live.add(p.id)
        if p.target:
            live.add(p.target)
    while True:
        cut = next((i for i, op in enumerate(store.ops) if live & {
            op.target.get("bid"), op.target.get("fid"), op.target.get("into"), op.target.get("pid"),
            op.payload.get("bid"), op.payload.get("new"), op.id}), len(store.ops))
        # A plan answered or reopened after the cut was in flight across it: its ops stay.
        late = {str(op.target.get("pid")) for op in store.ops[cut:] if op.kind in K.TURNS and op.conflict is None} - live
        if not late:
            return cut
        for pid in late:
            live.add(pid)
            live.update(store.plans[pid].ops if pid in store.plans else ())


def state_at(store: Store, cut: int) -> Store:
    """The store as the first ``cut`` ops left it."""
    if cut >= len(store.ops):
        return store
    out = Store()
    for op in store.ops[:cut]:
        # As a rebuild replays: a refused op stays refused, or a stranger's refused op in a merged log
        # would become trunk text at the next fold.
        replay_recorded(out, Op.from_json(json.loads(json.dumps(op.to_json()))))
    return out


def snapshot_ops(store: Store, session: str, clock: Clock) -> list[dict]:
    """The ops that rebuild ``store`` from nothing, as JSON records."""
    out: list[dict] = []
    seq = 0

    def emit(kind, target, payload, **extra):
        nonlocal seq
        seq += 1
        d = {"id": f"{session}:{seq}", "at": clock.tick(), "actor": IMPORT, "batch": session,
             "kind": kind, "target": target, "payload": payload}
        d.update(extra)
        out.append(d)
        return d["id"]

    prev = START
    for b in store.all_blocks():
        texts = {f: b.text(f).to_json() for f in b.layout.text}
        content = {k: v for k, v in b.content.items() if k not in b.layout.text}
        # `ranked_by` and `void` are how a verdict judges a move the fold takes away.
        payload = {"kind": b.kind, "level": b.level, "after": prev, "rank": b.rank, "ranked_by": b.ranked_by,
                   "content": content, "texts": texts, **layout_entry(b.kind, b.layout)}
        if b.added_by:
            payload["added_by"] = b.added_by       # who may write into a comment they added
        if b.added_plan:
            payload["added_plan"] = b.added_plan   # keeps state_fingerprint equal across a fold
        if b.prior:
            payload["prior"] = {k: [list(e) for e in v] for k, v in b.prior.items()}    # what `lower` compares against
        if b.void:
            payload["void"] = {k: list(v) for k, v in b.void.items()}
        if not b.live:
            payload["dead"] = b.dead      # the killer keeps its id, so an undo still matches
            if b.dead_actor:
                payload["dead_actor"], payload["dead_at"] = b.dead_actor, b.dead_at
            if b.dead_in:
                payload["dead_in"] = b.dead_in
        if b.detached:
            # What this dead heading owned: the phantom's settle and the undo read it.
            payload["detached"] = [dict(e) for e in b.detached]
        if b.id in store.bound_once:
            # Reflect proposes deleting a feature that had code and has none; no attach is left to read.
            payload["bound_once"] = True
        w = store.watermarks_by_fid.get(b.id)
        if w is not None and (w.code_at or w.realized_at):
            # Drift compares these with the prose's clock, and the ops that set them are folded away.
            payload["code_at"], payload["realized_at"] = w.code_at, w.realized_at
        emit(K.BLOCK_ADD, {"bid": b.id}, payload)
        prev = b.id
    for bnd in store.bindings.values():
        emit(K.BIND_ATTACH, {"fid": bnd.feature}, {"symbol": bnd.symbol, "fingerprint": bnd.fingerprint,
                                                   "types_hash": bnd.types_hash, "set_by": bnd.set_by})
    for p in store.plans.values():
        # Every plan in a folded prefix is decided (`settled_prefix`).
        emit(K.PLAN_OPEN, {"pid": p.id}, {"kind": p.kind, "target": p.target, "note": p.note,
                                          "ops": list(p.ops), "opened_by": p.opened_by,
                                          **({"build": True} if p.build else {})}, actor=p.actor)
        # Signed by whoever answered, and naming the folded verdict, whose effect the blocks above hold.
        emit(K.PLAN_ACCEPT if p.status == "accepted" else K.PLAN_REJECT, {"pid": p.id}, {"verdict": p.verdict},
             actor=p.decided_by or IMPORT)
    for fid, w in store.watermarks_by_fid.items():
        if fid not in store.blocks or not (w.handoff or w.realized):
            continue
        # One op restores both frontiers whatever the block's kind now. After the bindings: a settle reads
        # evidence from the ops after the latest hand-off, which must not include the attaches above.
        asked = store.by_id.get(w.handoffs[-1]) if w.handoff and w.handoffs else None
        payload = {"covers": w.handoff, "realized": w.realized}
        if w.handoff_covers:
            # `derive._takes_back` reads what each hand-off covered.
            payload["handoff_covers"] = {k: dict(v) for k, v in w.handoff_covers.items()}
        for k in ("asked", "delete_code"):
            if asked is not None and asked.payload.get(k):
                payload[k] = asked.payload[k]
        emit(K.FEATURE_HANDOFF, {"fid": fid}, payload, actor=asked.actor if asked is not None else IMPORT)
    return out


class TurnOpen(RuntimeError):
    """An agent's turn is open: a fold would re-emit a queued hand-off under a new op id after the build
    cited the old one, and the build would never settle."""


def write_snapshot(codoc_dir: str | Path, store: Store, clock: Clock) -> Path | None:
    """Write ``log/snapshot-<hlc>.jsonl`` folding the settled prefix and archive the session files it covers
    whole; None when nothing is settled. A writer holding an archived file open notices at its next call
    (``Workspace.follow_disk``)."""
    if epoch_alive(codoc_dir):
        raise TurnOpen("an agent's turn is open; its build settles when the turn ends. Snapshot after that.")
    cut = settled_prefix(store)
    if cut == 0:
        return None
    folded = state_at(store, cut)
    frontier: dict[str, int] = {}
    for op in store.ops[:cut]:
        sid, _, seq = op.id.rpartition(":")
        frontier = frontier_union(frontier, {sid: int(seq)})
    d = L.log_dir(codoc_dir)
    d.mkdir(parents=True, exist_ok=True)
    stamp = clock.tick()
    session = f"snap-{stamp.split('-')[0]}"
    ops = snapshot_ops(folded, session, clock)
    path = d / f"{L.SNAPSHOT_PREFIX}{stamp}.jsonl"
    header = {"header": 1, "session": session, "opened": stamp, "frontier": frontier,
              "snapshot": True}
    atomic_write(path, "".join([json.dumps(header) + "\n"] + [json.dumps(o, ensure_ascii=False) + "\n" for o in ops]))
    archive = d / L.ARCHIVE_DIR
    archive.mkdir(exist_ok=True)
    # A file that also holds ops after the cut stays; the frontier keeps its folded half from applying twice.
    for old in L.list_sessions(codoc_dir):
        sess = L.read_session(old)
        if sess.valid and sess.ops and all(in_frontier(o.id, frontier) for o in sess.ops):
            old.replace(archive / old.name)
    for old_snap in L.list_snapshots(codoc_dir):
        if old_snap != path:
            old_snap.replace(archive / old_snap.name)
    return path
