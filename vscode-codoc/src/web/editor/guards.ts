// Two plugins that keep the page from disagreeing with the shadows: one refuses an
// unrecorded structural change, the other composes inserted text to NFC.
import type { Fragment, Node as PMNode } from '@tiptap/pm/model';
import { Plugin, type EditorState, type Transaction } from '@tiptap/pm/state';
import { AddMarkStep, RemoveMarkStep, ReplaceStep } from '@tiptap/pm/transform';

import { nfc } from '../calc/projection';
import { RECORDED } from './commands';

/** Whether two documents hold the same blocks (type and bid) in the same order. */
export function sameStructure(before: PMNode, after: PMNode): boolean {
    if (before === after) return true;
    if (before.childCount !== after.childCount) return false;
    for (let i = 0; i < before.childCount; i++) {
        const x = before.child(i), y = after.child(i);
        if (x !== y && (x.type !== y.type || (x.attrs.bid ?? null) !== (y.attrs.bid ?? null))) return false;
    }
    return true;
}

/** Whether every step of `tr` changes inline content inside one textblock, so the
 *  checks that walk every block can skip it. */
export function insideBlocks(tr: Transaction): boolean {
    return tr.steps.every((step, i) => {
        if (!(step instanceof ReplaceStep || step instanceof AddMarkStep || step instanceof RemoveMarkStep)) return false;
        const { from, to } = step as unknown as { from: number; to: number };
        const $from = tr.docs[i].resolve(from);
        if ($from.depth !== 1 || !$from.parent.isTextblock || to > $from.end()) return false;
        return !(step instanceof ReplaceStep) || (step.slice.openStart === 0 && step.slice.openEnd === 0 && inline(step.slice.content));
    });
}

function inline(content: Fragment): boolean {
    let ok = true;
    content.forEach(n => { ok &&= n.isInline; });
    return ok;
}

export function structureGuard(): Plugin {
    return new Plugin({ filterTransaction: (tr, st) => !!tr.getMeta(RECORDED) || !tr.docChanged || insideBlocks(tr) || sameStructure(st.doc, tr.doc) });
}

/** Compose each inserted run to NFC, recording nothing (the op already carried NFC).
 *  Per run, not per text node: `e` and U+0301 typed as two keystrokes stay two characters. */
function composeNFC(trs: readonly Transaction[], _old: EditorState, next: EditorState): Transaction | null {
    const ranges: Array<[number, number]> = [];
    trs.forEach((t, i) => {
        t.steps.forEach((step, j) => {
            step.getMap().forEach((_a, _b, fromB, toB) => {
                let from = fromB, to = toB;
                const rest = t.mapping.slice(j + 1);
                from = rest.map(from, -1);
                to = rest.map(to, 1);
                for (const later of trs.slice(i + 1)) { from = later.mapping.map(from, -1); to = later.mapping.map(to, 1); }
                if (to > from) ranges.push([from, to]);
            });
        });
    });
    if (!ranges.length) return null;
    const size = next.doc.content.size;
    const fixes: Array<{ from: number; to: number; node: PMNode }> = [];
    for (const [from, to] of ranges) {
        const a = Math.max(0, from), b = Math.min(size, to);
        if (b <= a) continue;
        const $a = next.doc.resolve(a), $b = next.doc.resolve(b);
        if (!$a.parent.isTextblock || $a.parent !== $b.parent) continue;
        const raw = next.doc.textBetween(a, b);
        const composed = nfc(raw);
        if (composed === raw) continue;
        const marks = next.doc.nodeAt(a)?.marks ?? [];
        fixes.push({ from: a, to: b, node: next.schema.text(composed, marks) });
    }
    if (!fixes.length) return null;
    let tr = next.tr;
    for (const f of fixes.sort((x, y) => y.from - x.from)) tr = tr.replaceWith(f.from, f.to, f.node);
    return tr.setMeta(RECORDED, []);
}

export function nfcGuard(): Plugin {
    return new Plugin({ appendTransaction: composeNFC });
}
