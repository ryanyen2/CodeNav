"""Pure views over the store (docs/model.md, Derived views): what a feature says, who
wrote which word, the three channels, the phase, the projection and the export.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from codoc.calculus import block_md
from codoc.calculus.block_md import BlockSpec
from codoc.calculus.doc import (
    HEADING, LAYOUT_KEY, PROSE, SOURCE, Block, is_source_field, layout_entry, registered_layouts,
)
from codoc.calculus.ids import LOOP, OpId, is_human
from codoc.calculus.inline_md import Span, render
from codoc.calculus.ops import BLOCK_SET, Op, in_frontier
from codoc.calculus.store import Store
from codoc.calculus.text import CITE, COMMENT, PROPOSALS, SUGGEST_DEL, SUGGEST_MARK, Mark, Seg, Text, struck_chars

# Pending intent: the document wins over a machine's repair (docs/concurrency.md, The machine gate).
HELD = ("edited", "queued", "planned")
_SPACE = re.compile(r"\s+")


def one_line(s) -> str:
    """Every whitespace run as one space. The directive is read line by line, so a
    client's text that broke its line would write a directive line of its own."""
    return _SPACE.sub(" ", str(s))


def live_spans(text: Text, kinds: frozenset | None = None) -> list[Span]:
    """Marks as live-offset spans; by default every kind but the proposals."""
    offsets = None
    out: list[Span] = []
    for m in text.marks:
        if (kinds is None and m.kind in PROPOSALS) or (kinds is not None and m.kind not in kinds):
            continue
        if offsets is None:
            offsets = text.live_offsets()
        span = text.live_span(m, offsets)
        if span:
            out.append(Span(m.kind, dict(m.attrs), span[0], span[1]))
    return out


def in_mode(text: Text, mode: str, store: Store | None) -> Text:
    """``text`` in a read mode (docs/model.md, Read modes): ``live``, ``rejected``,
    ``accepted``, or ``loop``, which takes the loop's own plans and the non-build ones
    answering a hand-off, since both describe code already written. Returns ``text``
    itself when the mode changes nothing, else a clone."""
    if mode == "live" or store is None:
        return text
    open_plans = store.open_plans
    taken = (set(open_plans) if mode == "accepted" else
             {pid for pid, p in open_plans.items()
              if p.actor == LOOP or not p.build and any((o := store.by_id.get(i)) is not None and o.caused_by
                                                        for i in p.ops)}
             if mode == "loop" else set())
    if not (any(s.live and s.plan in open_plans and s.plan not in taken for s in text.segs)
            or any(m.attrs.get("plan") in taken for m in text.proposals())):
        return text
    view = text.clone()
    for s in view.segs:
        if s.live and s.plan in open_plans and s.plan not in taken:
            s.dead = "view"
    for m in view.proposals():
        if m.attrs.get("plan") not in taken:
            continue
        if m.kind == SUGGEST_DEL:
            view.kill(struck_chars(m), by="view")      # what accept would kill, not the range
        else:
            view.set_mark(m.attrs.get("mark", ""), {k[2:]: v for k, v in m.attrs.items() if k.startswith("a:")},
                          m.start, m.end, bool(m.attrs.get("on")), actor=m.actor, op=m.op)
        view.marks.remove(m)
    return view


def markdown(text: Text, mode: str = "live", store: Store | None = None) -> str:
    view = in_mode(text, mode, store)
    return render(view.live_text(), live_spans(view))


def text_string(kind: str, path: str, text: Text, mode: str = "live", store: Store | None = None) -> str:
    """Raw for a source field, inline Markdown for any other."""
    if is_source_field(kind, path):
        return in_mode(text, mode, store).live_text()
    return markdown(text, mode, store)


def field_text(block: Block, path: str, mode: str = "live", store: Store | None = None) -> str:
    return text_string(block.kind, path, block.text(path), mode, store)


def title(store: Store, fid: str, mode: str = "live") -> str:
    return markdown(store.blocks[fid].text(), mode, store)


def unvetted_block(store: Store, b: Block) -> bool:
    """A still-open plan added ``b``: until the verdict it is hidden in the ``rejected``
    mode and from the directive, and the lift will not fetch a stranger's address."""
    return b.added_plan in store.open_plans


def set_value(payload: dict) -> tuple[bool, object]:
    """What a content ``block.set`` wrote, as (absent, value)."""
    return (True, None) if payload.get("unset") else (False, payload.get("value"))


