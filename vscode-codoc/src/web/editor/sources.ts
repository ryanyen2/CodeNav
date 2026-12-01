// The code each block cites: a chip widget at the block's end naming it at the level its
// section does not already say (`chipLabel`), and the magnifier card it opens (`SourceCard`).
import type { Node as PMNode } from '@tiptap/pm/model';
import { Plugin, PluginKey } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView } from '@tiptap/pm/view';

import type { Projection } from '../calc/projection';
import type { Peek } from '../../wire';
import { REPAINT } from './decorations';
import { fresh, langOf, tokens } from './highlight';

const fileAndPath = (s: string): [string, string] => {
    const at = s.indexOf('::');
    return at < 0 ? [s, ''] : [s.slice(0, at), s.slice(at + 2)];
};
const MODULE = '__module__';

/** The cites each block's open plans propose, so a proposal shows its code before the verdict. */
function proposedCites(proj: Projection): Map<string, string[]> {
    const out = new Map<string, string[]>();
    for (const list of Object.values(proj.claims ?? {})) {
        for (const c of list) {
            if (c.stage === 'marked' && c.symbol && c.text.startsWith('cite:')) out.set(c.bid, [...(out.get(c.bid) ?? []), c.symbol]);
        }
    }
    return out;
}

/** A heading's own bound symbols, and those of its whole subtree. */
interface Section { own: string[]; subtree: string[] }

function sections(doc: PMNode, proj: Projection): Map<string, Section> {
    const out = new Map<string, Section>();
    const open: Array<{ level: number; s: Section }> = [];
    doc.forEach(n => {
        if (n.type.name !== 'heading') return;
        const level = Number(n.attrs.level) || 1;
        while (open.length && open[open.length - 1].level >= level) open.pop();
        const own = proj.bindings.by_feature[n.attrs.bid as string] ?? [];
        const s: Section = { own, subtree: [...own] };
        for (const up of open) up.s.subtree.push(...own);
        open.push({ level, s });
        out.set(n.attrs.bid as string, s);
    });
    return out;
}

/** A block's cite marks, its plans' proposed cites, and for a heading its bound code (a
 *  theme's: the code under it). */
function blockSources(node: PMNode, proj: Projection, proposed = proposedCites(proj), secs?: Map<string, Section>): string[] {
    const out = new Set<string>();
    if (node.isTextblock && !node.type.spec.code) {
        node.forEach(child => { for (const m of child.marks) if (m.type.name === 'cite' && m.attrs.symbol) out.add(String(m.attrs.symbol)); });
    }
    for (const s of proposed.get(node.attrs.bid as string) ?? []) out.add(s);
    if (node.type.name === 'heading') {
        const sec = secs?.get(node.attrs.bid as string);
        const own = sec?.own ?? proj.bindings.by_feature[node.attrs.bid as string] ?? [];
        for (const s of own.length ? own : sec?.subtree ?? []) out.add(s);
    }
    return [...out];
}

/** File-tree order: by file, the module first, each symbol right after its container. */
function treeOrder(a: string, b: string): number {
    const [fa, pa] = fileAndPath(a), [fb, pb] = fileAndPath(b);
    if (fa !== fb) return fa < fb ? -1 : 1;
    if (pa === MODULE || pb === MODULE) return pa === pb ? 0 : pa === MODULE ? -1 : 1;
    const xa = pa.split('.'), xb = pb.split('.');
    for (let i = 0; i < Math.min(xa.length, xb.length); i++) if (xa[i] !== xb[i]) return xa[i] < xb[i] ? -1 : 1;
    return xa.length - xb.length;
}

export function byFile(symbols: readonly string[]): Array<{ file: string; symbols: string[] }> {
    const out: Array<{ file: string; symbols: string[] }> = [];
    for (const s of [...new Set(symbols)].sort(treeOrder)) {
        const f = fileAndPath(s)[0];
        if (out[out.length - 1]?.file === f) out[out.length - 1].symbols.push(s); else out.push({ file: f, symbols: [s] });
    }
    return out;
}

const base = (f: string) => f.split('/').pop() ?? f;
/** Its last two path segments (`Ledger.balances`), or the file for a module. */
const nameOf = (s: string) => {
    const [f, p] = fileAndPath(s);
    return !p || p === MODULE ? base(f) : p.split('.').slice(-2).join('.');
};

/** A theme (a heading with no own code), a heading with code, or a statement whose section's
 *  code is in the files `within`. */
