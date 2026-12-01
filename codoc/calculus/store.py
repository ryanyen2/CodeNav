"""The in-memory state the applier mutates: a cache of the op log that ``replay(log)``
rebuilds exactly (I6). The head counters are cache keys (docs/model.md, Cache keys).
"""
from __future__ import annotations

import bisect
import copy
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from codoc.calculus import ops as K
from codoc.calculus import rank as R
from codoc.calculus.doc import HEADING, Block
from codoc.calculus.ids import CharRef, OpId, is_human
from codoc.calculus.ops import Op, covered, frontier_union
from codoc.calculus.text import AnchorError, Mark, Text


def file_of(symbol: str) -> str:
    """``f.py`` for ``f.py::g`` and for ``f.py``."""
    return symbol.split("::", 1)[0]


@dataclass
class Binding:
    feature: str
    symbol: str             # ``file::symbol_path``, as the index names a chunk
    fingerprint: str = ""
    types_hash: str = ""
    # Reflect skips a chunk only when the loop set its hashes: an agent's or a person's
    # attach says the code is theirs, not that the prose describes it.
    set_by: str = ""

    @property
    def file(self) -> str:
        return file_of(self.symbol)

    def to_json(self) -> dict:
        return {"feature": self.feature, "symbol": self.symbol,
                "fingerprint": self.fingerprint, "types_hash": self.types_hash, "set_by": self.set_by}


@dataclass
class Plan:
    id: str
    actor: str
    kind: str = "edit"            # edit | add | move | delete
    target: str | None = None
    note: str = ""
    status: str = "open"          # open | accepted | rejected
    ops: list[OpId] = field(default_factory=list)   # in apply order
    opened_by: OpId | None = None
    # Accepting asks for the code (``codoc_propose``). These three live here, not on the
    # ops, because a fold archives the opening and verdict ops.
    build: bool = False
    decided_by: str = ""
    verdict: OpId = ""      # the op a reopen may undo

    @property
    def asks_for_code(self) -> bool:
        """Accepting hands its features off. Never a delete plan: removing code is its
        own decision (``codoc handoff --delete-code``)."""
        return self.build and self.kind != "delete"

    @property
    def adopted(self) -> bool:
        """Accepted, and its words are now a request: a person's plan, or one that asks
        for code. Any other accepted plan describes code already written."""
        return self.status == "accepted" and (is_human(self.actor) or self.asks_for_code)

    def to_json(self) -> dict:
        return {"id": self.id, "actor": self.actor, "kind": self.kind, "target": self.target,
                "note": self.note, "status": self.status, "ops": list(self.ops), "opened_by": self.opened_by,
                "build": self.build, "decided_by": self.decided_by, "verdict": self.verdict}


@dataclass
class Watermarks:
    handoff: dict = field(default_factory=dict)     # Frontier
    realized: dict = field(default_factory=dict)    # Frontier
    handoffs: list[OpId] = field(default_factory=list)   # oldest first
    # What each hand-off in force covered: decides whether deleting one's own words takes
    # them back or removes a request (``derive._takes_back``). Survives a fold.
    handoff_covers: dict[OpId, dict] = field(default_factory=dict)
    # Drift's clocks, kept as state so a snapshot can fold the ops away.
    code_at: str = ""       # code under the feature last moved (``ops.moved_code``)
    realized_at: str = ""   # a realization last settled it

    @property
    def queued(self) -> bool:
        """Handed off and not yet realized."""
        return bool(self.handoff) and not covered(self.handoff, self.realized)


Policy = Callable[["Store", Op], str | None]   # (store, op) → denial reason, or None


class _CopyOnFetch(dict):
    """A fork's blocks: each is copied from the parent when first fetched by key.
    Iterating does not copy, so a write that reaches blocks by iterating (an accept,
    ``verdict._proposed_marks``) would write into the parent."""

    def __init__(self, parent: dict) -> None:
        super().__init__(parent)
        self.mine: set[str] = set()

    def __getitem__(self, bid: str) -> Block:
        b = dict.__getitem__(self, bid)
        if bid not in self.mine:
            b = copy.deepcopy(b)
            dict.__setitem__(self, bid, b)
            self.mine.add(bid)
        return b

    def get(self, bid, default=None):
        return self[bid] if bid in self else default


