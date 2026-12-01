"""Code → document: the reflect pass (docs/workflows.md, Code to document: reflect, where the
steps and how each edit lands are tabled). ``propose`` is injectable: ``(changes, subtree,
all_titles, **kw) → list[dict]`` of raw ops; tests inject a fake."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field

from codoc.calculus import ops as K
from codoc.calculus.derive import HELD, open_plans_on, phase, title
from codoc.calculus.ids import LOOP, new_batch_id
from codoc.calculus.ingest import strike_bodies
from codoc.calculus.ops import Op
from codoc.calculus.store import Store
from codoc.index.changes import ChangeSet, ChunkRef
from codoc.index.graph import Graph
from codoc.llm.provider import cost_since, spent
from codoc.loops.context import aliases, impacted_features, owner_of, renamed, select_context
from codoc.loops.edits import PLAN_KIND, Change, Compiler, delete_open, title_from_file
from codoc.loops.lint import checked, comments
from codoc.workspace import Workspace

MAX_ADDED_PER_CALL = 25
# An alias (`f3`, `f3.7`) in free text, not inside a word or a version number.
_ALIAS = re.compile(r"(?<![A-Za-z0-9_.])f\d+(?:\.\d+)?(?![A-Za-z0-9_])")


@dataclass
class ReflectResult:
    auto: Counter = field(default_factory=Counter)
    plans: list[str] = field(default_factory=list)
    llm_calls: int = 0
    cost: float | None = None                                       # US dollars the calls reported; None when none did
    refused: list[tuple[str, str]] = field(default_factory=list)   # (bid or kind, reason)
    caused: dict[str, str] = field(default_factory=dict)            # fid -> handoff op cited
    removed: set[str] = field(default_factory=set)                  # symbols removed from the code
    ops: list[Op] = field(default_factory=list)                     # everything this pass wrote

    def summary(self) -> str:
        parts = [", ".join(f"{n} {k}" for k, n in sorted(self.auto.items())) or "no auto ops"]
        if self.plans:
            parts.append(f"{len(self.plans)} plan(s)")
        if self.llm_calls:
            parts.append(f"{self.llm_calls} LLM call(s)" + (f", ${self.cost:.4f}" if self.cost is not None else ""))
        if self.refused:
            parts.append(f"{len(self.refused)} refused")
        return " · ".join(parts)


class _Pass:
    """One pass's writer: every op lands in ``res.ops``, and its trunk ops are one batch."""

    def __init__(self, ws: Workspace, res: ReflectResult, caused_by: dict[str, str]) -> None:
        self.ws, self.res, self._caused = ws, res, caused_by
        self.plan_of: dict[str, str] = {}      # a node this pass proposed -> its plan
        self.batch = new_batch_id()

    @property
    def store(self) -> Store:
        return self.ws.store

    def cause(self, fid: str | None) -> str | None:
        return self._caused.get(fid) if fid else None

    def submit(self, bodies: list[dict], **kw) -> list[Op]:
        kw["batch"] = kw.get("batch") or self.batch
        ops = self.ws.submit(bodies, actor=LOOP, **kw)
        self.res.ops.extend(ops)
        return ops

    def open_plan(self, **kw) -> str:
        pid = self.ws.open_plan(actor=LOOP, **kw)
        self.res.ops.append(self.store.by_id[self.store.plans[pid].opened_by])
        self.res.plans.append(pid)
        return pid


