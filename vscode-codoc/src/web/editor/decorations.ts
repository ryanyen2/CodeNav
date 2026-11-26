/**
 * decorations.ts: everything drawn on the prose, as ProseMirror decorations.
 *
 * Nothing drawn is stored in the document. calc/claims.ts says what to paint
 * on each block in scalar offsets; `decorationsFor` places those paints at
 * document positions, draws removed text as a widget carrying the words the
 * code dropped, and puts a phase marker at each heading. `Paints` keeps the
 * result between transactions and redraws only the blocks whose paints
 * changed, because rebuilding every decoration on every keystroke is what
 * makes typing slow in a large tree. `listNumbers` puts each numbered list
 * item's number on it.
 */
import type { Node as PMNode } from '@tiptap/pm/model';
import { Plugin, PluginKey, type Transaction } from '@tiptap/pm/state';
import { Mapping, ReplaceStep } from '@tiptap/pm/transform';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

import { PHASE_LABEL, paintsFor, type Paint } from '../calc/claims';
import { SOURCE, inFrontier, isOneLine, isProvisional, kindOf, pathOf, refEq, refsOf, textField, type CharRef, type Phase, type ProjectedBlock, type Projection } from '../calc/projection';
import type { Shadow } from '../calc/shadow';
import { REPLACED } from './commands';
import { icon } from './icons';
import { insideBlocks, sameStructure } from './guards';

/** What the page is showing: the projection in hand, whether the History stance is on,
 *  and who the viewer is (their words are drawn as theirs, anyone else's as a teammate's). */
export interface Shown {
    projection: Projection;
    history: boolean;
    viewer: () => string;
    /** Whether words the viewer types into this block are ink: not in a group
     *  heading's feature, and not by a suggester (whose words become a plan). */
    inks?: (bid: string, doc: PMNode) => boolean;
}

/** The viewer's own words that no projection shows yet, as the ink the next
 *  projection will draw on them: provisional characters, and characters of ops
 *  past the projection's frontier, outside every claim the block has. */
function fresh(doc: PMNode, b: PMNode, pb: ProjectedBlock | undefined, shadow: Shadow | undefined, painted: Paint[], shown: Shown): Paint[] {
    const bid = b.attrs.bid as string;
    if (!shadow || !shown.inks || !isOneLine(kindOf(b)) && !SOURCE.has(kindOf(b))) return [];
    const frontier = shown.projection.frontier;
    const f = pb ? textField(pb, pathOf(pb.kind)) : null;
    const known = new Set((f?.runs ?? []).map(r => r.op));
    const covered = (i: number) => painted.some(p => p.start <= i && i < p.end);
    const out: Paint[] = [];
    let run: Paint | null = null;
    shadow.refs.forEach((r, i) => {
        const mine = (isProvisional(r) || (!known.has(r[0]) && !inFrontier(r[0], frontier))) && !covered(i);
        if (!mine) { run = null; return; }
        if (run && run.end === i) run.end = i + 1;
        else { run = { bid, start: i, end: i + 1, cls: 'ink-unsent', title: 'you · not handed off yet' }; out.push(run); }
    });
    // Asked last: whether a block's words are ink walks the document, and
    // almost every block has no unanswered words to ask about.
    return out.length && shown.inks(bid, doc) ? out : [];
}

/** A removal: a mark with no width at its place, so nothing moves when one
 *  arrives; the words it took are inside it, for the hover card and for
 *  "Show removed words". */
function removalMark(at: number, p: Pick<Paint, 'cls' | 'title' | 'text'>, key: string, spec: Record<string, unknown> = {}): Decoration {
    return Decoration.widget(at, () => {
        const el = document.createElement('span');
        el.className = `codoc-paint codoc-${p.cls}`;
        el.contentEditable = 'false';
        el.dataset.tip = p.title;
        el.setAttribute('aria-label', `${p.title}: ${p.text}`);
        const gone = document.createElement('del');
        gone.className = 'codoc-gone';
        gone.textContent = p.text ?? '';
        el.append(gone);
        return el;
    }, { side: -1, marks: [], ignoreSelection: true, key, ...spec });
}

