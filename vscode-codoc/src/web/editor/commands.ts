// The structural gestures: each returns its ops and the matching transaction, tagged
// `RECORDED` so the recorder skips it, or null when it does not apply. Every op is one the
// applier accepts (docs/model.md, "Block ops"); shadows advance with the document.
import type { Node as PMNode } from '@tiptap/pm/model';
import { type EditorState, Selection, TextSelection, type Transaction } from '@tiptap/pm/state';

import { ITEMS, MAX_LEVEL, PROSE, SOURCE, START, isOneLine, isProvisional, kindOf, nfc, pathOf, type CharRef, type OpBody,
         type Projection } from '../calc/projection';
import { deleteOf, scalarOffset } from '../calc/recorder';
import { Shadow } from '../calc/shadow';
import type { CardFields } from './card';
import { clampLevel } from './schema';

/** Transaction meta: its ops. The guard lets it through; an empty list sends nothing. */
export const RECORDED = 'codoc:recorded';
/** Transaction meta: the client ids a gesture's inserts minted, which the shadow's refs name. */
export const GESTURE_CIDS = 'codoc:cids';
/** Transaction meta: an adoption replaced the whole document; rebuild rather than map. */
export const REPLACED = 'codoc:replaced';
/** Transaction meta: the blocks a gesture moved, kept in place until a projection shows it. */
export const MOVED = 'codoc:moved';

export interface Gesture { tr: Transaction; ops: OpBody[]; cids: string[] }

export interface Env {
    shadows: Map<string, Shadow>;
    nextBid: () => string;
    nextCid: () => string;
    /** Why a gesture was not performed, shown as a notice. */
    refuse?: (why: string) => void;
    projection?: () => Projection;
    /** Whether the viewer wrote a character of `bid`; without it, only unacked ones count. */
    mine?: (bid: string) => (r: CharRef) => boolean;
    /** Card field shadows (card.ts); a pasted card fills its entry. */
    cards?: CardFields;
}

function blockAt(state: EditorState, pos: number): { node: PMNode; pos: number; index: number } | null {
    const $p = state.doc.resolve(pos);
    if ($p.depth < 1) return null;
    return { node: $p.node(1), pos: $p.before(1), index: $p.index(0) };
}

export function done(tr: Transaction, ops: OpBody[], cids: string[] = [], moved: string[] = []): Gesture {
    return { tr: tr.setMeta(RECORDED, ops).setMeta(GESTURE_CIDS, cids).setMeta(MOVED, moved), ops, cids };
}

export const isLevelled = (kind: string): boolean => kind === 'heading' || ITEMS.has(kind);

export const lineAttrs = (kind: string, bid: string, head: number, level: number) =>
    (isLevelled(kind) ? { bid, head, level } : { bid, head });

const dropStart = (bid: string, shadow: Shadow, n: number): OpBody => deleteOf({ bid, path: 'text' }, shadow.delete(0, n));

/** The top-level blocks a selection touches, with the part of each it covers. */
export function selectedBlocks(state: EditorState): Array<{ node: PMNode; pos: number; index: number; from: number; to: number }> {
    const { from, to } = state.selection;
    const out: Array<{ node: PMNode; pos: number; index: number; from: number; to: number }> = [];
    state.doc.forEach((node, pos, index) => {
        const start = pos + 1, end = pos + node.nodeSize - 1;
        if (end < from || start > to) return;
        out.push({ node, pos, index, from: Math.max(0, Math.max(from, start) - start), to: Math.max(0, Math.min(to, end) - start) });
    });
    return out;
}

/** Delete the selection as ops (docs/editor.md, section 4). Across blocks: cut both ends, one
 *  `block.delete` for those between, merge two prose ends. Refused over part of a heading, or
 *  every block or feature. With `landing` (text follows) a prose end is always kept for it. */
