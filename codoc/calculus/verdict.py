"""``plan.accept``, ``plan.reject`` and their undo ``plan.reopen`` (docs/concurrency.md,
Plans and verdicts).

A verdict computes its steps from the decision and the plan's ops every time it applies,
replay included, so a log cannot carry an effect its verdict would not have. Each step
names what it changed by identity and carries what it replaced, so undoing it needs the
step alone. A reopen undoes the recorded steps newest first.
"""
from __future__ import annotations

from codoc.calculus import ops as K
from codoc.calculus.derive import without_plans
from codoc.calculus.doc import HEADING, Block, level_for
from codoc.calculus.ids import OpId
from codoc.calculus.ops import Conflict, Op, body
from codoc.calculus.store import Binding, Plan, Store
from codoc.calculus.text import SUGGEST_DEL, SUGGEST_MARK, Mark, MarkError, struck_chars


def _plan_ops(store: Store, plan: Plan) -> list[Op]:
    return [store.by_id[i] for i in plan.ops if i in store.by_id and store.by_id[i].conflict is None]


def _closure(plan_ops: list[Op], subset: list[OpId]) -> list[OpId]:
    """The accepted ops plus every plan op that minted an anchor or block they use."""
    by_id = {o.id: o for o in plan_ops}
    creators: dict[str, OpId] = {}
    for o in plan_ops:
        if o.kind == K.BLOCK_ADD:
            creators[o.target["bid"]] = o.id
        elif o.kind == K.BLOCK_SPLIT:
            creators[o.payload.get("new", "")] = o.id
    want = {i for i in subset if i in by_id}
    changed = True
    while changed:
        changed = False
        for i in list(want):
            o = by_id[i]
            deps = [v[0] for key in K.ANCHOR_KEYS
                    if isinstance(v := o.payload.get(key), list) and len(v) == 2 and v[0] in by_id]
            dep = creators.get(o.payload.get("bid") or o.target.get("bid") or o.target.get("fid") or "")
            if dep:
                deps.append(dep)
            for d in deps:
                if d not in want:
                    want.add(d)
                    changed = True
    return [o.id for o in plan_ops if o.id in want]


# The step vocabulary is the table in docs/concurrency.md (Plans and verdicts, Steps).

_SHAPE = ("kind", "level", "rank", "ranked_by")      # a `set` step's block attributes; other keys are content
_BINDING = ("feature", "symbol", "fingerprint", "types_hash", "set_by")


def _seglist(v) -> list[tuple[str, int, int]]:
    return [(str(o), int(k), int(n)) for o, k, n in v]


def _mark_step(block: Block, path: str, m: Mark, on: bool) -> dict:
    """A ``mark`` step, with the characters it covers: undoing it finds the mark by them,
    so a split, merge or move since does not hide it."""
    return {"do": "mark", "bid": block.id, "path": path, "mark": m.to_json(), "on": on,
            "segments": [list(x) for x in block.text(path).segments_between(m.start, m.end)]}


def _run(store: Store, me: Op, steps, touched: set[str], undo_of: str | None = None) -> list[dict]:
    """Do ``steps``, or with ``undo_of`` (their verdict) undo them newest first. Returns
    them as they took effect, in list order, without the ones that changed nothing."""
    order = list(reversed(steps)) if undo_of else list(steps)
    done = [_step(store, me, s, touched, undo_of) for s in order]
    if undo_of:
        done.reverse()
    return [x for d in done for x in d]