_SHAPE = ("kind", "level")      # block attributes a `block.set` writes; any other path is content


def _field(b: Block, path: str) -> tuple[bool, object]:
    """As (absent, value)."""
    return (False, getattr(b, path)) if path in _SHAPE else (path not in b.content, b.content.get(path))


def _wrote(op: Op, path: str) -> tuple[bool, object]:
    """What ``op`` wrote to ``path``, as (absent, value); a kind set writes the level too."""
    if path == "level" and op.target.get("path") == "kind":
        return False, op.payload.get("level")
    return (False, op.payload.get("value")) if path in _SHAPE else set_value(op.payload)


def _replaced(op: Op, path: str):
    return op.payload.get("prev_level" if path == "level" and op.target.get("path") == "kind" else "prev")


def _sets_on(op: Op, b: Block, path: str) -> bool:
    """``op`` is a ``block.set`` on ``path`` of ``b``; a kind set counts for the level."""
    return op.kind == BLOCK_SET and op.target.get("bid") == b.id \
        and op.target.get("path") in (path, "kind" if path == "level" else path)


def _sets(store: Store, b: Block, path: str) -> list:
    """``[op, value it replaced, plan]`` oldest first: ``Block.prior`` for content, the
    block's own ops for ``kind`` and ``level``."""
    if path not in _SHAPE:
        return b.prior.get(path) or []
    return [[o.id, _replaced(o, path), o.plan or ""] for o in store.ops_on([b.id])
            if o.conflict is None and _sets_on(o, b, path)]


def without_plans(store: Store, b: Block, path: str, past: tuple[str, ...],
                  undoing: list[Op] | tuple = ()) -> tuple[bool, object, list[Op]]:
    """Field ``path`` of ``b`` with plans' sets taken out, as (absent, value, took): the
    one rule for the value from before the plans (docs/model.md, Read modes).

    Walks the sets newest first from the field as it is. A set whose plan's status is
    in ``past``, or that is in ``undoing``, is taken out when it wrote the value in
    hand, and passed when a verdict already took it back. Any other set, or one whose
    op a fold archived, ends the walk, so a value someone set since stands."""
    taking = {o.id: o for o in undoing if _sets_on(o, b, path)}
    now, took = _field(b, path), []
    for op_id, prev, pid in reversed(_sets(store, b, path)):
        plan = store.plans.get(pid) if pid else None
        if op_id not in taking and (plan is None or plan.status not in past):
            break
        was = (prev is None, prev)
        if was == now:
            continue
        op = taking.get(op_id) or store.by_id.get(op_id)
        if op is None:
            break
        if _wrote(op, path) != now:
            continue        # a verdict already took it back
        now = was
        took.append(op)
    return now[0], now[1], took


def rejected_content(store: Store, b: Block) -> dict:
    """``b.content`` with JSON fields as the ``rejected`` mode reads them: a field an
    open plan set reads as its owner's value, so a suggester's value is neither shown,
    nor sent to the agent, nor fetched before a verdict."""
    out = dict(b.content)
    for k, sets in b.prior.items():
        if any(e[2] in store.open_plans for e in sets):
            absent, value, _ = without_plans(store, b, k, ("open", "rejected"))
            if absent:
                out.pop(k, None)
            else:
                out[k] = value
    return out


def block_spec(store: Store, b: Block, mode: str = "live") -> BlockSpec | None:
    """``b`` as Markdown says it in ``mode``, or None when it says nothing there."""
    if mode == "rejected" and unvetted_block(store, b):
        return None
    if b.kind == HEADING:
        md = markdown(b.text(), mode, store)
        if b.text().live_len() and not md.strip():
            return None            # a proposed node: only an open plan's words
        return BlockSpec(HEADING, b.level, md, id=b.id)
    if b.kind in PROSE:
        md = markdown(b.text(), mode, store)
        return BlockSpec(b.kind, b.level, md) if md.strip() else None
    if not b.layout.export:
        return None
    content = rejected_content(store, b) if mode == "rejected" else b.content
    plain = {k: v for k, v in content.items() if k not in b.layout.text}
    if b.kind in SOURCE:
        source = field_text(b, "source", mode, store)
        return BlockSpec(b.kind, text=source, content=plain) if source.strip() else None
    texts = {f: field_text(b, f, mode, store) for f in b.layout.text}
    # The fence says which keys are Text, so a paste without the kind's code rebuilds the block.
    return BlockSpec(b.kind, content={LAYOUT_KEY: b.layout.to_json(), **plain, **{f: t for f, t in texts.items() if t}},
                     id=b.id)