export function deleteSelection(state: EditorState, env: Env, landing = false): Gesture | null {
    if (state.selection.empty) return null;
    const parts = selectedBlocks(state);
    if (!parts.length) return null;
    const refuse = (why: string): null => { env.refuse?.(why); return null; };
    const last = parts.length - 1;
    const outside = parts[0].index > 0 || parts[last].index < state.doc.childCount - 1;
    type Fate = 'cut' | 'delete' | 'keep';
    const fates: Fate[] = [];
    for (const [i, p] of parts.entries()) {
        const kind = kindOf(p.node);
        const covered = p.to > p.from;
        const whole = covered && p.from === 0 && p.to === p.node.content.size;
        if (p.node.isAtom || (i > 0 && i < last)) fates.push('delete');
        else if (parts.length === 1) fates.push('cut');
        else if (kind === 'heading') {
            if (covered && !whole) return refuse('a selection that covers part of a heading is not deleted; select the whole heading');
            fates.push(whole ? 'delete' : 'keep');
        } else if (landing) fates.push(SOURCE.has(kind) && whole ? 'delete' : 'cut');
        else fates.push(whole && outside ? 'delete' : 'cut');
    }
    if (parts.length === 1 && !env.shadows.get(parts[0].node.attrs.bid as string)) return null;
    const gone = parts.filter((_p, i) => fates[i] === 'delete');
    let headings = 0;
    state.doc.forEach(n => { if (n.type.name === 'heading') headings++; });
    if (gone.length === state.doc.childCount) return refuse('a selection that takes every block is not deleted');
    if (headings && gone.filter(p => p.node.type.name === 'heading').length === headings) {
        return refuse('a selection that takes every feature is not deleted');
    }
    const first = parts[0], tail = parts[last];
    const merge = parts.length > 1 && fates[0] === 'cut' && fates[last] === 'cut'
        && PROSE.has(kindOf(first.node)) && PROSE.has(kindOf(tail.node));

    const ops: OpBody[] = [];
    for (const [i, p] of parts.entries()) {
        if (fates[i] !== 'cut' || p.to <= p.from) continue;
        const bid = p.node.attrs.bid as string;
        const shadow = env.shadows.get(bid)!;
        const refs = shadow.delete(scalarOffset(p.node, p.from), scalarOffset(p.node, p.to));
        if (refs.length) ops.push(deleteOf({ bid, path: pathOf(kindOf(p.node)) }, refs));
    }
    // One delete naming every block, so the applier reads each one's feature before any dies.
    if (gone.length) {
        const ids = gone.map(p => p.node.attrs.bid as string);
        ops.push({ kind: 'block.delete', target: { bid: ids[0] }, payload: { ids } });
        for (const bid of ids) env.shadows.delete(bid);
    }
    if (merge) {
        const into = first.node.attrs.bid as string, dying = tail.node.attrs.bid as string;
        ops.push({ kind: 'block.merge', target: { into, bid: dying, path: 'text' }, payload: {} });
        env.shadows.get(into)!.append(env.shadows.get(dying)!);
        env.shadows.delete(dying);
    }

    const cut = (p: typeof first) => p.node.copy(p.node.content.cut(0, p.from).append(p.node.content.cut(p.to)));
    const ends: PMNode[] = [];
    let caret = -1;              // offset into `ends` where the caret goes
    if (parts.length === 1 || merge) {
        ends.push(first.node.copy(first.node.content.cut(0, first.from).append(tail.node.content.cut(tail.to))));
        caret = 1 + first.from;
    } else {
        const head = fates[0] === 'delete' ? null : fates[0] === 'cut' ? cut(first) : first.node;
        const back = fates[last] === 'delete' ? null : fates[last] === 'cut' ? cut(tail) : tail.node;
        const prose = (i: number, p: typeof first) => fates[i] === 'cut' && PROSE.has(kindOf(p.node));
        let blank: PMNode | null = null;
        if (landing && !prose(0, first) && !prose(last, tail)) {
            // No prose end kept: a new paragraph stands where the selection was.
            const nb = env.nextBid();
            const after = head ? first.node.attrs.bid as string : first.index > 0 ? state.doc.child(first.index - 1).attrs.bid as string : START;
            ops.push({ kind: 'block.add', target: { bid: nb }, payload: { kind: 'paragraph', after } });
            env.shadows.set(nb, new Shadow());
            blank = state.schema.nodes.paragraph.create({ bid: nb, head: 0 });
        }
        for (const n of [head, blank, back]) if (n) ends.push(n);
        const backStart = (head?.nodeSize ?? 0) + (blank?.nodeSize ?? 0);
        if (landing) caret = prose(0, first) ? 1 + first.from : prose(last, tail) ? backStart + 1 : (head?.nodeSize ?? 0) + 1;
        else if (fates[0] === 'cut') caret = 1 + first.from;
        else if (back) caret = backStart + 1;
        else if (head) caret = head.nodeSize - 1;          // the end of a heading left alone
    }
    const start = first.pos, end = tail.pos + tail.node.nodeSize;
    let tr = state.tr.replaceWith(start, end, ends);
    tr = tr.setSelection(caret >= 0 ? TextSelection.create(tr.doc, start + caret) : Selection.near(tr.doc.resolve(Math.min(start, tr.doc.content.size)), -1));
    return done(tr, ops);
}

