"""``Text``: a field's characters as segments ``(op, k0, len)`` with their author and
clock, live and dead, plus marks over character identity (docs/model.md).

Dead segments keep their place forever, so a deleted character is still a position an
insert, a split or a comment can name. A character is held by one Text at a time: a merge
moves segments, never copies them. A range ``start..end`` means whatever is live between
the ends; a segment list means exactly those characters (what undo and verdicts act on).
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field, replace

from codoc.calculus.ids import END, START, CharRef, OpId

# Mark kinds: bold (grows over text typed at its end), code, link{href}, cite{symbol}
# (link and cite exclusive), and the WHOLE kinds, removed only whole: comment{block},
# suggest_del{plan, chars}, suggest_mark{plan, mark, on, a:*}. A plan's mark toggle is a
# suggest_mark record beside the trunk's marks, so a verdict never has to find a mark a
# split, a merge or another plan has moved since.
BOLD, CODE, LINK, CITE, COMMENT, SUGGEST_DEL = "bold", "code", "link", "cite", "comment", "suggest_del"
SUGGEST_MARK = "suggest_mark"
GROWS_AFTER = frozenset({BOLD})
EXCLUSIVE = frozenset({LINK, CITE})
WHOLE = frozenset({COMMENT, SUGGEST_DEL, SUGGEST_MARK})
PROPOSALS = frozenset({SUGGEST_DEL, SUGGEST_MARK})

Segment = tuple[OpId, int, int]   # (op, k0, len)


class AnchorError(KeyError):
    """A character this Text does not hold (I5: report, never guess)."""


class MarkError(ValueError):
    """A partial removal of a WHOLE mark."""


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def struck_chars(m: "Mark") -> list[Segment]:
    """A ``suggest_del``'s characters, recorded when placed, so accepting it kills
    nothing typed between them since."""
    out = []
    for ref in (m.attrs.get("chars") or "").split(","):
        op_id, _, k = ref.rpartition(":")
        if op_id and k.isdigit():
            out.append((op_id, int(k), 1))
    return out


@dataclass(eq=False)
class Seg:
    op: OpId
    k0: int
    chars: str
    actor: str
    at: str
    plan: str | None = None
    dead: OpId | None = None
    # The killer's actor and clock live here, not only on the op, so a snapshot can fold the ops away.
    dead_actor: str = ""
    dead_at: str = ""
    # An op that killed these again as `dead` (an undo of a restore). `dead` keeps the
    # delete's identity for its own undo; this dates the removal for `derive._takes_back`.
    redead: OpId | None = None
    redead_at: str = ""

    @property
    def len(self) -> int:
        return len(self.chars)

    @property
    def live(self) -> bool:
        return self.dead is None

    def ref(self, i: int) -> CharRef:
        return (self.op, self.k0 + i)

    @property
    def first(self) -> CharRef:
        return (self.op, self.k0)

    @property
    def last(self) -> CharRef:
        return (self.op, self.k0 + len(self.chars) - 1)

    def to_json(self) -> dict:
        d = {"op": self.op, "k0": self.k0, "chars": self.chars, "actor": self.actor, "at": self.at}
        if self.plan:
            d["plan"] = self.plan
        if self.dead_actor:
            d["dead_actor"] = self.dead_actor
        if self.dead_at:
            d["dead_at"] = self.dead_at
        if self.dead:
            d["dead"] = self.dead
        if self.redead:
            d["redead"], d["redead_at"] = self.redead, self.redead_at
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Seg":
        return cls(d["op"], d["k0"], d["chars"], d["actor"], d["at"], d.get("plan"), d.get("dead"),
                   d.get("dead_actor", ""), d.get("dead_at", ""), d.get("redead"), d.get("redead_at", ""))


@dataclass
class Mark:
    kind: str
    attrs: dict
    start: CharRef
    end: CharRef          # inclusive
    actor: str = ""       # a person's bold is a Focus directive, the loop's is not
    op: OpId = ""         # the placing op: how a verdict or an undo finds it
    at: str = ""          # placing a mark is looking at the prose, which drift measures

    def same(self, other: "Mark") -> bool:
        return self.kind == other.kind and self.attrs == other.attrs

    def piece(self, start: CharRef, end: CharRef) -> "Mark":
        return Mark(self.kind, dict(self.attrs), start, end, self.actor, self.op, self.at)

    def to_json(self) -> dict:
        d = {"kind": self.kind, "attrs": self.attrs, "start": list(self.start), "end": list(self.end)}
        if self.actor:
            d["actor"] = self.actor
        if self.op:
            d["op"] = self.op
        if self.at:
            d["at"] = self.at
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Mark":
        return cls(d["kind"], dict(d.get("attrs") or {}), tuple(d["start"]), tuple(d["end"]),
                   d.get("actor", ""), d.get("op", ""), d.get("at", ""))


Pos = tuple[int, int]   # (segment index, offset); comparable


@dataclass
class Text:
    segs: list[Seg] = field(default_factory=list)
    marks: list[Mark] = field(default_factory=list)

    def live_text(self) -> str:
        return "".join(s.chars for s in self.segs if s.live)

    def live_len(self) -> int:
        return sum(len(s.chars) for s in self.segs if s.live)

    def locate(self, ref: CharRef) -> Pos:
        """Live or dead. Raises ``AnchorError``."""
        op, k = ref
        for i, s in enumerate(self.segs):
            if s.op == op and s.k0 <= k < s.k0 + len(s.chars):
                return (i, k - s.k0)
        raise AnchorError(ref)

    def holds(self, ref: CharRef) -> bool:
        try:
            self.locate(ref)
            return True
        except AnchorError:
            return False

    def ref_at(self, offset: int) -> CharRef:
        seen = 0
        for s in self.segs:
            if not s.live:
                continue
            if seen + len(s.chars) > offset:
                return s.ref(offset - seen)
            seen += len(s.chars)
        raise IndexError(offset)

    def first_ref(self) -> CharRef | None:
        return self.segs[0].first if self.segs else None

    def last_ref(self) -> CharRef | None:
        return self.segs[-1].last if self.segs else None

    def last_live_ref(self) -> CharRef | None:
        for s in reversed(self.segs):
            if s.live:
                return s.last
        return None

    def live_refs(self):
        for s in self.segs:
            if s.live:
                for i in range(len(s.chars)):
                    yield s.ref(i)

    def ops(self) -> set[OpId]:
        """Every op with a segment (live or dead) or a mark here."""
        return {s.op for s in self.segs} | {m.op for m in self.marks if m.op}

    def live_offsets(self) -> dict[CharRef, int]:
        out: dict[CharRef, int] = {}
        i = 0
        for s in self.segs:
            if s.live:
                for k in range(len(s.chars)):
                    out[s.ref(k)] = i
                    i += 1
        return out

    def mark_refs(self, m: Mark) -> list[CharRef]:
        """The live characters under ``m``, in sequence order."""
        return self._live_between(self.locate(m.start), self.locate(m.end))

    def _live_between(self, start: Pos, end: Pos) -> list[CharRef]:
        (si, so), (ei, eo) = start, end
        out: list[CharRef] = []
        for i in range(si, ei + 1):
            seg = self.segs[i]
            if not seg.live:
                continue
            lo = so if i == si else 0
            hi = eo if i == ei else len(seg.chars) - 1
            out.extend(seg.ref(k) for k in range(lo, hi + 1))
        return out

    def live_span(self, m: Mark, offsets: dict[CharRef, int] | None = None) -> tuple[int, int] | None:
        """``m`` as a half-open live-offset span, or None when nothing under it is live."""
        refs = self.mark_refs(m)
        if not refs:
            return None
        offsets = offsets if offsets is not None else self.live_offsets()
        return offsets[refs[0]], offsets[refs[-1]] + 1

    def mark_text(self, m: Mark) -> str:
        span = self.live_span(m)
        return self.live_text()[span[0]:span[1]] if span else ""

    def _cut(self, i: int, off: int) -> None:
        """Ensure a segment boundary at ``off`` inside segment ``i``."""
        s = self.segs[i]
        if off <= 0 or off >= len(s.chars):
            return
        head = replace(s, chars=s.chars[:off])
        tail = replace(s, k0=s.k0 + off, chars=s.chars[off:])
        self.segs[i : i + 1] = [head, tail]

    def _coalesce(self) -> None:
        out: list[Seg] = []
        for s in self.segs:
            if out:
                p = out[-1]
                if (p.op == s.op and p.k0 + len(p.chars) == s.k0 and p.dead == s.dead and p.redead == s.redead
                        and p.plan == s.plan and p.actor == s.actor and p.at == s.at):
                    out[-1] = replace(p, chars=p.chars + s.chars)
                    continue
            out.append(s)
        self.segs = out

    def _isolate(self, start: CharRef, end: CharRef) -> tuple[int, int]:
        """Cut at both ends; return the inclusive segment index range."""
        si, so = self.locate(start)
        ei, eo = self.locate(end)
        if (ei, eo) < (si, so):
            raise AnchorError(("range", start, end))
        self._cut(si, so)
        si, _ = self.locate(start)
        ei, eo = self.locate(end)
        self._cut(ei, eo + 1)
        ei, _ = self.locate(end)
        return si, ei

    def _isolate_identity(self, op: OpId, k0: int, ln: int) -> list[int]:
        """Cut so the characters ``(op, k0 .. k0+ln)`` held here are whole segments;
        return their indices. Those held by another Text are ignored."""
        lo, hi = k0, k0 + ln
        i = 0
        while i < len(self.segs):
            s = self.segs[i]
            if s.op == op and s.k0 < hi and s.k0 + len(s.chars) > lo:
                if s.k0 < lo:
                    self._cut(i, lo - s.k0)
                    i += 1
                    s = self.segs[i]
                if s.k0 + len(s.chars) > hi:
                    self._cut(i, hi - s.k0)
            i += 1
        return [i for i, s in enumerate(self.segs) if s.op == op and lo <= s.k0 < hi]

    def insert(self, after: CharRef | str, chars: str, *, op: OpId, actor: str, at: str,
               plan: str | None = None) -> Seg:
        """Mint ``chars`` as one segment after ``after`` (live or dead) or at START.
        Only GROWS_AFTER marks extend over it (I2)."""
        if not chars:
            raise ValueError("insert of empty text")
        seg = Seg(op, 0, chars, actor, at, plan)
        if after == START:
            self.segs.insert(0, seg)
            return seg
        i, off = self.locate(after)  # type: ignore[arg-type]
        self._cut(i, off + 1)
        i, _ = self.locate(after)  # type: ignore[arg-type]
        self.segs.insert(i + 1, seg)
        for m in self.marks:
            if m.kind in GROWS_AFTER and m.end == after:
                m.end = seg.last
        return seg

    def delete(self, start: CharRef, end: CharRef, *, by: OpId, by_actor: str = "", by_at: str = "") -> list[Segment]:
        """Kill every live character in ``start..end``; return the segments killed."""
        si, ei = self._isolate(start, end)
        killed: list[Segment] = []
        for i in range(si, ei + 1):
            s = self.segs[i]
            if s.live:
                self.segs[i] = replace(s, dead=by, dead_actor=by_actor, dead_at=by_at)
                killed.append((s.op, s.k0, len(s.chars)))
        self._coalesce()
        return killed

    def live_chars_between(self, start: CharRef, end: CharRef) -> list[CharRef]:
        """What ``delete`` would kill, by identity."""
        s, e = self.locate(start), self.locate(end)
        if e < s:
            raise AnchorError(("range", start, end))
        return self._live_between(s, e)

    def segments_between(self, start: CharRef, end: CharRef) -> list[Segment]:
        """Every character in ``start..end``, live or dead, as segments."""
        (si, so), (ei, eo) = self.locate(start), self.locate(end)
        out: list[Segment] = []
        for i in range(si, ei + 1):
            s = self.segs[i]
            lo, hi = (so if i == si else 0), (eo if i == ei else len(s.chars) - 1)
            out.append((s.op, s.k0 + lo, hi - lo + 1))
        return out

    def bounds(self, segments: list[Segment]) -> tuple[CharRef, CharRef] | None:
        """The first and last of the named characters held here, or None."""
        hit: list[tuple[CharRef, CharRef]] = []
        for s in self.segs:
            ov = [(max(s.k0, k0), min(s.k0 + len(s.chars), k0 + n) - 1) for op, k0, n in segments if op == s.op]
            ov = [(lo, hi) for lo, hi in ov if lo <= hi]
            if ov:
                hit.append(((s.op, min(lo for lo, _ in ov)), (s.op, max(hi for _, hi in ov))))
        return (hit[0][0], hit[-1][1]) if hit else None

    def kill(self, segments: list[Segment], *, by: OpId, by_actor: str = "", by_at: str = "",
             again: tuple[OpId, str] | None = None) -> list[Segment]:
        """Kill exactly the named live characters, nothing between them; return what
        died. ``again`` is ``(op, at)`` when another op kills them as ``by``."""
        killed: list[Segment] = []
        for op, k0, ln in segments:
            for i in self._isolate_identity(op, k0, ln):
                s = self.segs[i]
                if s.live:
                    self.segs[i] = replace(s, dead=by, dead_actor=by_actor, dead_at=by_at,
                                           redead=again[0] if again else None, redead_at=again[1] if again else "")
                    killed.append((s.op, s.k0, len(s.chars)))
        self._coalesce()
        return killed

    def revive(self, segments: list[Segment], *, by: OpId | None = None) -> list[Segment]:
        """Revive the named dead characters; with ``by``, only those it killed (an undo
        never resurrects what a later op killed)."""
        revived: list[Segment] = []
        for op, k0, ln in segments:
            for i in self._isolate_identity(op, k0, ln):
                s = self.segs[i]
                if not s.live and (by is None or s.dead == by):
                    self.segs[i] = replace(s, dead=None, dead_actor="", dead_at="", redead=None, redead_at="")
                    revived.append((s.op, s.k0, len(s.chars)))
        self._coalesce()
        return revived

    def kill_op(self, op: OpId, *, by: OpId, by_actor: str = "", by_at: str = "") -> list[Segment]:
        segs = [(s.op, s.k0, len(s.chars)) for s in self.segs if s.op == op and s.live]
        return self.kill(segs, by=by, by_actor=by_actor, by_at=by_at) if segs else []

    def set_mark(self, kind: str, attrs: dict, start: CharRef, end: CharRef, on: bool,
                 *, actor: str = "", op: OpId = "", at: str = "", adjoin: bool = True) -> tuple[list[Mark], list[Mark]]:
        """Toggle a mark over ``start..end``; ``(removed, added)`` is exactly the inverse.
        On merges with an overlapping same mark and, if ``adjoin``, a touching one."""
        self.locate(start)
        self.locate(end)
        if self._before(end, start):
            raise AnchorError(("range", start, end))
        new = Mark(kind, dict(attrs), start, end, actor, op, at)
        removed: list[Mark] = []
        added: list[Mark] = []
        if on:
            if kind in WHOLE:
                for m in self.marks:
                    if m.same(new) and m.start == start and m.end == end:
                        return [], []   # idempotent
                self.marks.append(new)
                return [], [new]
            if kind in EXCLUSIVE:
                for m in list(self.marks):
                    if m.kind in EXCLUSIVE and not m.same(new) and self._overlaps(m, new):
                        self.marks.remove(m)
                        removed.append(m)
                        pieces = self._cut_out(m, new)
                        self.marks.extend(pieces)
                        added.extend(pieces)
            # Widening keeps the existing placer (a person's cite stays theirs) but takes
            # this op's clock, which drift reads as the last touch.
            lo, hi = new.start, new.end
            keep_actor, keep_op = actor, op
            merged = False
            for m in list(self.marks):
                if m.same(new) and (self._overlaps(m, new) or adjoin and self._adjacent(m, new)):
                    self.marks.remove(m)
                    if not merged:
                        keep_actor, keep_op, merged = m.actor, m.op, True
                    removed.append(m)
                    lo = m.start if self._before(m.start, lo) else lo
                    hi = m.end if self._before(hi, m.end) else hi
            new = Mark(kind, dict(attrs), lo, hi, keep_actor, keep_op, at)
            self.marks.append(new)
            added.append(new)
            return removed, added
        if kind in WHOLE:
            for m in list(self.marks):
                if m.same(new) and m.start == start and m.end == end:
                    self.marks.remove(m)
                    return [m], []
            raise MarkError(f"{kind} marks are removed whole; no exact match for {start}..{end}")
        for m in list(self.marks):
            if m.same(new) and self._overlaps(m, new):
                self.marks.remove(m)
                removed.append(m)
                pieces = self._cut_out(m, new)
                self.marks.extend(pieces)
                added.extend(pieces)
        return removed, added

    def proposals(self, plan: str | None = None, kind: str | None = None) -> list[Mark]:
        """The ``suggest_del`` / ``suggest_mark`` records, optionally of one plan or kind."""
        return [m for m in self.marks
                if m.kind in (PROPOSALS if kind is None else {kind})
                and (plan is None or m.attrs.get("plan") == plan)]

    def _before(self, a: CharRef, b: CharRef) -> bool:
        return self.locate(a) < self.locate(b)

    def _overlaps(self, m: Mark, n: Mark) -> bool:
        return not (self._before(m.end, n.start) or self._before(n.end, m.start))

    def _adjacent(self, m: Mark, n: Mark) -> bool:
        """No live character between them, in either order."""
        return self._next_live(m.end) == self._first_live_from(n.start) or \
            self._next_live(n.end) == self._first_live_from(m.start)

    def _first_live_from(self, ref: CharRef) -> CharRef | None:
        p = self.locate(ref)
        while p is not None:
            if self.segs[p[0]].live:
                return self._ref_at_pos(p)
            p = self._next_pos(p)
        return None

    def _next_live(self, ref: CharRef) -> CharRef | None:
        p = self._next_pos(self.locate(ref))
        return self._first_live_from(self._ref_at_pos(p)) if p is not None else None

    def _next_pos(self, p: Pos) -> Pos | None:
        i, off = p
        if off + 1 < len(self.segs[i].chars):
            return (i, off + 1)
        return (i + 1, 0) if i + 1 < len(self.segs) else None

    def _prev_pos(self, p: Pos) -> Pos | None:
        i, off = p
        if off > 0:
            return (i, off - 1)
        return (i - 1, len(self.segs[i - 1].chars) - 1) if i > 0 else None

    def _ref_at_pos(self, p: Pos) -> CharRef:
        return self.segs[p[0]].ref(p[1])

    def _cut_out(self, m: Mark, hole: Mark) -> list[Mark]:
        """The 0, 1 or 2 pieces of ``m`` outside ``hole``."""
        out: list[Mark] = []
        if self._before(m.start, hole.start):
            p = self._prev_pos(self.locate(hole.start))
            assert p is not None
            out.append(m.piece(m.start, self._ref_at_pos(p)))
        if self._before(hole.end, m.end):
            p = self._next_pos(self.locate(hole.end))
            assert p is not None
            out.append(m.piece(self._ref_at_pos(p), m.end))
        return out

    def split(self, at: CharRef | str) -> "Text":
        """Split after ``at``; ``self`` keeps the head, the tail is returned."""
        if at == START:
            cut = 0
        else:
            i, off = self.locate(at)  # type: ignore[arg-type]
            self._cut(i, off + 1)
            i, _ = self.locate(at)  # type: ignore[arg-type]
            cut = i + 1
        tail = Text(self.segs[cut:], [])
        self.segs = self.segs[:cut]
        head_last = self.last_ref()
        tail_first = tail.first_ref()
        keep: list[Mark] = []
        for m in self.marks:
            hs, he = self.holds(m.start), self.holds(m.end)
            if hs and he:
                keep.append(m)
            elif not hs and not he:
                tail.marks.append(m)
            else:
                assert head_last is not None and tail_first is not None
                keep.append(m.piece(m.start, head_last))
                tail.marks.append(m.piece(tail_first, m.end))
        self.marks = keep
        return tail

    def merge(self, tail: "Text") -> CharRef | str:
        """Move ``tail``'s segments and marks onto ``self``, leaving it empty. Returns the
        split point that inverts it (END for an empty head)."""
        at: CharRef | str = self.last_ref() or END
        seam_head, seam_tail = self.last_ref(), tail.first_ref()
        self.segs.extend(tail.segs)
        for tm in tail.marks:
            if seam_head is not None and tm.start == seam_tail:
                hm = next((h for h in self.marks if h.same(tm) and h.end == seam_head), None)
                if hm is not None:
                    hm.end = tm.end
                    continue
            self.marks.append(tm)
        tail.segs, tail.marks = [], []
        self._coalesce()
        return at

    def to_json(self) -> dict:
        return {"segs": [s.to_json() for s in self.segs], "marks": [m.to_json() for m in self.marks]}

    @classmethod
    def from_json(cls, d: dict) -> "Text":
        return cls([Seg.from_json(s) for s in d.get("segs", [])], [Mark.from_json(m) for m in d.get("marks", [])])

    def clone(self) -> "Text":
        return Text([replace(s) for s in self.segs], [m.piece(m.start, m.end) for m in self.marks])

    def sorted_marks_json(self) -> list[dict]:
        """Marks in sequence order, for order-insensitive equality."""
        return [m.to_json() for m in sorted(self.marks, key=lambda m: (self.locate(m.start), m.kind, sorted(m.attrs.items())))]
