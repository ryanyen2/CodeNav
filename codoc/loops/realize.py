"""Document → code: the realize queue (``realize.md``) and the realization watermark
(docs/workflows.md, Document to code; docs/concurrency.md, Hand-off and realization).
Hand-offs are written by the surfaces; nothing here infers one."""
from __future__ import annotations

from pathlib import Path

from codoc import kinds as registry
from codoc.calculus import ops as K
from codoc.calculus.apply import apply
from codoc.calculus.derive import (
    description, first_message, in_mode, ink, kind_words, live_spans, one_line, prose_blocks, queued, realized_content,
    removals, title,
)
from codoc.calculus.doc import BUILTIN
from codoc.calculus.ids import IMPORT, LOOP, is_human
from codoc.calculus.ops import Op, in_frontier
from codoc.calculus.store import Store, Watermarks, file_of
from codoc.calculus.text import BOLD, COMMENT, LINK
from codoc.llm.prompt import format_prompt, load_prompt
from codoc.workspace import Roles, Workspace
from codoc.workspace.epoch import epoch_alive
from codoc.workspace.layout import REALIZE, atomic_write
from codoc.workspace.roles import OWNER


def rejected_view(store: Store) -> Store:
    """The store with every open plan rejected, on a fork: what the directive, the queue and the
    hub's scope read. The ``rejected`` read mode alone misses an open plan's moves, kind or level
    changes and splits, so each plan is taken back by the applier's own ``plan.reject``."""
    plans = [p.id for p in store.open_plans.values() if p.ops]
    if not plans:
        return store
    at = store.ops[-1].at

    def reject_all(view: Store) -> None:
        for n, pid in enumerate(reversed(plans)):
            # `import`: not a person, so no reader takes these kills for anyone's removal.
            apply(view, Op(id=f"view:{n}", at=at, actor=IMPORT, batch="", kind=K.PLAN_REJECT, target={"pid": pid}))
        # An open plan's block says nothing, even one a reject would keep for another's words; a
        # handed-off heading stays, since killing it would ask for a removal.
        asked = {fid for fid, w in view.watermarks_by_fid.items() if w.queued}
        for bid in [b.id for b in view.blocks.values() if b.live and b.added_plan in plans and b.id not in asked]:
            view.blocks[bid].kill(f"view:{len(plans)}", IMPORT, at)

    # ponytail: a fork, so the cost is the blocks the open plans reach and a few
    # dict copies the size of the tree, not the log; computed again per call
    # (render_queue, pending), memoize on (store.id, store.pos) if that shows.
    return store.fork(reject_all)


def render_queue(store: Store, root_dir: str = ".", doc_language=None, roles: Roles | None = None) -> str:
    if not any(w.queued for w in store.watermarks_by_fid.values()):
        return ""                               # skip the view's copy
    store = rejected_view(store)
    items = []
    for fid in queued(store):
        w = store.watermarks(fid)
        latest_handoff = w.handoffs[-1] if w.handoffs else ""
        body = directive(store, fid, roles)
        items.append(body.replace("### ", f"### ⟨d:{latest_handoff}⟩ ", 1) if latest_handoff else body)
    if not items:
        return ""
    template = load_prompt("realize", doc_language=doc_language)
    return format_prompt(template, root_dir=root_dir, directives="\n\n".join(items))


def write_queue(codoc_dir: str | Path, store: Store, root_dir: str = ".", doc_language=None) -> Path | None:
    path = Path(codoc_dir) / REALIZE
    text = render_queue(store, root_dir, doc_language, Roles.load(codoc_dir))
    if not text:
        if path.exists():
            path.unlink()
        return None
    atomic_write(path, text)
    return path


def settle(ws: Workspace, res=None, *, sha: str = "") -> list[Op]:
    """Record ``feature.realized`` for each queued feature once a binding op on any feature cites its
    latest hand-off on a symbol a build touched since (``ops.built_code``); a citing op on unbuilt
    code is a review. A plan's op counts once accepted. A phantom settles on the citing pass ``res``."""
    out = []
    store = ws.store
    for fid in queued(store):
        w = store.watermarks_by_fid[fid]
        if not w.handoffs:
            continue
        latest_handoff = w.handoffs[-1]
        since = [o for o in store.ops[store.position.get(latest_handoff, 0):]
                 if o.conflict is None and o.kind.startswith("bind.") and _taken(store, o)]
        moved = {o.payload.get("symbol") for o in since if K.built_code(o.kind, o.payload)}
        cites = [o for o in since if o.caused_by == latest_handoff and o.payload.get("symbol") in moved]
        if not cites and not (res and res.caused.get(fid) == latest_handoff
                              and _phantom_done(store, fid, latest_handoff, res.removed)):
            continue
        out.extend(ws.submit([{"kind": K.FEATURE_REALIZED, "target": {"fid": fid},
                               "payload": {"covers": dict(w.handoff), "sha": sha,
                                           "files": sorted({file_of(o.payload["symbol"]) for o in cites})}}],
                             actor=LOOP, caused_by=latest_handoff))
    return out


def settle_if_idle(ws: Workspace, res=None, *, sha: str, now: float | None = None) -> list[Op]:
    """``settle``, unless an agent epoch is open (its build is in progress); whoever sees it close settles."""
    if epoch_alive(ws.codoc_dir, now=now):
        return []
    return settle(ws, res, sha=sha)


