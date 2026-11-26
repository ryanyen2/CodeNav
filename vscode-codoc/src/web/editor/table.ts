/**
 * table.ts: a table block read as a table and edited as its Markdown.
 *
 * A table is a source block (its `source` field holds the `| a | b |` lines,
 * which is what the store keeps and what is edited). Raw lines do not line up
 * and a long cell runs off the column, so while the caret is elsewhere the
 * block is drawn as a table. When the caret enters it (an arrow key, a find
 * match, a click on a cell, which puts the caret in that cell's text) the raw
 * lines are shown and edited as before. Changes on it are painted in its cells,
 * as on the lines (decorations.ts hands them over as a node decoration's spec),
 * so a teammate's edit never swaps the table for its lines. Lines that are not
 * a table yet stay raw.
 *
 * The raw text stays the node's content; the drawn table is a sibling the
 * editor ignores, rebuilt from the text when the text changes.
 */
import type { Node as PMNode } from '@tiptap/pm/model';
import { DOMSerializer } from '@tiptap/pm/model';
import { Plugin, TextSelection } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView, type NodeView } from '@tiptap/pm/view';

import type { Paint } from '../calc/claims';

/** The cell's words; the offset of their first character in the source, and the offset just past their last. */
interface Cell { text: string; at: number; to: number }
export interface Table { head: Cell[]; rows: Cell[][] }

/** The cells of one `| a | b |` line, each with the offset of its first
 *  non-blank character; null when the line is not a table row. A `\|` is a
 *  pipe inside a cell. */
function row(line: string, at: number): Cell[] | null {
    const start = line.indexOf('|');
    if (start < 0 || line.slice(0, start).trim() || !line.trimEnd().endsWith('|')) return null;
    const end = line.trimEnd().length - 1;
    const out: Cell[] = [];
    let from = start + 1;
    for (let i = from; i <= end; i++) {
        if (line[i] === '|' && line[i - 1] !== '\\') {
            const raw = line.slice(from, i);
            const lead = raw.length - raw.trimStart().length;
            out.push({ text: raw.trim().replace(/\\\|/g, '|'), at: at + from + lead, to: at + from + lead + raw.trim().length });
            from = i + 1;
        }
    }
    return out.length ? out : null;
}

/** A Markdown table: a header row, a `---` row, then rows. Null for anything else. */
export function parseTable(src: string): Table | null {
    const rows: Cell[][] = [];
    let at = 0;
    for (const line of src.split('\n')) {
        if (line.trim()) {
            const r = row(line, at);
            if (!r) return null;
            rows.push(r);
        }
        at += line.length + 1;
    }
    if (rows.length < 2 || !rows[1].every(c => /^:?-+:?$/.test(c.text))) return null;
    return { head: rows[0], rows: rows.slice(2) };
}

/** A paint over the source, in UTF-16 offsets of the block's text. */
type CellPaint = Paint;

/** A removal: a mark with no width holding the words, as decorations.ts draws one on the lines. */
function removal(p: CellPaint): HTMLElement {
    const el = document.createElement('span');
    el.className = `codoc-paint codoc-${p.cls}`;
    el.dataset.tip = p.title;
    el.setAttribute('aria-label', `${p.title}: ${p.text}`);
    const gone = document.createElement('del');
    gone.className = 'codoc-gone';
    gone.textContent = p.text ?? '';
    el.append(gone);
    return el;
}

/** A cell's words from its source `src[from, to)`: `code` in the code face,
 *  `**bold**` bold, `\|` a pipe, everything else as text; each character in
 *  the paints that cover its offset (or the marker that opened its span), and
 *  each removal before the first character at or after its place. */
function cellWords(el: HTMLElement, src: string, from: number, to: number, paints: CellPaint[], removals: Array<[number, CellPaint]>): void {
    let code = false, bold = false, run = '', key = '', covering: CellPaint[] = [];
    // A marker is not drawn: the paints on one that opens a span (a teammate
    // made words bold) cover the words it opens, until it closes.
    let codeBy: CellPaint[] = [], boldBy: CellPaint[] = [];
    const on = (at: number, n: number) => paints.filter(p => p.start < at + n && at < p.end);
    const flush = () => {
        if (!run) return;
        let node: Node = document.createTextNode(run);
        for (const p of [...covering].reverse()) {
            const s = document.createElement('span');
            s.className = `codoc-paint codoc-${p.cls}`;
            s.dataset.tip = p.title;
            s.setAttribute('aria-description', p.title);
            if (p.plan) s.dataset.plan = p.plan;
            s.append(node);
            node = s;
        }
        if (bold) { const b = document.createElement('strong'); b.append(node); node = b; }
        if (code) { const c = document.createElement('code'); c.className = 'codoc-code'; c.append(node); node = c; }
        el.append(node);
        run = '';
    };
    let r = 0;
    for (let i = from; i < to; i++) {
        while (r < removals.length && removals[r][0] <= i) { flush(); el.append(removal(removals[r++][1])); }
        const ch = src[i];
        // Only a span that closes in the cell: an unmatched marker's paint stays on the marker.
        if (ch === '`') { flush(); code = !code; codeBy = code && src.indexOf('`', i + 1) > -1 && src.indexOf('`', i + 1) < to ? on(i, 1) : []; continue; }
        if (!code && ch === '*' && src[i + 1] === '*') {
            flush(); bold = !bold;
            const close = src.indexOf('**', i + 2);
            boldBy = bold && close > -1 && close < to ? on(i, 2) : [];
            i++; continue;
        }
        const at = i;
        const out = ch === '\\' && src[i + 1] === '|' ? (i++, '|') : ch;
        const cover = paints.filter(p => (p.start <= at && at < p.end) || codeBy.includes(p) || boldBy.includes(p));
        const k = cover.map(p => paints.indexOf(p)).join(',');
        if (k !== key) { flush(); key = k; covering = cover; }
        run += out;
    }
    flush();
    while (r < removals.length) el.append(removal(removals[r++][1]));
}