def reflect(ws: Workspace, cs: ChangeSet, graph: Graph, *, propose, repo_name: str = "codebase",
            config=None, doc_language=None, allow_delete: bool = True,
            under_epoch: bool = False, landed: frozenset[str] = frozenset()) -> ReflectResult:
    store = ws.store
    res = ReflectResult()
    # Cite a hand-off when an agent session just closed, or a commit trailer names it (`landed`).
    caused_by = {fid: did for fid, did in _causes(store).items() if under_epoch or did in landed}
    res.caused = dict(caused_by)
    res.removed = {r.symbol for r in cs.removed}
    p = _Pass(ws, res, caused_by)

    # 1. Binding maintenance.
    removed_owner: dict[str, str] = {}
    bodies: list[dict] = []
    for r in cs.removed:
        b = store.bindings.get(r.symbol)
        if b:
            removed_owner[r.symbol] = b.feature
            bodies.append(_bind(K.BIND_DETACH, b.feature, r.symbol, caused_by=p.cause(b.feature)))
    # A bound chunk is judged unless the loop set the hashes it has now (it described this code
    # already). Another's binding says whose code it is, not that the prose fits. A pass stopped
    # between refresh and model call left `cs.unjudged`, judged whatever its binding says.
    stale: dict[str, str] = {}                  # bound symbol to judge -> its feature
    for c in cs.modified + cs.added:
        b = store.bindings.get(c.symbol)
        if b and (b.fingerprint != c.fingerprint or b.types_hash != c.types_hash or b.set_by != LOOP
                  or c.symbol in cs.unjudged):
            stale[c.symbol] = b.feature
            bodies.append(_bind(K.BIND_REFRESH, b.feature, c.symbol, c.fingerprint, c.types_hash,
                                caused_by=p.cause(b.feature)))
    if bodies:
        for op in p.submit(bodies):
            if op.conflict is None:
                res.auto[op.kind.split(".")[1]] += 1
    relocated: set[str] = set()
    reloc_bodies = []
    for added, removed in _relocations(cs, removed_owner):
        owner = removed_owner[removed.symbol]
        reloc_bodies.append(_bind(K.BIND_ATTACH, owner, added.symbol, added.fingerprint,
                                  added.types_hash, caused_by=p.cause(owner)))
        relocated.add(added.symbol)
    if reloc_bodies:
        for op in p.submit(reloc_bodies):
            if op.conflict is None:
                res.auto["relocate"] += 1

    # 2. Emptied features → delete plans. State-based, not edge-triggered, so a feature emptied while
    # held is proposed on the next quiet pass.
    if allow_delete:
        for fid in _emptied(store):
            if phase(store, fid) not in HELD:     # the document wins
                _delete_plan(p, fid, note="lost all of its code")

    # 3. One LLM pass over what needs judgment.
    added_unbound = [a for a in cs.added if a.symbol not in store.bindings and a.symbol not in relocated]
    modified_bound = [(c, stale[c.symbol]) for c in cs.modified + cs.added if c.symbol in stale]
    if not added_unbound and not modified_bound:
        return res
    changed_symbols = {c.symbol for c in cs.added + cs.modified + cs.removed}
    subtree, all_titles, graph_ctx = select_context(store, graph, cs.touched_files(), changed_symbols, mode="loop")
    impacted = impacted_features(store, graph, changed_symbols)
    changes: dict = {
        "added": [],
        "modified": [{"symbol": c.symbol, "current_feature_id": fid, "source": (c.source or "")[:600]}
                     for c, fid in modified_bound],
        "removed": [{"symbol": r.symbol, "current_feature_id": removed_owner.get(r.symbol)} for r in cs.removed],
        "graph": graph_ctx,
    }
    if impacted:
        changes["impacted"] = [{"feature_id": f, "via": sorted(v)} for f, v in impacted.items()]
    # The model sees aliases; an alias that names nothing stays and is refused as unknown.
    names = aliases(store, subtree)
    changes, subtree, titles = renamed(changes, names), renamed(subtree, names), renamed(all_titles, names)
    raw_ops: list[dict] = []
    mark = spent()
    for batch in _batches(added_unbound, MAX_ADDED_PER_CALL) or [[]]:
        changes["added"] = [{"symbol": a.symbol, "source": (a.source or "")[:600]} for a in batch]
        # A reason may come only from the changed code's comments or the descriptions around it.
        shown = [comments(c.get("source", "")) for k in ("added", "modified") for c in changes.get(k, [])]
        fresh, again = checked(propose, changes, subtree, titles, repo_name=repo_name, config=config,
                               doc_language=doc_language, evidence="\n".join([*shown, json.dumps(subtree, ensure_ascii=False)]))
        raw_ops.extend(fresh or [])
        titles = titles + [{"id": "(proposed this pass)", "title": o.get("title"), "parent_id": o.get("parent_id")}
                           for o in (fresh or []) if isinstance(o, dict) and o.get("kind") == "add_node" and o.get("title")]
        res.llm_calls += 1 + again
    res.cost = cost_since(mark)
    raw_ops = renamed(raw_ops, {a: real for real, a in names.items()})
    # A rationale becomes a plan note: an alias in it reads as its feature's title.
    shown_as = {a: title(store, store.feature_of(real) or real, "rejected") for real, a in names.items()}
    for raw in raw_ops:
        if isinstance(raw, dict) and isinstance(raw.get("rationale"), str):
            raw["rationale"] = _ALIAS.sub(lambda m: shown_as.get(m.group(0), m.group(0)), raw["rationale"])

    # The model may bind only what this change set added or modified.
    hashes = {c.symbol: (c.fingerprint, c.types_hash) for c in cs.added + cs.modified}
    compiler = Compiler(store, hashes=hashes, bindable=set(hashes))
    placed: set[str] = set()
    for raw in raw_ops:
        change = compiler.compile(raw)
        if change.refused:
            res.refused.append((change.kind, change.refused))
            continue
        if change.kind == "delete_node" and not (allow_delete and phase(store, change.target) not in HELD):
            continue
        if _land(p, change):
            placed.update(change.bound)

    # 4. What the model left unplaced: the feature owning most graph neighbours, else a node per file.
    homeless: dict[str, list[str]] = {}
    for a in added_unbound:
        if a.symbol in placed or a.symbol in store.bindings:
            continue
        home = graph.neighbor_feature(a.symbol, lambda s: owner_of(store, s))
        if home and store.blocks.get(home) and store.blocks[home].live:
            p.submit([_bind(K.BIND_ATTACH, home, a.symbol, a.fingerprint, a.types_hash,
                            caused_by=p.cause(home))])
            res.auto["net"] += 1
        else:
            homeless.setdefault(a.file, []).append(a.symbol)
    for file, symbols in homeless.items():
        _land(p, compiler.compile({"kind": "add_node", "title": title_from_file(file), "bindings": symbols,
                                   "rationale": "no feature covered this file"}))
    return res


