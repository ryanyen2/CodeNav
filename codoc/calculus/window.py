"""The timeline window (docs/model.md, ``history_window``): the last ops, each with the
text of the blocks it touched right after it, plus every touched block's text before
the window. Derived by un-applying the window newest first on clones of the live fields.

Characters are found by identity in the clones, never by the block an op named: a split
or merge since moved them, and the walk has already put them back. That is also why the
un-apply is unconditional: every later effect on an op's characters is already undone.
``born``, ``dead``, ``ranks`` and ``shape`` say what held entering the window; each entry
says what its op changed, for the reader to fold forward.
"""
from __future__ import annotations

from codoc.calculus import ops as K
from codoc.calculus.ids import END, START, ref_from_json
from codoc.calculus.ops import Op
from codoc.calculus.store import Store
from codoc.calculus.text import Mark, Segment, Text

WHOLE_OP = -1          # a segment length meaning "everything this op minted"


def _fields(store: Store, bid: str) -> tuple[str, ...]:
    b = store.blocks.get(bid)
    return b.layout.text if b is not None else ()


def history_window(store: Store, limit: int = 200) -> dict:
    ops = [o for o in store.ops[-limit:] if o.conflict is None]
    clones: dict[tuple[str, str], Text] = {}
    # op -> clones that may hold its characters (a superset: indexed when made and after a
    # split or merge, the only moves); `made` keeps `holders`' hits in clone order.
    where: dict[str, set[tuple[str, str]]] = {}
    made: dict[tuple[str, str], int] = {}

    def index(key: tuple[str, str]) -> None:
        for s in clones[key].segs:
            where.setdefault(s.op, set()).add(key)

    def clone(bid: str, path: str) -> Text | None:
        key = (bid, path)
        if key not in clones:
            b = store.blocks.get(bid)
            if b is None or not isinstance(b.content.get(path), Text):
                return None
            clones[key] = b.content[path].clone()
            made[key] = len(made)
            index(key)
        return clones[key]

    def holders(path: str, chars: list[Segment], default: str | None = None) -> list[tuple[str, str]]:
        """Fields holding any of these characters: the clones, else today's store, else
        the block the op named."""
        maybe = {k for op, _, _ in chars for k in where.get(op, ()) if k[1] == path}
        hit = sorted((k for k in maybe if _holds_any(clones[k], chars)), key=made.__getitem__)
        if not hit:
            for op, _, _ in chars:
                for b, p in store.holders(op):
                    if p == path and (b.id, p) not in hit:
                        hit.append((b.id, p))
        if not hit and default and default in store.blocks:
            hit.append((default, path))
        return hit

    def touched(o: Op) -> list[tuple[str, str]]:
        p, t = o.payload, o.target
        path = p.get("path") or t.get("path", "text")
        bid = p.get("bid") or t.get("bid")
        if o.kind in (K.TEXT_DELETE, K.TEXT_RESTORE) and p.get("segments"):
            return holders(path, _segs(p["segments"]), bid)
        if o.kind == K.TEXT_INSERT:
            return holders(path, [(o.id, 0, WHOLE_OP)], bid)
        if o.kind == K.TEXT_MARK:
            return holders(path, [_one(m["start"]) for m in p.get("added", []) + p.get("removed", [])], bid)
        if o.kind in (K.TEXT_DELETE, K.TEXT_RESTORE):
            return [(bid, path)] if bid in store.blocks else []
        if o.kind == K.BLOCK_SPLIT:
            return [(bid or t["bid"], path), (p["new"], path)]
        if o.kind == K.BLOCK_MERGE:
            return [(t["into"], path), (t["bid"], path)]
        if o.kind == K.BLOCK_ADD:
            return [(t["bid"], f) for f in _fields(store, t["bid"])]
        if o.kind in (K.BLOCK_DELETE, K.BLOCK_RESTORE):
            key = "killed" if o.kind == K.BLOCK_DELETE else "revived"
            return [(i, f) for i in p.get(key, []) for f in _fields(store, i)]
        if o.kind in K.TURNS:
            out: list[tuple[str, str]] = []
            for st in p.get("steps") or []:
                if st["do"] in ("kill", "revive"):
                    for h in holders(st.get("path", "text"), _segs(st["segments"]), st.get("bid")):
                        if h not in out:
                            out.append(h)
            return out
        return []

    def unapply(o: Op) -> None:
        """Reverse one op on the clones; other kinds leave text alone."""
        p, t = o.payload, o.target
        path = p.get("path") or t.get("path", "text")
        if o.kind in (K.TEXT_DELETE, K.TEXT_RESTORE) and p.get("segments"):
            segs = _segs(p["segments"])
            for text in _each(clone, touched(o)):
                text.revive(segs) if o.kind == K.TEXT_DELETE else text.kill(segs, by="view")
        elif o.kind == K.TEXT_INSERT:
            for text in _each(clone, touched(o)):
                text.kill_op(o.id, by="view")
        elif o.kind == K.TEXT_MARK:
            for mj in p.get("added", []):
                mk = Mark.from_json(mj)
                for text in _each(clone, holders(path, [_one(mj["start"])], p.get("bid") or t.get("bid"))):
                    if mk in text.marks:
                        text.marks.remove(mk)
            for mj in p.get("removed", []):
                mk = Mark.from_json(mj)
                for text in _each(clone, holders(path, [_one(mj["start"])], p.get("bid") or t.get("bid"))):
                    if mk not in text.marks and text.holds(mk.start) and text.holds(mk.end):
                        text.marks.append(mk)
        elif o.kind == K.BLOCK_SPLIT:
            head, tail = clone(p.get("bid") or t["bid"], path), clone(p["new"], path)
            if head is None or tail is None:
                return
            first, second = (tail, head) if p.get("new_first") else (head, tail)
            first.merge(second)
            if p.get("new_first"):
                head.segs, head.marks, tail.segs, tail.marks = tail.segs, tail.marks, [], []
            index((p.get("bid") or t["bid"], path))
        elif o.kind == K.BLOCK_MERGE:
            into, dead = clone(t["into"], path), clone(t["bid"], path)
            if into is None or dead is None:
                return
            at = ref_from_json(p["at"]) if "at" in p else END
            if p.get("order") == "before":
                # The dead block's words were put in front.
                tail = into.split(at if at != END else START)
                dead.segs, dead.marks, into.segs, into.marks = into.segs, into.marks, tail.segs, tail.marks
            else:
                tail = into.split(START if at == END else at)
                dead.segs, dead.marks = tail.segs, tail.marks
            index((t["bid"], path))
        elif o.kind in K.TURNS:
            for st, undo in _unapplied(o):
                if st["do"] in ("kill", "revive"):
                    segs = _segs(st["segments"])
                    for text in _each(clone, holders(st.get("path", "text"), segs, st.get("bid"))):
                        text.revive(segs) if (st["do"] == "kill") == undo else text.kill(segs, by="view")

    entries: list[dict] = []
    born: set[str] = set()
    dead = {b.id for b in store.blocks.values() if not b.live}
    rank = {b.id: b.rank for b in store.blocks.values()}
    shape = {b.id: {"kind": b.kind, "level": b.level} for b in store.blocks.values()}
    for o in reversed(ops):
        # Walking newest first, `born` holds the blocks born after this op. A block off the
        # page reads as nothing, though the store keeps its words for anchors.
        after: dict[str, dict[str, str]] = {}
        for bid, path in touched(o):
            if bid not in born and (t := clone(bid, path)) is not None:
                after.setdefault(bid, {})[path] = "" if bid in dead else t.live_text()
        gone, back = _liveness(o)
        moved = _rank_rows(o)
        entries.append({"pos": store.position[o.id], "id": o.id, "at": o.at, "actor": o.actor, "kind": o.kind,
                        "batch": o.batch, "batch_first": store.batch_first.get(o.batch, store.position[o.id]),
                        "plan": o.plan, "caused_by": o.caused_by, "blocks": after, "inverse": list(o.inverse),
                        "live": {**{i: False for i in gone}, **{i: True for i in back}},
                        "ranks": {i: rank[i] for i, _ in moved if i in rank},
                        "shape": {i: dict(shape[i]) for i, _ in _shape_rows(o) if i in shape}})
        unapply(o)
        dead.difference_update(gone)
        dead.update(back)
        rank.update(moved)
        for i, was in _shape_rows(o):
            if i in shape:
                shape[i].update(was)
        if o.kind == K.BLOCK_ADD:
            born.add(o.target["bid"])
        elif o.kind == K.BLOCK_SPLIT and not o.payload.get("new_takes"):
            born.add(o.payload["new"])
    entries.reverse()
    before: dict[str, dict[str, str]] = {}
    for (bid, path), t in clones.items():
        if bid not in born:
            before.setdefault(bid, {})[path] = "" if bid in dead else t.live_text()
    named = {bid for bid, _ in clones} | born | {i for e in entries for i in e["live"]} | {i for e in entries for i in e["ranks"]}
    return {"start": (store.position[ops[0].id] if ops else store.pos), "head": store.pos, "before": before,
            "born": sorted(born), "dead": sorted(dead & named),
            "ranks": {b: r for b, r in rank.items() if b in named},
            # For blocks the projection no longer shows as they were (deleted, kind changed).
            "shape": {b: shape[b] for b in sorted(named) if b in shape},
            "ops": entries}