def kind_words(b: Block, store: Store | None = None) -> str:
    """A plugin block as a model reads it without the kind's code, or ""."""
    words = [w for f in b.layout.text if (w := field_text(b, f, "rejected", store).strip())]
    return one_line(f"{b.kind}: {'; '.join(words)}") if words else ""


def thread_id(b: Block) -> str:
    """A comment's ``thread``, else its own id. Same rule as ``comments.ts``
    ``threadIdOf``; ``thread-cases.json`` pins both."""
    t = b.content.get("thread")
    return t if isinstance(t, str) and t else b.id


def first_message(store: Store, b: Block) -> Block | None:
    """The message whose fields are the thread's: the one the thread id names if live,
    else the earliest live one (as ``threadsOf``). By rank, not ``store.ordered()``,
    so the policy can answer from a view without the order (``validate._policy_view``)."""
    tid = thread_id(b)
    named = store.blocks.get(tid)
    if named is not None and named.live and named.kind == COMMENT and thread_id(named) == tid:
        return named
    return min((x for x in store.blocks.values() if x.live and x.kind == COMMENT and thread_id(x) == tid),
               key=lambda x: (x.rank, x.id), default=None)


def description(store: Store, fid: str, mode: str = "live") -> str:
    """The feature's prose and source blocks as Markdown; plugin kinds say nothing here."""
    specs = [s for b in store.body(fid)[1:]
             if b.kind in PROSE or b.kind in SOURCE
             if (s := block_spec(store, b, mode)) is not None]
    return block_md.render(specs).rstrip("\n")


@dataclass
class Run:
    start: int          # live offsets, half-open
    end: int
    actor: str
    at: str
    plan: str | None = None
    op: OpId = ""       # character i of the run is (op, k0 + i)
    k0: int = 0


def attribution(text: Text, merge: bool = True) -> list[Run]:
    """Live segments as offset runs; ``merge`` joins adjacent runs of one actor and plan
    (display), without it each run is one segment (the editor)."""
    out: list[Run] = []
    i = 0
    for s in text.segs:
        if not s.live:
            continue
        r = Run(i, i + len(s.chars), s.actor, s.at, s.plan, s.op, s.k0)
        i += len(s.chars)
        if merge and out and out[-1].actor == r.actor and out[-1].plan == r.plan and out[-1].end == r.start:
            out[-1].end = r.end
            out[-1].at = max(out[-1].at, r.at)
        else:
            out.append(r)
    return out


def block_written_by(store: Store, bid: str) -> str:
    """``human`` if a person wrote any live character, else the newest live segment's
    actor, else "". Open plans' words are nobody's yet. Any person's word makes the
    block theirs, so a machine appending to it does not loosen the rewrite gate."""
    b = store.blocks[bid]
    newest = ("", "")
    for f in b.layout.text:
        for s in b.text(f).segs:
            if not s.live or s.plan in store.open_plans:
                continue
            if is_human(s.actor):
                return "human"
            if s.at > newest[0]:
                newest = (s.at, s.actor)
    return newest[1]


@dataclass
class Claim:
    bid: str
    path: str           # "" for a whole block
    start: int          # live offsets, half-open; a removal is zero-width at its place
    end: int
    channel: str        # human | plan | code
    stage: str          # human: unsent | sent; plan: open | removed | marked | unmarked; code: added | removed
    actor: str
    text: str = ""
    plan: str = ""      # the plan, on the plan channel
    symbol: str = ""    # what a proposed cite names, so the editor can list it before the verdict


def prose_blocks(store: Store, fid: str) -> list[Block]:
    """The body's blocks in the reading flow: writing a comment is not editing prose."""
    return [b for b in store.body(fid) if b.layout.flow]