/** Split `node` at `pos` (scalar offset `off`); a heading's tail becomes a paragraph. */
export function splitAt(tr: Transaction, env: Env, node: PMNode, pos: number, off: number): { tr: Transaction; op: OpBody; nid: string } {
    const bid = node.attrs.bid as string;
    const shadow = env.shadows.get(bid)!;
    const nid = env.nextBid();
    const op = { kind: 'block.split', target: { bid, path: 'text' }, payload: { at: off === 0 ? START : shadow.ref(off - 1), new: nid } };
    env.shadows.set(nid, shadow.split(off));
    const heading = node.type.name === 'heading';
    return { op, nid, tr: tr.split(pos, 1, [{ type: heading ? tr.doc.type.schema.nodes.paragraph : node.type,
                                               attrs: heading ? { bid: nid, head: 0 } : { ...node.attrs, bid: nid, head: 0 } }]) };
}

export function splitBlock(state: EditorState, env: Env): Gesture | null {
    const { from, empty } = state.selection;
    if (!empty) return null;
    const b = blockAt(state, from);
    if (!b || !isOneLine(kindOf(b.node))) return null;
    const bid = b.node.attrs.bid as string;
    const shadow = env.shadows.get(bid);
    if (!shadow) return null;
    const off = scalarOffset(b.node, state.doc.resolve(from).parentOffset);
    const newFirst = off === 0 && shadow.length > 0;
    const { op, nid, ...split } = splitAt(state.tr, env, b.node, from, off);
    let tr = split.tr;
    const tailStart = tr.doc.resolve(tr.mapping.map(from)).before(1);
    if (newFirst) {
        // At the start of a block with words, the id stays with the words: the halves trade ids.
        const head = tr.doc.nodeAt(b.pos)!, tail = tr.doc.nodeAt(tailStart)!;
        tr = tr.setNodeMarkup(b.pos, tail.type, tail.attrs).setNodeMarkup(tailStart, head.type, head.attrs);
        const words = env.shadows.get(nid)!;
        env.shadows.set(nid, env.shadows.get(bid)!);
        env.shadows.set(bid, words);
    }
    tr = tr.setSelection(TextSelection.create(tr.doc, tailStart + 1));
    return done(tr, [op]);
}

export function mergeBackward(state: EditorState, env: Env): Gesture | null {
    const { from, empty } = state.selection;
    if (!empty) return null;
    const $from = state.doc.resolve(from);
    if ($from.depth !== 1 || $from.parentOffset !== 0 || $from.index(0) === 0) return null;
    const cur = $from.node(1);
    const prev = state.doc.child($from.index(0) - 1);
    if (!PROSE.has(kindOf(cur)) || !PROSE.has(kindOf(prev))) return null;
    return merge(state, env, prev, $from.before(1) - prev.nodeSize, cur, $from.before(1));
}

export function mergeForward(state: EditorState, env: Env): Gesture | null {
    const { from, empty } = state.selection;
    if (!empty) return null;
    const $from = state.doc.resolve(from);
    if ($from.depth !== 1 || $from.parentOffset !== $from.parent.content.size) return null;
    const idx = $from.index(0);
    if (idx + 1 >= state.doc.childCount) return null;
    const cur = $from.node(1);
    const next = state.doc.child(idx + 1);
    if (!PROSE.has(kindOf(cur)) || !PROSE.has(kindOf(next))) return null;
    return merge(state, env, cur, $from.before(1), next, $from.after(1));
}