/** Maps positions in the document before step `i` back to the one before the
 *  transaction. Built from the first `i` maps: `Mapping.invert` ignores a
 *  slice's bounds and would undo every step. */
function before(tr: Transaction, i: number): Mapping {
    return new Mapping(tr.mapping.maps.slice(0, i)).invert();
}

/** What a transaction removed inside one block: where, in its new document,
 *  the words were, the words, and their range in the document before it. */
function removed(tr: Transaction): Array<{ at: number; text: string; from: number; to: number }> {
    const out: Array<{ at: number; text: string; from: number; to: number }> = [];
    tr.steps.forEach((step, i) => {
        if (!(step instanceof ReplaceStep)) return;
        const doc = tr.docs[i], rest = tr.mapping.slice(i + 1), back = before(tr, i);
        step.getMap().forEach((from, to, at) => {
            if (to <= from) return;
            const $f = doc.resolve(from), $t = doc.resolve(to);
            if ($f.depth < 1 || !$f.sameParent($t) || !$f.parent.isTextblock) return;
            out.push({ at: rest.map(at, -1), text: doc.textBetween(from, to), from: back.map(from, 1), to: back.map(to, -1) });
        });
    });
    return out;
}

/** What a typing transaction inserted, as ranges in its new document. */
function inserted(tr: Transaction): Array<{ from: number; to: number }> {
    const out: Array<{ from: number; to: number }> = [];
    tr.steps.forEach((step, i) => {
        if (!(step instanceof ReplaceStep) || !step.slice.size) return;
        const rest = tr.mapping.slice(i + 1);
        step.getMap().forEach((_a, _b, from, to) => { if (to > from) out.push({ from: rest.map(from, -1), to: rest.map(to, 1) }); });
    });
    return out;
}

/** Transaction meta: redraw the decorations though the document did not change. */
export const REPAINT = 'codoc:repaint';

/** UTF-16 offset inside a textblock for a scalar offset. */
export function unitOffset(block: PMNode, scalar: number): number {
    let units = 0;
    let seen = 0;
    for (let i = 0; i < block.childCount && seen < scalar; i++) {
        const cps = Array.from(block.child(i).text ?? '');
        const take = Math.min(cps.length, scalar - seen);
        units += cps.slice(0, take).join('').length;
        seen += take;
    }
    return units;
}

/**
 * Each numbered item's number, as `data-n` on its node: the number the export
 * writes (`block_md.render`). Markdown nests a list one level at a time, so an
 * item is counted at `min(level, level of the item before it + 1)`, and at 1
 * after a block that is not an item. A numbered item counts among the numbered
 * items at that level; the count restarts after a shallower item, a bullet at
 * the same level, or a block that is not an item, and a deeper item in between
 * does not restart it (docs/model.md, "The Markdown form"). Rebuilt on every
 * change to the document's blocks, one pass over the top level; an edit inside
 * one block's text only moves the numbers it has.
 */
export function listNumbers(): Plugin<DecorationSet> {
    const build = (doc: PMNode): DecorationSet => {
        const decos: Decoration[] = [];
        const counters = new Map<number, number>();
        let prev = 0;
        doc.forEach((node, pos) => {
            const name = node.type.name;
            if (name !== 'bullet' && name !== 'numbered') { counters.clear(); prev = 0; return; }
            const level = Math.min(node.attrs.level as number, prev + 1);
            prev = level;
            for (const l of [...counters.keys()]) if (l > level) counters.delete(l);
            if (name === 'bullet') { counters.delete(level); return; }
            const n = (counters.get(level) ?? 0) + 1;
            counters.set(level, n);
            decos.push(Decoration.node(pos, pos + node.nodeSize, { 'data-n': `${n}.` }));
        });
        return DecorationSet.create(doc, decos);
    };
    const key = new PluginKey<DecorationSet>('codoc-numbers');
    return new Plugin<DecorationSet>({
        key,
        state: { init: (_c, state) => build(state.doc),
                 apply: (tr, prev) => (!tr.docChanged ? prev : insideBlocks(tr) ? prev.map(tr.mapping, tr.doc) : build(tr.doc)) },
        props: { decorations: state => key.getState(state) ?? null },
    });
}