/** The paints decorations.ts handed this table, if any. */
const paintsOf = (decos: readonly Decoration[]): CellPaint[] =>
    (decos.find(d => (d.spec as { cells?: CellPaint[] }).cells)?.spec as { cells?: CellPaint[] } | undefined)?.cells ?? [];

export function tableView(node: PMNode, view: EditorView, getPos: () => number | undefined, decos: readonly Decoration[] = []): NodeView {
    let current = node;
    const spec = DOMSerializer.renderSpec(document, node.type.spec.toDOM!(node));
    const dom = spec.dom as HTMLElement;
    const drawn = document.createElement('div');
    drawn.className = 'codoc-table';
    drawn.contentEditable = 'false';
    dom.prepend(drawn);
    let text = '', painted = '';

    const draw = (n: PMNode, paints: CellPaint[]) => {
        const key = JSON.stringify(paints);
        if (n.textContent === text && key === painted && drawn.childElementCount) return;
        text = n.textContent;
        painted = key;
        const t = parseTable(text);
        dom.classList.toggle('is-raw', !t);
        if (!t) { drawn.replaceChildren(); return; }
        // A removal goes to the first cell whose words end at or after its
        // place (a removed row: the next row's first cell), else the last cell.
        const all = [t.head, ...t.rows].flat();
        const placed = new Map<Cell, Array<[number, CellPaint]>>();
        for (const p of paints.filter(q => q.end <= q.start && q.text).sort((a, b) => a.start - b.start)) {
            const c = all.find(x => x.to >= p.start) ?? all[all.length - 1];
            placed.set(c, [...(placed.get(c) ?? []), [Math.max(p.start, c.at), p]]);
        }
        const spans = paints.filter(p => p.end > p.start);
        const table = document.createElement('table');
        const tr = (cells: Cell[], tag: 'th' | 'td') => {
            const r = document.createElement('tr');
            for (const c of cells) {
                const cell = document.createElement(tag);
                cell.dataset.at = String(c.at);
                cellWords(cell, text, c.at, c.to, spans, placed.get(c) ?? []);
                r.append(cell);
            }
            return r;
        };
        const head = document.createElement('thead');
        head.append(tr(t.head, 'th'));
        const body = document.createElement('tbody');
        body.append(...t.rows.map(r => tr(r, 'td')));
        table.append(head, body);
        drawn.replaceChildren(table);
    };

    // A click on a cell puts the caret in that cell's words in the raw lines.
    drawn.addEventListener('mousedown', ev => {
        ev.preventDefault();
        const pos = getPos();
        if (pos === undefined) return;
        const cell = (ev.target as HTMLElement).closest('[data-at]') as HTMLElement | null;
        const at = Math.min(Number(cell?.dataset.at ?? current.content.size), current.content.size);
        view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, pos + 1 + at)));
        view.focus();
    });

    draw(node, paintsOf(decos));
    return {
        dom,
        contentDOM: spec.contentDOM as HTMLElement,
        update(n, outer) {
            // Any change of attributes (id, head, kind, label) is drawn again from scratch.
            if (!n.sameMarkup(current)) return false;
            current = n;
            draw(n, paintsOf(outer));
            return true;
        },
        // Only a press on the drawn table is the view's own; a drag over it
        // still reaches the editor, so a block can be dropped there.
        stopEvent: ev => drawn.contains(ev.target as Node) && /^(mouse|pointer|click|dblclick)/.test(ev.type),
        ignoreMutation: m => m.type !== 'selection' && drawn.contains(m.target),
    };
}

/** Marks the table holding the caret, which shows its raw lines; and moves an
 *  up or down arrow into a drawn table, whose lines the browser cannot put a
 *  caret in while they are hidden. */
export function tableEditing(): Plugin {
    return new Plugin({
        props: {
            handleKeyDown(view, ev) {
                if ((ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') || ev.shiftKey || ev.altKey || ev.metaKey || ev.ctrlKey) return false;
                const down = ev.key === 'ArrowDown';
                const { selection, doc } = view.state;
                const { $head } = selection;
                if (!selection.empty || $head.depth < 1 || !view.endOfTextblock(down ? 'down' : 'up')) return false;
                const i = $head.index(0) + (down ? 1 : -1);
                if (i < 0 || i >= doc.childCount) return false;
                const next = doc.child(i);
                if (next.type.name !== 'source' || next.attrs.kind !== 'table') return false;
                let at = 0;
                for (let j = 0; j < i; j++) at += doc.child(j).nodeSize;
                const caret = down ? at + 1 : at + 1 + next.content.size;
                view.dispatch(view.state.tr.setSelection(TextSelection.create(doc, caret)).scrollIntoView());
                return true;
            },
            decorations(state) {
                const { $head } = state.selection;
                if ($head.depth < 1) return null;
                const n = $head.node(1);
                if (n.type.name !== 'source' || n.attrs.kind !== 'table') return null;
                const pos = $head.before(1);
                return DecorationSet.create(state.doc, [Decoration.node(pos, pos + n.nodeSize, { class: 'is-editing' })]);
            },
        },
    });
}