/** Merge `dying` into `into`, or delete an empty `into` paragraph so the words keep their id. */
function merge(state: EditorState, env: Env, into: PMNode, intoPos: number, dying: PMNode, dyingPos: number): Gesture | null {
    const a = env.shadows.get(into.attrs.bid as string);
    const b = env.shadows.get(dying.attrs.bid as string);
    if (!a || !b) return null;
    if (into.type.name === 'paragraph' && a.length === 0) {
        let tr = state.tr.delete(intoPos, intoPos + into.nodeSize);
        tr = tr.setSelection(TextSelection.create(tr.doc, tr.mapping.map(dyingPos) + 1));
        env.shadows.delete(into.attrs.bid as string);
        return done(tr, [{ kind: 'block.delete', target: { bid: into.attrs.bid }, payload: {} }]);
    }
    const caret = intoPos + into.nodeSize - 1;
    let tr = state.tr.join(dyingPos);
    tr = tr.setSelection(TextSelection.create(tr.doc, caret));
    a.append(b);
    env.shadows.delete(dying.attrs.bid as string);
    return done(tr, [{ kind: 'block.merge', target: { into: into.attrs.bid, bid: dying.attrs.bid, path: 'text' }, payload: {} }]);
}

/** Backspace or Delete in an empty paragraph or source block with nothing to merge with. */
export function removeEmpty(state: EditorState, env: Env, dir: 'back' | 'forward'): Gesture | null {
    const { $from, empty } = state.selection;
    if (!empty || $from.depth !== 1 || $from.parent.content.size || state.doc.childCount < 2) return null;
    const cur = $from.parent;
    const kind = kindOf(cur);
    if (kind !== 'paragraph' && !SOURCE.has(kind)) return null;
    const n = $from.index(0) + (dir === 'back' ? -1 : 1);
    if (n < 0 || n >= state.doc.childCount) return null;
    if (kind === 'paragraph' && PROSE.has(kindOf(state.doc.child(n)))) return null;
    const bid = cur.attrs.bid as string;
    if (!env.shadows.get(bid)) return null;
    let tr = state.tr.delete($from.before(1), $from.after(1));
    const near = dir === 'back' ? $from.before(1) - 1 : tr.mapping.map($from.after(1) + 1);
    tr = tr.setSelection(Selection.near(tr.doc.resolve(Math.max(0, Math.min(near, tr.doc.content.size))), dir === 'back' ? -1 : 1));
    env.shadows.delete(bid);
    return done(tr, [{ kind: 'block.delete', target: { bid }, payload: {} }]);
}

/** Turn the caret's block into `kind`, dropping its first `markerUnits` UTF-16 units (a typed
 *  `## ` or `/query`). `level` defaults to the item's own between list kinds, else 1. */
export function setKind(state: EditorState, env: Env, kind: string, level?: number, markerUnits = 0): Gesture | null {
    const b = blockAt(state, state.selection.from);
    if (!b || !isOneLine(kind) || !isOneLine(kindOf(b.node))) return null;
    const bid = b.node.attrs.bid as string;
    const shadow = env.shadows.get(bid);
    if (!shadow) return null;
    const cur = kindOf(b.node);
    const lvl = !isLevelled(kind) ? 0
        : clampLevel(level ?? (ITEMS.has(cur) && ITEMS.has(kind) ? b.node.attrs.level as number : 1));
    const ops: OpBody[] = [];
    let tr = state.tr;
    const marker = scalarOffset(b.node, markerUnits);
    if (marker > 0) {
        ops.push(dropStart(bid, shadow, marker));
        tr = tr.delete(b.pos + 1, b.pos + 1 + markerUnits);
    }
    if (cur !== kind || (lvl && lvl !== b.node.attrs.level)) {
        ops.push({ kind: 'block.set', target: { bid, path: 'kind' }, payload: lvl ? { value: kind, level: lvl } : { value: kind } });
        tr = tr.setNodeMarkup(b.pos, state.schema.nodes[kind], lineAttrs(kind, bid, b.node.attrs.head as number, lvl));
    }
    return ops.length ? done(tr, ops) : null;
}

/** A source block after the caret's block, its marker dropped; a paragraph holding only the
 *  marker is replaced (deleted, then added), since a paragraph cannot become a source block. */