/** The decorations for the blocks in `only`, or for every block. */
function decorationsFor(doc: PMNode, paints: Map<string, Paint[]>, shown: Shown,
                        only?: ReadonlySet<string>): Decoration[] {
    const decos: Decoration[] = [];
    doc.forEach((block, pos) => {
        const bid = block.attrs.bid as string | null;
        if (!bid || (only && !only.has(bid))) return;
        // Beside a heading, a clock when a build is about to rewrite the
        // feature: queued, planned or being built. Every other state shows in
        // the words themselves, the outline and the ruler.
        if (block.type.name === 'heading') {
            const phase: Phase = shown.projection.phases[bid] ?? 'synced';
            if (phase === 'queued' || phase === 'planned' || phase === 'realizing') {
                decos.push(Decoration.widget(pos + 1, () => {
                    const el = document.createElement('span');
                    el.className = `codoc-marker codoc-marker-${phase}`;
                    el.innerHTML = icon('clock', 14);
                    el.setAttribute('role', 'img');
                    el.dataset.tip = PHASE_LABEL[phase];
                    el.setAttribute('aria-label', PHASE_LABEL[phase]);
                    return el;
                }, { side: -1, key: `marker:${bid}:${phase}` }));
            }
        }
        // A drawn table paints its changes in its cells (table.ts), so a change
        // on it never swaps the table for its lines and nothing below moves.
        if ((paints.get(bid)?.length ?? 0) > 0 && block.type.name === 'source' && block.attrs.kind === 'table') {
            const cells = paints.get(bid)!.map(p => ({ ...p, start: unitOffset(block, p.start), end: unitOffset(block, p.end) }));
            decos.push(Decoration.node(pos, pos + block.nodeSize, {}, { cells }));
        }
        for (const p of paints.get(bid) ?? []) {
            const from = pos + 1 + unitOffset(block, p.start);
            // A removal (a person's, or the code's) is a mark at its place
            // with no width, so nothing moves when one arrives; the words it
            // took are inside it, for the hover card and for "Show removed words".
            if (p.end <= p.start) {
                if (p.text) decos.push(removalMark(from, p, `removed:${p.cls}:${bid}:${p.start}:${p.text}`));
                continue;
            }
            const to = pos + 1 + unitOffset(block, p.end);
            if (to > from) {
                decos.push(Decoration.inline(from, to, { class: `codoc-paint codoc-${p.cls}`, 'data-tip': p.title, 'aria-description': p.title,
                                                         ...(p.plan ? { 'data-plan': p.plan } : {}) }, { cls: p.cls }));
            }
        }
    });
    return decos;
}

/**
 * A block's paints moved from the projection's text onto the page's. The two
 * differ while the block holds words the daemon has not answered, so each
 * painted character is found in the shadow by identity: a paint keeps the
 * characters still on the page, splits where the page has new ones between
 * them, and is dropped when none is left. A zero-width paint stays after the
 * character it followed.
 */
