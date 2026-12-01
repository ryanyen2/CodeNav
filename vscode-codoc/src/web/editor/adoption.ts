// Bringing the page in line with a projection (docs/editor.md, section 6). Held blocks keep
// their node; placed ones keep the page's place; the rest follow the projection.
import type { Node as PMNode } from '@tiptap/pm/model';
import { TextSelection, type Transaction } from '@tiptap/pm/state';
import type { EditorView } from '@tiptap/pm/view';

import { adoptionPlan, blockNode, flowBlocks } from '../calc/adopt';
import type { CharRef, Projection } from '../calc/projection';
import { scalarOffset } from '../calc/recorder';
import type { Shadow } from '../calc/shadow';
import { RECORDED, REPLACED } from './commands';
import { REPAINT, unitOffset, type Paints, type Shown } from './decorations';
import type { Outbox } from './outbox';

export type Adopt = (next: Projection) => void;

type End = { bid: string; off: number; ref: CharRef | undefined };

export function adopter(view: EditorView, shadows: Map<string, Shadow>, outbox: Outbox, paints: Paints, shown: Shown): Adopt {
    const schema = view.state.schema;

    /** Mark the blocks whose paints this projection can have changed: their fields, or their
     *  feature's phase, editors or claims. Plans are not compared: a verdict moves the `head`
     *  of every block a plan touched, so those are in `changed`. */
    function markPaints(prev: Projection, next: Projection, changed: Set<string>, reordered: boolean): void {
        if (reordered || paints.allMarked) {
            paints.mark();
            return;
        }
        const features = new Set<string>();
        for (const fid of new Set([...Object.keys(prev.phases), ...Object.keys(next.phases)])) {
            if (prev.phases[fid] !== next.phases[fid] || !sameList(prev.editors?.[fid], next.editors?.[fid])) features.add(fid);
        }
        for (const fid of new Set([...Object.keys(prev.claims), ...Object.keys(next.claims)])) {
            if (!sameList(prev.claims[fid], next.claims[fid])) features.add(fid);
        }
        for (const bid of changed) paints.mark(bid);
        if (features.size) for (const [bid, fid] of paints.featureOf) if (fid && features.has(fid)) paints.mark(bid);
    }

    /** A selection end as identity: its block, offset, and the character before it. */
    function endAt(pos: number): End | null {
        const $p = view.state.doc.resolve(pos);
        if ($p.depth < 1) return null;
        const block = $p.node(1), bid = block.attrs.bid as string;
        const off = scalarOffset(block, $p.parentOffset);
        return { bid, off, ref: off > 0 ? shadows.get(bid)?.refs[off - 1] : undefined };
    }

    /** Where an end is in `doc`: after the same character, or null when it is gone
     *  (with `loose`, its old offset). */
    function posOf(doc: PMNode, e: End | null, loose: boolean): number | null {
        if (!e) return null;
        let k = e.off;
        if (k > 0) {
            const i = e.ref ? shadows.get(e.bid)?.indexOf(e.ref) ?? -1 : -1;
            if (i >= 0) k = i + 1;
            else if (!loose) return null;
        }
        let pos: number | null = null;
        doc.forEach((n, p) => { if (n.attrs.bid === e.bid) pos = Math.min(p + 1 + unitOffset(n, k), doc.content.size); });
        return pos;
    }

    /** A range comes back when both ends exist; otherwise the caret goes where the head was. */
    function restoreSelection(tr: Transaction, anchor: End | null, head: End | null): Transaction {
        const a = posOf(tr.doc, anchor, false), h = posOf(tr.doc, head, false);
        if (a !== null && h !== null) return tr.setSelection(TextSelection.create(tr.doc, a, h));
        const at = posOf(tr.doc, head, true);
        return at === null ? tr : tr.setSelection(TextSelection.create(tr.doc, at));
    }

    return function adopt(next) {
        // A projection can arrive after a newer one (async reads, a watcher firing twice).
        const rebuilt = next.store !== shown.projection.store;
        if (!rebuilt && next.head < shown.projection.head) return;
        outbox.flush();
        if (rebuilt) outbox.rebuilt();
        outbox.covered(next.frontier);
        // Re-read every unheld block after a rebuild, and a refused block once it is free.
        const held = outbox.held(next.frontier);
        const placed = outbox.placed(held);
        const force = rebuilt ? new Set<string>() : outbox.reloadable(next.frontier);
        if (rebuilt) view.state.doc.forEach(n => { if (!held.has(n.attrs.bid)) force.add(n.attrs.bid as string); });
        const prev = shown.projection;
        shown.projection = next;
        const current: Array<{ bid: string; head: number }> = [];
        view.state.doc.forEach(n => current.push({ bid: n.attrs.bid as string, head: force.has(n.attrs.bid) ? -1 : n.attrs.head as number }));
        const plan = adoptionPlan(current, next, held, placed);
        if (!plan.length) {
            markPaints(prev, next, new Set(), false);
            view.dispatch(view.state.tr.setMeta(REPAINT, true));
            return;
        }
        const anchor = endAt(view.state.selection.anchor), head = endAt(view.state.selection.head);
        const changed = new Set<string>();

        // Only words changed (the common case): replace in place, keeping the decoration set.
        if (plan.every(st => st.kind === 'replace')) {
            let tr = view.state.tr;
            for (const st of plan) {
                const b = next.blocks.find(x => x.id === st.bid);
                if (!b) continue;
                const { node, shadow } = blockNode(schema, b);
                if (shadow) shadows.set(b.id, shadow);
                let at = -1;
                tr.doc.forEach((n, pos) => { if (n.attrs.bid === b.id) at = pos; });
                if (at < 0) continue;
                tr = tr.replaceWith(at, at + tr.doc.nodeAt(at)!.nodeSize, node);
                changed.add(b.id);
            }
            markPaints(prev, next, changed, rebuilt);
            tr = tr.setMeta(RECORDED, []).setMeta(REPAINT, true);
            view.dispatch(restoreSelection(tr, anchor, head));
            return;
        }

        const currentNodes = new Map<string, PMNode>();
        view.state.doc.forEach(n => currentNodes.set(n.attrs.bid as string, n));
        const order: string[] = [];
        const nodeFor = new Map<string, PMNode>();
        for (const b of flowBlocks(next)) {
            const cur = currentNodes.get(b.id);
            // Held and absent: the person removed it. Placed: it keeps the page's place, below.
            if ((held.has(b.id) && !cur) || placed.has(b.id)) continue;
            order.push(b.id);
            if (cur?.attrs.head !== b.head || force.has(b.id)) changed.add(b.id);
            if (cur && (held.has(b.id) || (cur.attrs.head === b.head && !force.has(b.id)))) { nodeFor.set(b.id, cur); continue; }
            const { node, shadow } = blockNode(schema, b);
            if (shadow) shadows.set(b.id, shadow);
            nodeFor.set(b.id, node);
        }
        // Other held blocks go after the nearest kept block before them, as their op names.
        const page = [...currentNodes.keys()];
        page.forEach((bid, i) => {
            if (nodeFor.has(bid) || !held.has(bid)) return;
            nodeFor.set(bid, currentNodes.get(bid)!);
            let j = i - 1;
            while (j >= 0 && !nodeFor.has(page[j])) j--;
            order.splice(j >= 0 ? order.indexOf(page[j]) + 1 : 0, 0, bid);
        });
        for (const bid of currentNodes.keys()) if (!nodeFor.has(bid)) { shadows.delete(bid); outbox.forget(bid); }
        markPaints(prev, next, changed, rebuilt || order.join(' ') !== page.join(' '));
        const newDoc = schema.nodes.doc.create(null, order.map(id => nodeFor.get(id)!));
        const tr = view.state.tr.replaceWith(0, view.state.doc.content.size, newDoc.content)
            .setMeta(RECORDED, []).setMeta(REPLACED, true).setMeta(REPAINT, true);
        view.dispatch(restoreSelection(tr, anchor, head));
    };
}

/** Field-wise equality for a feature's editors or claims (each projection is a fresh parse). */
function sameList(a: readonly unknown[] | undefined, b: readonly unknown[] | undefined): boolean {
    if (a === b) return true;
    if (!a?.length || !b?.length) return !a?.length && !b?.length;
    return a.length === b.length && a.every((x, i) => x === b[i] || sameFields(x, b[i]));
}

function sameFields(x: unknown, y: unknown): boolean {
    if (typeof x !== 'object' || typeof y !== 'object' || !x || !y) return false;
    const kx = Object.keys(x);
    return kx.length === Object.keys(y).length
        && kx.every(k => (x as Record<string, unknown>)[k] === (y as Record<string, unknown>)[k]);
}
