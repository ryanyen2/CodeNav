"""Blocks, their layouts and the heading fold (docs/model.md, Blocks and Features).

A block's ``layout`` says which content fields are Text; the rest are JSON values that
``block.set`` replaces whole. ``level`` is a heading's or list item's depth (1..6), else 0.
A feature is a live heading; its body runs to the next live heading, its range to the next
one at its level or shallower.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from codoc.calculus.ids import BlockId, OpId
from codoc.calculus.text import Text

HEADING = "heading"
PARAGRAPH = "paragraph"
BULLET = "bullet"
NUMBERED = "numbered"
TABLE = "table"
DIAGRAM = "diagram"
CODE_BLOCK = "code"

ITEMS = frozenset({BULLET, NUMBERED})
PROSE = frozenset({PARAGRAPH, BULLET, NUMBERED})     # one line of inline text
LEVELLED = frozenset({HEADING, BULLET, NUMBERED})
SOURCE = frozenset({TABLE, DIAGRAM, CODE_BLOCK})     # a raw, multi-line ``source`` Text

MAX_LEVEL = 6


@dataclass(frozen=True)
class Layout:
    """Which fields are Text, whether the block is in the reading flow, whether the
    export writes it. Recorded at add and never changed, so a clone without the
    kind's code reads the block the same way."""
    text: tuple[str, ...] = ()
    flow: bool = True
    export: bool = True

    def to_json(self) -> dict:
        return {"text": list(self.text), "flow": self.flow, "export": self.export}

    @classmethod
    def from_json(cls, d) -> "Layout":
        text = d.get("text", []) if isinstance(d, dict) else None
        if not isinstance(text, list) or not all(isinstance(f, str) and f != LAYOUT_KEY for f in text):
            raise TypeError("layout")
        return cls(tuple(dict.fromkeys(text)), bool(d.get("flow", True)), bool(d.get("export", True)))


OPAQUE = Layout()       # a kind nobody declared: every field is JSON
LAYOUT_KEY = "$layout"  # the layout's key in a plugin block's `codoc:` fence; no field may be named so
BUILTIN: dict[str, Layout] = {
    **{k: Layout(("text",)) for k in (HEADING, PARAGRAPH, BULLET, NUMBERED)},
    **{k: Layout(("source",)) for k in SOURCE},
}
_REGISTERED: dict[str, Layout] = {}
_LIFTED: dict[str, frozenset[str]] = {}


def layout_entry(kind: str, layout: Layout) -> dict:
    """``{"layout": ...}`` for a non-builtin kind; a builtin's is never sent or stored."""
    return {} if kind in BUILTIN else {"layout": layout.to_json()}


def registered_layouts() -> dict[str, Layout]:
    return dict(_REGISTERED)


def register_kind(kind: str, layout: Layout, lifted: frozenset[str] = frozenset()) -> None:
    """Declare a plugin kind's layout and the fields only its ``lift`` writes."""
    if kind not in BUILTIN:
        _REGISTERED[kind] = layout
        _LIFTED[kind] = lifted


def lifted_fields(kind: str) -> frozenset[str]:
    """Fields only the loop's lift writes; no client may send one (``inbox.client_payload``)."""
    return _LIFTED.get(kind, frozenset())


def layout_of(kind: str) -> Layout:
    """The layout for a new block of ``kind``; an existing block's is ``Block.layout``."""
    return BUILTIN.get(kind) or _REGISTERED.get(kind) or OPAQUE


def is_source_field(kind: str, path: str) -> bool:
    """Taken as written, never parsed as inline Markdown."""
    return kind in SOURCE and path == "source"


def is_one_line(kind: str) -> bool:
    """A line break in its text is a new block."""
    return kind == HEADING or kind in PROSE


def level_for(kind: str, level: int | None) -> int:
    return clamp_level(level or 1) if kind in LEVELLED else 0