def _step(store: Store, me: Op, s: dict, touched: set[str], undo_of: str | None) -> list[dict]:
    fwd = undo_of is None
    do = s["do"]
    if do in ("kill", "revive"):
        dies = (do == "kill") == fwd
        if s.get("by"):
            by, actor, at = str(s["by"]), s.get("actor", ""), s.get("at", "")
        else:                   # this op, or the verdict being undone
            by, actor, at = (me.id, me.actor, me.at) if fwd else (undo_of, "", "")
        segs = _seglist(s["segments"])
        out = []
        for block, p in _holders_of(store, segs):
            t = block.text(p)
            got = t.kill(segs, by=by, by_actor=actor, by_at=at) if dies else t.revive(segs, by=by)
            if got:
                out.append({**s, "bid": block.id, "path": p, "segments": [list(g) for g in got]})
                touched.add(block.id)
        return out
    if do == "mark":
        mk, segs = Mark.from_json(s["mark"]), _seglist(s["segments"])
        named = lambda ref: any(o == ref[0] and k <= ref[1] < k + n for o, k, n in segs)
        out = []
        for block, p in _holders_of(store, segs):
            t = block.text(p)
            if bool(s["on"]) == fwd:
                ends = t.bounds(segs)
                got = [x for x in ([mk.piece(*ends)] if ends else []) if x not in t.marks]
                t.marks.extend(got)
            else:
                got = [x for x in t.marks if x.piece(mk.start, mk.end) == mk and named(x.start)]
                t.marks = [x for x in t.marks if x not in got]
            if got:
                store.index_text(block.id, p, t)
                touched.add(block.id)
                out += [{**s, "bid": block.id, "path": p, "mark": x.to_json()} for x in got]
        return out
    if do == "set":
        b = store.blocks[s["bid"]]
        frm, to = dict(s.get("from") or {}), dict(s.get("to") or {})
        want, keys = (to if fwd else frm), list(dict.fromkeys([*frm, *to]))
        if not fwd and "rank" in to and b.ranked_by != to["ranked_by"]:
            return []           # ranked since the verdict: that move stands
        was = _read(b, keys)
        for k in keys:
            if k == "rank":
                store.set_rank(b.id, want[k], want["ranked_by"])
            elif k == "ranked_by":
                continue        # set with the rank
            elif k in _SHAPE:
                setattr(b, k, want[k])
            elif k in want:
                b.content[k] = want[k]
            else:
                b.content.pop(k, None)
        if "kind" in keys or "level" in keys:
            b.level = level_for(b.kind, b.level)
        now = _read(b, keys)
        if now == was:
            return []
        touched.add(b.id)
        out = {k: v for k, v in s.items() if k not in ("detached", "attached", "held")}
        out.update({"from": was, "to": now} if fwd else {"from": now, "to": was})
        if "kind" in keys:
            # As `block.set` has it: an undo takes back the symbols the record names
            # (`bindings`), a reopen the ones this step `detached`; values from the block.
            named = s.get("bindings") if fwd else s.get("detached")
            kept = [dict(e) for e in b.detached if e.get("set")]
            detached, attached = store.refeature(b, was["kind"], [e["symbol"] for e in named or []])
            out.update({k: v for k, v in (("detached", detached), ("attached", attached)) if v})
            gone = {e["symbol"] for e in detached}
            if fwd and (held := [e for e in kept if e["symbol"] in gone]):
                out["held"] = held          # the entries leaving replaced
            if not fwd and s.get("detached"):
                # The block keeps what it kept before the verdict: the entries the step's
                # leaving wrote go, and the ones it replaced come back in place.
                prior = {e["symbol"]: dict(e) for e in s.get("held") or []}
                ours = {e["symbol"] for e in s["detached"]}
                b.detached = [prior.get(d["symbol"], d) if d.get("set") else d for d in b.detached
                              if not (d.get("set") and d["symbol"] in ours - prior.keys())]
        return [out]
    if do == "void":
        b, move = store.blocks[s["bid"]], str(s["op"])
        if fwd == (move in b.void):
            return []
        if fwd:
            b.void[move] = list(s["to"])
        else:
            del b.void[move]
        touched.add(b.id)
        return [dict(s)]
    if do == "kill_block":
        b = store.blocks[s["bid"]]
        if fwd and b.live:
            feature = str(s.get("in") or "")
            b.kill(me.id, me.actor, me.at, feature)
            if feature:
                store.removed.setdefault(feature, set()).add(b.id)
        elif not fwd and b.dead == undo_of:
            b.revive()
        else:
            return []
        touched.add(b.id)
        return [dict(s)]
    if do == "keep":
        # At its index, so a reopen puts a dropped entry back where it was.
        b, key = store.blocks[s["bid"]], str(s["symbol"])
        want = s.get("to") if fwd else s.get("from")
        i = next((j for j, d in enumerate(b.detached) if d.get("set") and d["symbol"] == key), None)
        was = b.detached[i] if i is not None else None
        if was == want:
            return []
        if i is None:
            i = min(int(s.get("at", len(b.detached))), len(b.detached))
        else:
            del b.detached[i]
        if want:
            b.detached.insert(i, {**want, "set": True})
        touched.add(b.id)
        return [{**s, "from": was, "to": want, "at": i} if fwd else {**s, "from": want, "to": was, "at": i}]
    if do == "bind":
        key = str(s["symbol"])
        want = s.get("to") if fwd else s.get("from")
        owner = store.blocks.get(want["feature"]) if want else None
        if want and (owner is None or not owner.live or owner.kind != HEADING):
            # Only a live heading owns code: a reject unbinds, a reopen leaves it.
            if not fwd:
                return []
            want = None
        cur = store.bindings.get(key)
        if want:
            store.bindings[key] = Binding(want["feature"], key, want.get("fingerprint", ""), want.get("types_hash", ""),
                                          want.get("set_by", ""))
            touched.add(want["feature"])
        else:
            store.bindings.pop(key, None)
        if cur is not None:
            touched.add(cur.feature)
        was = cur.to_json() if cur else None
        return [{**s, "from": was, "to": want} if fwd else {**s, "from": want, "to": was}]
    # detach, the one kind left: only this module writes steps
    if fwd:
        got = store.detach_dead([s["fid"]])
        if not got:
            return []
        touched.add(s["fid"])
        return [{"do": "detach", "fid": s["fid"], "bindings": got}]
    touched.update(store.reattach(s.get("bindings") or []))
    return [dict(s)]


