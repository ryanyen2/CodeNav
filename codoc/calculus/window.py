"""The timeline window (docs/model.md, ``history_window``): the last ``limit`` ops with, per
op, the text of every block it touched as it read right after the op, and
each touched block's text as it read before the window, both as
``{bid: {field: text}}`` over every Text field of the block. Derived by
un-applying the window backwards on clones of the live fields, so the
reconstruction is exact (a fuzz test checks it against a prefix replay) and the
editor's scrubber never pushes old prose through the recorder. Each entry
carries the op's recorded inverse, which is what undo submits.

Characters are found **by identity, in the clones**, never by the block an op
named: a split or a merge since then moved them, and the walk has already put
them back where they were. Today's store answers only when no clone holds
them. That is also what makes the un-apply unconditional: by the time an op is
reversed, every later effect on its characters is already gone, so whatever
state they are in is the one this op left.

A block born inside the window is absent from ``before`` and named in ``born``,
so a reader never shows it before it existed. Three more facts are folded
forward by the reader the same way ``before`` is. For each, the window says
what was true entering it and what each op changed:

- ``dead`` and each entry's ``live``: which blocks were not on the page. A
  reader without this shows a deleted paragraph on every page after its
  deletion, and a merged-away one as an empty phantom, because their text is
  still in the store.
- ``ranks``: per block, the rank it held ENTERING the window, folded back from
  each op that displaced one: a move, or a verdict's ``set`` step, read from
  the side the op left (a reopen undid its steps, so that is their ``to``).
  Each entry's ``ranks`` is the same kind of row for that op alone, read
  forward like its ``blocks``: what the page looked like once it had applied.
  What never moved keeps today's rank, which is what it had; a reader folds the
  two together.

Each entry carries ``batch_first``: where its batch began, so an undo can tell
a batch it holds whole from one that reaches back past the window.
"""
from __future__ import annotations

from codoc.calculus import ops as K
from codoc.calculus.ids import END, ref_from_json
from codoc.calculus.ops import Op
from codoc.calculus.store import Store
from codoc.calculus.text import START, Mark, Segment, Text

WHOLE_OP = -1          # a character range standing for "everything this op minted"


def _fields(store: Store, bid: str) -> tuple[str, ...]:
    """The Text fields the window reports for a block: every one of its layout."""
    b = store.blocks.get(bid)
    return b.layout.text if b is not None else ()


def history_window(store: Store, limit: int = 200) -> dict:
    ops = [o for o in store.ops[-limit:] if o.conflict is None]
    clones: dict[tuple[str, str], Text] = {}
    # Which clones may hold characters of an op, and the order the clones were
    # made in, so `holders` looks only at those and still lists its hits in the
    # clones' order. A superset: a clone gets an entry when it is made and
    # again after a split or a merge moves characters into it, which are the
    # only ways characters change fields; kills and revives keep them in place.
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
        """Every field holding any of these characters as the walk has them
        now: the clones first, today's store when none of them does, and the
        block the op named when the store has lost them too."""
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
        """Reverse one op on the clones. Anything not listed leaves text alone."""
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
            # The half that kept the text is `head` unless the new block came first.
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
                # The dying block's words were put in front: they are the head.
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
        # A block born after this op did not exist then, and `born` holds
        # exactly those, since we are walking newest first.
        # A block that was not on the page then read as nothing, whatever text
        # the store still holds for it: a deleted paragraph keeps its words so
        # an anchor can still name them, and a reader that showed them would
        # put the paragraph back on every page after its deletion.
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
            # A block the window names but the projection does not (one deleted
            # inside it, or one whose kind has changed since) has nowhere else
            # to say what it was. Folded forward like the ranks.
            "shape": {b: shape[b] for b in sorted(named) if b in shape},
            "ops": entries}


def _liveness(o: Op) -> tuple[list[str], list[str]]:
    """The blocks this op took off the page, and the blocks it put back."""
    p = o.payload
    if o.kind == K.BLOCK_DELETE:
        return [str(i) for i in p.get("killed", [])], []
    if o.kind == K.BLOCK_RESTORE:
        return [], [str(i) for i in p.get("revived", [])]
    if o.kind == K.BLOCK_MERGE:
        return [str(o.target.get("bid"))], []
    if o.kind == K.BLOCK_SPLIT and p.get("new_takes"):
        return [], [str(p.get("new"))]              # a merge's inverse brings the dead block back
    if o.kind in K.TURNS:
        blocks = [str(st["bid"]) for st in p.get("steps") or [] if st["do"] == "kill_block"]
        return ([], blocks) if o.kind == K.PLAN_REOPEN else (blocks, [])
    return [], []


def _unapplied(o: Op) -> list[tuple[dict, bool]]:
    """A verdict's steps in the order un-applying it meets them, each with
    whether that is undoing it. A verdict did its steps, so un-applying it
    undoes them newest first; a reopen undid them, so un-applying it does them
    again, oldest first."""
    steps = o.payload.get("steps") or []
    return [(st, True) for st in reversed(steps)] if o.kind != K.PLAN_REOPEN else [(st, False) for st in steps]


def _set_rows(o: Op, keys: tuple[str, ...]) -> list[tuple[str, dict]]:
    """(block, its ``keys`` before ``o``) for each ``set`` step of a verdict,
    in the order un-applying the op meets them, so folding them in turn leaves
    what the block had before the op."""
    out = []
    for st, undo in _unapplied(o):
        was = st.get("from" if undo else "to") or {}
        if st["do"] == "set" and (row := {k: was[k] for k in keys if k in was}):
            out.append((str(st["bid"]), row))
    return out


def _shape_rows(o: Op) -> list[tuple[str, dict]]:
    """(block, what its kind and level were before ``o``). Only ``block.set``
    and a verdict undoing one change either."""
    p = o.payload
    if o.kind == K.BLOCK_SET and o.target.get("path") == "kind":
        return [(str(o.target["bid"]), {"kind": str(p.get("prev")), "level": int(p.get("prev_level") or 0)})]
    if o.kind == K.BLOCK_SET and o.target.get("path") == "level":
        return [(str(o.target["bid"]), {"level": int(p.get("prev") or 0)})]
    if o.kind in K.TURNS:
        return _set_rows(o, ("kind", "level"))
    return []


def _rank_rows(o: Op) -> list[tuple[str, str]]:
    """(block, the rank it held before ``o``). A move records what it
    displaced as ``prev`` (or, when it is itself a restore, in its inverse); a
    verdict records it in its ``set`` steps."""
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
    """A single character, as a one-long segment."""
    return (str(ref[0]), int(ref[1]), 1)


def _holds_any(t: Text, chars: list[Segment]) -> bool:
    return any(s.op == op and (ln == WHOLE_OP or (s.k0 < k0 + ln and s.k0 + len(s.chars) > k0))
               for s in t.segs for op, k0, ln in chars)


def _each(clone, keys):
    for bid, path in keys:
        text = clone(bid, path)
        if text is not None:
            yield text