type Place = { level: 'theme' } | { level: 'heading' } | { level: 'statement'; within: ReadonlySet<string> };

/** The chip's words: the first source at the level its section does not already say (a theme's
 *  folder or sole file, a heading's file, a statement's function, with its file when the section
 *  spans several), and how many more there are at that level. */
export function chipLabel(symbols: readonly string[], place: Place): { text: string; more: number } {
    const sorted = [...new Set(symbols)].sort(treeOrder);
    if (!sorted.length) return { text: '', more: 0 };
    const files = [...new Set(sorted.map(s => fileAndPath(s)[0]))];
    if (place.level === 'theme') {
        if (files.length === 1) return { text: base(files[0]), more: 0 };
        const dirs = [...new Set(files.map(f => f.split('/').slice(0, -1).slice(-2).join('/')))];
        return { text: dirs[0] ? `${dirs[0]}/` : base(files[0]), more: dirs.length - 1 };
    }
    if (place.level === 'heading') return { text: base(files[0]), more: files.length - 1 };
    const first = sorted[0];
    const [f, p] = fileAndPath(first);
    const local = place.within.size === 1 && files.every(x => place.within.has(x));
    const text = local || !p || p === MODULE ? nameOf(first) : `${base(f)} › ${nameOf(first)}`;
    return { text, more: sorted.length - 1 };
}

function blockNode(doc: PMNode, bid: string): PMNode | null {
    for (let i = 0; i < doc.childCount; i++) if (doc.child(i).attrs.bid === bid) return doc.child(i);
    return null;
}

function chip(text: string, more: number, count: number): HTMLElement {
    const el = document.createElement('span');
    el.className = 'codoc-src';
    el.contentEditable = 'false';
    el.setAttribute('role', 'button');
    el.setAttribute('aria-label', `Code: ${text}${more ? ` and ${more} more` : ''} (${count} source${count === 1 ? '' : 's'})`);
    const label = document.createElement('span');
    label.className = 'codoc-src-label';
    label.textContent = text;
    el.append(label);
    if (more) {
        const m = document.createElement('span');
        m.className = 'codoc-src-more';
        m.textContent = `+${more}`;
        el.append(m);
    }
    return el;
}

/** A block's words citing `symbol`, or all its cited words when null. */
interface Lit { bid: string; symbol: string | null }
const LIT = 'codoc:lit-sources';

/** Decorations, since a class set on ProseMirror's own DOM is undone on its next DOM read. */
function lights(doc: PMNode, lit: Lit | null): DecorationSet {
    if (!lit) return DecorationSet.empty;
    const decos: Decoration[] = [];
    doc.forEach((node, pos) => {
        if (node.attrs.bid !== lit.bid) return;
        node.forEach((child, off) => {
            if (child.marks.some(m => m.type.name === 'cite' && (lit.symbol === null || m.attrs.symbol === lit.symbol))) {
                decos.push(Decoration.inline(pos + 1 + off, pos + 1 + off + child.nodeSize, { class: 'codoc-lit' }));
            }
        });
    });
    return DecorationSet.create(doc, decos);
}

export function sourcesPlugins(projection: () => Projection): Plugin[] {
    const litKey = new PluginKey<{ lit: Lit | null; set: DecorationSet }>('codoc-lit');
    const lit = new Plugin<{ lit: Lit | null; set: DecorationSet }>({
        key: litKey,
        state: { init: () => ({ lit: null, set: DecorationSet.empty }),
                 apply: (tr, prev) => {
                     const next = tr.getMeta(LIT) as Lit | null | undefined;
                     if (next !== undefined) return { lit: next, set: lights(tr.doc, next) };
                     return tr.docChanged ? { lit: prev.lit, set: lights(tr.doc, prev.lit) } : prev;
                 } },
        props: { decorations: state => litKey.getState(state)?.set ?? null },
    });
    return [chipsPlugin(projection), lit];
}

