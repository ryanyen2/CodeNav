"""What each MCP tool does (docs/architecture.md, 2. The coding agent, MCP tools).

Reads replay the logs read-only; writes go through ``daemon.client`` as ``agent-<CODOC_AGENT>``.
Every tree edit is compiled against the tree and the code on disk before anything is written,
and one refusal writes nothing. A ``propose`` plan is opened with ``build: true``, so accepting
it hands off; a ``reflect`` plan describes code already written, so accepting takes the words."""
from __future__ import annotations

import os
from pathlib import Path

from codoc.calculus.block_md import BlockSpec
from codoc.calculus.derive import description, offered_plans, phase, title
from codoc.calculus.doc import HEADING, fold_tree
from codoc.calculus.ids import new_plan_id
from codoc.calculus.ingest import block_bodies, concat_bodies
from codoc.daemon import client
from codoc.daemon.publish import REALIZE_OWNER_ENV, write_realizing
from codoc.daemon.reads import doc_language_block
from codoc.doclang import detect_prose_language, workspace_doc_language
from codoc.index.graph import Graph
from codoc.llm.prompt import titles_outline
from codoc.loops.context import description_blocks, feature_context, select_context, written_by
from codoc.loops.edits import PLAN_KIND, Change, Compiler, delete_open, symbol
from codoc.workspace.epoch import note_cited, read_activity
from codoc.workspace.inbox import AGENT_CLIENT
from codoc.workspace.layout import GRAPH_CACHE


def agent_client() -> str:
    """The inbox this server writes to, ``agent-<CODOC_AGENT>``; the one place the agent's name is read."""
    name = f"agent-{os.environ.get('CODOC_AGENT') or 'claude-code'}"
    if not AGENT_CLIENT.fullmatch(name):
        raise ValueError(f"CODOC_AGENT must be lowercase letters, digits, '-' or '_': {name[6:]!r}")
    return name


def _err(msg: str) -> dict:
    return {"ok": False, "error": msg}


def _open(codoc_dir: str):
    ws = client.read(codoc_dir)
    return ws, Graph.load(Path(codoc_dir) / GRAPH_CACHE)


def _lang(text: str, default) -> dict:
    got = detect_prose_language(text, default)
    return {"lang": got.code} if got.code != default.code else {}


def read_context(codoc_dir: str, *, files: list[str] | None = None, feature_id: str | None = None,
                 include_bindings: bool = True) -> dict:
    """The features ``files`` bind and their neighbours, or ``feature_id``'s context plus any the files add."""
    ws, graph = _open(codoc_dir)
    store = ws.store
    if not files and not feature_id:
        return _err("pass files=[...] and/or feature_id")
    if feature_id:
        b = store.blocks.get(feature_id)
        if b is None or not b.live or b.kind != HEADING:
            return _err(f"unknown feature_id {feature_id!r}")
        subtree, all_titles, ctx = feature_context(store, graph, feature_id)
        if files:
            have = {e["id"] for e in subtree}
            subtree += [e for e in select_context(store, graph, set(files))[0] if e["id"] not in have]
    else:
        subtree, all_titles, ctx = select_context(store, graph, set(files))
    default = workspace_doc_language(codoc_dir)
    for row in subtree:
        row.update(_lang(" ".join(b["text"] for b in row.get("blocks", [])) or row["title"], default))
        if not include_bindings:
            row["binding_count"] = len(row.pop("bindings", []))
    return {"ok": True, "subtree": subtree, "titles_outline": titles_outline(all_titles), "graph": ctx,
            "doc_language": doc_language_block(codoc_dir)}