def ink(store: Store, fid: str) -> list[Claim]:
    """Human live segments past the realized frontier: ``unsent`` past the hand-off,
    else ``sent``. Runs merge only within one actor and stage. A group has none."""
    if store.is_group(fid):
        return []
    w = store.watermarks(fid)
    out: list[Claim] = []
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            t = b.text(f)
            lt = t.live_text()
            last: Claim | None = None
            for r in attribution(t, merge=False):
                if not is_human(r.actor) or r.plan or in_frontier(r.op, w.realized):
                    last = None
                    continue
                stage = "sent" if in_frontier(r.op, w.handoff) else "unsent"
                if last and last.actor == r.actor and last.stage == stage and last.end == r.start:
                    last.end = r.end
                    last.text = lt[last.start:last.end]
                    continue
                last = Claim(b.id, f, r.start, r.end, "human", stage, r.actor, lt[r.start:r.end])
                out.append(last)
    return out


def ground(store: Store, fid: str) -> list[Claim]:
    """The loop's untagged inserts (``added``) and kills (``removed``, zero-width) since
    the person last touched the feature or handed it off; nothing if they never did."""
    w = store.watermarks(fid)
    since = touched_at(store, fid, human_only=True)
    if not w.handoff and not since:
        return []

    def new(op_id: str, at: str) -> bool:
        return at > since and not in_frontier(op_id, w.handoff)

    out: list[Claim] = []
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            t = b.text(f)
            i = 0
            for s in t.segs:
                if s.live:
                    if s.actor == LOOP and not s.plan and new(s.op, s.at):
                        out.append(Claim(b.id, f, i, i + len(s.chars), "code", "added", s.actor, s.chars))
                    i += len(s.chars)
                elif s.dead and s.dead_actor == LOOP and new(s.dead, s.dead_at):
                    out.append(Claim(b.id, f, i, i, "code", "removed", s.dead_actor, s.chars))
    return out


def plan_claims(store: Store, fid: str) -> list[Claim]:
    """Open plans' insertions (``open``), suggested deletions (``removed``) and mark
    toggles on this feature."""
    out: list[Claim] = []
    open_plans = store.open_plans
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            t = b.text(f)
            # Most fields hold no open plan's words or cuts: skip the cost of runs and offsets.
            if not (any(s.live and s.plan in open_plans for s in t.segs)
                    or any(m.attrs.get("plan") in open_plans for m in t.proposals(kind=SUGGEST_DEL))):
                continue
            lt = t.live_text()
            for r in attribution(t):
                if r.plan in open_plans:
                    out.append(Claim(b.id, f, r.start, r.end, "plan", "open", r.actor, lt[r.start:r.end], r.plan))
            for sp in _suggest_spans(t, open_plans):
                pid = sp.attrs["plan"]
                out.append(Claim(b.id, f, sp.start, sp.end, "plan", "removed", store.plans[pid].actor,
                                 lt[sp.start:sp.end], pid))
    return out + mark_claims(store, fid)


def mark_claims(store: Store, fid: str) -> list[Claim]:
    """Open plans' mark toggles (``marked`` / ``unmarked``), text ``<mark>:<words>``."""
    out: list[Claim] = []
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            t = b.text(f)
            offsets = lt = None
            for m in t.proposals(kind=SUGGEST_MARK):
                plan = store.plans.get(str(m.attrs.get("plan") or ""))
                if plan is None or plan.status != "open":
                    continue
                if offsets is None:
                    offsets, lt = t.live_offsets(), t.live_text()
                span = t.live_span(m, offsets)
                if span:
                    out.append(Claim(b.id, f, span[0], span[1], "plan",
                                     "marked" if m.attrs.get("on") else "unmarked", plan.actor,
                                     f"{m.attrs.get('mark', '')}:{lt[span[0]:span[1]]}", plan.id,
                                     str(m.attrs.get("a:symbol", "")) if m.attrs.get("mark") == CITE else ""))
    return out


def _suggest_spans(t: Text, plans) -> list[Span]:
    """What accepting each ``suggest_del`` of ``plans`` kills, as live-offset spans."""
    offsets = None
    out: list[Span] = []
    for m in t.proposals(kind=SUGGEST_DEL):
        pid = m.attrs.get("plan")
        if pid not in plans:
            continue
        if offsets is None:
            offsets = t.live_offsets()
        runs: list[list[int]] = []
        for i in sorted(offsets[(o, k)] for o, k, _ in struck_chars(m) if (o, k) in offsets):
            if runs and runs[-1][1] == i:
                runs[-1][1] = i + 1
            else:
                runs.append([i, i + 1])
        out.extend(Span(SUGGEST_DEL, {"plan": pid}, a, b) for a, b in runs)
    return out