function chipsPlugin(projection: () => Projection): Plugin<DecorationSet> {
    const build = (doc: PMNode): DecorationSet => {
        const proj = projection();
        const proposed = proposedCites(proj);
        const secs = sections(doc, proj);
        const decos: Decoration[] = [];
        let section: Section | null = null;
        doc.forEach((node, pos) => {
            const isHeading = node.type.name === 'heading';
            if (isHeading) section = secs.get(node.attrs.bid as string) ?? null;
            const symbols = blockSources(node, proj, proposed, secs);
            if (!symbols.length || !node.isTextblock) return;
            const sec = section as Section | null;
            const place: Place = isHeading ? (sec?.own.length ? { level: 'heading' } : { level: 'theme' })
                : { level: 'statement', within: new Set((sec?.own.length ? sec.own : sec?.subtree ?? []).map(x => fileAndPath(x)[0])) };
            const { text, more } = chipLabel(symbols, place);
            decos.push(Decoration.widget(pos + node.nodeSize - 1, () => chip(text, more, symbols.length),
                { side: 1, ignoreSelection: true, stopEvent: () => true, key: `src:${node.attrs.bid}:${text}:${more}:${symbols.join('|')}` }));
        });
        return DecorationSet.create(doc, decos);
    };
    const key = new PluginKey<DecorationSet>('codoc-sources');
    return new Plugin<DecorationSet>({
        key,
        state: { init: (_c, state) => build(state.doc),
                 apply: (tr, prev) => (tr.docChanged || tr.getMeta(REPAINT) ? build(tr.doc) : prev) },
        props: { decorations: state => key.getState(state) ?? null },
    });
}

interface SourceHost {
    projection(): Projection;
    open?(target: string): void;
    peek?(symbol: string): Promise<Peek | null>;
}

const OPEN_DELAY = 150, CLOSE_DELAY = 220;
const CARD_HEIGHT = 300;     // app.css `.codoc-peek`

/** The magnifier a chip opens: one whole file at a time, cited lines bright. Fixed size and
 *  placed once, so nothing under the pointer moves while code arrives or a tab is chosen. */
export class SourceCard {
    private readonly el: HTMLElement;
    private readonly code: HTMLElement;
    private readonly foot: HTMLElement;
    private chipEl: HTMLElement | null = null;
    private bid: string | null = null;
    private files: Array<{ file: string; symbols: string[] }> = [];
    private shown = -1;
    /** Each showing takes a number; an answer for an older one is dropped. */
    private ask = 0;
    private ranges: Array<{ from: number; to: number; symbol: string }> = [];
    private timer: number | undefined;

    constructor(private readonly view: EditorView, private readonly parent: HTMLElement, private readonly host: SourceHost) {
        this.el = document.createElement('div');
        this.el.className = 'codoc-pop codoc-peek';
        this.el.setAttribute('role', 'dialog');
        this.el.hidden = true;
        this.code = document.createElement('pre');
        this.code.className = 'codoc-peek-code';
        this.foot = document.createElement('div');
        this.foot.className = 'codoc-peek-foot';
        this.el.append(this.code, this.foot);
        parent.append(this.el);

        // A cited line opens its symbol; anywhere else, the first one.
        this.code.addEventListener('click', ev => {
            const at = Number((ev.target as HTMLElement).closest?.('[data-n]')?.getAttribute('data-n'));
            const hit = this.ranges.find(r => at >= r.from && at <= r.to) ?? this.ranges[0];
            const target = hit?.symbol ?? this.files[this.shown]?.file;
            if (target) { this.host.open?.(target); this.close(); }
        });
        const dom = view.dom as HTMLElement;
        dom.addEventListener('mouseover', ev => {
            const c = (ev.target as HTMLElement).closest?.('.codoc-src') as HTMLElement | null;
            if (!c) return;
            window.clearTimeout(this.timer);
            if (c !== this.chipEl) this.timer = window.setTimeout(() => this.open(c), OPEN_DELAY);
        });
        dom.addEventListener('mousedown', ev => {
            const c = (ev.target as HTMLElement).closest?.('.codoc-src') as HTMLElement | null;
            if (!c) return;
            ev.preventDefault();   // the caret stays where it was
            window.clearTimeout(this.timer);
            if (c === this.chipEl) this.close(); else this.open(c);
        });
        const leave = (ev: MouseEvent) => {
            const to = ev.relatedTarget as Node | null;
            if (to && (this.el.contains(to) || this.chipEl?.contains(to))) return;
            window.clearTimeout(this.timer);
            this.timer = window.setTimeout(() => this.close(), CLOSE_DELAY);
        };
        dom.addEventListener('mouseout', ev => { if ((ev.target as HTMLElement).closest?.('.codoc-src')) leave(ev); });
        this.el.addEventListener('mouseout', leave);
        this.el.addEventListener('mouseover', () => window.clearTimeout(this.timer));
        document.addEventListener('keydown', ev => { if (ev.key !== 'Tab' && !this.el.contains(document.activeElement)) this.close(); else if (ev.key === 'Escape') this.close(); }, true);
    }

