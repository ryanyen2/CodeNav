"""Tree edits → ops. A tree edit is what a model pass or a coding agent says about the tree:

    attach       {feature_id, bindings}
    detach       {feature_id, bindings}
    add_node     {id?, parent_id?, title, description, bindings?}
    amend        {feature_id, title?, blocks: [{id, text} | {id, delete: true} | {text}]}
    move_node    {feature_id, parent_id?}
    delete_node  {feature_id}
    note         {feature_id, id, text}    a margin note on block ``id``

``bindings`` are ``file::symbol_path``; ``description`` and ``text`` are Markdown; an
``add_node``'s ``id`` is a temporary name later edits may use as ``parent_id``.
``Compiler.compile`` reads the store and writes nothing; where a ``Change`` lands is the caller's.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from codoc.calculus import block_md
from codoc.calculus import ops as K
from codoc.calculus.block_md import BlockSpec
from codoc.calculus.derive import field_text
from codoc.calculus.doc import HEADING, ITEMS, PROSE, SOURCE
from codoc.calculus.ids import START, new_block_id
from codoc.calculus.ingest import block_bodies, concat_bodies
from codoc.calculus.store import Store
from codoc.calculus.text import COMMENT
from codoc.loops.context import notes

KINDS = ("attach", "detach", "add_node", "amend", "move_node", "delete_node", "note")
# The plan kind an edit opens as a proposal; any other edit opens an `edit` plan.
PLAN_KIND = {"add_node": "add", "move_node": "move", "delete_node": "delete"}


def delete_open(store: Store, fid: str) -> bool:
    return any(pl.kind == "delete" and pl.target == fid for pl in store.open_plans.values())


@dataclass
class Rewrite:
    """New text for one existing Text field: an ``ingest``."""
    bid: str
    path: str
    new_md: str


@dataclass
class Change:
    """What one edit asks for. ``bodies`` is one batch, submitted unchanged (it carries ``$ins``
    anchors); ``strikes`` only a plan can carry; ``structural``: it adds, removes, moves or re-kinds a block."""
    kind: str
    target: str | None = None
    note: str = ""
    bodies: list[dict] = field(default_factory=list)
    rewrites: list[Rewrite] = field(default_factory=list)
    strikes: list[str] = field(default_factory=list)
    bound: list[str] = field(default_factory=list)     # the symbols this change attaches
    structural: bool = False
    refused: str | None = None


def validate(raw) -> str | None:
    """Why ``raw`` cannot be compiled, or None. Shape only: ``compile`` checks ids."""
    if not isinstance(raw, dict):
        return "not an object"
    kind = raw.get("kind")
    if kind not in KINDS:
        return f"unknown kind {kind!r}"
    if kind != "add_node" and not isinstance(raw.get("feature_id"), str):
        return f"{kind}.feature_id must be a string"
    if kind == "add_node" and not (isinstance(raw.get("title"), str) and raw["title"].strip()):
        return "add_node.title must be a non-empty string"
    for name in ("title", "description", "rationale", "parent_id", "id"):
        if raw.get(name) is not None and not isinstance(raw[name], str):
            return f"{kind}.{name} must be a string"
    if "bindings" in raw and not isinstance(raw["bindings"] or [], list):
        return f"{kind}.bindings must be a list"
    if kind in ("attach", "detach") and not raw.get("bindings"):
        return f"{kind}.bindings is empty"
    if kind == "note" and not (isinstance(raw.get("id"), str) and (raw.get("text") or "").strip()):
        return "note needs the block's id and a text"
    blocks = raw.get("blocks")
    if blocks is not None:
        if kind != "amend" or not isinstance(blocks, list) or not all(isinstance(e, dict) for e in blocks):
            return "amend.blocks must be a list of objects"
        for e in blocks:
            if e.get("id") is not None and not isinstance(e["id"], str):
                return "amend.blocks[].id must be a string"
            if e.get("text") is not None and not isinstance(e["text"], str):
                return "amend.blocks[].text must be a string"
            if e.get("id") is None and not (e.get("text") or "").strip():
                return "amend.blocks[] entry has neither id nor text"
    return None


def symbol(binding) -> str | None:
    """A binding as ``file::symbol_path``; a ``[file, symbol]`` pair is read too."""
    if isinstance(binding, (list, tuple)) and len(binding) == 2:
        binding = binding[1]
    return binding if isinstance(binding, str) and "::" in binding else None


def one_line(md: str) -> str:
    return " ".join((md or "").split())


def title_from_file(file: str) -> str:
    """``rate_limit.py`` → ``Rate limit``."""
    stem = os.path.splitext(os.path.basename(file))[0]
    words = stem.replace("-", " ").replace("_", " ").strip()
    return (words[:1].upper() + words[1:]) if words else file


class Compiler:
    """Compiles one reply's edits in order, remembering the nodes it minted so a later edit may
    name one as parent. A node is placed by ``under`` when its op applies, so the changes land the
    same whether applied one by one or all at the end. ``hashes``: symbol → ``(fingerprint,
    types_hash)``; ``bindable``: the only symbols an edit may bind; ``cites``: the hand-off built."""

    def __init__(self, store: Store, *, hashes: dict | None = None, bindable: set | None = None,
                 cites: str | None = None) -> None:
        self.store = store
        self.hashes = hashes or {}
        self.bindable = bindable
        self.cites = cites
        self.minted: dict[str, str] = {}                 # temporary id -> heading id

    def compile(self, raw: dict) -> Change:
        err = validate(raw)
        if err:
            return Change(str(raw.get("kind") if isinstance(raw, dict) else ""), refused=err)
        change = getattr(self, "_" + raw["kind"])(raw)   # _attach, _detach, _add_node, ...
        change.note = raw.get("rationale") or change.note
        return change

    def _attach(self, raw: dict) -> Change:
        fid = self._feature(raw["feature_id"])
        if fid is None:
            return Change("attach", refused=f"unknown feature {raw['feature_id']!r}")
        binds = self._binds(raw.get("bindings"))
        if not binds:
            return Change("attach", fid, refused="no bindable symbol")
        # An owned symbol is refreshed only when a cited build changed it: a citing op settles a
        # hand-off, and re-attaching unchanged code is no evidence.
        owned = [s for s in binds if getattr(self.store.bindings.get(s), "feature", None) == fid]
        bodies = [self._bind(fid, s) for s in binds if s not in owned]
        bodies += [self._bind(fid, s, K.BIND_REFRESH) for s in owned if self.cites and self._built(s)]
        return Change("attach", fid, bodies=bodies, bound=[s for s in binds if s not in owned])

    def _detach(self, raw: dict) -> Change:
        fid = self._feature(raw["feature_id"])
        if fid is None:
            return Change("detach", refused=f"unknown feature {raw['feature_id']!r}")
        owned: list[str] = []
        for raw_bind in raw.get("bindings") or []:
            key = symbol(raw_bind)
            bound = self.store.bindings.get(key) if key else None
            if bound is not None and bound.feature == fid and key not in owned:
                owned.append(key)
        if not owned:
            return Change("detach", fid, refused="the feature owns none of those symbols")
        return Change("detach", fid, bodies=[{"kind": K.BIND_DETACH, "target": {"fid": fid},
                                              "payload": {"symbol": s}} for s in owned])

    def _add_node(self, raw: dict) -> Change:
        specs = [BlockSpec(HEADING, 1, one_line(raw["title"]))]
        specs += [s for s in block_md.parse(raw.get("description") or "", headings=False)
                  if s.kind in PROSE or s.kind in SOURCE]
        bodies, ids = block_bodies(specs, after=START)
        fid = ids[0]
        bodies[0] = {"kind": K.BLOCK_ADD, "target": {"bid": fid},
                     "payload": {"kind": HEADING, "under": self._feature(raw.get("parent_id")) or START}}
        binds = self._binds(raw.get("bindings"))
        bodies += [self._bind(fid, s) for s in binds]
        if raw.get("id"):
            self.minted[raw["id"]] = fid
        return Change("add_node", fid, bodies=bodies, bound=binds, structural=True)

    def _amend(self, raw: dict) -> Change:
        fid = self._feature(raw["feature_id"])
        if fid is None or fid not in self.store.blocks:
            return Change("amend", refused=f"unknown feature {raw['feature_id']!r}")
        change = Change("amend", fid)
        if (raw.get("title") or "").strip():
            change.rewrites.append(Rewrite(fid, "text", one_line(raw["title"])))
        body = {b.id: b for b in self.store.body(fid)[1:] if b.kind in PROSE or b.kind in SOURCE}
        # A new block follows the block the entry before it names, else ends the body.
        last = self.store.body(fid)[-1].id
        for entry in raw.get("blocks") or []:
            bid, text = entry.get("id"), entry.get("text") or ""
            specs = block_md.parse(text, headings=False, absolute=True)
            if bid is not None:
                block = body.get(bid)
                if block is None:
                    change.refused = f"{bid}: not a block of this feature's description"
                    return change
                if entry.get("delete") or not specs:
                    change.strikes.append(bid)
                    change.structural = True
                else:
                    err = self._rewrite(change, block, specs[0])
                    if err:
                        change.refused = f"{bid}: {err}"
                        return change
                    specs = specs[1:]   # anything after the first block is new, placed after it
                last = bid
            specs = [s for s in specs if s.kind in PROSE or s.kind in SOURCE]
            if specs:
                bodies, ids = block_bodies(specs, after=last)
                change.bodies = concat_bodies(change.bodies, bodies)
                change.structural = True
                last = ids[-1]
        return change

    def _move_node(self, raw: dict) -> Change:
        fid = self._feature(raw["feature_id"])
        if fid is None or fid not in self.store.blocks:
            return Change("move_node", refused=f"unknown feature {raw['feature_id']!r}")
        parent = self._feature(raw.get("parent_id"))
        if parent in {b.id for b in self.store.range(fid)}:
            return Change("move_node", fid, refused="a feature cannot move under itself")
        return Change("move_node", fid, structural=True, bodies=[
            {"kind": K.BLOCK_MOVE, "target": {"bid": fid}, "payload": {"under": parent or START}}])

    def _delete_node(self, raw: dict) -> Change:
        fid = self._feature(raw["feature_id"])
        if fid is None or fid not in self.store.blocks:
            return Change("delete_node", refused=f"unknown feature {raw['feature_id']!r}")
        return Change("delete_node", fid, strikes=[b.id for b in self.store.body(fid)], structural=True)

    def _note(self, raw: dict) -> Change:
        """A ``scope: note`` comment thread on one block: no hand-off reads it as a request, and it
        holds no mark, so it changes no word of the prose. The same words noted twice are refused."""
        fid = self._feature(raw["feature_id"])
        if fid is None or fid not in self.store.blocks:
            return Change("note", refused=f"unknown feature {raw['feature_id']!r}")
        on = {b.id: b for b in self.store.body(fid) if b.layout.flow}.get(raw["id"])
        if on is None:
            return Change("note", fid, refused=f"{raw['id']}: not a block of this feature")
        body = one_line(raw["text"])
        if any(n["id"] == on.id and n["text"] == body for n in notes(self.store, fid)):
            return Change("note", fid, refused=f"{raw['id']}: already noted")
        words = one_line(field_text(on, on.layout.text[0], "live", self.store)) if on.layout.text else ""
        bid = new_block_id()
        spec = BlockSpec(COMMENT, id=bid, content={"thread": bid, "anchor": on.id, "anchor_text": words[:120],
                                                   "scope": "note", "status": "open", "body": body})
        bodies, _ = block_bodies([spec], after=on.id, keep_ids=True)
        return Change("note", fid, bodies=bodies)

    def _feature(self, ref: str | None) -> str | None:
        """A minted temporary id's heading, or a live heading's own id; None otherwise."""
        if ref in self.minted:
            return self.minted[ref]
        b = self.store.blocks.get(ref) if ref else None
        return ref if b is not None and b.live and b.kind == HEADING else None

    def _binds(self, raw_binds) -> list[str]:
        out: list[str] = []
        for b in raw_binds or []:
            key = symbol(b)
            if key and key not in out and (self.bindable is None or key in self.bindable):
                out.append(key)
        return out

    def _bind(self, fid: str, sym: str, kind: str = K.BIND_ATTACH) -> dict:
        fingerprint, types_hash = self.hashes.get(sym, ("", ""))
        return {"kind": kind, "target": {"fid": fid},
                "payload": {"symbol": sym, "fingerprint": fingerprint, "types_hash": types_hash}}

    def _built(self, sym: str) -> bool:
        """Whether owned ``sym`` changed since the hand-off ``cites``: its hashes differ from the
        binding's, or a reflect pass already took the change (``ops.built_code`` since)."""
        b = self.store.bindings[sym]
        if self.hashes.get(sym, (b.fingerprint, b.types_hash)) != (b.fingerprint, b.types_hash):
            return True
        since = self.store.position.get(self.cites, len(self.store.ops))
        return any(K.built_code(o.kind, o.payload) and o.payload.get("symbol") == sym and o.conflict is None
                   for o in self.store.ops[since:])

    def _rewrite(self, change: Change, block, spec: BlockSpec) -> str | None:
        """Make ``block`` read as ``spec``, or say why not: prose may change marker, source must keep its kind."""
        if block.kind in SOURCE:
            if spec.kind != block.kind:
                return f"a {block.kind} cannot become a {spec.kind}"
            change.rewrites.append(Rewrite(block.id, "source", spec.text))
            return None
        if spec.kind not in PROSE:
            return f"a {block.kind} cannot become a {spec.kind}"
        if spec.kind != block.kind:
            payload = {"value": spec.kind, **({"level": spec.level} if spec.kind in ITEMS else {})}
            change.bodies = concat_bodies(change.bodies, [
                {"kind": K.BLOCK_SET, "target": {"bid": block.id, "path": "kind"}, "payload": payload}])
            change.structural = True
        elif spec.kind in ITEMS and spec.level != block.level:
            change.bodies = concat_bodies(change.bodies, [
                {"kind": K.BLOCK_SET, "target": {"bid": block.id, "path": "level"}, "payload": {"value": spec.level}}])
            change.structural = True
        change.rewrites.append(Rewrite(block.id, "text", spec.text))
        return None