def open_plans_on(store: Store, fid: str) -> list[str]:
    """Offered plans targeting a block of the body or with ops landed in it."""
    offered = {p.id for p in offered_plans(store)}
    if not offered:
        return []
    ids = {b.id for b in store.body(fid)}
    out = {pid for pid in offered if store.plans[pid].target in ids}
    out.update(o.plan for o in store.ops_on(ids) if o.plan in offered and not o.conflict)
    return sorted(out)


def editors(store: Store, fid: str) -> list[str]:
    """Actors of unsent ink and removals: any makes the feature `edited`, and ⌘S hands
    off only the features that name the viewer."""
    return sorted({c.actor for c in ink(store, fid) + removals(store, fid) if c.stage == "unsent"})


def removals(store: Store, fid: str) -> list[Claim]:
    """Unrealized removals by a person: each killed run zero-width at its place, then
    each deleted block (path ""), ``unsent`` or ``sent``. Pending intent like ink.

    A verdict's kill counts only when it adopted its plan (``Plan.adopted``) and the
    words were not the plan's own. Not a removal: a plan taking back its own words
    (``_answered``), a person taking back their unsent ones (``_takes_back``, which
    covers the `#`s the editor deletes for `## `). A group has none."""
    if store.is_group(fid):
        return []
    w = store.watermarks(fid)
    verdicts: dict | None = None

    def stage(op_id: str) -> str:
        return "" if in_frontier(op_id, w.realized) else "sent" if in_frontier(op_id, w.handoff) else "unsent"

    out: list[Claim] = []
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            i = 0
            for sg in b.text(f).segs:
                if sg.live:
                    i += len(sg.chars)
                elif is_human(sg.dead_actor) and (st := stage(sg.redead or sg.dead)) \
                        and not _takes_back(sg, sg.dead_actor, sg.redead or sg.dead, w):
                    verdicts = verdicts if verdicts is not None else _verdict_ops(store)
                    if not _answered(store, verdicts, sg):
                        out.append(Claim(b.id, f, i, i, "human", st, sg.dead_actor, sg.chars))
    for b in removed_blocks(store, fid):
        if st := stage(b.dead):
            words = " ".join(b.text(f).live_text() for f in b.layout.text).strip()
            out.append(Claim(b.id, "", 0, 0, "human", st, b.dead_actor, words))
    return out


def _takes_back(sg: Seg, killer: str, kill: str | None, w) -> bool:
    """``killer`` (with op ``kill``) takes back their own trunk words that no hand-off
    covered without also covering the removal: the edit getting smaller, not a request.
    Causal, from ``Watermarks.handoff_covers``, which a fold keeps."""
    if sg.actor != killer or sg.plan:
        return False
    if not in_frontier(sg.op, w.handoff):
        return True
    return not any(in_frontier(sg.op, c) and not (kill and in_frontier(kill, c)) for c in w.handoff_covers.values())


def _verdict_ops(store: Store) -> dict:
    """Verdict op -> plan, read from the plans, which a fold keeps."""
    return {p.verdict: p for p in store.plans.values() if p.verdict}


def _answered(store: Store, verdicts: dict, sg: Seg) -> bool:
    """The removal is nobody's request: the minting plan killed its own words, or a
    verdict killed them for a plan not adopted or for the plan's own words."""
    own = store.plans.get(sg.plan) if sg.plan else None
    if own is not None and sg.dead in own.ops:
        return True
    p = verdicts.get(sg.dead)
    return p is not None and (sg.plan == p.id or not p.adopted)


def removed_blocks(store: Store, fid: str) -> list[Block]:
    """Flow blocks a person deleted that held document words (not only an open plan's,
    not only the deleter's own unsent ones)."""
    w = store.watermarks(fid)
    out = []
    for b in store.removed_body(fid):
        if not (b.layout.flow and is_human(b.dead_actor)):
            continue
        if any(s.live and s.plan not in store.open_plans and not _takes_back(s, b.dead_actor, b.dead, w)
               for f in b.layout.text for s in b.text(f).segs):
            out.append(b)
    return out


def phase(store: Store, fid: str, realizing: set[str] = frozenset(), who: list[str] | None = None) -> str:
    """The feature's lifecycle state; a person's pending intent outranks the code side.
    ``realizing`` is a lease outside the store; ``who`` is ``editors()`` if known."""
    if editors(store, fid) if who is None else who:
        return "edited"
    if fid in realizing:
        return "realizing"
    if store.watermarks(fid).queued:
        return "queued" if any(b.feature == fid for b in store.bindings.values()) else "planned"
    if open_plans_on(store, fid):
        return "proposed"
    if _drifted(store, fid):
        return "drifted"
    return "synced"


