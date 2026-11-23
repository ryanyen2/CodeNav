"""The publisher's memo is a pure-function cache (docs/model.md, Cache keys):
after any op, a warm ``Publisher`` writes what a cold one would, byte for
byte, and a move re-derives only the features whose body it changed."""
import random

from codoc.calculus import ops as K
from codoc.calculus.apply import apply
from codoc.calculus.doc import HEADING, PARAGRAPH
from codoc.calculus.ids import START
from codoc.calculus.store import Store
from codoc.daemon.publish import Publisher
from tests.helpers import Clock, Mint, heading, invert, paragraph

FILES = ("projection.json", "tree.codoc", "history.json", "realize.md")
ROOT = "/repo"      # realize.md names the root; the same for both publishers


def tree(clock: Clock) -> tuple[Store, Mint, Mint, Mint]:
    """Two groups of two bound features each, written by the loop."""
    s, loop = Store(), Mint("loop", "loop", clock)
    me, mate = Mint("me", "human:local", clock), Mint("mate", "human:b", clock)
    after = START
    for t, feats in (("t1", ("a", "b")), ("t2", ("c", "d"))):
        heading(loop, s, t, f"Theme {t}", level=1, after=after)
        paragraph(loop, s, f"{t}p", f"About {t}.", after=t)
        after = f"{t}p"
        for f in feats:
            heading(loop, s, f, f"Feature {f}", level=2, after=after)
            paragraph(loop, s, f"{f}1", f"{f} does one thing.", after=f)
            paragraph(loop, s, f"{f}2", f"{f} does another.", after=f"{f}1")
            apply(s, loop.op(K.BIND_ATTACH, {"fid": f}, {"symbol": f"{f}.py::run", "fingerprint": "x", "types_hash": "y"}))
            after = f"{f}2"
    return s, loop, me, mate


def files(d) -> dict:
    return {f: (d / f).read_bytes() if (d / f).exists() else None for f in FILES}


def same_as_cold(tmp_path, warm: Publisher, s: Store, step) -> None:
    status = warm.publish(s, force=True)
    cold_dir = tmp_path / f"cold{step}" / ".codoc"
    cold_dir.mkdir(parents=True)
    cold = Publisher(cold_dir, ROOT)
    assert cold.publish(s, force=True)["state"] == status["state"], step
    assert files(warm.codoc_dir) == files(cold_dir), step
    assert warm.phases(s) == cold.phases(s), step


def live_text_blocks(s: Store) -> list[str]:
    return [b.id for b in s.ordered() if b.layout.flow and "text" in b.layout.text]


