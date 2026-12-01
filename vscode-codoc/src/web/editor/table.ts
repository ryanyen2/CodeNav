// A table block: its `source` lines are the node's content and what is edited, but while the
// caret is elsewhere a drawn table (a sibling the editor ignores) shows instead, painted
// from the spec decorations.ts hands over, so a teammate's edit never swaps it for the lines.
import type { Node as PMNode } from '@tiptap/pm/model';
import { DOMSerializer } from '@tiptap/pm/model';
import { Plugin, TextSelection } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView, type NodeView } from '@tiptap/pm/view';

import type { Paint } from '../calc/claims';

/** A cell's words and their [at, to) offsets in the source. */
interface Cell { text: string; at: number; to: number }
interface Table { head: Cell[]; rows: Cell[][] }

/** The cells of one `| a | b |` line, or null when it is not a row. `\|` is a pipe in a cell. */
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

/** A removal: a zero-width mark holding the removed words, for the hover card and "Show removed words". */
export function removal(p: Pick<Paint, 'cls' | 'title' | 'text'>): HTMLElement {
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

/** A cell's words from `src[from, to)` with `code`, `**bold**` and `\|` drawn; each character
 *  under the paints covering it, each removal before the first character at or after its place. */
function cellWords(el: HTMLElement, src: string, from: number, to: number, paints: Paint[], removals: Array<[number, Paint]>): void {
    let code = false, bold = false, run = '', key = '', covering: Paint[] = [];
    // Markers are not drawn, so paints on an opening marker cover the words it opens.
    let codeBy: Paint[] = [], boldBy: Paint[] = [];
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
const paintsOf = (decos: readonly Decoration[]): Paint[] =>
    (decos.find(d => (d.spec as { cells?: Paint[] }).cells)?.spec as { cells?: Paint[] } | undefined)?.cells ?? [];

export function tableView(node: PMNode, view: EditorView, getPos: () => number | undefined, decos: readonly Decoration[] = []): NodeView {
    let current = node;
    const spec = DOMSerializer.renderSpec(document, node.type.spec.toDOM!(node));
    const dom = spec.dom as HTMLElement;
    const drawn = document.createElement('div');
    drawn.className = 'codoc-table';
    drawn.contentEditable = 'false';
    dom.prepend(drawn);
    let text = '', painted = '';

    const draw = (n: PMNode, paints: Paint[]) => {
        const key = JSON.stringify(paints);
        if (n.textContent === text && key === painted && drawn.childElementCount) return;
        text = n.textContent;
        painted = key;
        const t = parseTable(text);
        dom.classList.toggle('is-raw', !t);
        if (!t) { drawn.replaceChildren(); return; }
        // A removal goes to the first cell ending at or after its place (a removed row: the
        // next row's first cell), else the last cell.
        const all = [t.head, ...t.rows].flat();
        const placed = new Map<Cell, Array<[number, Paint]>>();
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

    // A click on a cell puts the caret in that cell's words in the lines.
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
            if (!n.sameMarkup(current)) return false;
            current = n;
            draw(n, paintsOf(outer));
            return true;
        },
        // Only presses: a drag over the table still reaches the editor, so a block can drop there.
        stopEvent: ev => drawn.contains(ev.target as Node) && /^(mouse|pointer|click|dblclick)/.test(ev.type),
        ignoreMutation: m => m.type !== 'selection' && drawn.contains(m.target),
    };
}

/** Marks the table holding the caret (it shows its lines), and moves an up or down arrow into
 *  a drawn table, since the browser cannot put a caret in its hidden lines. */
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