export function insertSource(state: EditorState, env: Env, kind: string, content: Record<string, unknown> = {},
                             source = '', markerUnits = 0): Gesture | null {
    const b = blockAt(state, state.selection.from);
    if (!b || !SOURCE.has(kind) || !isOneLine(kindOf(b.node))) return null;
    const bid = b.node.attrs.bid as string;
    const shadow = env.shadows.get(bid);
    if (!shadow) return null;
    const marker = scalarOffset(b.node, markerUnits);
    const replace = kindOf(b.node) === 'paragraph' && marker === shadow.length;
    const text = nfc(source);
    const nb = env.nextBid();
    const node = state.schema.nodes.source.create({ bid: nb, head: 0, kind, lang: content.lang ?? null, derived: content.derived === true },
                                                  text ? state.schema.text(text) : undefined);
    const ops: OpBody[] = [];
    let tr = state.tr;
    let at: number;
    if (replace) {
        const prev = b.index > 0 ? state.doc.child(b.index - 1).attrs.bid as string : START;
        ops.push({ kind: 'block.delete', target: { bid }, payload: {} });
        ops.push({ kind: 'block.add', target: { bid: nb }, payload: { kind, after: prev, content } });
        tr = tr.replaceWith(b.pos, b.pos + b.node.nodeSize, node);
        env.shadows.delete(bid);
        at = b.pos;
    } else {
        if (marker > 0) {
            ops.push(dropStart(bid, shadow, marker));
            tr = tr.delete(b.pos + 1, b.pos + 1 + markerUnits);
        }
        ops.push({ kind: 'block.add', target: { bid: nb }, payload: { kind, after: bid, content } });
        at = b.pos + b.node.nodeSize - markerUnits;
        tr = tr.insert(at, node);
    }
    const sh = new Shadow();
    const cids: string[] = [];
    if (text) {
        const cid = env.nextCid();
        ops.push({ kind: 'text.insert', target: { bid: nb, path: 'source' }, payload: { after: START, text } });
        cids.push(cid);
        sh.insert(0, text, cid);
    }
    env.shadows.set(nb, sh);
    tr = tr.setSelection(TextSelection.create(tr.doc, at + 1 + node.content.size));
    return done(tr, ops, cids);
}

/** Enter after a paragraph holding only ```` ```lang ```` or a table row the viewer wrote. */
export function sourceFromMarker(state: EditorState, env: Env): Gesture | null {
    const { $from, empty } = state.selection;
    if (!empty || $from.depth !== 1 || $from.parent.type.name !== 'paragraph' || $from.parentOffset !== $from.parent.content.size) return null;
    const text = $from.parent.textContent;
    const fence = /^```\s*([^\s`]*)\s*$/.exec(text);
    if (fence) {
        const lang = fence[1];
        return lang === 'mermaid' ? insertSource(state, env, 'diagram', {}, '', text.length)
            : insertSource(state, env, 'code', lang ? { lang } : {}, '', text.length);
    }
    if (!/^\|.*\|.*\|$/.test(text)) return null;
    // Replacing another actor's paragraph would re-author their words.
    const bid = $from.parent.attrs.bid as string;
    const mine = env.mine?.(bid) ?? isProvisional;
    return env.shadows.get(bid)?.refs.every(mine) ? insertSource(state, env, 'table', {}, text, text.length) : null;
}

/** Mod-Enter: an empty paragraph after the caret's block, the way out of a source block. */
export function paragraphAfter(state: EditorState, env: Env): Gesture | null {
    const b = blockAt(state, state.selection.from);
    if (!b || !b.node.attrs.bid) return null;
    const nb = env.nextBid();
    const at = b.pos + b.node.nodeSize;
    let tr = state.tr.insert(at, state.schema.nodes.paragraph.create({ bid: nb, head: 0 }));
    tr = tr.setSelection(TextSelection.create(tr.doc, at + 1));
    env.shadows.set(nb, new Shadow());
    return done(tr, [{ kind: 'block.add', target: { bid: nb }, payload: { kind: 'paragraph', after: b.node.attrs.bid } }]);
}

/** A heading's top-level index, level, parent's index (-1 for none) and depth. The parent is
 *  the nearest earlier heading of a lower level, whatever the gap (docs/model.md, "Features"). */
interface Head { index: number; level: number; parent: number; depth: number }

export function heads(doc: PMNode): Head[] {
    const out: Head[] = [], open: Head[] = [];
    doc.forEach((n, _pos, index) => {
        if (n.type.name !== 'heading') return;
        const level = n.attrs.level as number;
        while (open.length && open[open.length - 1].level >= level) open.pop();
        const h = { index, level, parent: open.length ? open[open.length - 1].index : -1, depth: open.length };
        open.push(h);
        out.push(h);
    });
    return out;
}

const before = (doc: PMNode, i: number): string => (i > 0 ? doc.child(i - 1).attrs.bid as string : START);