def test_a_warm_publisher_writes_what_a_cold_one_would_through_structure_and_plans(tmp_path):
    """Text and structural ops in a random order: moves, Tab-style moves,
    splits, merges, deletes and their undo, levels and kinds, new headings
    that become groups, plans opened and decided, bindings, hand-offs."""
    for seed in range(4):
        clock = Clock()
        s, loop, me, mate = tree(clock)
        warm_dir = tmp_path / f"warm{seed}" / ".codoc"
        warm_dir.mkdir(parents=True)
        warm = Publisher(warm_dir, ROOT)
        rng = random.Random(seed)
        undoable, plans, n = [], [], 0
        for step in range(90):
            m = rng.choice([me, me, mate])
            texts = live_text_blocks(s)
            heads = [h.id for h in s.headings()]
            bid = rng.choice(texts)
            t = s.blocks[bid].text()
            r, op = rng.random(), None
            if r < 0.14:
                at = list(t.last_live_ref()) if t.live_len() else START
                op = apply(s, m.op(K.TEXT_INSERT, {"bid": bid, "path": "text"}, {"after": at, "text": f" w{step}"}))
            elif r < 0.22 and t.live_len() > 2:
                i = rng.randrange(t.live_len() - 1)
                op = apply(s, m.op(K.TEXT_DELETE, {"bid": bid, "path": "text"},
                                   {"from": list(t.ref_at(i)), "to": list(t.ref_at(min(i + 2, t.live_len() - 1)))}))
            elif r < 0.30:
                h = rng.choice(heads)
                rng_ids = {b.id for b in s.range(h)}
                dest = rng.choice([b.id for b in s.ordered() if b.id not in rng_ids] or [None])
                if dest:
                    op = apply(s, m.op(K.BLOCK_MOVE, {"bid": h}, {"after": dest}))
            elif r < 0.38:
                # Tab or Shift-Tab: the heading moved to where it is, one level deeper or shallower.
                h = rng.choice(heads)
                order = [b.id for b in s.ordered()]
                i = order.index(h)
                op = apply(s, m.op(K.BLOCK_MOVE, {"bid": h},
                                   {"after": order[i - 1] if i else START, "level_delta": rng.choice([-1, 1])}))
            elif r < 0.44 and t.live_len() > 1:
                op = apply(s, m.op(K.BLOCK_SPLIT, {"bid": bid, "path": "text"},
                                   {"new": f"n{seed}_{step}", "at": list(t.ref_at(rng.randrange(t.live_len())))}))
            elif r < 0.49:
                prev, nxt = s.live_neighbours_of(bid)
                other = next((x for x in (nxt, prev) if x and s.blocks[x].kind == PARAGRAPH), None)
                if other and s.blocks[bid].kind == PARAGRAPH:
                    op = apply(s, m.op(K.BLOCK_MERGE, {"into": bid, "bid": other, "path": "text"}, {}))
            elif r < 0.55 and (s.blocks[bid].kind == PARAGRAPH or len(heads) > 4):
                op = apply(s, m.op(K.BLOCK_DELETE, {"bid": bid}, {}))
            elif r < 0.60:
                h = rng.choice(heads)
                op = apply(s, m.op(K.BLOCK_SET, {"bid": h, "path": "level"}, {"value": rng.choice([1, 2, 3])}))
            elif r < 0.64:
                kind = PARAGRAPH if s.blocks[bid].kind == HEADING else HEADING
                op = apply(s, m.op(K.BLOCK_SET, {"bid": bid, "path": "kind"}, {"value": kind, "level": 2}))
            elif r < 0.68:
                # A new heading the person types, which the next Tabs may make a group.
                nb = f"g{seed}_{step}"
                apply(s, m.op(K.BLOCK_ADD, {"bid": nb}, {"kind": HEADING, "level": 1, "after": rng.choice(texts)}))
                op = apply(s, m.op(K.TEXT_INSERT, {"bid": nb, "path": "text"}, {"after": START, "text": "Group"}))
            elif r < 0.74:
                pid = f"P{seed}_{step}"
                apply(s, loop.op(K.PLAN_OPEN, {"pid": pid}, {"kind": "edit", "target": bid}))
                at = list(t.last_live_ref()) if t.live_len() else START
                op = apply(s, loop.op(K.TEXT_INSERT, {"bid": bid, "path": "text"}, {"after": at, "text": " maybe"}, plan=pid))
                plans.append(pid)
            elif r < 0.80 and plans:
                pid = plans.pop(rng.randrange(len(plans)))
                op = apply(s, me.op(rng.choice([K.PLAN_ACCEPT, K.PLAN_REJECT]), {"pid": pid}, {}))
            elif r < 0.84:
                h = rng.choice(heads)
                op = apply(s, loop.op(K.BIND_ATTACH, {"fid": h}, {"symbol": f"z.py::s{rng.randrange(4)}", "fingerprint": f"{step}"}))
            elif r < 0.88:
                bound = [b for b in s.bindings.values()]
                if bound:
                    b = rng.choice(bound)
                    op = apply(s, loop.op(K.BIND_DETACH, {"fid": b.feature}, {"symbol": b.symbol}))
            elif r < 0.93:
                op = apply(s, me.op(K.FEATURE_HANDOFF, {"fid": rng.choice(heads)}, {}))
            elif undoable:
                for u in invert(s, me, undoable.pop(rng.randrange(len(undoable)))):
                    op = u
            if op is None:
                continue
            if op.conflict is None and op.inverse:
                undoable.append(op)
            n += 1
            same_as_cold(tmp_path, warm, s, (seed, step, op.kind, op.conflict))
        assert n > 60


def test_a_restore_into_another_feature_takes_the_removal_off_the_first(tmp_path):
    """A paragraph deleted from `a` keeps its rank where it died. Once `a` has
    moved away that place is in `b`, and restoring it puts it in `b`'s body: `a`
    no longer shows the removal, though its own blocks are as they were."""
    s, loop, me, _ = tree(Clock())
    warm = Publisher(tmp_path / ".codoc", ROOT)
    (tmp_path / ".codoc").mkdir()
    gone = apply(s, me.op(K.BLOCK_DELETE, {"bid": "a2"}, {}))
    same_as_cold(tmp_path, warm, s, "delete")
    assert warm.phases(s)["a"] == "edited"
    apply(s, me.op(K.BLOCK_MOVE, {"bid": "a"}, {"after": "d2"}))
    same_as_cold(tmp_path, warm, s, "move")
    invert(s, me, gone)
    assert [b.id for b in s.body("t1")] == ["t1", "t1p", "a2"] and [b.id for b in s.body("a")] == ["a", "a1"]
    same_as_cold(tmp_path, warm, s, "restore")
    assert warm.phases(s)["a"] == "synced"