function onPage(paints: Paint[], b: ProjectedBlock, shadow: Shadow | undefined): Paint[] {
    const f = textField(b, pathOf(b.kind));
    if (!paints.length || !f || !shadow) return paints;
    const refs = refsOf(f);
    if (refs.length === shadow.length && refs.every((r, i) => refEq(r, shadow.refs[i]))) return paints;
    const key = (r: CharRef | undefined) => JSON.stringify(r);
    const index = new Map(shadow.refs.map((r, i) => [key(r), i]));
    const at = (k: number) => index.get(key(refs[k]));
    const out: Paint[] = [];
    for (const p of paints) {
        if (p.end <= p.start) {
            const i = p.start === 0 ? -1 : at(p.start - 1);
            if (i !== undefined) out.push({ ...p, start: i + 1, end: i + 1 });
            continue;
        }
        let run: Paint | null = null;
        for (let k = p.start; k < p.end; k++) {
            const i = at(k);
            if (i === undefined) run = null;
            else if (run && run.end === i) run.end = i + 1;
            else { run = { ...p, start: i, end: i + 1 }; out.push(run); }
        }
    }
    return out;
}

/** A drawn table reads its paints from its node decoration's spec, which
 *  mapping carries as a whole. Move each paint with its words, as an inline
 *  decoration moves (a span keeps out words typed at its edges; a removal stays
 *  before them), and add the viewer's own new words, so the cells are right
 *  before the projection that answers the typing arrives. */
function moveTablePaints(tr: Transaction, prev: DecorationSet, set: DecorationSet, doc: PMNode,
                         inked: ReadonlyArray<{ from: number; to: number }>, cuts: ReadonlyArray<{ at: number; text: string }>,
                         dirty: ReadonlySet<string>): DecorationSet {
    // Only a table the transaction touched: its ranges, in the document before
    // it; once each, however many of its words changed.
    const touched = new Map<number, Decoration>();
    tr.steps.forEach((step, i) => {
        const back = before(tr, i);
        step.getMap().forEach((from, to) => { for (const d of prev.find(back.map(from, -1), back.map(to, 1), spec => !!spec.cells)) touched.set(d.from, d); });
    });
    const mine = (pos: number, end: number, bid: string): Paint[] => [
        ...inked.filter(r => r.from > pos && r.to < end)
            .map(r => ({ bid, start: r.from - pos - 1, end: r.to - pos - 1, cls: 'ink-unsent' as const, title: 'you · not handed off yet' })),
        ...cuts.filter(c => c.at > pos && c.at < end)
            .map(c => ({ bid, start: c.at - pos - 1, end: c.at - pos - 1, cls: 'cut-you' as const, title: 'you removed this · not handed off yet', text: c.text }))];
    const done = new Set<number>();
    for (const d of touched.values()) {
        const cells = (d.spec as { cells: Paint[] }).cells;
        const at = tr.mapping.mapResult(d.from, 1);
        const node = at.deleted ? null : doc.nodeAt(at.pos);
        if (!node || dirty.has(node.attrs.bid as string)) continue;       // gone, or drawn again from the projection
        done.add(at.pos);
        const a = d.from + 1, b = at.pos + 1, end = at.pos + node.nodeSize;
        const moved: Paint[] = cells.flatMap(p => {
            // A removal goes with the character before it, as its widget does on the lines.
            if (p.end <= p.start) { const k = tr.mapping.mapResult(a + p.start, -1); return k.deleted ? [] : [{ ...p, start: k.pos - b, end: k.pos - b }]; }
            const s = tr.mapping.map(a + p.start, 1) - b, e = tr.mapping.map(a + p.end, -1) - b;
            return e > s ? [{ ...p, start: s, end: e }] : [];
        });
        moved.push(...mine(at.pos, end, node.attrs.bid as string));
        if (JSON.stringify(moved) === JSON.stringify(cells)) continue;
        set = set.remove(set.find(at.pos, at.pos).filter(x => x.from === at.pos && (x.spec as { cells?: unknown }).cells))
                 .add(doc, [Decoration.node(at.pos, end, {}, { cells: moved })]);
    }
    // A table with no paints yet takes the viewer's new words and removals too.
    for (const r of [...inked, ...cuts.map(c => ({ from: c.at, to: c.at }))]) {
        const $at = doc.resolve(r.from);
        if ($at.depth < 1) continue;
        const node = $at.node(1), pos = $at.before(1);
        if (node.type.name !== 'source' || node.attrs.kind !== 'table' || done.has(pos) || dirty.has(node.attrs.bid as string)) continue;
        done.add(pos);
        set = set.add(doc, [Decoration.node(pos, pos + node.nodeSize, {}, { cells: mine(pos, pos + node.nodeSize, node.attrs.bid as string) })]);
    }
    return set;
}

