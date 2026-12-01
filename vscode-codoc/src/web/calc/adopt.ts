/** A projection as ProseMirror nodes, per block, and the plan for adopting it around held blocks. Pure. */
import type { Node as PMNode, Schema } from '@tiptap/pm/model';

import { SOURCE, isBuiltin, layoutOf, refsOf, textField, type ProjectedBlock, type Projection, type Span } from './projection';
import { Shadow } from './shadow';

/** The blocks in the reading flow: not comments (drawn in the margin), nor a kind laid out of it. */
export function flowBlocks(proj: Projection): ProjectedBlock[] {
    return proj.blocks.filter(b => b.kind !== 'comment' && b.layout?.flow !== false);
}

/** One block's node and its shadow. A non-builtin kind is a card (editor/card.ts), which keeps its own shadows. */
export function blockNode(schema: Schema, b: ProjectedBlock): { node: PMNode; shadow: Shadow | null } {
    if (SOURCE.has(b.kind)) {
        const f = textField(b, 'source');
        const attrs = { bid: b.id, head: b.head, kind: b.kind, lang: (b.fields.lang as string | undefined) || null, derived: b.fields.derived === true };
        const node = schema.nodes.source.create(attrs, f?.text ? schema.text(f.text) : undefined);
        return { node, shadow: f ? Shadow.fromField(f.text, refsOf(f)) : null };
    }
    if (!isBuiltin(b.kind)) {
        return { node: schema.nodes.kindBlock.create({ bid: b.id, head: b.head, kind: b.kind, fields: b.fields, layout: layoutOf(b) }), shadow: null };
    }
    const f = textField(b);
    const type = schema.nodes[b.kind];
    const attrs = b.kind === 'paragraph' ? { bid: b.id, head: b.head } : { bid: b.id, head: b.head, level: b.level || 1 };
    if (!f) return { node: type.create(attrs), shadow: null };
    return { node: type.create(attrs, inlineNodes(schema, f.text, f.spans)), shadow: Shadow.fromField(f.text, refsOf(f)) };
}

/** `text` as text nodes with the marks of `spans`; a mark the schema lacks is left out. */
export function inlineNodes(schema: Schema, text: string, spans: readonly Span[]): PMNode[] {
    const chars = Array.from(text);
    if (!chars.length) return [];
    const known = spans.filter(r => r.end > r.start && schema.marks[r.kind]);
    const cuts = new Set<number>([0, chars.length]);
    for (const r of known) { cuts.add(Math.min(r.start, chars.length)); cuts.add(Math.min(r.end, chars.length)); }
    const points = Array.from(cuts).sort((a, b) => a - b);
    const out: PMNode[] = [];
    for (let i = 0; i + 1 < points.length; i++) {
        const [a, b] = [points[i], points[i + 1]];
        const marks = known.filter(r => r.start <= a && r.end >= b).map(r => schema.marks[r.kind].create(r.attrs));
        out.push(schema.text(chars.slice(a, b).join(''), marks));
    }
    return out;
}

export interface AdoptionStep {
    kind: 'replace' | 'insert' | 'remove' | 'move';
    bid: string;
    /** index in the target order */
    index: number;
}

/**
 * Steps that bring the document in line with `proj`. A `held` block keeps its content but takes its
 * projected place, unless it is also `placed` (the page moved it after this projection).
 */
export function adoptionPlan(current: Array<{ bid: string; head: number }>, proj: Projection, held: ReadonlySet<string>,
                             placed: ReadonlySet<string> = new Set()): AdoptionStep[] {
    const target = flowBlocks(proj);
    const have = new Map(current.map((c, i) => [c.bid, { ...c, index: i }]));
    const want = new Map(target.map((b, i) => [b.id, { b, index: i }]));
    const steps: AdoptionStep[] = [];
    for (const [bid, c] of have) {
        if (!want.has(bid) && !held.has(bid)) steps.push({ kind: 'remove', bid, index: c.index });
    }
    target.forEach((b, i) => {
        const c = have.get(b.id);
        // Held but absent: the person removed it, and an older projection must not bring it back.
        if (!c) { if (!held.has(b.id)) steps.push({ kind: 'insert', bid: b.id, index: i }); }
        else if (!held.has(b.id) && c.head !== b.head) steps.push({ kind: 'replace', bid: b.id, index: i });
    });
    const kept = current.filter(c => want.has(c.bid) && !placed.has(c.bid)).map(c => c.bid);
    const wantedOrder = target.map(b => b.id).filter(id => have.has(id) && !placed.has(id));
    kept.forEach((bid, i) => { if (wantedOrder[i] !== bid) steps.push({ kind: 'move', bid, index: wantedOrder.indexOf(bid) }); });
    return steps;
}

/** Build a whole document from a projection (first mount, or a full reload). */
export function docFrom(schema: Schema, proj: Projection): { doc: PMNode; shadows: Map<string, Shadow> } {
    const shadows = new Map<string, Shadow>();
    const nodes: PMNode[] = [];
    for (const b of flowBlocks(proj)) {
        const { node, shadow } = blockNode(schema, b);
        nodes.push(node);
        if (shadow) shadows.set(b.id, shadow);
    }
    return { doc: schema.nodes.doc.create(null, nodes), shadows };
}