def test_a_plan_leaving_the_page_through_another_feature_ends_the_proposal(tmp_path):
    """A plan whose target was deleted is offered while its words are on the
    page. It wrote into `a` and `c`, then took its words in `c` back; when a
    person deletes its words in `a`, nothing of it is left to decide, and `c`
    is no longer `proposed`, though nothing in `c` changed."""
    s, loop, me, _ = tree(Clock())
    (tmp_path / ".codoc").mkdir()
    warm = Publisher(tmp_path / ".codoc", ROOT)
    apply(s, loop.op(K.PLAN_OPEN, {"pid": "P"}, {"kind": "edit", "target": "b1"}))
    ins_a = apply(s, loop.op(K.TEXT_INSERT, {"bid": "a1", "path": "text"},
                             {"after": list(s.blocks["a1"].text().last_live_ref()), "text": " also"}, plan="P"))
    ins_c = apply(s, loop.op(K.TEXT_INSERT, {"bid": "c1", "path": "text"},
                             {"after": list(s.blocks["c1"].text().last_live_ref()), "text": " too"}, plan="P"))
    apply(s, loop.op(K.TEXT_DELETE, {"bid": "c1", "path": "text"}, {"segments": [[ins_c.id, 0, 4]]}, plan="P"))
    apply(s, me.op(K.BLOCK_DELETE, {"bid": "b1"}, {}))
    same_as_cold(tmp_path, warm, s, "offered")
    assert warm.phases(s)["c"] == "proposed"
    apply(s, me.op(K.TEXT_DELETE, {"bid": "a1", "path": "text"}, {"segments": [[ins_a.id, 0, 5]]}))
    same_as_cold(tmp_path, warm, s, "gone")
    assert warm.phases(s)["c"] == "synced"


def test_a_move_re_derives_only_the_features_it_changed(tmp_path, monkeypatch):
    """Moving one feature's subtree re-derives that feature and those whose
    body or next heading it changed, not the tree."""
    import codoc.daemon.publish as P

    s, _, me, _ = tree(Clock())
    (tmp_path / ".codoc").mkdir()
    warm = Publisher(tmp_path / ".codoc", ROOT)
    warm.publish(s, force=True)
    seen: list[str] = []
    real = P.phase
    monkeypatch.setattr(P, "phase", lambda store, fid, *a, **k: seen.append(fid) or real(store, fid, *a, **k))
    apply(s, me.op(K.BLOCK_MOVE, {"bid": "a"}, {"after": "d2"}))
    warm.publish(s)
    assert sorted(seen) == ["a"]
    seen.clear()
    # A rename touches the heading alone.
    apply(s, me.op(K.TEXT_INSERT, {"bid": "c", "path": "text"},
                   {"after": list(s.blocks["c"].text().last_live_ref()), "text": "s"}))
    warm.publish(s)
    assert seen == ["c"]


def test_accepting_a_plan_whose_words_moved_to_another_feature_ends_their_claim(tmp_path):
    """Accepting a plan turns its words into ordinary text without writing
    them, and the verdict touches the blocks its ops named. A split that
    carried the words into another block, moved since into `c`, leaves `c`'s
    blocks as they were: the plans head is what says `c`'s claim has gone."""
    s, loop, me, _ = tree(Clock())
    (tmp_path / ".codoc").mkdir()
    warm = Publisher(tmp_path / ".codoc", ROOT)
    apply(s, loop.op(K.PLAN_OPEN, {"pid": "P"}, {"kind": "edit", "target": "a1"}))
    ins = apply(s, loop.op(K.TEXT_INSERT, {"bid": "a1", "path": "text"},
                           {"after": list(s.blocks["a1"].text().last_live_ref()), "text": " also"}, plan="P"))
    apply(s, me.op(K.BLOCK_SPLIT, {"bid": "a1", "path": "text"}, {"new": "a1b", "at": [ins.id, 0]}))
    apply(s, me.op(K.BLOCK_MOVE, {"bid": "a1b"}, {"after": "c1"}))
    same_as_cold(tmp_path, warm, s, "open")
    claims = lambda: __import__("json").loads((tmp_path / ".codoc" / "projection.json").read_text())["claims"]  # noqa: E731
    assert any(c["plan"] == "P" for c in claims().get("c", []))
    apply(s, me.op(K.PLAN_ACCEPT, {"pid": "P"}, {}))
    same_as_cold(tmp_path, warm, s, "accepted")
    assert not any(c["plan"] == "P" for c in claims().get("c", []))


def test_the_realizing_lease_is_in_the_key(tmp_path):
    """The lease is the one input from outside the store: taking it and
    letting it go change the phase with no op."""
    import json
    import os

    from codoc.daemon.publish import write_realizing

    s, _, me, _ = tree(Clock())
    d = tmp_path / ".codoc"
    d.mkdir()
    warm = Publisher(d, ROOT)
    apply(s, me.op(K.FEATURE_HANDOFF, {"fid": "a"}, {}))
    phases = lambda: json.loads((d / "projection.json").read_text())["phases"]  # noqa: E731
    warm.publish(s)
    assert phases()["a"] == "queued"
    write_realizing(d, pid=os.getpid())
    warm.publish(s)
    assert phases()["a"] == "realizing"
    (d / "status.json").write_text(json.dumps({"state": "queued"}))
    warm.publish(s)
    assert phases()["a"] == "queued"
