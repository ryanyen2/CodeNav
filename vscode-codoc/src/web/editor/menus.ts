// The `/` block menu, the `@` citation picker and the Mod-K link field. A pick is a command
// (commands.ts) or an ordinary transaction the recorder reads; nothing here builds ops.
import { TextSelection, type EditorState } from '@tiptap/pm/state';
import type { EditorView } from '@tiptap/pm/view';

import type { Projection } from '../calc/projection';
import { deleteFeature, insertSource, setKind, type Env, type Gesture } from './commands';

interface MenuItem { label: string; detail?: string; run: () => void }

interface Trigger { kind: '/' | '@'; from: number; query: string }

/** The trigger before the caret: `/` only at a block's start, neither in a source block. */
export function triggerAt(state: EditorState): Trigger | null {
    const { $from, empty } = state.selection;
    if (!empty || $from.depth !== 1 || $from.parent.type.spec.code) return null;
    const before = $from.parent.textBetween(0, $from.parentOffset, '\n');
    const slash = /^\/(\S*)$/.exec(before);
    if (slash) return { kind: '/', from: $from.start(1), query: slash[1] };
    const at = /(?:^|\s)@(\S*)$/.exec(before);
    if (at) return { kind: '@', from: $from.pos - at[1].length - 1, query: at[1] };
    return null;
}

/** Bound symbols matching the query, nearest names first. */
export function citeItems(bindings: Projection['bindings'], query: string, limit = 8): Array<{ symbol: string; label: string }> {
    const q = query.toLowerCase();
    const seen = new Set<string>();
    const out: Array<{ symbol: string; label: string; rank: number }> = [];
    for (const list of Object.values(bindings.by_feature)) {
        for (const symbol of list) {
            if (seen.has(symbol)) continue;
            seen.add(symbol);
            const label = symbol.split('::').pop() || symbol;
            const rank = !q ? 1 : label.toLowerCase().startsWith(q) ? 0 : symbol.toLowerCase().includes(q) ? 1 : -1;
            if (rank >= 0) out.push({ symbol, label, rank });
        }
    }
    return out.sort((a, b) => a.rank - b.rank || a.label.localeCompare(b.label)).slice(0, limit)
        .map(({ symbol, label }) => ({ symbol, label }));
}

export class Menus {
    private readonly el: HTMLElement;
    private items: MenuItem[] = [];
    private index = 0;

    constructor(private readonly view: EditorView, private readonly env: Env, private readonly projection: () => Projection, parent: HTMLElement) {
        this.el = document.createElement('div');
        this.el.className = 'codoc-menu';
        this.el.hidden = true;
        parent.append(this.el);
    }

    get open(): boolean { return !this.el.hidden; }

    /** After every transaction: open, filter or close. */
    update(): void {
        const t = triggerAt(this.view.state);
        if (!t) { this.close(); return; }
        this.items = t.kind === '/' ? this.blockItems(t) : this.citeMenu(t);
        if (!this.items.length) { this.close(); return; }
        this.index = Math.min(this.index, this.items.length - 1);
        this.render();
        placeUnder(this.el, this.view, this.view.state.selection.from);
        this.el.hidden = false;
    }

    handleKeyDown(ev: KeyboardEvent): boolean {
        if (!this.open) return false;
        if (ev.key === 'ArrowDown') { this.index = (this.index + 1) % this.items.length; this.render(); return true; }
        if (ev.key === 'ArrowUp') { this.index = (this.index - 1 + this.items.length) % this.items.length; this.render(); return true; }
        if (ev.key === 'Enter' || ev.key === 'Tab') { this.items[this.index]?.run(); this.close(); return true; }
        if (ev.key === 'Escape') { this.close(); return true; }
        return false;
    }

    close(): void {
        this.el.hidden = true;
        this.index = 0;
    }

    private render(): void {
        this.el.replaceChildren(...this.items.map((it, i) => {
            const row = document.createElement('div');
            row.className = `codoc-menu-item${i === this.index ? ' is-active' : ''}`;
            row.textContent = it.label;
            if (it.detail) {
                const d = document.createElement('span');
                d.className = 'codoc-menu-detail';
                d.textContent = it.detail;
                row.append(d);
            }
            row.addEventListener('mousedown', ev => { ev.preventDefault(); it.run(); this.close(); });
            return row;
        }));
    }

