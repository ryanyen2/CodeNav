"""The loop's lift pass: re-derive every live kind block that has a ``lift`` from the code."""
from __future__ import annotations

from dataclasses import replace

from codoc.calculus.derive import HELD, phase, rejected_content, unvetted_block
from codoc.calculus.ids import LOOP
from codoc.kinds import LiftContext, get, plain
from codoc.kinds.write import write_block
from codoc.workspace import Workspace


def lift_pass(ws: Workspace, graph=None, codoc_dir: str | None = None) -> int:
    """The number of blocks whose content changed."""
    store = ws.store
    changed = 0
    for block in list(store.ordered()):
        kind = get(block.kind)
        if kind is None or kind.lift is None or unvetted_block(store, block):  # an open plan's block says nothing
            continue
        fid = store.feature_of(block.id)
        if fid and phase(store, fid) in HELD:  # the document wins
            continue
        bindings = [b for b in store.bindings.values() if b.feature == fid] if fid else []
        # A field an open plan set reads as the owner's: a suggested url is not fetched before a verdict.
        vetted = replace(block, content=rejected_content(store, block))
        new = kind.lift(LiftContext(store=store, block=vetted, feature=fid, bindings=bindings, graph=graph, codoc_dir=codoc_dir))
        if not new:
            continue
        current = plain(block, store, mode="live")
        delta = {k: v for k, v in new.items() if current.get(k) != v}
        if not delta:
            continue
        # Read off the code like a binding refresh: `derived` keeps it on the trunk past the machine gate.
        w = write_block(ws, block.id, delta, actor=LOOP, derived=True)
        if w.ops:
            changed += 1
    return changed