def read_tree(codoc_dir: str, *, root_id: str | None = None, depth: int = 0, include_bindings: bool = False) -> dict:
    ws, _ = _open(codoc_dir)
    store = ws.store
    heads = store.headings()
    ids = {h.id for h in heads}
    if root_id and root_id not in ids:
        return _err(f"unknown root_id {root_id!r}")
    default = workspace_doc_language(codoc_dir)
    by_feature: dict[str, list] = {}
    for b in store.bindings.values():
        by_feature.setdefault(b.feature, []).append(b)
    out: list[dict] = []

    def walk(nodes, level, parent):
        for n in nodes:
            binds = by_feature.get(n.id, [])
            out.append({"id": n.id, "title": title(store, n.id, "rejected"), "blocks": description_blocks(store, n.id),
                        "parent_id": parent,
                        "phase": phase(store, n.id), "binding_count": len(binds),
                        "files": sorted({b.file for b in binds}), "written_by": written_by(store, n.id),
                        **({"bindings": sorted(b.symbol for b in binds)} if include_bindings else {}),
                        **_lang(description(store, n.id, "rejected") or title(store, n.id), default)})
            if depth <= 0 or level < depth:
                walk(n.children, level + 1, n.id)

    roots = fold_tree(heads)
    if root_id:
        roots = [_find(roots, root_id)]
    walk(roots, 1, None)
    # Not every open plan: one with nothing left on the page cannot be answered from any surface.
    plans = [{"plan_id": p.id, "kind": p.kind, "target": p.target, "actor": p.actor, "note": p.note}
             for p in offered_plans(store)]
    return {"ok": True, "features": out, "plans": plans, "doc_language": doc_language_block(codoc_dir)}


def _find(nodes, fid):
    for n in nodes:
        if n.id == fid:
            return n
        hit = _find(n.children, fid)
        if hit is not None:
            return hit
    return None


def _compile(codoc_dir: str, root_dir: str | None, store, ops: list[dict],
             cites: str | None) -> tuple[list[Change], str | None]:
    """Every edit compiled in order, or the first refusal; ``cites`` is the hand-off the edits report as built.

    A binding must name a chunk on disk now, keyed as the index keys it (so code written
    this turn binds before any pass indexed it); a file outside the repository is refused."""
    from codoc.index.app import canonical_file, code_on_disk
    root = root_dir or Path(codoc_dir).parent
    ops = [dict(raw) if isinstance(raw, dict) else raw for raw in ops or []]
    binds: dict[int, list[str]] = {}
    for i, raw in enumerate(ops):
        if not isinstance(raw, dict) or not isinstance(raw.get("bindings"), list):
            continue
        named = []
        for b in raw["bindings"]:
            if (sym := symbol(b)) is None:
                continue                # not a binding: dropped, as the compiler drops it
            file, _, name = sym.partition("::")
            if (rel := canonical_file(root, file)) is None:
                return [], f"ops[{i}] ({raw.get('kind')}): {sym} names a file outside the repository"
            named.append(f"{rel}::{name}")
        raw["bindings"] = named
        if raw.get("kind") in ("attach", "add_node"):
            binds[i] = named
    hashes = code_on_disk(root, {s.split("::")[0] for named in binds.values() for s in named})
    compiler = Compiler(store, hashes=hashes, bindable=set(hashes), cites=cites)
    changes = []
    for i, raw in enumerate(ops):
        missing = [s for s in binds.get(i, []) if s not in hashes]
        if missing:
            return [], f"ops[{i}] ({raw['kind']}): " + "; ".join(_unbindable(root, s) for s in missing)
        change = compiler.compile(raw)
        if change.refused:
            return [], f"ops[{i}] ({change.kind}): {change.refused}"
        changes.append(change)
    return changes, None


def _unbindable(root, sym: str) -> str:
    """Why ``sym`` cannot be bound: the index does not read its file, or the file does not define it."""
    from codoc.index.app import why_not_indexed
    file = sym.split("::")[0]
    if why := why_not_indexed(Path(root).resolve(), file):
        return f"{sym} cannot be bound: {file} {why}"
    return f"the code does not define {sym}; bind only symbols the files hold now"


def _handoff(caused_by: str | None) -> str | None:
    """The hand-off op id a call cites: the queue shows ``d:<op id>``, ops cite the bare id."""
    return caused_by.removeprefix("d:") if caused_by else caused_by


def _cite(codoc_dir: str, did: str | None, results: list[dict]) -> None:
    """Record on the epoch, for the Stop hook, that the call cited ``did`` once an op of it landed."""
    if did and any(r.get("ops") and not r.get("conflict") for r in results):
        try:
            note_cited(codoc_dir, did)
        except OSError:          # a lock timeout: at worst the Stop hook asks once more
            pass