/** Where each of `bids` sits in the document, as a `[from, to)` range. */
function blockRanges(doc: PMNode, bids: ReadonlySet<string>): Array<{ from: number; to: number }> {
    const out: Array<{ from: number; to: number }> = [];
    doc.forEach((block, pos) => {
        if (bids.has(block.attrs.bid as string)) out.push({ from: pos, to: pos + block.nodeSize });
    });
    return out;
}

/**
 * The paints per block and the decoration set built from them, kept across
 * transactions.
 *
 * Whoever changes what a block should look like calls `mark`, for that block
 * or for all of them, and the plugin redraws what is marked at the next
 * transaction that changes the document or carries `REPAINT`. A change to the
 * document's structure marks every block by itself, because the feature a
 * block sits in (`featureOf`, which adoption reads to mark a feature's blocks)
 * is where it sits.
 */
export class Paints {
    readonly plugin: Plugin<DecorationSet>;
    /** The feature each block sits in, as of the last full redraw. */
    readonly featureOf = new Map<string, string | null>();
    private readonly byBlock = new Map<string, Paint[]>();
    private all = true;
    private readonly dirty = new Set<string>();

    /** `shadows` are the page's blocks with their character identities (calc/shadow.ts). */
    constructor(private readonly shown: Shown, private readonly shadows: Map<string, Shadow>) {
        const key = new PluginKey<DecorationSet>('codoc-paints');
        this.plugin = new Plugin<DecorationSet>({
            key,
            state: {
                init: (_config, state) => this.build(state.doc),
                apply: (tr, prev, _old, state) => {
                    if (!tr.docChanged && !tr.getMeta(REPAINT)) return prev;
                    // An adoption that rebuilds the document replaces it in one
                    // step, and mapping every decoration through that costs more
                    // than building them again, so `REPLACED` rebuilds too.
                    if (tr.docChanged && (tr.getMeta(REPLACED) || (!insideBlocks(tr) && !sameStructure(tr.before, tr.doc)))) this.all = true;
                    if (this.all) return this.build(state.doc);
                    const dirty = new Set(this.dirty);
                    const paints = this.refresh(state.doc);
                    let set = prev.map(tr.mapping, state.doc);
                    if (dirty.size) {
                        // Inside the block's edges: a range's ends touch the node
                        // decorations of the blocks before and after it (a drawn
                        // table's paints), which are not this block's to remove.
                        for (const r of blockRanges(state.doc, dirty)) set = set.remove(set.find(r.from + 1, r.to - 1));
                        set = set.add(state.doc, decorationsFor(state.doc, paints, this.shown, dirty));
                    }
                    // Words the viewer just typed are ink from the keystroke,
                    // not from the projection that answers it half a second
                    // later; a redraw of the block reads them from the shadow.
                    const inked: Array<{ from: number; to: number }> = [];
                    const cuts: Array<{ at: number; text: string }> = [];
                    if (tr.docChanged && !tr.getMeta(REPLACED) && this.shown.inks) {
                        const marks: Decoration[] = [];
                        // Words the viewer removed are a removal from the keystroke,
                        // as the next projection will draw it; their own words not
                        // handed off yet go without a trace.
                        for (const r of removed(tr)) {
                            const $at = state.doc.resolve(r.at);
                            const bid = $at.depth >= 1 ? $at.node(1).attrs.bid as string | null : null;
                            if (!bid || dirty.has(bid) || !this.shown.inks(bid, state.doc)) continue;
                            const own = prev.find(r.from, r.to, spec => spec.cls === 'ink-unsent');
                            let kept = '';
                            for (let k = r.from; k < r.to; k++) if (!own.some(d => d.from <= k && k < d.to)) kept += r.text[k - r.from] ?? '';
                            if (!kept) continue;
                            // Holding Backspace or Delete grows one mark rather than
                            // stacking one per character: the words join it before or after.
                            let text = kept;
                            for (const o of prev.find(r.from, r.to, spec => spec.local === true)) {
                                const was = (o.spec as { text: string; key: string });
                                if (o.from === r.to) text = text + was.text;
                                else if (o.from === r.from) text = was.text + text;
                                else continue;
                                set = set.remove(set.find(r.at, r.at, spec => spec.key === was.key));
                            }
                            const cut = { cls: 'cut-you' as const, title: 'you removed this · not handed off yet', text };
                            marks.push(removalMark(r.at, cut, `removed:cut-you:${bid}:local:${r.at}:${text}`, { local: true, text }));
                            cuts.push({ at: r.at, text: kept });
                        }
                        for (const r of inserted(tr)) {
                            const $at = state.doc.resolve(r.from);
                            const bid = $at.depth >= 1 ? $at.node(1).attrs.bid as string | null : null;
                            if (bid && !dirty.has(bid) && this.shown.inks(bid, state.doc)) {
                                marks.push(Decoration.inline(r.from, r.to, { class: 'codoc-paint codoc-ink-unsent', 'data-tip': 'you · not handed off yet' }, { cls: 'ink-unsent' }));
                                inked.push(r);
                            }
                        }
                        if (marks.length) set = set.add(state.doc, marks);
                    }
                    if (tr.docChanged && !tr.getMeta(REPLACED)) set = moveTablePaints(tr, prev, set, state.doc, inked, cuts, dirty);
                    return set;
                },
            },
            props: { decorations: state => key.getState(state) ?? null },
        });
    }