@dataclass
class Block:
    id: BlockId
    kind: str
    rank: str
    level: int = 0
    content: dict = field(default_factory=dict)   # field -> Text | JSON
    added_by: str = ""      # a suggester may write into a comment they added and no other
    added_plan: str = ""    # while that plan is open the block is its proposal
    dead: OpId | None = None
    # A dead heading's bindings, moved off the store when it died: what the removal
    # directive names and an undo re-attaches. Entries marked `set` came off by a kind change.
    detached: list = field(default_factory=list)
    # Who removed it and when, kept here as a segment keeps its killer, so a fold loses nothing.
    dead_actor: str = ""
    dead_at: str = ""
    # The feature it was removed from; "" when no words were (a merge, a rejected plan's add).
    dead_in: str = ""
    layout: Layout = OPAQUE
    # The op that last set `rank`. A verdict puts a plan's move back only while this is
    # still that move, since a rank string can be handed out again.
    ranked_by: OpId = ""
    # Rejected plans' moves that could not be put back, each with the place it found the
    # block in: an undo that comes back to one goes on to that place.
    void: dict = field(default_factory=dict)      # move op -> [rank, level, ranked_by]
    # The author's (and plans') JSON-field sets the realization has not covered, oldest first.
    prior: dict = field(default_factory=dict)     # field -> [[op, value it replaced, plan], ...]

    def __post_init__(self) -> None:
        self.layout = BUILTIN.get(self.kind) or self.layout

    @property
    def live(self) -> bool:
        return self.dead is None

    def kill(self, op: OpId, actor: str = "", at: str = "", feature: str = "") -> None:
        self.dead, self.dead_actor, self.dead_at, self.dead_in = op, actor, at, feature

    def revive(self) -> None:
        self.dead, self.dead_actor, self.dead_at, self.dead_in = None, "", "", ""

    def unvoid(self, rank: str, level: int, ranked_by: str) -> tuple[str, int, str]:
        """Where an undo of a move puts the block: past every voided move to the place
        that move found it."""
        seen: set[str] = set()
        while ranked_by in self.void and ranked_by not in seen:     # seen: a forged restore can make a cycle
            seen.add(ranked_by)
            rank, level, ranked_by = self.void[ranked_by]
        return rank, level, ranked_by

    def text(self, path: str = "text") -> Text:
        t = self.content.get(path)
        if not isinstance(t, Text):
            raise KeyError(f"{self.id}.{path} is not a Text field")
        return t

    def to_json(self) -> dict:
        content = {k: (v.to_json() if isinstance(v, Text) else v) for k, v in self.content.items()}
        d = {"id": self.id, "kind": self.kind, "rank": self.rank, "ranked_by": self.ranked_by, "level": self.level,
             "content": content, **layout_entry(self.kind, self.layout)}
        if self.added_by:
            d["added_by"] = self.added_by
        if self.added_plan:
            d["added_plan"] = self.added_plan
        if self.prior:
            d["prior"] = {k: [list(e) for e in v] for k, v in self.prior.items()}
        if self.void:
            d["void"] = {k: list(v) for k, v in self.void.items()}
        if self.dead:
            d["dead"] = self.dead
            if self.dead_actor:
                d["dead_actor"], d["dead_at"] = self.dead_actor, self.dead_at
            if self.dead_in:
                d["dead_in"] = self.dead_in
        if self.detached:
            d["detached"] = [dict(e) for e in self.detached]
        return d


def empty_content(layout: Layout, content: dict | None = None) -> dict:
    """Every Text field empty; other fields from ``content``."""
    out = {k: v for k, v in (content or {}).items() if k not in layout.text}
    out.update({f: Text() for f in layout.text})
    return out


def clamp_level(level: int) -> int:
    return max(1, min(MAX_LEVEL, int(level)))


@dataclass
class TreeNode:
    id: BlockId
    level: int
    children: list["TreeNode"] = field(default_factory=list)


def fold_tree(headings: list[Block]) -> list[TreeNode]:
    """Headings in order as a forest: a deeper heading is a child, whatever the gap."""
    roots: list[TreeNode] = []
    stack: list[TreeNode] = []
    for h in headings:
        node = TreeNode(h.id, h.level)
        while stack and stack[-1].level >= h.level:
            stack.pop()
        if stack:
            stack[-1].children.append(node)
        else:
            roots.append(node)
        stack.append(node)
    return roots


def parent_of(headings: list[Block], index: int) -> BlockId | None:
    """The nearest preceding heading with a shallower level."""
    level = headings[index].level
    for j in range(index - 1, -1, -1):
        if headings[j].level < level:
            return headings[j].id
    return None