def _bind(kind: str, fid: str, symbol: str, fingerprint: str = "", types_hash: str = "",
          caused_by: str | None = None) -> dict:
    body = {"kind": kind, "target": {"fid": fid}, "payload": {"symbol": symbol}}
    if kind != K.BIND_DETACH:
        body["payload"].update({"fingerprint": fingerprint, "types_hash": types_hash})
    if caused_by:
        body["caused_by"] = caused_by
    return body


def _emptied(store: Store) -> list[str]:
    """Live features with no bindings that had some once, and no delete plan of any verdict."""
    bound = {b.feature for b in store.bindings.values()}
    proposed = {pl.target for pl in store.plans.values() if pl.kind == "delete"}
    # A symbol an open plan's `bind.attach` displaced (I8) is not lost: rejecting the plan gives it back.
    for o in store.ops:
        if o.kind != K.BIND_ATTACH or o.conflict or not o.plan:
            continue
        pl = store.plans.get(o.plan)
        displaced = o.payload.get("displaced")
        if pl is not None and pl.status == "open" and displaced:
            bound.add(displaced["feature"])
    out = []
    for h in store.headings():
        if h.id in bound or h.id in proposed:
            continue
        # Any attach ever held, not a detach: a displaced symbol leaves no detach. Survives a snapshot.
        if h.id in store.bound_once:
            out.append(h.id)
    return out


def _causes(store: Store) -> dict[str, str]:
    """feature → its latest hand-off, for every hand-off no realization covers yet."""
    return {fid: w.handoffs[-1] for fid, w in store.watermarks_by_fid.items()
            if w.queued and w.handoffs}