def queued(store: Store) -> list[str]:
    """Unrealized hand-offs in document order, then dead headings still waiting."""
    pending = {fid for fid, w in store.watermarks_by_fid.items() if w.queued}
    out = [h.id for h in store.headings() if h.id in pending]
    out.extend(sorted(fid for fid in pending if fid in store.blocks and not store.blocks[fid].live))
    return out


def in_flight(store: Store, offered: list | None = None) -> list[str]:
    """Queued features and those an offered plan is about, whatever their phase."""
    out = set(queued(store))
    for p in offered_plans(store) if offered is None else offered:
        out.update(plan_features(store, p))
    return sorted(out)


def reads_its_ops(store: Store, fid: str) -> bool:
    """A view still reads this feature's ops, so a snapshot may not fold them: only an
    open plan's verdict does, undoing its ops by identity. Every other view reads
    state (segments, marks, blocks and watermarks carry their actors and clocks)."""
    b = store.blocks.get(fid)
    return b is not None and b.live and bool(open_plans_on(store, fid))


def touched_at(store: Store, fid: str, *, human_only: bool = False) -> str:
    """The newest clock on the prose: a character written or removed, a mark placed."""
    newest = ""
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            t = b.text(f)
            for sg in t.segs:
                if not human_only or is_human(sg.actor):
                    newest = max(newest, sg.at)
                if sg.dead and (not human_only or is_human(sg.dead_actor)):
                    newest = max(newest, sg.dead_at, sg.redead_at)
            for m in t.marks:
                if not human_only or is_human(m.actor):
                    newest = max(newest, m.at)
    return newest


def _drifted(store: Store, fid: str) -> bool:
    """Bound code moved (``ops.moved_code``) since anyone touched the prose or a
    realization settled it."""
    w = store.watermarks(fid)
    if not w.code_at:
        return False
    return w.code_at > max(w.realized_at, touched_at(store, fid))


def realized_content(store: Store, b: Block, realized: dict) -> dict:
    """``b``'s content as its author last had it realized (``kinds.plain``'s shape):
    only the author's changes since ``realized`` are undone, since ``lower`` speaks for
    them; a lifted value is already in the code, an open plan's is nobody's yet."""
    out = {k: text_string(b.kind, k, _at_realized(store, v, realized), "rejected", store)
           if k in b.layout.text and isinstance(v, Text) else v for k, v in rejected_content(store, b).items()}
    for k, sets in b.prior.items():
        first = next((e for e in sets if not in_frontier(e[0], realized)
                      and (not e[2] or (p := store.plans.get(e[2])) is not None and p.adopted)), None)
        if first is None:
            continue
        if first[1] is None:
            out.pop(k, None)
        else:
            out[k] = first[1]
    return out


def _at_realized(store: Store, text: Text, realized: dict) -> Text:
    t = text.clone()
    t.segs = [s for s in t.segs if in_frontier(s.op, realized) or not _authored(store, s)]
    verdicts = _verdict_ops(store)
    for s in t.segs:
        if s.dead and not in_frontier(s.dead, realized) and is_human(s.dead_actor) and not _answered(store, verdicts, s):
            s.dead = None
    t.marks = [m for m in t.marks if t.holds(m.start) and t.holds(m.end)]
    return t


def _authored(store: Store, sg: Seg) -> bool:
    """A person minted them, or an adopted plan did."""
    p = store.plans.get(sg.plan) if sg.plan else None
    return is_human(sg.actor) or p is not None and p.adopted


def history(store: Store, fid: str) -> list[Op]:
    """Ops recorded against the body's blocks now, oldest first, conflicts included."""
    return store.ops_on([b.id for b in store.body(fid)])


def dead_cites(store: Store) -> list[tuple[str, Mark]]:
    out = []
    for b in store.ordered():
        for f in b.layout.text:
            for m in b.text(f).marks:
                if m.kind == CITE and m.attrs.get("symbol", "") not in store.bindings:
                    out.append((b.id, m))
    return out