def _taken(store: Store, o: Op) -> bool:
    """A plan's op is evidence only once a verdict accepted it (and did not leave it out)."""
    if not o.plan:
        return True
    plan = store.plans.get(o.plan)
    verdict = store.by_id.get(plan.verdict) if plan and plan.status == "accepted" else None
    return verdict is not None and o.id in (verdict.payload.get("accepted") or [])


def _phantom_done(store: Store, fid: str, latest_handoff: str, removed: set[str]) -> bool:
    """A deleted feature has no bindings left to cite, so it settles when the code its delete detached
    is gone, or at once when the hand-off did not ask for the code to go."""
    b = store.blocks.get(fid)
    ho = store.by_id.get(latest_handoff)
    if b is None or b.live or ho is None:
        return False
    if not ho.payload.get("delete_code"):
        return True
    owned = {e["symbol"] for e in b.detached if not e.get("set")}     # `set`: a kind change's, not the delete's
    return bool(owned) and owned <= removed


def directive(store: Store, fid: str, roles: Roles | None = None) -> str:
    """The realize prompt item for a feature, read from ``rejected_view``. Quoted words go through
    ``one_line`` so none starts a line. ``roles`` voices each comment by its author."""
    store = rejected_view(store)
    b = store.blocks.get(fid)
    if b is None:
        return ""
    w = store.watermarks(fid)
    ho = store.by_id.get(w.handoffs[-1]) if w.handoffs else None
    lines = []
    if not b.live:
        lines.append(f"### REMOVE FEATURE {one_line(title(store, fid, 'rejected'))} ⟨{fid}⟩")
        if ho and ho.payload.get("delete_code"):
            lines.append("Delete the code this feature owned; it was removed from the tree on purpose.")
        else:
            lines.append("Stop tracking this feature's code; do not delete anything.")
    else:
        lines += [f"### {one_line(title(store, fid, 'rejected'))} ⟨{fid}⟩", "",
                  description(store, fid, "rejected") or "(no description)"]
    if changes := _human_changes(store, fid):
        lines += ["", "Changed since the last realization:", *(f"- {c}" for c in changes)]
    if focus := _focus(store, fid, w):
        lines += ["", "Focus: " + "; ".join(f'"{one_line(t)}"' for t in focus)]
    if consult := _all_links(store, fid):
        lines += ["", "Consult: " + ", ".join(f"{one_line(t)} <{one_line(u)}>" for t, u in consult)]
    reads, asks = _kind_lines(store, fid, w, roles or Roles())
    for line in reads + asks:
        lines += ["", line]
    if ho and ho.payload.get("asked"):
        lines += ["", f"Author asked: {ho.payload['asked']}"]
    return "\n".join(lines)


# The roles whose comment is the person's own note; anyone else's is a contributor's.
_OWN_VOICE = (OWNER, "maintainer", "machine")


def _kind_lines(store: Store, fid: str, w: Watermarks, roles: Roles) -> tuple[list[str], list[str]]:
    """``(reads, asks)``: each in-flow block's ``consult``, then each block's ``lower`` of what changed
    since the last realization. A comment takes its thread's ``status``, ``scope`` and
    ``anchor_text`` from the first message, as the margin does, and is voiced by its own author."""
    reads: list[str] = []
    asks: list[str] = []
    ctx: object | None = None
    for b in store.body(fid):
        kind = registry.get(b.kind)
        if kind is None:
            if b.kind not in BUILTIN and b.layout.flow and (said := kind_words(b, store)):
                reads.append(said)
            continue
        new = registry.plain(b, store)
        if b.kind == COMMENT:
            head = registry.plain(first_message(store, b) or b, store)
            new.update({k: head.get(k) for k in ("status", "scope", "anchor_text")})
            new["contributor"] = "" if roles.role(b.added_by) in _OWN_VOICE else b.added_by
        if b.layout.flow and (said := kind.consult(new)):
            reads.append(said)
        if kind.lower is None:
            continue
        old = realized_content(store, b, w.realized)
        if ctx is None:
            ctx = registry.LowerContext(fid, [x for x in store.bindings.values() if x.feature == fid])
        if ask := kind.lower(old, new, ctx):
            asks.append(ask)
    return reads, asks


def _human_changes(store: Store, fid: str) -> list[str]:
    """The person's sent ink, then sent removals: read from the text, so a fold keeps them."""
    return [f"added: \"{one_line(c.text)}\"" for c in ink(store, fid) if c.stage == "sent"] \
        + [f"removed: \"{one_line(c.text)}\"" for c in removals(store, fid) if c.stage == "sent"]


def _focus(store: Store, fid: str, w: Watermarks) -> list[str]:
    """Words a person bolded since the last realization, read from the marks (so a fold keeps them)
    in the ``rejected`` mode (so an open plan's words inside are not quoted as theirs)."""
    out: list[str] = []
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            t = in_mode(b.text(f), "rejected", store)
            for m in t.marks:
                if m.kind == BOLD and is_human(m.actor) and m.op and not in_frontier(m.op, w.realized):
                    if words := t.mark_text(m):
                        out.append(words)
    return out


def _all_links(store: Store, fid: str) -> list[tuple[str, str]]:
    """The links in the feature's prose (the ``Consult:`` line the agent fetches); a link in a
    comment is not prose, so not a page to fetch."""
    out = []
    for b in prose_blocks(store, fid):
        for f in b.layout.text:
            t = in_mode(b.text(f), "rejected", store)
            lt = t.live_text()
            for sp in live_spans(t):
                if sp.kind == LINK:
                    out.append((lt[sp.start:sp.end], sp.attrs.get("href", "")))
    return out