def _relocations(cs: ChangeSet, removed_owner: dict) -> list[tuple[ChunkRef, ChunkRef]]:
    """``(added, removed)`` pairs of one bound chunk moved (same content) or renamed (unique AST shape)."""
    removed = [r for r in cs.removed if r.symbol in removed_owner]
    used: set[str] = set()
    out = []
    by_tok: dict[str, list[ChunkRef]] = {}
    for r in removed:
        by_tok.setdefault(r.fingerprint, []).append(r)
    matched: set[str] = set()
    for a in cs.added:
        cands = [c for c in by_tok.get(a.fingerprint, []) if c.symbol not in used]
        if a.fingerprint and cands:
            c = cands[0]
            used.add(c.symbol)
            matched.add(a.symbol)
            out.append((a, c))
    # A rename: a shape unique among everything removed (bound or not) and among what arrived.
    shapes_removed_all = Counter(r.types_hash for r in cs.removed if r.types_hash)
    by_shape_removed: dict[str, list[ChunkRef]] = {}
    for r in removed:
        if r.symbol not in used and r.types_hash:
            by_shape_removed.setdefault(r.types_hash, []).append(r)
    by_shape_added: dict[str, list[ChunkRef]] = {}
    for a in cs.added:
        if a.symbol not in matched and a.types_hash:
            by_shape_added.setdefault(a.types_hash, []).append(a)
    for shape, adds in by_shape_added.items():
        rems = by_shape_removed.get(shape, [])
        if len(adds) == 1 and len(rems) == 1 and shapes_removed_all[shape] == 1:
            out.append((adds[0], rems[0]))
            used.add(rems[0].symbol)
    return out


def _batches(items: list, size: int) -> list[list]:
    by_file: dict[str, list] = {}
    for a in items:
        by_file.setdefault(a.file, []).append(a)
    batches: list[list] = []
    cur: list = []
    for f in sorted(by_file):
        chunk = by_file[f]
        if cur and len(cur) + len(chunk) > size:
            batches.append(cur)
            cur = []
        cur.extend(chunk)
    if cur:
        batches.append(cur)
    return batches


def _land(p: _Pass, change: Change) -> bool:
    """Write one compiled edit as docs/workflows.md tables it; whether anything was written."""
    fid, cause = change.target, p.cause(change.target)
    if change.kind in ("attach", "detach"):
        plan = p.plan_of.get(fid)
        ops = p.submit(change.bodies, plan=plan, batch=plan, caused_by=cause)
        landed = sum(1 for o in ops if o.conflict is None)
        p.res.auto[change.kind] += landed
        return landed > 0
    if change.kind == "amend":
        # The model read the loop's open plan (``loop`` mode), so its repair joins that plan.
        own = next((pid for pid in open_plans_on(p.store, fid) if p.store.plans[pid].actor == LOOP), None)
        done = p.ws.amend(fid, rewrites=[(r.bid, r.path, r.new_md, None) for r in change.rewrites],
                          bodies=change.bodies, strikes=change.strikes, actor=LOOP, note=change.note,
                          caused_by=cause, structural=change.structural, join=own, batch=p.batch)
        p.res.ops.extend(done.ops)
        p.res.refused.extend(done.refused)
        if done.plan and done.plan != own:
            p.res.plans.append(done.plan)
        elif done.ops and not done.plan:
            p.res.auto["amend"] += 1           # a small rewording, on the trunk
        return bool(done.ops)
    if change.kind == "note":
        # On the trunk: a note changes no word of the prose.
        if not any(o.conflict is None for o in p.submit(change.bodies, caused_by=cause)):
            return False
        p.res.auto["note"] += 1
        return True
    if change.kind == "delete_node" and delete_open(p.store, fid):
        return False
    pid = p.open_plan(kind=PLAN_KIND[change.kind], target=fid, note=change.note)
    if change.kind == "add_node":
        p.plan_of[fid] = pid
    p.submit(change.bodies + strike_bodies(p.store, change.strikes, pid), plan=pid, batch=pid, caused_by=cause)
    return True


def _delete_plan(p: _Pass, fid: str, note: str) -> str:
    pid = p.open_plan(kind="delete", target=fid, note=note)
    bodies = strike_bodies(p.store, [b.id for b in p.store.body(fid)], pid)
    if bodies:
        p.submit(bodies, plan=pid, batch=pid)
    return pid