def block_entry(store: Store, b: Block) -> dict:
    """One block as the editor reads it; memoizable on ``block_head[b.id]``. Spans are
    the document's own marks: what a plan proposes is in ``plan_claims``."""
    entry = {"id": b.id, "kind": b.kind, "level": b.level, "rank": b.rank, "head": store.block_head.get(b.id, 0),
             "fields": {}, **layout_entry(b.kind, b.layout)}
    for f in b.layout.text:
        t = b.text(f)
        entry["fields"][f] = {
            "text": t.live_text(),
            "runs": [r.__dict__ for r in attribution(t, merge=False)],
            "spans": [{"kind": s.kind, "attrs": s.attrs, "start": s.start, "end": s.end} for s in live_spans(t)],
        }
    for k, v in b.content.items():
        if k not in b.layout.text:
            entry["fields"][k] = v
    return entry


def feature_claims(store: Store, fid: str) -> list[dict]:
    """Everything the editor draws on a feature's prose: ink, removals, plan claims, ground."""
    return [{k: v for k, v in c.__dict__.items() if v or k != "symbol"}
            for c in ink(store, fid) + removals(store, fid) + plan_claims(store, fid) + ground(store, fid)]


def projection(store: Store, realizing: set[str] = frozenset(), phases: dict[str, str] | None = None,
               entry=block_entry, claims=feature_claims, editors_of=editors) -> dict:
    """What an editor needs (docs/model.md, ``projection``). ``phases``, ``entry``,
    ``claims`` and ``editors_of`` let a caller pass memoized ones."""
    blocks = []
    phases = dict(phases) if phases is not None else {}
    for b in store.ordered():
        if b.kind == HEADING and b.id not in phases:
            phases[b.id] = phase(store, b.id, realizing)
        blocks.append(entry(store, b))
    by_feature: dict[str, list[str]] = {}
    for bd in store.bindings.values():
        by_feature.setdefault(bd.feature, []).append(bd.symbol)
    offered = offered_plans(store)
    return {"store": store.id, "head": store.pos, "frontier": dict(store.frontier), "blocks": blocks,
            "phases": phases, "editors": {fid: editors_of(store, fid) for fid, p in phases.items() if p == "edited"},
            "plans": [{**p.to_json(), "hands_off": accept_handoffs(store, p)} for p in offered],
            "in_flight": in_flight(store, offered), "bindings": {"by_feature": by_feature},
            "claims": {fid: c for fid in phases if (c := claims(store, fid))},
            # So a pasted fence without `$layout` splits its fields as the applier would.
            "kinds": {k: layout.to_json() for k, layout in sorted(registered_layouts().items())}}


def plan_features(store: Store, plan) -> list[str]:
    """Every live feature a plan names or one of its ops lands in."""
    out: list[str] = []
    seen: set[str] = set()      # ops repeat blocks, and each feature_of walk is O(order)
    for bid in [plan.target] + [(store.by_id[i].target.get("bid") or store.by_id[i].target.get("fid"))
                                for i in plan.ops if i in store.by_id]:
        if not bid or bid in seen:
            continue
        seen.add(bid)
        fid = store.feature_of(bid) if bid in store.blocks else None
        if fid and fid not in out:
            out.append(fid)
    return out


def accept_handoffs(store: Store, plan) -> list[str]:
    """The features accepting a plan that asks for code hands off, groups left out
    (the applier refuses their hand-off)."""
    return [f for f in plan_features(store, plan) if not store.is_group(f)] if plan.asks_for_code else []


def offered_plans(store: Store) -> list:
    """Open plans with no target, a live one, or words still live on the page; a plan
    with nothing left on the page comes back with its target."""
    return [p for p in store.open_plans.values()
            if p.target is None or (p.target in store.blocks and store.blocks[p.target].live) or _on_page(store, p)]


def _on_page(store: Store, plan) -> bool:
    for op_id in plan.ops:
        for b, f in store.holders(op_id):
            if b.live and any(s.live and s.op == op_id for s in b.text(f).segs):
                return True
        for b, f, m in store.placed_by(op_id):
            if b.live and m.kind in PROPOSALS and b.text(f).mark_refs(m):
                return True
    return False


def export_spec(store: Store, b: Block) -> BlockSpec | None:
    """One block of ``tree.codoc``; memoizable on ``(block_head[b.id], plans_head)``."""
    return block_spec(store, b, "rejected")


def export_markdown(store: Store, spec=export_spec) -> str:
    """``tree.codoc``, one-way: nothing reads it back."""
    return block_md.render([s for b in store.ordered() if (s := spec(store, b)) is not None], ids=True, generated=True)