def _liveness(o: Op) -> tuple[list[str], list[str]]:
    """The blocks this op took off the page, and those it put back."""
    p = o.payload
    if o.kind == K.BLOCK_DELETE:
        return [str(i) for i in p.get("killed", [])], []
    if o.kind == K.BLOCK_RESTORE:
        return [], [str(i) for i in p.get("revived", [])]
    if o.kind == K.BLOCK_MERGE:
        return [str(o.target.get("bid"))], []
    if o.kind == K.BLOCK_SPLIT and p.get("new_takes"):
        return [], [str(p.get("new"))]              # a merge's inverse revives the block
    if o.kind in K.TURNS:
        blocks = [str(st["bid"]) for st in p.get("steps") or [] if st["do"] == "kill_block"]
        return ([], blocks) if o.kind == K.PLAN_REOPEN else (blocks, [])
    return [], []


def _unapplied(o: Op) -> list[tuple[dict, bool]]:
    """``(step, undo?)`` in un-apply order: a verdict's newest first undone, a reopen's
    oldest first redone."""
    steps = o.payload.get("steps") or []
    return [(st, True) for st in reversed(steps)] if o.kind != K.PLAN_REOPEN else [(st, False) for st in steps]


def _set_rows(o: Op, keys: tuple[str, ...]) -> list[tuple[str, dict]]:
    """(block, its ``keys`` before ``o``) per ``set`` step, in un-apply order."""
    out = []
    for st, undo in _unapplied(o):
        was = st.get("from" if undo else "to") or {}
        if st["do"] == "set" and (row := {k: was[k] for k in keys if k in was}):
            out.append((str(st["bid"]), row))
    return out