    /** Mark one block's paints stale, or every block's. */
    mark(bid?: string): void {
        if (bid === undefined) this.all = true;
        else this.dirty.add(bid);
    }

    /** Whether every block is already marked. */
    get allMarked(): boolean {
        return this.all;
    }

    private build(doc: PMNode): DecorationSet {
        return DecorationSet.create(doc, decorationsFor(doc, this.refresh(doc), this.shown));
    }

    /** Recompute the marked paints, clear the marks, and return the paints. */
    private refresh(doc: PMNode): Map<string, Paint[]> {
        const { projection, history } = this.shown;
        const viewer = this.shown.viewer();
        if (this.all) {
            this.byBlock.clear();
            this.featureOf.clear();
            const byId = new Map(projection.blocks.map(b => [b.id, b]));
            let fid: string | null = null;
            doc.forEach(block => {
                const bid = block.attrs.bid as string | null;
                if (!bid) return;
                if (block.type.name === 'heading') fid = bid;
                this.featureOf.set(bid, fid);
                const pb = byId.get(bid);
                const ps = pb ? onPage(paintsFor(pb, projection, history, viewer), pb, this.shadows.get(bid)) : [];
                this.byBlock.set(bid, [...ps, ...fresh(doc, block, pb, this.shadows.get(bid), ps, this.shown)]);
            });
        } else {
            const nodes = new Map<string, PMNode>();
            doc.forEach(n => { if (this.dirty.has(n.attrs.bid as string)) nodes.set(n.attrs.bid as string, n); });
            for (const bid of this.dirty) {
                if (!this.featureOf.has(bid)) continue;
                const pb = projection.blocks.find(b => b.id === bid);
                const ps = pb ? onPage(paintsFor(pb, projection, history, viewer), pb, this.shadows.get(bid)) : [];
                const node = nodes.get(bid);
                this.byBlock.set(bid, node ? [...ps, ...fresh(doc, node, pb, this.shadows.get(bid), ps, this.shown)] : ps);
            }
        }
        this.all = false;
        this.dirty.clear();
        return this.byBlock;
    }
}