def reflect(codoc_dir: str, *, ops: list[dict], rationale: str = "", caused_by: str | None = None,
            root_dir: str | None = None) -> dict:
    """What the agent did to the code: bindings on the trunk, amends through the gate, the rest one plan."""
    caused_by = _handoff(caused_by)
    ws, _ = _open(codoc_dir)
    changes, err = _compile(codoc_dir, root_dir, ws.store, ops, caused_by)
    if err:
        return _err(err)
    minted = {c.target for c in changes if c.kind == "add_node"}
    trunk = [c for c in changes if c.kind in ("attach", "detach", "note") and c.target not in minted]
    amends = [c for c in changes if c.kind == "amend" and c.target not in minted]
    planned = [c for c in changes if c not in trunk and c not in amends]
    out: dict = {"ok": True, "applied": [], "amended": [], "planned": None}
    bodies = [b for c in trunk for b in c.bodies]
    if bodies:
        out["applied"] = client.write(codoc_dir, client=agent_client(), bodies=bodies, caused_by=caused_by, root_dir=root_dir)
    for c in amends:
        got = client.amend(codoc_dir, client=agent_client(), fid=c.target,
                           rewrites=[_rewrite(ws.store, r) for r in c.rewrites], bodies=c.bodies,
                           strikes=c.strikes, structural=c.structural, note=c.note or rationale,
                           caused_by=caused_by, root_dir=root_dir)
        out["amended"].append({"feature_id": c.target, **got})
    if planned:
        out["planned"] = _write_plans(codoc_dir, ws.store, planned, note=rationale, caused_by=caused_by,
                                      root_dir=root_dir, build=False)
    _cite(codoc_dir, caused_by, [*out["applied"], *out["amended"], out["planned"] or {}])
    return out


def propose(codoc_dir: str, *, ops: list[dict], note: str = "", caused_by: str | None = None,
            root_dir: str | None = None) -> dict:
    """A plan of tree edits, drawn in place for the person to accept or reject."""
    caused_by = _handoff(caused_by)
    ws, _ = _open(codoc_dir)
    # Code not yet written reports no build, so an owned symbol is not refreshed under a plan.
    changes, err = _compile(codoc_dir, root_dir, ws.store, ops, None)
    if err:
        return _err(err)
    if not changes:
        return _err("no ops")
    out = _write_plans(codoc_dir, ws.store, changes, note=note, caused_by=caused_by, root_dir=root_dir, build=True)
    _cite(codoc_dir, caused_by, [out])
    return out


def _rewrite(store, r) -> dict:
    return {"bid": r.bid, "path": r.path, "new_md": r.new_md, "base_text": store.blocks[r.bid].text(r.path).live_text()}


def _write_plans(codoc_dir: str, store, changes: list[Change], *, note: str, caused_by: str | None,
                 root_dir: str | None, build: bool) -> dict:
    """Each deletion as its own plan (none for a feature already proposed for deletion), the rest as one.

    ``build``: accepting asks for the code. An error only when no plan was written."""
    deletions: dict[str, Change] = {}
    for c in changes:
        if c.kind == "delete_node" and c.target not in deletions and not delete_open(store, c.target):
            deletions[c.target] = c
    rest = [c for c in changes if c.kind != "delete_node"]
    groups = ([(rest, note, build)] if rest else []) + [([c], c.note or note, False) for c in deletions.values()]
    results = [_write_plan(codoc_dir, store, group, note=n, caused_by=caused_by, root_dir=root_dir, build=b)
               for group, n, b in groups]
    written = [r for r in results if r.get("ok")]
    if not written:
        return results[0] if results else _err("every feature named is already proposed for deletion")
    out = {"ok": True, "plan_id": written[0]["plan_id"], "plan_ids": [r["plan_id"] for r in written],
           "ops": sum(r["ops"] for r in written), "note": written[0]["note"]}
    refused = [x for r in written for x in r.get("refused", [])] + [r["error"] for r in results if not r.get("ok")]
    if refused:
        out["refused"] = refused
    return out


