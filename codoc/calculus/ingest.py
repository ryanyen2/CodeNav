"""Content -> op bodies: the one place a diff decides anything (docs/model.md, Content as ops).

``block_bodies`` adds new blocks whole; ``ingest`` diffs new text for one field against
the base the caller was shown. Pure: mints no op ids and applies nothing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from codoc.calculus import ops as K
from codoc.calculus.block_md import BlockSpec
from codoc.calculus.doc import BUILTIN, LAYOUT_KEY, Layout, is_source_field, layout_entry, layout_of
from codoc.calculus.ids import REWRITERS, START, CharRef, actor_kind, is_human, new_block_id
from codoc.calculus.inline_md import parse
from codoc.calculus.scripts import PER_CHARACTER, script_of
from codoc.calculus.text import BOLD, CITE, CODE, GROWS_AFTER, LINK, SUGGEST_DEL, Mark, Text, nfc

VISIBLE_MARKS = frozenset({BOLD, CODE, LINK, CITE})     # the kinds Markdown can express
PENDING = "$ins"                                        # ["$ins", i, k]: char k of the batch's i-th insert


@dataclass
class Ingest:
    bodies: list[dict] = field(default_factory=list)   # in apply order
    deleted_fraction: float = 0.0
    deleted: int = 0
    refused: str | None = None

    @property
    def unchanged(self) -> bool:
        return not self.bodies and self.refused is None


def tokenize(text: str) -> list[str]:
    """Lossless tokens: words, punctuation runs, whitespace runs, and one per character
    of an unspaced script, so rewriting one character does not re-author a sentence."""
    out: list[str] = []
    for m in re.finditer(r"\s+|\w+|[^\w\s]+", text):
        tok = m.group(0)
        if not tok.isspace() and _unspaced(tok):
            out.extend(tok)
        else:
            out.append(tok)
    return out


def _unspaced(word: str) -> bool:
    return any(script_of(c) in PER_CHARACTER for c in word)


def ingest(text: Text, *, bid: str, path: str, base_text: str, new_md: str, actor: str,
           trunk: bool = True, multiline: bool = False, raw: bool = False) -> Ingest:
    """The ops that turn ``text`` into ``new_md`` (a fixed point). ``trunk``: the
    human-mark refusal applies. ``multiline``: newlines are content. ``raw``: not
    parsed as inline Markdown."""
    res = Ingest()
    new_plain, new_spans = (nfc(new_md), []) if raw else parse(nfc(new_md))
    if "\n" in new_plain and not multiline:
        res.refused = "multi_paragraph"
        return res
    live = text.live_text()
    if nfc(base_text) != live:
        res.refused = "stale_base"
        return res
    refs = list(text.live_refs())
    a, b = tokenize(live), tokenize(new_plain)
    sm = SequenceMatcher(str.isspace, a, b, autojunk=False)
    a_off, b_off = _offsets(a), _offsets(b)
    survivors: dict[int, CharRef] = {}                    # new offset -> the base char there
    deletes: list[tuple[CharRef, CharRef]] = []
    inserts: list[tuple[CharRef | str, int, int]] = []    # (anchor, new_start, new_end)
    last_survivor: CharRef | str = START
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i1, i2):
                for c in range(len(a[k])):
                    survivors[b_off[j1 + (k - i1)] + c] = refs[a_off[k] + c]
            last_survivor = refs[a_off[i2 - 1] + len(a[i2 - 1]) - 1]
            continue
        if i2 > i1:
            deletes.append((refs[a_off[i1]], refs[a_off[i2 - 1] + len(a[i2 - 1]) - 1]))
        if j2 > j1:
            inserts.append((last_survivor, b_off[j1], b_off[j2 - 1] + len(b[j2 - 1])))
    index = {r: i for i, r in enumerate(refs)}
    res.deleted = sum(index[e] - index[s] + 1 for s, e in deletes)
    res.deleted_fraction = (res.deleted / len(live)) if live else 0.0

    to_new = {r: o for o, r in survivors.items()}
    cover: dict[tuple, set[int]] = {}
    for sp in new_spans:
        if sp.end > sp.start:
            cover.setdefault(_key(sp.kind, sp.attrs), set()).update(range(sp.start, sp.end))
    existing: list[tuple[Mark, list[int]]] = []
    for m in text.marks:
        if m.kind not in VISIBLE_MARKS:
            continue
        offs = sorted(to_new[r] for r in text.mark_refs(m) if r in to_new)
        existing.append((m, offs))
        kept = any(o in cover.get(_key(m.kind, m.attrs), ()) for o in offs)
        if trunk and actor_kind(actor) in REWRITERS and is_human(m.actor) and not kept and text.mark_refs(m):
            res.refused = f"would_drop_human_{m.kind}"
            return res

    target = {"bid": bid, "path": path}
    for s, e in deletes:
        res.bodies.append({"kind": K.TEXT_DELETE, "target": target, "payload": {"from": list(s), "to": list(e)}})
    for anchor, s, e in inserts:
        res.bodies.append({"kind": K.TEXT_INSERT, "target": target,
                           "payload": {"after": anchor if isinstance(anchor, str) else list(anchor),
                                       "text": new_plain[s:e]}})

    def mark(kind: str, attrs: dict, start, end, on: bool) -> None:
        res.bodies.append({"kind": K.TEXT_MARK, "target": target,
                           "payload": {"kind": kind, "attrs": dict(attrs), "start": start, "end": end, "on": on}})

    # Shrink: surviving characters the new text does not mark this way.
    for m, offs in existing:
        covered = cover.get(_key(m.kind, m.attrs), set())
        for lo, hi in _runs(o for o in offs if o not in covered):
            mark(m.kind, m.attrs, list(survivors[lo]), list(survivors[hi]), False)
    # An insert landing inside a mark (or at a growing one's end) is covered by it: take
    # the mark off the inserted words the new text does not mark.
    for idx, (anchor, s, e) in enumerate(inserts):
        for m, _ in existing:
            if anchor == START or not _swallows(text, m, anchor):
                continue
            covered = cover.get(_key(m.kind, m.attrs), set())
            for lo, hi in _runs(o for o in range(s, e) if o not in covered):
                mark(m.kind, m.attrs, [PENDING, idx, lo - s], [PENDING, idx, hi - s], False)
    # Widen or mint every new span not already wholly under a same mark.
    for sp in new_spans:
        if sp.end <= sp.start:
            continue
        want = set(range(sp.start, sp.end))
        if any(m.kind == sp.kind and m.attrs == sp.attrs and want <= set(offs) for m, offs in existing):
            continue
        mark(sp.kind, sp.attrs, _ref_for(sp.start, survivors, inserts), _ref_for(sp.end - 1, survivors, inserts), True)
    return res


def _key(kind: str, attrs: dict) -> tuple:
    return (kind, tuple(sorted(attrs.items())))


def _swallows(text: Text, m: Mark, anchor: CharRef) -> bool:
    """Would an insert after ``anchor`` sit under ``m`` (dead characters included)?"""
    a = text.locate(anchor)
    lo, hi = text.locate(m.start), text.locate(m.end)
    return lo <= a < hi or (m.kind in GROWS_AFTER and a == hi)


def _runs(offsets) -> list[tuple[int, int]]:
    """Maximal runs of consecutive integers, as inclusive pairs."""
    out: list[tuple[int, int]] = []
    for o in sorted(offsets):
        if out and out[-1][1] + 1 == o:
            out[-1] = (out[-1][0], o)
        else:
            out.append((o, o))
    return out


def _offsets(tokens: list[str]) -> list[int]:
    out, pos = [], 0
    for t in tokens:
        out.append(pos)
        pos += len(t)
    return out


def _ref_for(offset: int, survivors: dict[int, CharRef], inserts: list[tuple[CharRef | str, int, int]]) -> list:
    """A new-text offset as a wire anchor: a survivor, or ``["$ins", index, k]``."""
    if offset in survivors:
        return list(survivors[offset])
    for idx, (_, s, e) in enumerate(inserts):
        if s <= offset < e:
            return [PENDING, idx, offset - s]
    raise AssertionError(f"offset {offset} maps to neither a survivor nor an insert")


def block_bodies(specs: list[BlockSpec], *, after: str, keep_ids: bool = False) -> tuple[list[dict], list[str]]:
    """Bodies adding ``specs`` after ``after``, and the block ids used. Marks anchor on
    ``["$ins", i, k]`` counted from the list's start: submit it as one batch, unchanged."""
    bodies: list[dict] = []
    ids: list[str] = []
    inserts = 0
    for spec in specs:
        bid = spec.id if keep_ids and spec.id else new_block_id()
        layout = _spec_layout(spec)
        fields = layout.text
        payload: dict = {"kind": spec.kind, "after": after, **layout_entry(spec.kind, layout)}
        if spec.level:
            payload["level"] = spec.level
        plain = {k: v for k, v in spec.content.items() if k not in fields and k != LAYOUT_KEY}
        if plain:
            payload["content"] = plain
        bodies.append({"kind": K.BLOCK_ADD, "target": {"bid": bid}, "payload": payload})
        texts = {fields[0]: spec.text} if spec.text and fields else {}
        texts.update({f: spec.content[f] for f in fields if isinstance(spec.content.get(f), str)})
        for path, md in texts.items():
            plain_text, spans = (nfc(md), []) if is_source_field(spec.kind, path) else parse(nfc(md))
            if not plain_text:
                continue
            target = {"bid": bid, "path": path}
            bodies.append({"kind": K.TEXT_INSERT, "target": target, "payload": {"after": START, "text": plain_text}})
            for sp in spans:
                if sp.end > sp.start:
                    bodies.append({"kind": K.TEXT_MARK, "target": target,
                                   "payload": {"kind": sp.kind, "attrs": dict(sp.attrs), "on": True,
                                               "start": [PENDING, inserts, sp.start], "end": [PENDING, inserts, sp.end - 1]}})
            inserts += 1
        ids.append(bid)
        after = bid
    return bodies, ids