def _read(b: Block, keys) -> dict:
    return {k: (getattr(b, k) if k in _SHAPE else b.content[k]) for k in keys if k in _SHAPE or k in b.content}


def _holders_of(store: Store, segs) -> list[tuple[Block, str]]:
    """Every field holding characters of these segments' ops."""
    seen: dict[tuple[str, str], tuple[Block, str]] = {}
    for o in dict.fromkeys(s[0] for s in segs):
        for b, p in store.holders(o):
            seen.setdefault((b.id, p), (b, p))
    return list(seen.values())


def _undo_steps(store: Store, o: Op, undone: list[Op]) -> list[dict]:
    """The steps that undo one plan op, read from the op and the store as they are now.

    A set goes to its value with every ``undone`` and rejected plan's set taken out
    (``derive.without_plans``): a later set by anyone else stands, so rejecting every
    plan that set a field, in any order, leaves what was there before them. A move is
    put back only while it still ranks the block, else voided. A binding goes back to
    the owner it displaced unless someone re-bound it since."""
    p, t = o.payload, o.target
    if o.kind == K.TEXT_INSERT:
        return [{"do": "kill", "bid": p["bid"], "path": p["path"], "segments": [[o.id, 0, len(p["text"])]]}]
    if o.kind == K.TEXT_DELETE:
        # A restore's undo killed as the delete it undid.
        by = (p["by"], p.get("by_actor", ""), p.get("by_at", "")) if p.get("by") else (o.id, o.actor, o.at)
        return [{"do": "revive", "bid": p["bid"], "path": p["path"], "segments": p["segments"],
                 "by": by[0], "actor": by[1], "at": by[2]}]
    if o.kind == K.TEXT_RESTORE:
        undone = store.by_id.get(str(p.get("by") or ""))
        return [{"do": "kill", "bid": p["bid"], "path": p["path"], "segments": p["segments"], "by": p.get("by"),
                 "actor": undone.actor if undone else "", "at": undone.at if undone else ""}]
    if o.kind == K.TEXT_MARK:
        # A plan's toggle is a record beside the trunk, found by its placer.
        return [_mark_step(b, f, m, False) for b, f, m in store.placed_by(o.id) if m in b.text(f).proposals(o.plan)]
    if o.kind in (K.BLOCK_ADD, K.BLOCK_SPLIT):
        b = store.blocks.get(t["bid"] if o.kind == K.BLOCK_ADD else p["new"])
        if b is not None and b.live and all(b.content[f].live_len() == 0 for f in b.layout.text):
            return [{"do": "kill_block", "bid": b.id}]
        return []
    if o.kind == K.BLOCK_SET:
        b, path = store.blocks.get(t["bid"]), t["path"]
        if b is None or not b.live:
            return []
        absent, value, took = without_plans(store, b, path, ("rejected",), undone)
        to = {} if absent else {path: value}
        if path == "kind":                                  # a kind set wrote the level too
            to["level"] = without_plans(store, b, "level", ("rejected",), undone)[1]
        step = {"do": "set", "bid": b.id, "from": _read(b, list(to) or [path]), "to": to}
        if path != "kind":
            return [step]
        # The code the heading lost: what this set and every set the walk took out took off.
        # A symbol bound by an attach this verdict also takes back is not lost: the block
        # first gets back what it kept before that attach (`_unkeep`).
        mine = {u.id for u in undone}
        lost, first = {}, []
        for x in (o, *took):
            for e in x.payload.get("detached") or []:
                y = _attached_by(store, x, e["symbol"])
                if y is not None and y.id in mine:
                    first += [k for k in _unkeep(store, y) if k not in first]
                    if "prev_fingerprint" not in y.payload:
                        continue
                lost.setdefault(e["symbol"], e)
        if not lost:
            return [*first, step]
        if b.kind != HEADING:
            step["bindings"] = list(lost.values())
            return [*first, step]
        # Still a heading (an open plan made it one again): bind the lost code directly,
        # from what the block keeps once `first` has run.
        kept = {e["symbol"]: e for e in b.detached if e.get("set")} | {k["symbol"]: k["to"] for k in first}
        return [*first, step] + [{"do": "bind", "symbol": k, "from": None,
                                  "to": {f: e.get(f, "") for f in _BINDING}}
                                 for k, e in kept.items() if e and k in lost and k not in store.bindings]
    if o.kind == K.BLOCK_MOVE:
        out = []
        for bid, *was in p.get("prev", []):
            b = store.blocks[bid]
            if b.ranked_by != o.id:
                out.append({"do": "void", "bid": bid, "op": o.id, "to": was})
                continue
            rank, level, by = b.unvoid(*was)
            to = {"rank": rank, "ranked_by": by, **({"level": level} if b.kind == HEADING else {})}
            out.append({"do": "set", "bid": bid, "from": _read(b, list(to)), "to": to})
        return out
    if o.kind == K.BIND_ATTACH:
        key, fid = p["symbol"], t["fid"]
        cur = store.bindings.get(key)
        out = _unkeep(store, o)
        # A kind set this verdict also takes back took this binding off: what is bound now
        # came back for another reason, and stays.
        taken = any(x.kind == K.BLOCK_SET and x.target.get("bid") == fid and x.target.get("path") == "kind"
                    and key in {e["symbol"] for e in x.payload.get("detached") or []}
                    and getattr(_attached_by(store, x, key), "id", None) == o.id for x in undone)
        if "prev_fingerprint" in p:
            # A refresh gives the old hashes back.
            to = {**cur.to_json(), **_old_hashes(p)} if cur is not None else None
        else:
            to = p.get("displaced")
        if cur is None:
            # A kind change took it off: back to the owner it displaced.
            return out + ([{"do": "bind", "symbol": key, "from": None, "to": to}] if to and (out or taken) else [])
        if cur.feature != fid or taken:
            return out
        if to is None and p.get("kept") and _owed(store, o, undone):
            # Owed from before this attach: back to what the block kept then.
            to = {k: p["kept"].get(k, "") for k in _BINDING}
        return out + [{"do": "bind", "symbol": key, "from": cur.to_json(), "to": to}]
    return []