def _write_plan(codoc_dir: str, store, changes: list[Change], *, note: str, caused_by: str | None,
                root_dir: str | None, build: bool) -> dict:
    """One plan holding every change, as one ``propose`` submission the applier takes back when nothing lands."""
    kinds = {PLAN_KIND.get(c.kind, "edit") for c in changes}
    kind = kinds.pop() if len(kinds) == 1 else "edit"      # a delete plan holds exactly one deletion
    target = changes[0].target if len(changes) == 1 and kind != "add" else None
    pid, bodies = new_plan_id(), []
    for c in changes:
        bodies = concat_bodies(bodies, c.bodies)
    got = client.propose(codoc_dir, client=agent_client(), pid=pid, kind=kind, target=target, note=note, build=build, bodies=bodies,
                         rewrites=[_rewrite(store, r) for c in changes for r in c.rewrites],
                         strikes=[bid for c in changes for bid in c.strikes], caused_by=caused_by, root_dir=root_dir)
    if got["status"] == "unchanged":
        return _err("nothing was written: " + ("; ".join(got["refused"]) or "no block would change"))
    out = {"ok": True, "plan_id": pid, "ops": len(got["ops"]),
           "note": "The person accepts or rejects this plan in the editor. "
                   + ("Accepting it deletes the feature; removing its code is a separate hand-off."
                      if kind == "delete" else
                      "Accepting it queues the work for you." if build else
                      "Accepting it takes the words only; nothing is queued.")}
    if got["status"] is None:
        out["note"] += " The daemon has not answered yet; read the tree to see the plan."
    if got["refused"]:
        out["refused"] = got["refused"]
    return out


def write_block(codoc_dir: str, *, content: dict, bid: str | None = None, kind: str | None = None,
                feature_id: str | None = None, plan: str | None = None, caused_by: str | None = None,
                root_dir: str | None = None) -> dict:
    """Content to a kind block, or a new one ending a feature: Text fields through ``ingest``, the rest ``block.set``."""
    from codoc.kinds import get, kinds
    from codoc.kinds.write import plan_write
    caused_by = _handoff(caused_by)
    ws, _ = _open(codoc_dir)
    store = ws.store
    if not isinstance(content, dict):
        return _err("content must be an object")
    if bid is None:
        # A new block and its text are one batch, so nothing waits for the add.
        k = get(kind) if kind else None
        if k is None:
            return _err(f"unknown kind {kind!r}; known: {sorted(x.name for x in kinds())}")
        if feature_id not in store.blocks or not store.blocks[feature_id].live:
            return _err(f"unknown feature_id {feature_id!r}")
        if err := k.validate(content):
            return _err(err)
        bodies, (bid,) = block_bodies([BlockSpec(kind, content=content)], after=store.body(feature_id)[-1].id)
        added = client.write(codoc_dir, client=agent_client(), bodies=bodies, plan=plan, caused_by=caused_by, root_dir=root_dir)
        refused = [a["conflict"] for a in added if a.get("conflict")]
        if refused:
            return _err(f"block.add refused: {refused[0]}")
        _cite(codoc_dir, caused_by, added)
        return {"ok": True, "bid": bid, "applied": added, "ingested": []}
    current = store.blocks.get(bid)
    if current is None:
        return _err(f"unknown block {bid!r}")
    p = plan_write(current, content)
    if p.refused:
        return _err(p.refused)
    results: dict = {"ok": True, "bid": bid, "applied": [], "ingested": []}
    if p.sets:
        results["applied"] = client.write(codoc_dir, client=agent_client(), bodies=p.sets, plan=plan, caused_by=caused_by, root_dir=root_dir)
    for f, base, new_md in p.ingests:
        results["ingested"].append({"field": f, **client.ingest(codoc_dir, client=agent_client(), bid=bid, path=f, base_text=base,
                                                                 new_md=new_md, plan=plan, caused_by=caused_by, root_dir=root_dir)})
    _cite(codoc_dir, caused_by, [*results["applied"], *results["ingested"]])
    return results


def realize_progress(codoc_dir: str, *, done: int, total: int, current: str = "") -> dict:
    """Renew this server's own realizing lease with 'building n of m'; returns the turn's reported hand-offs."""
    shown = min(done + 1, total)
    write_realizing(codoc_dir, pending=max(0, total - done), owner=os.environ.setdefault(REALIZE_OWNER_ENV, f"mcp-{os.getpid()}"),
                    detail=f"building {shown} of {total}" + (f": {current}" if current else ""))
    return {"ok": True, "reported": [f"d:{d}" for d in read_activity(codoc_dir).get("cited") or []]}