    private open(c: HTMLElement): void {
        const block = c.closest('[data-bid]') as HTMLElement | null;
        const node = block && blockNode(this.view.state.doc, block.dataset.bid ?? '');
        if (!block || !node) return;
        const proj = this.host.projection();
        const symbols = blockSources(node, proj, proposedCites(proj), sections(this.view.state.doc, proj));
        if (!symbols.length) return;
        this.close();
        this.chipEl = c;
        this.bid = block.dataset.bid ?? null;
        this.files = byFile(symbols);
        c.classList.add('is-open');
        this.view.dispatch(this.view.state.tr.setMeta(LIT, { bid: this.bid!, symbol: null } satisfies Lit));
        this.place(c);
        this.el.hidden = false;
        void this.show(0);
    }

    close(): void {
        window.clearTimeout(this.timer);
        if (this.el.hidden) return;
        this.el.hidden = true;
        this.ask++;
        this.chipEl?.classList.remove('is-open');
        this.chipEl = null;
        this.bid = null;
        this.view.dispatch(this.view.state.tr.setMeta(LIT, null));
    }

    private async show(i: number): Promise<void> {
        const { file, symbols } = this.files[i];
        const ask = ++this.ask;
        this.shown = i;
        this.ranges = [];
        this.footer(file);
        this.code.replaceChildren();
        const peeks = this.host.peek ? await Promise.all(symbols.map(s => this.host.peek!(s))) : [];
        if (ask !== this.ask) return;
        const found = peeks.filter((p): p is Peek => !!p);
        if (!found.length) {
            const note = document.createElement('div');
            note.className = 'codoc-peek-note';
            note.textContent = this.host.peek ? `${symbols.map(nameOf).join(', ')}: not found in ${file}` : 'The code shows in VS Code.';
            this.code.append(note);
            return;
        }
        this.ranges = found.map(p => ({ from: p.from, to: p.to, symbol: p.symbol }));
        const { first, lines } = found[0];
        const lang = langOf(file), state = fresh();
        let top: HTMLElement | null = null;
        const firstCited = Math.min(...this.ranges.map(r => r.from));
        lines.forEach((text, k) => {
            const n = first + k;
            const line = document.createElement('div');
            line.className = this.ranges.some(r => n >= r.from && n <= r.to) ? 'codoc-peek-line is-cited' : 'codoc-peek-line';
            line.dataset.n = String(n);
            const no = document.createElement('span');
            no.className = 'codoc-peek-no';
            no.textContent = String(n);
            line.append(no);
            for (const [cls, t] of tokens(text, lang, state)) {
                if (!cls) { line.append(t); continue; }
                const span = document.createElement('span');
                span.className = cls;
                span.textContent = t;
                line.append(span);
            }
            if (!text) line.append(' ');
            this.code.append(line);
            if (n === Math.max(first, firstCited - 3)) top = line;
        });
        // The cited lines a few lines from the top.
        this.code.scrollTop = (top as HTMLElement | null)?.offsetTop ?? 0;
    }

    private footer(file: string): void {
        const path = document.createElement('span');
        path.className = 'codoc-peek-path';
        path.textContent = file;
        const right = document.createElement('span');
        right.className = 'codoc-peek-tabs';
        if (this.files.length > 1) {
            this.files.forEach((f, j) => {
                const tab = document.createElement('button');
                tab.className = `codoc-peek-tab${j === this.shown ? ' is-on' : ''}`;
                tab.textContent = base(f.file);
                tab.addEventListener('click', ev => { ev.stopPropagation(); if (j !== this.shown) void this.show(j); });
                right.append(tab);
            });
        } else {
            right.textContent = 'Click to open';
            right.classList.add('is-hint');
        }
        this.foot.replaceChildren(path, right);
    }

    /** Under the chip, or over it when the view has no room below. */
    private place(c: HTMLElement): void {
        const box = this.parent.getBoundingClientRect(), r = c.getBoundingClientRect();
        const width = Math.min(560, box.width - 32);
        const left = Math.max(16, Math.min(r.left - box.left, box.width - width - 16));
        const below = window.innerHeight - r.bottom >= CARD_HEIGHT + 16;
        const top = below ? r.bottom - box.top + 6 : r.top - box.top - CARD_HEIGHT - 6;
        this.el.style.width = `${width}px`;
        this.el.style.left = `${left + this.parent.scrollLeft}px`;
        this.el.style.top = `${top + this.parent.scrollTop}px`;
    }
}