def _owed(store: Store, y: Op, undone: list[Op]) -> bool:
    """Whether ``y``'s block would hold the symbol without ``y``: an older kind set that
    took it off is taken out, and its plan was rejected after ``y`` (so that reject
    could not give it back while ``y`` held it)."""
    b, key, at = store.blocks.get(y.target["fid"]), y.payload["symbol"], store.position.get(y.id, -1)
    if b is None or not b.live or b.kind != HEADING:
        return False
    return any(store.position.get(x.id, -1) < at < store.position.get(getattr(store.plans.get(x.plan or ""), "verdict", ""), -1)
               and key in {e["symbol"] for e in x.payload.get("detached") or []}
               for x in without_plans(store, b, "kind", ("rejected",), undone)[2])


def _old_hashes(p: dict) -> dict:
    """The hashes and setter a refresh replaced."""
    return {"fingerprint": p.get("prev_fingerprint", ""), "types_hash": p.get("prev_types_hash", ""),
            "set_by": p.get("prev_set_by", "")}


def _attached_by(store: Store, x: Op, symbol: str) -> Op | None:
    """The newest ``bind.attach`` of ``symbol`` to ``x``'s block before kind set ``x``."""
    bid, at = x.target["bid"], store.position.get(x.id, -1)
    return next((y for y in reversed(store.ops_on([bid])) if store.position[y.id] < at and y.kind == K.BIND_ATTACH
                 and y.conflict is None and y.target.get("fid") == bid and y.payload.get("symbol") == symbol), None)