def _spec_layout(spec: BlockSpec) -> Layout:
    """The fence's layout, else this process's for the kind."""
    if spec.kind not in BUILTIN and LAYOUT_KEY in spec.content:
        try:
            return Layout.from_json(spec.content[LAYOUT_KEY])
        except TypeError:
            pass
    return layout_of(spec.kind)


def concat_bodies(first: list[dict], more: list[dict]) -> list[dict]:
    """``first + more`` as one batch, ``more``'s ``$ins`` anchors shifted."""
    shift = sum(1 for b in first if b["kind"] == K.TEXT_INSERT)
    if not shift:
        return first + more
    out = list(first)
    for b in more:
        payload = dict(b["payload"])
        for key in K.ANCHOR_KEYS:
            v = payload.get(key)
            if isinstance(v, list) and len(v) == 3 and v[0] == PENDING:
                payload[key] = [PENDING, v[1] + shift, v[2]]
        out.append({**b, "payload": payload})
    return out


def strike_bodies(store, bids: list[str], pid: str) -> list[dict]:
    """A ``suggest_del`` under ``pid`` over each non-empty Text field of ``bids``."""
    bodies = []
    for bid in bids:
        b = store.blocks[bid]
        for f in b.layout.text:
            t = b.text(f)
            if t.live_len():
                bodies.append({"kind": K.TEXT_MARK, "target": {"bid": bid, "path": f},
                               "payload": {"kind": SUGGEST_DEL, "attrs": {"plan": pid}, "on": True,
                                           "start": list(t.ref_at(0)), "end": list(t.last_live_ref())}})
    return bodies


def as_plan_bodies(bodies: list[dict], plan: str) -> list[dict]:
    """Each ``text.delete`` becomes a ``suggest_del``: a plan proposes, never kills."""
    out = []
    for b in bodies:
        if b["kind"] == K.TEXT_DELETE:
            p = b["payload"]
            out.append({"kind": K.TEXT_MARK, "target": b["target"],
                        "payload": {"kind": SUGGEST_DEL, "attrs": {"plan": plan},
                                    "start": p["from"], "end": p["to"], "on": True}})
        else:
            out.append(b)
    return out


def resolve_pending_refs(payload: dict, insert_ids: list[str], *, as_ref=lambda op_id, k: [op_id, k]) -> None:
    """Resolve ``["$ins", i, k]`` anchors in place; an index past ``insert_ids`` is left
    to fail as an unknown anchor."""
    for key in K.ANCHOR_KEYS:
        v = payload.get(key)
        if isinstance(v, list) and len(v) == 3 and v[0] == PENDING and isinstance(v[1], int) and 0 <= v[1] < len(insert_ids):
            payload[key] = as_ref(insert_ids[v[1]], v[2])