    private blockItems(t: Trigger): MenuItem[] {
        const marker = t.query.length + 1;
        const item = (label: string, detail: string, g: (state: EditorState) => Gesture | null): MenuItem =>
            ({ label, detail, run: () => { const r = g(this.view.state); if (r) this.view.dispatch(r.tr); } });
        const all: MenuItem[] = [
            ...[1, 2, 3].map(level => item(`Heading ${level}`, `${'#'.repeat(level)} `, s => setKind(s, this.env, 'heading', level, marker))),
            item('Paragraph', 'plain prose', s => setKind(s, this.env, 'paragraph', undefined, marker)),
            item('Bullet list', '- ', s => setKind(s, this.env, 'bullet', undefined, marker)),
            item('Numbered list', '1. ', s => setKind(s, this.env, 'numbered', undefined, marker)),
            item('Table', '| a | b |', s => insertSource(s, this.env, 'table', {}, '', marker)),
            item('Code block', '```', s => insertSource(s, this.env, 'code', {}, '', marker)),
            item('Diagram', '```mermaid', s => insertSource(s, this.env, 'diagram', {}, '', marker)),
        ];
        const caret = this.view.state.selection.$from.parent;
        if (caret.type.name === 'heading') {
            all.push(item('Delete feature', 'its heading and text', s => deleteFeature(s, this.env, caret.attrs.bid as string)));
        }
        const q = t.query.toLowerCase();
        return all.filter(it => !q || it.label.toLowerCase().replace(/\s/g, '').includes(q.replace(/\s/g, '')));
    }

    private citeMenu(t: Trigger): MenuItem[] {
        return citeItems(this.projection().bindings, t.query).map(c => ({
            label: c.label, detail: c.symbol.split('::')[0],
            run: () => {
                const { state } = this.view;
                const to = state.selection.from;
                // Set as code too: a cite alone reads as prose.
                const mark = state.schema.marks.cite.create({ symbol: c.symbol }), code = state.schema.marks.code.create();
                let tr = state.tr.replaceWith(t.from, to, state.schema.text(c.label, [mark, code]));
                tr = tr.setSelection(TextSelection.create(tr.doc, t.from + c.label.length)).removeStoredMark(mark).removeStoredMark(code);
                this.view.dispatch(tr);
            },
        }));
    }
}

export class LinkInput {
    private readonly el: HTMLElement;
    private readonly input: HTMLInputElement;

    constructor(private readonly view: EditorView, parent: HTMLElement) {
        this.el = document.createElement('div');
        this.el.className = 'codoc-menu codoc-link-input';
        this.el.hidden = true;
        this.input = document.createElement('input');
        this.input.className = 'codoc-find-input';
        this.input.placeholder = 'https://…';
        this.input.setAttribute('aria-label', 'Link address; empty removes the link');
        this.el.append(this.input);
        parent.append(this.el);
        this.input.addEventListener('keydown', ev => {
            if (ev.key === 'Enter') { ev.preventDefault(); this.apply(this.input.value.trim()); }
            else if (ev.key === 'Escape') { ev.preventDefault(); this.close(); }
        });
        this.input.addEventListener('blur', () => { this.el.hidden = true; });
    }

    /** Open over the selection, prefilled with its link; false when nothing is selected. */
    show(): boolean {
        const { from, to, empty } = this.view.state.selection;
        if (empty) return false;
        const type = this.view.state.schema.marks.link;
        let href = '';
        this.view.state.doc.nodesBetween(from, to, n => { href ||= (type.isInSet(n.marks)?.attrs.href as string | undefined) ?? ''; });
        placeUnder(this.el, this.view, from);
        this.el.hidden = false;
        this.input.value = href;
        this.input.focus();
        this.input.select();
        return true;
    }

    /** Link the selected words to `raw`, or unlink them when it is empty. */
    apply(raw: string): void {
        const { state } = this.view;
        const { from, to, empty } = state.selection;
        const type = state.schema.marks.link;
        if (!empty) {
            // The Markdown form reads only http(s) targets as links.
            const href = raw && !/^https?:\/\//i.test(raw) ? `https://${raw}` : raw;
            const tr = href ? state.tr.addMark(from, to, type.create({ href })) : state.tr.removeMark(from, to, type);
            if (tr.docChanged) this.view.dispatch(tr);
        }
        this.close();
    }

    close(): void {
        this.el.hidden = true;
        this.view.focus();
    }
}

function placeUnder(el: HTMLElement, view: EditorView, pos: number): void {
    const c = view.coordsAtPos(pos);
    const box = el.offsetParent?.getBoundingClientRect() ?? { left: 0, top: 0 };
    el.style.left = `${c.left - box.left}px`;
    el.style.top = `${c.bottom - box.top + 4}px`;
}