/** Tab / Shift-Tab: a list item changes level; a heading moves with its range as an outliner
 *  row, under its previous sibling or after its parent's range (docs/editor.md, section 4). */
export function indent(state: EditorState, delta: 1 | -1, env?: Pick<Env, 'refuse'>): Gesture | null {
    const b = blockAt(state, state.selection.from);
    if (!b) return null;
    const kind = kindOf(b.node);
    const bid = b.node.attrs.bid as string;
    if (ITEMS.has(kind)) {
        const level = (b.node.attrs.level as number) + delta;
        if (level < 1 || level > MAX_LEVEL) return null;
        const tr = state.tr.setNodeMarkup(b.pos, undefined, { ...b.node.attrs, level });
        return done(tr, [{ kind: 'block.set', target: { bid, path: 'level' }, payload: { value: level } }]);
    }
    if (kind !== 'heading') return null;
    const doc = state.doc;
    const hs = heads(doc);
    const i = hs.findIndex(h => h.index === b.index), h = hs[i];
    let after = before(doc, b.index), level: number;
    if (delta > 0) {
        let sib = i - 1;
        while (sib >= 0 && hs[sib].parent !== h.parent) sib--;
        if (sib < 0) return null;
        level = hs[sib].level + 1;
    } else {
        if (h.parent < 0) return null;
        const [, end] = dominatedRange(doc, b.index), [, parentEnd] = dominatedRange(doc, h.parent);
        if (parentEnd > end) after = doc.child(parentEnd - 1).attrs.bid as string;
        level = doc.child(h.parent).attrs.level as number;
    }
    const g = moveBlock(state, bid, after, level - h.level, env);
    if (!g) return null;
    let at = 0;
    g.tr.doc.forEach((n, pos) => { if (n.attrs.bid === bid) at = pos; });
    const shift = at - b.pos, inside = (p: number) => Math.min(Math.max(p + shift, at + 1), at + 1 + b.node.content.size);
    g.tr.setSelection(TextSelection.create(g.tr.doc, inside(state.selection.anchor), inside(state.selection.head)));
    return g;
}

/** A heading and every block after it up to a heading at its level or above. */
function dominatedRange(doc: PMNode, index: number): [number, number] {
    const h = doc.child(index);
    if (h.type.name !== 'heading') return [index, index + 1];
    let end = index + 1;
    while (end < doc.childCount) {
        const n = doc.child(end);
        if (n.type.name === 'heading' && n.attrs.level <= h.attrs.level) break;
        end++;
    }
    return [index, end];
}

/** Move a block with its range after `afterBid`, shifting its headings by `levelDelta`. Null
 *  into its own range or when nothing changes; refused past levels 1 to 6. */
export function moveBlock(state: EditorState, bid: string, afterBid: string, levelDelta = 0, env?: Pick<Env, 'refuse'>): Gesture | null {
    const doc = state.doc;
    let idx = -1, afterIdx = -1;
    doc.forEach((n, _pos, i) => { if (n.attrs.bid === bid) idx = i; if (n.attrs.bid === afterBid) afterIdx = i; });
    if (idx < 0 || (afterBid !== START && afterIdx < 0)) return null;
    const [s, e] = dominatedRange(doc, idx);
    if (afterBid !== START && afterIdx >= s && afterIdx < e) return null;
    const inPlace = afterBid === START ? s === 0 : afterIdx === s - 1;
    if (inPlace && !levelDelta) return null;
    const nodes: PMNode[] = [];
    let start = 0, end = 0;
    doc.forEach((n, pos, i) => { if (i === s) start = pos; if (i === e - 1) end = pos + n.nodeSize; if (i >= s && i < e) nodes.push(n); });
    // The applier would clamp, silently making a feature its parent's sibling.
    if (nodes.some(n => n.type.name === 'heading' && (n.attrs.level + levelDelta < 1 || n.attrs.level + levelDelta > MAX_LEVEL))) {
        env?.refuse?.(`a feature cannot go deeper than level ${MAX_LEVEL}`);
        return null;
    }
    const moved = nodes.map(n => n.type.name === 'heading' && levelDelta
        ? n.type.create({ ...n.attrs, level: n.attrs.level + levelDelta }, n.content, n.marks)
        : n);
    let tr = state.tr;
    if (inPlace) {
        // One replace: deleting first could empty the doc, which ProseMirror refills.
        tr = tr.replaceWith(start, end, moved);
    } else {
        tr = tr.delete(start, end);
        let insertAt = 0;
        if (afterBid !== START) tr.doc.forEach((n, pos) => { if (n.attrs.bid === afterBid) insertAt = pos + n.nodeSize; });
        tr = tr.insert(insertAt, moved);
    }
    return done(tr, [{ kind: 'block.move', target: { bid }, payload: { after: afterBid, level_delta: levelDelta } }], [],
                nodes.map(n => n.attrs.bid as string));
}