def _shape_rows(o: Op) -> list[tuple[str, dict]]:
    """(block, its kind and level before ``o``)."""
    p = o.payload
    if o.kind == K.BLOCK_SET and o.target.get("path") == "kind":
        return [(str(o.target["bid"]), {"kind": str(p.get("prev")), "level": int(p.get("prev_level") or 0)})]
    if o.kind == K.BLOCK_SET and o.target.get("path") == "level":
        return [(str(o.target["bid"]), {"level": int(p.get("prev") or 0)})]
    if o.kind in K.TURNS:
        return _set_rows(o, ("kind", "level"))
    return []


def _rank_rows(o: Op) -> list[tuple[str, str]]:
    """(block, its rank before ``o``): a move's ``prev`` (a restore's inverse), a
    verdict's ``set`` steps."""
    if o.kind in K.TURNS:
        return [(b, str(row["rank"])) for b, row in _set_rows(o, ("rank",))]
    if o.kind == K.BLOCK_MOVE:
        rows = o.payload.get("prev")
        if rows is None and o.inverse:
            rows = (o.inverse[0].get("payload") or {}).get("restore")
    else:
        return []
    return [(str(r[0]), str(r[1])) for r in (rows or [])]


def _segs(segments) -> list[Segment]:
    return [(str(s[0]), int(s[1]), int(s[2])) for s in segments or ()]


def _one(ref) -> Segment:
    return (str(ref[0]), int(ref[1]), 1)


def _holds_any(t: Text, chars: list[Segment]) -> bool:
    return any(s.op == op and (ln == WHOLE_OP or (s.k0 < k0 + ln and s.k0 + len(s.chars) > k0))
               for s in t.segs for op, k0, ln in chars)


def _each(clone, keys):
    for bid, path in keys:
        text = clone(bid, path)
        if text is not None:
            yield text

