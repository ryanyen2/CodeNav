"""Where kind-block content becomes ops (docs/model.md, Content as ops): ``block.set`` for JSON
fields, ``ingest`` for Text fields. No other module emits ops against a kind block. A new kind
block goes through ``ingest.block_bodies``. ``plan_write`` is pure; ``write_block`` runs it."""
from __future__ import annotations

from dataclasses import dataclass, field

from codoc.calculus import ops as K
from codoc.calculus.doc import Block
from codoc.calculus.ops import Op
from codoc.calculus.text import Text
from codoc.kinds import get
from codoc.workspace import Workspace


@dataclass
class WritePlan:
    sets: list[dict] = field(default_factory=list)                 # block.set bodies
    ingests: list[tuple[str, str, str]] = field(default_factory=list)   # (field, base_text, new_md)
    refused: str | None = None


def plan_write(block: Block | None, content: dict) -> WritePlan:
    """What bringing ``block`` to ``content`` takes; fields not named are left alone."""
    if block is None:
        return WritePlan(refused="no_block")
    if not block.live:
        return WritePlan(refused="dead_block")
    kind = get(block.kind)
    if kind is None:
        # No code for this kind here: only the Text fields its recorded layout names can be written.
        other = sorted(k for k in content if k not in block.layout.text)
        if other:
            return WritePlan(refused=f"no schema for {block.kind!r} here; only its Text fields can be written, "
                                     f"not {', '.join(other)}")
        if not all(isinstance(v, str) for v in content.values()):
            return WritePlan(refused="a Text field is written as a Markdown string")
    elif err := kind.validate(content, partial=True):
        return WritePlan(refused=err)
    out = WritePlan()
    for k, v in content.items():
        if k in block.layout.text:
            cur = block.content.get(k)
            out.ingests.append((k, cur.live_text() if isinstance(cur, Text) else "", v))
        elif block.content.get(k) != v:
            out.sets.append({"kind": K.BLOCK_SET, "target": {"bid": block.id, "path": k}, "payload": {"value": v}})
    return out


@dataclass
class Written:
    bid: str
    ops: list[Op] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)   # (field, reason)


def write_block(ws: Workspace, bid: str, content: dict, *, actor: str, derived: bool = False) -> Written:
    out = Written(bid)
    p = plan_write(ws.store.blocks.get(bid), content)
    if p.refused:
        out.refused.append(("", p.refused))
        return out
    if p.sets:
        out.ops.extend(ws.submit(p.sets, actor=actor))
    for f, base, new_md in p.ingests:
        res, ops = ws.ingest(bid, f, base_text=base, new_md=new_md, actor=actor, derived=derived)
        if res.refused:
            out.refused.append((f, res.refused))
        out.ops.extend(ops)
    return out