/** A drop on the upper or lower half of block `on`, as one `block.move` (docs/editor.md, section 4). */
export function dropBlock(state: EditorState, bid: string, on: string, below: boolean, env?: Pick<Env, 'refuse'>): Gesture | null {
    const d = dropTarget(state.doc, bid, on, below);
    return d && moveBlock(state, bid, d.after, d.levelDelta, env);
}

/** Where `dropBlock` puts `bid`: after which block, and its headings' level shift. A heading
 *  lands only at a feature boundary, so no heading is parted from its body. */
export function dropTarget(doc: PMNode, bid: string, on: string, below: boolean): { after: string; levelDelta: number } | null {
    let idx = -1, t = -1;
    doc.forEach((n, _pos, i) => { if (n.attrs.bid === bid) idx = i; if (n.attrs.bid === on) t = i; });
    if (idx < 0 || t < 0 || idx === t) return null;
    if (doc.child(idx).type.name !== 'heading') return { after: below ? on : before(doc, t), levelDelta: 0 };
    const [s, e] = dominatedRange(doc, idx);
    if (t >= s && t < e) return null;
    const isHead = (i: number) => i < doc.childCount && doc.child(i).type.name === 'heading';
    let f = t;   // the feature `on` is in
    while (f >= 0 && !isHead(f)) f--;
    const into = f >= 0 && (f !== t || below) ? f : -1;
    let at = into >= 0 ? f + 1 : f < 0 ? t + 1 : t;
    while (at < doc.childCount && !isHead(at)) at++;
    const home = at === s || at === e;
    const n = at === s ? e : at;
    const next = n < doc.childCount ? doc.child(n).attrs.level as number : 0;   // the heading it will precede
    const own = doc.child(idx).attrs.level as number;
    const fl = into >= 0 ? doc.child(into).attrs.level as number : 0;
    const level = into >= 0 ? (next > fl ? next : fl) : (next || own);
    return { after: home ? before(doc, s) : before(doc, at), levelDelta: level - own };
}

/** Delete a feature's heading and own body; its child headings go up one level. The applier
 *  detaches its bindings itself, so an undo re-attaches them. */
export function deleteFeature(state: EditorState, env: Env, fid: string): Gesture | null {
    const doc = state.doc;
    let idx = -1;
    doc.forEach((n, _p, i) => { if (n.attrs.bid === fid) idx = i; });
    if (idx < 0 || doc.child(idx).type.name !== 'heading') return null;
    let end = idx + 1;
    while (end < doc.childCount && doc.child(end).type.name !== 'heading') end++;
    // Checked on the range: ProseMirror refills an emptied doc, so childCount is never 0.
    if (end - idx >= doc.childCount) { env.refuse?.('the only feature cannot be deleted'); return null; }
    const [, domEnd] = dominatedRange(doc, idx);
    const ops: OpBody[] = [{ kind: 'block.delete', target: { bid: fid }, payload: {} }];
    let tr = state.tr;
    for (let i = end; i < domEnd; i++) {
        const n = doc.child(i);
        if (n.type.name === 'heading') {
            let pos = 0;
            doc.forEach((_n, p, j) => { if (j === i) pos = p; });
            tr = tr.setNodeMarkup(pos, undefined, { ...n.attrs, level: Math.max(1, n.attrs.level - 1) });
            ops.push({ kind: 'block.set', target: { bid: n.attrs.bid, path: 'level' }, payload: { value: Math.max(1, n.attrs.level - 1) } });
        }
    }
    let start = 0, stop = 0;
    doc.forEach((n, pos, i) => { if (i === idx) start = pos; if (i === end - 1) stop = pos + n.nodeSize; });
    tr = tr.delete(start, stop);
    for (let i = idx; i < end; i++) env.shadows.delete(doc.child(i).attrs.bid as string);
    return done(tr, ops);
}