class Store:
    def __init__(self, policy: Policy | None = None) -> None:
        # Positions restart with a rebuild: compare them only under the same id.
        self.id = uuid.uuid4().hex[:12]
        self.blocks: dict[str, Block] = {}
        self.order: list[tuple[str, str]] = []   # (rank, id), dead blocks too: "after" one still names a place
        # Feature -> blocks that died in it (``Block.dead_in``); revived ones are filtered on read.
        self.removed: dict[str, set[str]] = {}
        self.bindings: dict[str, Binding] = {}   # symbol -> its one owner (I8)
        self.plans: dict[str, Plan] = {}
        # Kept apart because decided plans accumulate for ever and readers ask per feature.
        self.open_plans: dict[str, Plan] = {}
        self.watermarks_by_fid: dict[str, Watermarks] = {}
        self.ops: list[Op] = []
        self.by_id: dict[OpId, Op] = {}
        self.position: dict[OpId, int] = {}       # op id -> index in ``ops``
        self.batch_first: dict[str, int] = {}     # batch -> position of its first op
        self.frontier: dict[str, int] = {}
        self.char_index: dict[OpId, set[tuple[str, str]]] = {}   # minting op -> (block, field)s
        self.mark_index: dict[OpId, set[tuple[str, str]]] = {}   # placing op -> (block, field)s
        self.block_head: dict[str, int] = {}
        self.ops_by_block: dict[str, list[int]] = {}             # block -> positions of its ops
        self.plans_head: int = 0
        self.policy: Policy | None = policy
        # Features that ever had code (one that lost it all is proposed for deletion).
        # State, not history: a fold leaves no `bind.attach` to read.
        self.bound_once: set[str] = set()
        self.forked = False

    @property
    def pos(self) -> int:
        return len(self.ops)

    def fork(self, write: Callable[[Store], object]) -> Store:
        """A throwaway copy as ``write`` leaves it (``realize.rejected_view``). The log and
        indexes are shared and never appended to, so ``write`` may only reject plans: an
        accept iterates the blocks (``_CopyOnFetch``) and would write into this store.
        Read the fork, never write it again: its untouched blocks are this store's."""
        f = copy.copy(self)
        # Its own id, so no cache keyed on the store mistakes it for this one; no policy.
        f.id, f.forked, f.policy = uuid.uuid4().hex[:12], True, None
        f.blocks = _CopyOnFetch(self.blocks)
        f.order = list(self.order)
        f.removed = {k: set(v) for k, v in self.removed.items()}
        f.bindings = dict(self.bindings)
        f.open_plans = {k: copy.copy(p) for k, p in self.open_plans.items()}
        f.plans = {**self.plans, **f.open_plans}
        f.watermarks_by_fid = dict(self.watermarks_by_fid)
        f.bound_once = set(self.bound_once)
        write(f)
        f.blocks = dict(f.blocks)               # done writing: a read copies nothing
        return f

    def add_block(self, block: Block) -> None:
        """A rank another block holds is not reused: two clones appending after the same
        paragraph compute the same key, and the merge must still order them."""
        if block.id in self.blocks:
            raise KeyError(block.id)
        block.rank = self._free(block.rank)
        self.blocks[block.id] = block
        bisect.insort(self.order, (block.rank, block.id))
        if block.dead_in:                    # a snapshot restoring a removed block
            self.removed.setdefault(block.dead_in, set()).add(block.id)

    def set_rank(self, bid: str, rank: str, by: OpId) -> str:
        """Re-rank ``bid`` as op ``by``; a taken rank (a restored one may have been handed
        out again) gives way to a free one just below. Returns the rank set."""
        b = self.blocks[bid]
        b.ranked_by = by
        i = self._index_of(bid)
        if i < len(self.order) and self.order[i] == (b.rank, bid):
            del self.order[i]
        b.rank = rank = self._free(rank)
        bisect.insort(self.order, (rank, bid))
        return rank

    def _free(self, rank: str) -> str:
        """``rank``, or one just below it when another block holds it."""
        i = bisect.bisect_left(self.order, (rank, ""))
        if i < len(self.order) and self.order[i][0] == rank:
            return R.between(self.order[i - 1][0] if i > 0 else "", rank)
        return rank

    def rank_after(self, after: str | None) -> str:
        """A fresh rank right after block ``after`` (live or dead), or at the start."""
        if after is None:
            hi = self.order[0][0] if self.order else ""
            return R.between("", hi) if hi else R.START
        b = self.blocks[after]
        i = bisect.bisect_right(self.order, (b.rank, after))
        if i >= len(self.order):
            return R.append_after(b.rank)
        return R.between(b.rank, self.order[i][0])

    def rank_before(self, bid: str) -> str:
        i = self._index_of(bid)
        lo = self.order[i - 1][0] if i > 0 else ""
        return R.between(lo, self.blocks[bid].rank)

    def ranks_after(self, after: str | None, n: int, exclude: set[str]) -> list[str]:
        """``n`` ascending ranks after ``after``, skipping the blocks being moved."""
        lo = "" if after is None else self.blocks[after].rank
        i = 0 if after is None else bisect.bisect_right(self.order, (lo, after))
        while i < len(self.order) and self.order[i][1] in exclude:
            i += 1
        hi = self.order[i][0] if i < len(self.order) else ""
        out: list[str] = []
        cur = lo
        for _ in range(n):
            cur = R.between(cur, hi) if hi else R.append_after(cur)
            out.append(cur)
        return out

    def ordered(self) -> list[Block]:
        return [self.blocks[i] for _, i in self.order if self.blocks[i].live]

    def all_blocks(self) -> list[Block]:
        return [self.blocks[i] for _, i in self.order]

    def _index_of(self, bid: str) -> int:
        b = self.blocks[bid]
        return bisect.bisect_left(self.order, (b.rank, bid))

    def range(self, bid: str) -> list[Block]:
        """A live heading and what follows up to the next live heading at its level or
        shallower: what ``block.move`` moves. Any other block is its own range."""
        return self._following(bid, lambda n, h: n.kind == HEADING and n.level <= h.level)

    def body(self, bid: str) -> list[Block]:
        """A live heading and what follows up to the next live heading: what a feature says
        and ``block.delete`` kills. Any other block is its own body."""
        return self._following(bid, lambda n, h: n.kind == HEADING)

    def _following(self, bid: str, stop) -> list[Block]:
        b = self.blocks[bid]
        out = [b]
        if b.kind != HEADING or not b.live:
            return out
        for j in range(self._index_of(bid) + 1, len(self.order)):
            n = self.blocks[self.order[j][1]]
            if not n.live:
                continue
            if stop(n, b):
                break
            out.append(n)
        return out

    def removed_body(self, fid: str) -> list[Block]:
        """Dead non-heading blocks that died in ``fid``, wherever they sit now."""
        if not self.blocks[fid].live:
            return []
        out = [self.blocks[i] for i in self.removed.get(fid, ())]
        return sorted((b for b in out if not b.live and b.kind != HEADING and b.dead_in == fid),
                      key=lambda b: (b.rank, b.id))

    def kill(self, ids: list[str], op: OpId, actor: str, at: str) -> None:
        """Kill ``ids``, each recording its feature, read for all first: a heading's body
        was in that heading, not in the one above it once the heading is dead."""
        features = {i: self.feature_of(i) or "" for i in ids}
        for i in ids:
            self.blocks[i].kill(op, actor, at, features[i])
            if features[i]:
                self.removed.setdefault(features[i], set()).add(i)

    def feature_of(self, bid: str) -> str | None:
        """The nearest live heading at or before ``bid``."""
        b = self.blocks.get(bid)
        if b is None:
            return None
        if b.kind == HEADING:
            return bid if b.live else None
        for j in range(self._index_of(bid) - 1, -1, -1):
            n = self.blocks[self.order[j][1]]
            if n.live and n.kind == HEADING:
                return n.id
        return None

    def headings(self) -> list[Block]:
        return [b for b in self.ordered() if b.kind == HEADING]

    def is_group(self, fid: str) -> bool:
        """A live heading with a child heading and no bindings: structure, not a feature
        to build, so its words are no request (docs/model.md, Phase)."""
        b = self.blocks.get(fid)
        if b is None or b.kind != HEADING or not b.live:
            return False
        for j in range(self._index_of(fid) + 1, len(self.order)):
            n = self.blocks[self.order[j][1]]
            if n.live and n.kind == HEADING:
                # ponytail: O(bindings) for a heading with a child; an index of
                # bindings by feature if a tree of thousands of parents shows it.
                return n.level > b.level and not any(x.feature == fid for x in self.bindings.values())
        return False

    def live_neighbours_of(self, bid: str) -> tuple[str | None, str | None]:
        """The live blocks around ``bid`` in the reading flow (a comment between two
        paragraphs does not separate them)."""
        # By index, never by slicing `self.order`: a cold publish calls this per block.
        i = self._index_of(bid)
        flows = lambda j: (b := self.blocks[self.order[j][1]]).live and b.layout.flow
        prev = next((self.order[j][1] for j in range(i - 1, -1, -1) if flows(j)), None)
        nxt = next((self.order[j][1] for j in range(i + 1, len(self.order)) if flows(j)), None)
        return prev, nxt

    def unbind(self, fid: str) -> list[dict]:
        """Drop ``fid``'s bindings; return them as ``reattach`` reads them."""
        mine = [{"fid": fid, **b.to_json()} for b in self.bindings.values() if b.feature == fid]
        for e in mine:
            del self.bindings[e["symbol"]]
        return mine

    def reattach(self, entries: list[dict]) -> set[str]:
        """Re-attach unless the symbol has an owner now or the block is no longer a
        heading. Returns the features that got a binding back."""
        got: set[str] = set()
        for e in entries:
            key = e["symbol"]
            owner = self.blocks.get(e["fid"])
            if owner is None or owner.kind != HEADING:
                continue
            if key not in self.bindings:
                self.bindings[key] = Binding(e["fid"], key, e.get("fingerprint", ""), e.get("types_hash", ""),
                                             e.get("set_by", ""))
                got.add(e["fid"])
            owner.detached = [d for d in owner.detached if d["symbol"] != key or d.get("set")]
        return got

    def detach_dead(self, fids: list[str]) -> list[dict]:
        """Move dead headings' bindings onto the block, where the settle and the undo read
        them after a fold. Entries a kind change kept (``set``) stay."""
        out = []
        for fid in fids:
            mine = self.unbind(fid)
            if mine:
                b = self.blocks[fid]
                b.detached = [*mine, *(e for e in b.detached if e.get("set"))]
            out.extend(mine)
        return out

    def kept(self, bid: str, symbol: str) -> dict | None:
        """The ``set`` entry ``bid`` keeps for ``symbol`` from a kind change, or None."""
        b = self.blocks.get(bid)
        return next((dict(e) for e in b.detached if e.get("set") and e["symbol"] == symbol), None) if b else None

    def refeature(self, b: Block, prev_kind: str, symbols) -> tuple[list[dict], list[dict]]:
        """The one rule for a kind change. A heading made another kind keeps its bindings
        on the block, marked ``set``. A block made a heading takes back the named
        ``symbols`` nobody owns now, with the values it kept: a payload names symbols,
        never values. A dead one (a reopen) keeps them for its restore.
        Returns ``(detached, attached)``."""
        if prev_kind == HEADING and b.kind != HEADING:
            gone = self.unbind(b.id)
            fresh = {e["symbol"]: {**e, "set": True} for e in gone}
            # In place, so a reopen taking the same code off again leaves the list as it was.
            b.detached = [fresh.pop(d["symbol"]) if d.get("set") and d["symbol"] in fresh else d for d in b.detached] \
                + list(fresh.values())
            return gone, []
        if b.kind == HEADING and prev_kind != HEADING:
            want = set(symbols or ())
            back = [{k: v for k, v in e.items() if k != "set"} for e in b.detached
                    if e.get("set") and e["symbol"] in want and e["symbol"] not in self.bindings]
            if b.live:
                self.reattach(back)
            else:
                kept = {e["symbol"] for e in b.detached if not e.get("set")}
                b.detached = [*b.detached, *(e for e in back if e["symbol"] not in kept)]
            return [], back
        return [], []

    def index_text(self, bid: str, path: str, text: Text) -> None:
        if self.forked:
            return
        for s in text.segs:
            self.char_index.setdefault(s.op, set()).add((bid, path))
        for m in text.marks:
            if m.op:
                self.mark_index.setdefault(m.op, set()).add((bid, path))

    def prune_index(self, bid: str, path: str, text: Text, was: set[OpId]) -> None:
        """After a split or merge, drop holders left with nothing of an op. ``was`` is the
        field's ``Text.ops()`` before the cut, which keeps this O(one field)."""
        holder = (bid, path)
        chars = {s.op for s in text.segs}
        marks = {m.op for m in text.marks if m.op}
        for op in was:
            if op not in chars and (idx := self.char_index.get(op)) is not None:
                idx.discard(holder)
            if op not in marks and (idx := self.mark_index.get(op)) is not None:
                idx.discard(holder)

    def holders(self, op: OpId) -> list[tuple[Block, str]]:
        """Every ``(block, field)`` holding characters ``op`` minted."""
        return [(self.blocks[b], p) for b, p in sorted(self.char_index.get(op, ())) if b in self.blocks]

    def placed_by(self, op: OpId) -> list[tuple[Block, str, Mark]]:
        """Every piece of every mark ``op`` placed, wherever a split or merge took it."""
        return [(self.blocks[b], p, m) for b, p in sorted(self.mark_index.get(op, ())) if b in self.blocks
                for m in self.blocks[b].text(p).marks if m.op == op]

    def locate_char(self, ref: CharRef, hint: tuple[str, str] | None = None) -> tuple[Block, str]:
        """The block and field holding ``ref``: a live holder first, then the hint.
        Raises ``AnchorError``."""
        cands: list[tuple[str, str]] = []
        if hint:
            cands.append(hint)
        cands.extend(c for c in sorted(self.char_index.get(ref[0], ())) if c != hint)
        found: list[tuple[Block, str]] = []
        for bid, path in cands:
            b = self.blocks.get(bid)
            if b is None:
                continue
            t = b.content.get(path)
            if isinstance(t, Text) and t.holds(ref):
                found.append((b, path))
        if not found:
            raise AnchorError(ref)
        live = [f for f in found if f[0].live]
        return (live or found)[0]

    def watermarks(self, fid: str) -> Watermarks:
        return self.watermarks_by_fid.setdefault(fid, Watermarks())

    def record(self, op: Op, touched: set[str]) -> None:
        if self.forked:
            return
        self.ops.append(op)
        self.by_id[op.id] = op
        self.position[op.id] = len(self.ops) - 1
        if op.batch:
            self.batch_first.setdefault(op.batch, len(self.ops) - 1)
        session, _, seq = op.id.rpartition(":")
        self.frontier = frontier_union(self.frontier, {session: int(seq)})
        pos = len(self.ops) - 1
        for bid in touched:
            self.block_head[bid] = pos + 1
            self.ops_by_block.setdefault(bid, []).append(pos)
        if not touched:
            # A refused or no-op op is still history of the block or plan target it named.
            pid = op.target.get("pid")
            plan_target = self.plans[pid].target if pid in self.plans else None
            for hint in (op.target.get("bid"), op.target.get("fid"), op.target.get("into"), plan_target):
                if hint:
                    self.ops_by_block.setdefault(hint, []).append(pos)
                    break
        if op.conflict is None and op.kind in K.PLAN_KINDS:
            # A plan's status changes the rejected read mode and the offered proposals,
            # on blocks it never touched.
            self.plans_head = pos + 1

    def ops_on(self, bids) -> list[Op]:
        """Oldest first, each once."""
        seen: set[int] = set()
        for b in bids:
            seen.update(self.ops_by_block.get(b, ()))
        return [self.ops[i] for i in sorted(seen)]

    def state_fingerprint(self) -> dict:
        """The observable state, order-insensitive, without positions or caches: what
        a fold and a replay must agree on."""
        blocks = []
        for b in self.all_blocks():
            j = b.to_json()
            for f in b.layout.text:
                j["content"][f]["marks"] = b.text(f).sorted_marks_json()
            blocks.append(j)
        return {
            "blocks": blocks,
            "bindings": sorted((k, v.to_json()) for k, v in self.bindings.items()),
            "plans": sorted((p.id, {**p.to_json(), "ops": sorted(p.ops)}) for p in self.plans.values()),
            "watermarks": {fid: {"handoff": w.handoff, "realized": w.realized, "handoff_covers": w.handoff_covers}
                           for fid, w in self.watermarks_by_fid.items() if w.handoff or w.realized},
        }