def _unkeep(store: Store, y: Op) -> list[dict]:
    """The ``keep`` step giving ``y``'s block back what it kept for the symbol before
    ``y``, so a later kind-change undo does not bring back code only ``y`` bound.
    Empty unless a kind change since took ``y``'s binding off."""
    p, fid = y.payload, y.target["fid"]
    held = store.kept(fid, p["symbol"])
    if held is None or held == p.get("kept"):
        return []
    to = {**held, **_old_hashes(p)} if "prev_fingerprint" in p else p.get("kept")
    return [{"do": "keep", "bid": fid, "symbol": p["symbol"], "from": held, "to": to}]


def _proposed_marks(store: Store, pid: str, accepted: set[str]) -> list[tuple[Block, str, Mark]]:
    """The plan's ``suggest_mark`` records whose op was accepted, in placing order."""
    out: list[tuple[Block, str, Mark, int]] = []
    for block in store.blocks.values():
        for p in block.layout.text:
            for m in block.text(p).proposals(pid, SUGGEST_MARK):
                if m.op in accepted:
                    out.append((block, p, m, store.position.get(m.op, 0)))
    out.sort(key=lambda t: t[3])
    return [(b, p, m) for b, p, m, _ in out]


def _apply_proposals(store: Store, pid: str, take: set[str], touched: set[str]) -> list[dict]:
    """Accepted mark proposals become trunk marks, under their proposer and op: the
    only moment a plan's toggle touches the trunk."""
    steps: list[dict] = []
    for block, p, m in _proposed_marks(store, pid, take):
        t = block.text(p)
        want = {k[2:]: v for k, v in m.attrs.items() if k.startswith("a:")}
        try:
            removed, added = t.set_mark(m.attrs.get("mark", ""), want, m.start, m.end, bool(m.attrs.get("on")),
                                        actor=m.actor, op=m.op, at=m.at)
        except MarkError:
            # Already removed: the document is in the asked-for state, so agree.
            removed, added = [], []
        t.marks.remove(m)
        store.index_text(block.id, p, t)
        touched.add(block.id)
        steps += [_mark_step(block, p, x, on)
                  for x, on in [*((x, False) for x in removed), *((x, True) for x in added), (m, False)]]
    return steps


def verdict(store: Store, op: Op, touched: set[str], accept: bool):
    """Reads only ``subset`` from the payload; the rest is computed from the plan's ops as
    they are now, so a redo is judged against the plan as it has become."""
    pid = op.target["pid"]
    plan = store.plans.get(pid)
    if plan is None:
        raise Conflict("no_plan", pid)
    if plan.status != "open":
        raise Conflict("plan_not_open", pid)
    p = op.payload
    every = _plan_ops(store, plan)
    _touch_plan(store, plan, every, touched)
    if "verdict" in p:
        # A snapshot's folded verdict: its blocks already hold what it did.
        _decide(store, plan, op, accept, str(p["verdict"]))
        return {"verdict": plan.verdict}, [body(K.PLAN_REOPEN, {"pid": pid}, {"by": plan.verdict})]
    subset = p.get("subset") if accept else None
    if not accept:
        take: set[str] = set()
    elif subset is None:
        take = {o.id for o in every}
    else:
        take = set(_closure(every, [str(s) for s in subset]))
    if accept and plan.kind == "delete" and plan.target and plan.target not in store.blocks:
        raise Conflict("no_feature", plan.target)
    strike = [(b, f, m) for o in every if o.id in take and o.kind == K.TEXT_MARK
              and o.payload.get("kind") == SUGGEST_DEL and o.payload.get("on", True)
              for b, f, m in store.placed_by(o.id)]
    steps: list[dict] = []
    undone = [o for o in every if o.id not in take]
    for o in reversed(undone):
        steps += _run(store, op, _undo_steps(store, o, undone), touched)
    for b, f, m in strike:
        if m in b.text(f).marks:
            steps += _run(store, op, [{"do": "kill", "bid": b.id, "path": f, "segments": [list(c) for c in struck_chars(m)]},
                                      _mark_step(b, f, m, False)], touched)
    if accept:
        steps += _apply_proposals(store, plan.id, take, touched)
        # Already deleted by hand: agree rather than conflict.
        if plan.kind == "delete" and plan.target and store.blocks[plan.target].live:
            steps += _run(store, op, [{"do": "kill_block", "bid": b.id, "in": plan.target} for b in store.body(plan.target)]
                          + [{"do": "detach", "fid": plan.target}], touched)
    _decide(store, plan, op, accept, op.id)
    record: dict = {"rejected": [o.id for o in every if o.id not in take], "steps": steps}
    if accept:
        record = {"subset": subset, "accepted": [o.id for o in every if o.id in take], **record}
    return record, [body(K.PLAN_REOPEN, {"pid": pid}, {"by": op.id})]


def _decide(store: Store, plan: Plan, op: Op, accept: bool, verdict_op: str) -> None:
    plan.status, plan.decided_by, plan.verdict = ("accepted" if accept else "rejected"), op.actor, verdict_op
    store.open_plans.pop(plan.id, None)


def reopen(store: Store, op: Op, touched: set[str]):
    """Undo the current verdict's recorded steps; reads only ``by``."""
    pid = op.target["pid"]
    plan = store.plans.get(pid)
    if plan is None:
        raise Conflict("no_plan", pid)
    if plan.status == "open":
        raise Conflict("plan_open", pid)
    by = str(op.payload["by"])
    if by != plan.verdict:
        raise Conflict("not_current_verdict", by)
    decided = store.by_id.get(by)
    if decided is None or decided.kind not in (K.PLAN_ACCEPT, K.PLAN_REJECT) or decided.target.get("pid") != pid:
        # A fold archived it with the plan's ops, which any later verdict would have to judge.
        raise Conflict("verdict_folded", by)
    undone = _run(store, op, decided.payload["steps"], touched, undo_of=by)
    was = plan.status
    plan.status, plan.decided_by, plan.verdict = "open", "", ""
    store.open_plans[pid] = plan
    _touch_plan(store, plan, _plan_ops(store, plan), touched)
    subset = decided.payload.get("subset")
    redo = body(decided.kind, {"pid": pid}, {} if subset is None else {"subset": subset})
    return {"from": was, "by": by, "steps": undone}, [redo]


def _touch_plan(store: Store, plan: Plan, pops: list[Op], touched: set[str]) -> None:
    """A verdict is history of the plan's target and every block its ops landed in."""
    if plan.target and plan.target in store.blocks:
        touched.add(plan.target)
    for o in pops:
        for key in ("bid", "into", "fid"):
            b = o.payload.get(key) if key == "bid" else o.target.get(key)
            if b in store.blocks:
                touched.add(b)
        nb = o.payload.get("new") if o.kind == K.BLOCK_SPLIT else None
        if nb in store.blocks:
            touched.add(nb)
