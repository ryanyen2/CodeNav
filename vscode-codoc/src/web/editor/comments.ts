/**
 * comments.ts: comment threads as kind blocks (docs/model.md, "Block kinds").
 *
 * A comment is a block of kind `comment` (one message per block, `thread`
 * shared by replies) anchored by a `comment{block}` mark on the words it
 * discusses. It is out of the reading flow: the editor never renders it as a
 * node; it draws a card in the margin beside the anchor block. Everything a
 * card does is ordinary ops by the person: a new thread is `block.add` +
 * `text.insert` (the body) + `text.mark(comment)`; a reply is another block;
 * Resolve is `block.set(status)`; Build it hands off the anchor's feature,
 * and the open thread is the request the agent reads with it.
 *
 * A thread is drawn as words, not a box: who wrote each message and what they
 * said, set beside the line it is about. Its reply field and its actions show
 * when the thread is in use (hovered, focused, or opened from its words). A
 * page too narrow for a margin shows one thread at a time, under its words,
 * when they are clicked.
 */
import type { EditorView } from '@tiptap/pm/view';

import { who } from '../calc/claims';
import { attr } from '../calc/ids';
import { START, textField, type OpBody, type ProjectedBlock, type Projection } from '../calc/projection';

interface Message { bid: string; actor: string; at: string; body: string }
export interface Thread {
    id: string;
    anchor: string;          // the block the mark sits in
    anchorText: string;
    /** What the thread asks for: the code, or the code and the prose. A `note` is
     *  the loop's aside on a detail the prose leaves to the code, and asks for nothing. */
    scope: 'code' | 'both' | 'note';
    status: 'open' | 'resolved';
    first: string;           // the message that speaks for the thread (`derive.first_message`)
    messages: Message[];
}

const COMMENT = 'comment';

/** Everything a card draws. A card whose key is unchanged is the same card and
 *  is left alone, with whatever its reader typed into it. */
function threadKey(t: Thread): string {
    return [t.anchor, t.anchorText, t.scope, t.status, t.messages.length,
            t.messages.map(m => `${m.actor}\u0000${m.body}`).join('\u0001')].join('|');
}

/** Where each thread's words are now: the block holding its `comment` mark.
 *  The `anchor` field is the hint the thread was written with; the mark is the
 *  anchor of record, and it travels with the words through a split or a merge. */
export function anchorsOf(proj: Projection): Map<string, string> {
    const out = new Map<string, string>();
    for (const b of proj.blocks) {
        const f = textField(b);
        for (const s of f?.spans ?? []) {
            if (s.kind === COMMENT && s.attrs.block) out.set(s.attrs.block, b.id);
        }
    }
    return out;
}

/** The thread a comment block is a message of: its `thread` when that is a
 *  non-empty string, else its own id. `derive.thread_id` reads it the same way;
 *  `test/fixtures/thread-cases.json` pins both. */
export function threadIdOf(b: ProjectedBlock): string {
    const t = (b.fields as Record<string, unknown>).thread;
    return typeof t === 'string' && t ? t : b.id;
}

/** Threads from the projection's comment blocks, in document order. A thread
 *  is open or resolved as a whole, and its first message says which, and what
 *  it is on and asks for (`anchor_text`, `scope`): the block the thread id
 *  names, when that is in this thread, else the thread's first message in
 *  document order. The directive and the policy on who may resolve a thread
 *  read the same block (`derive.first_message`), so a reply that says `open`
 *  on a resolved thread, or asks for more than its first message, is neither
 *  shown nor sent to the agent. */
export function threadsOf(proj: Projection): Thread[] {
    const live = anchorsOf(proj);
    const groups = new Map<string, ProjectedBlock[]>();
    for (const b of proj.blocks) {
        if (b.kind !== COMMENT) continue;
        const id = threadIdOf(b);
        const g = groups.get(id);
        if (g) g.push(b); else groups.set(id, [b]);
    }
    return [...groups].map(([id, blocks]) => {
        const head = blocks.find(b => b.id === id) ?? blocks[0];
        const f = head.fields as Record<string, unknown>;
        return { id, anchor: live.get(id) ?? String(f.anchor ?? ''), anchorText: String(f.anchor_text ?? ''),
                 scope: f.scope === 'both' || f.scope === 'note' ? f.scope : 'code', status: f.status === 'resolved' ? 'resolved' : 'open',
                 first: head.id, messages: blocks.map(message) };
    });
}

function message(b: ProjectedBlock): Message {
    const body = textField(b, 'body');
    const first = body?.runs[0];
    return { bid: b.id, actor: first?.actor ?? '', at: first?.at ?? '', body: body?.text ?? '' };
}

/** The ops for a new thread on `anchor`'s words `[start, end]` (character refs). */
export function newThreadOps(bid: string, anchor: string, anchorText: string, body: string, scope: 'code' | 'both',
                             start: unknown, end: unknown): OpBody[] {
    return [
        { kind: 'block.add', target: { bid }, payload: { kind: COMMENT, after: anchor,
          content: { thread: bid, anchor, anchor_text: anchorText, scope, status: 'open' } } },
        { kind: 'text.insert', target: { bid, path: 'body' }, payload: { after: START, text: body } },
        { kind: 'text.mark', target: { bid: anchor, path: 'text' }, payload: { kind: COMMENT, attrs: { block: bid }, start, end, on: true } },
    ];
}

function replyOps(t: Thread, bid: string, body: string): OpBody[] {
    const last = t.messages[t.messages.length - 1]?.bid ?? t.anchor;
    return [
        { kind: 'block.add', target: { bid }, payload: { kind: COMMENT, after: last,
          content: { thread: t.id, anchor: t.anchor, anchor_text: t.anchorText, scope: t.scope, status: t.status } } },
        { kind: 'text.insert', target: { bid, path: 'body' }, payload: { after: START, text: body } },
    ];
}

export function resolveOps(t: Thread): OpBody[] {
    return t.messages.map(m => ({ kind: 'block.set', target: { bid: m.bid, path: 'status' }, payload: { value: 'resolved' } }));
}

export interface MarginHost {
    submit(ops: OpBody[]): void;
    /** Hand the anchor's feature off, and build it. */
    build(thread: Thread): void;
    newBid(): string;
    featureOf(bid: string): string | null;
    /** The viewer, and whether they answer for the tree. A contributor may
     *  resolve only a thread they started and may not hand off. The applier
     *  refuses the rest, and a button whose refusal reloads the card is worse
     *  than no button. */
    me?(): { actor: string; decides: boolean };
}

/** How wide a thread is beside the text, and the gap between them. */
const WIDTH = 240, GAP = 48;

/** Which side of its words a card over the page opens on, in the page's
 *  coordinates: under them when it fits in the view, over them when only that
 *  fits, else under. The caller decides once, when the card opens, and keeps
 *  that side while it stays open, so a keystroke, an adoption or a scroll never
 *  flips it; near the bottom edge it no longer opens below the fold. */
export function popAbove(top: number, bottom: number, h: number, view: { top: number; bottom: number }): boolean {
    return bottom + 6 + h > view.bottom && top - 6 - h >= view.top;
}

/** The card's top on the side chosen. */
export const popTop = (top: number, bottom: number, h: number, above: boolean): number => above ? top - 6 - h : bottom + 6;

/** The margin: one card per open thread, hung beside its anchor's line. */
export class Margin {
    readonly el: HTMLElement;
    private threads: Thread[] = [];
    private draft: { anchor: string; anchorText: string; start: unknown; end: unknown } | null = null;
    /** The thread opened from its words, or focused. */
    private active: string | null = null;
    /** For each card open over the page, the side it opened on (`popAbove`). */
    private readonly above = new Map<string, boolean>();
    private frame = 0;

    constructor(private readonly page: HTMLElement, private readonly view: () => EditorView | null, private readonly host: MarginHost) {
        this.el = document.createElement('aside');
        this.el.className = 'codoc-margin';
        page.append(this.el);
        window.addEventListener('resize', () => this.layout());
        // Clicking commented words opens their thread; clicking elsewhere on the page closes it.
        page.addEventListener('mousedown', ev => {
            const t = ev.target as HTMLElement | null;
            if (t?.closest?.('.codoc-card')) return;
            const words = t?.closest?.('[data-comment]') as HTMLElement | null;
            this.open(words?.dataset.comment || null);
        });
    }

    update(proj: Projection): void {
        this.threads = threadsOf(proj).filter(t => t.status === 'open');
        if (this.active && !this.threads.some(t => t.id === this.active)) this.active = null;
        this.render();
    }

    /** Start a thread on the current selection (the app passes the anchor refs). */
    compose(anchor: string, anchorText: string, start: unknown, end: unknown): void {
        this.draft = { anchor, anchorText, start, end };
        this.active = null;
        this.render();
        // Place the card before focusing it, and focus without scrolling: a
        // field focused where it was first put (the top of the page) would
        // take the reader's view there.
        this.place();
        (this.el.querySelector('.codoc-card.is-draft textarea') as HTMLTextAreaElement | null)?.focus({ preventScroll: true });
    }

    /** Open a thread (or none), as clicking its words does. */
    open(id: string | null): void {
        if (id === this.active) return;
        this.active = id;
        for (const [key, held] of this.cards) held.el.classList.toggle('is-active', key === id);
        this.light();
        this.layout();
    }

    /** One element per thread, kept across updates and keyed by its id. Only a
     *  card whose thread changed is rebuilt. A card that is never replaced
     *  keeps what its reader typed into it, the focus and the caret, none of
     *  which survive a rebuild because a textarea's value lives only in the DOM. */
    private cards = new Map<string, { el: HTMLElement; key: string }>();

    /** Who the cards were drawn for: a message by the viewer reads "you". */
    private drawnFor = '';

    private render(): void {
        const me = this.host.me?.().actor ?? '';
        if (me !== this.drawnFor) {
            this.drawnFor = me;
            for (const [id, held] of this.cards) if (id !== 'draft') { held.el.remove(); this.cards.delete(id); }
        }
        const want = new Map<string, Thread | null>();
        if (this.draft) want.set('draft', null);
        for (const t of this.threads) want.set(t.id, t);
        for (const [id, held] of this.cards) {
            if (!want.has(id)) { held.el.remove(); this.cards.delete(id); }
        }
        for (const [id, t] of want) {
            const key = id === 'draft' ? `draft:${this.draft?.anchor}:${this.draft?.anchorText}` : threadKey(t!);
            const held = this.cards.get(id);
            if (held && held.key === key) { this.el.append(held.el); continue; }   // append = move into order
            const el = this.card(t, t ? null : this.draft);
            el.classList.toggle('is-active', id === this.active);
            held?.el.replaceWith(el);
            if (!held) this.el.append(el);
            this.cards.set(id, { el, key });
        }
        this.light();
        this.layout();
    }

    private card(t: Thread | null, draft: Margin['draft']): HTMLElement {
        const anchor = t?.anchor ?? draft!.anchor;
        const card = document.createElement('div');
        card.className = `codoc-card${t ? '' : ' is-draft'}${t?.scope === 'note' ? ' is-note' : ''}`;
        card.dataset.anchor = anchor;
        if (t) card.dataset.thread = t.id;
        const me = this.host.me?.() ?? { actor: '', decides: true };
        const msgs = t?.messages ?? [];
        for (const m of msgs) {
            const row = document.createElement('div');
            row.className = 'codoc-card-msg';
            const name = document.createElement('span');
            name.className = 'codoc-card-who';
            name.textContent = m.actor ? who(m.actor, me.actor) : '…';
            const body = document.createElement('div');
            body.className = 'codoc-card-body';
            body.textContent = m.body;
            row.append(name, body);
            card.append(row);
        }
        if (msgs.length > 1) {
            const more = document.createElement('div');
            more.className = 'codoc-card-more';
            more.textContent = msgs.length === 2 ? '1 reply' : `${msgs.length - 1} replies`;
            card.append(more);
        }
        const ta = document.createElement('textarea');
        ta.className = 'codoc-card-input';
        ta.placeholder = t ? 'Reply' : 'Comment';
        ta.rows = 1;
        card.append(ta);
        const actions = document.createElement('div');
        actions.className = 'codoc-card-actions';
        const post = (scope: Thread['scope']) => {
            const body = ta.value.trim();
            if (!body) return;
            if (t) this.host.submit(replyOps(t, this.host.newBid(), body));
            else { const d = draft!; this.host.submit(newThreadOps(this.host.newBid(), d.anchor, d.anchorText, body, scope === 'both' ? 'both' : 'code', d.start, d.end)); this.draft = null; }
            ta.value = '';
            this.render();
        };
        // Enter sends; Shift-Enter is a new line; Escape puts the thread away.
        ta.addEventListener('keydown', ev => {
            if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); post(t?.scope ?? 'code'); }
            else if (ev.key === 'Escape') { ev.preventDefault(); if (!t) { this.draft = null; this.render(); } else this.open(null); this.view()?.dom.focus({ preventScroll: true }); }
        });
        if (t) {
            btn(actions, 'Reply', () => post(t.scope));
            if (me.decides || t.messages.find(m => m.bid === t.first)?.actor === me.actor) {
                btn(actions, 'Resolve', () => { this.host.submit(resolveOps(t)); });
            }
            if (me.decides && t.scope !== 'note') btn(actions, 'Hand off', () => this.host.build(t), 'codoc-btn-human', 'Ask the agent to act on this thread');
            card.append(actions);
        } else {
            // What the agent may change for this request: the code, or the code and the description.
            const scope = document.createElement('label');
            scope.className = 'codoc-scope';
            const both = document.createElement('input');
            both.type = 'checkbox';
            scope.append(both, 'Also update the prose');
            btn(actions, 'Comment', () => post(both.checked ? 'both' : 'code'), 'codoc-btn-human');
            btn(actions, 'Cancel', () => { this.draft = null; this.render(); });
            card.append(scope, actions);
            ta.addEventListener('keydown', ev => {
                if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && both.checked) { ev.stopImmediatePropagation(); ev.preventDefault(); post('both'); }
            }, { capture: true });
        }
        if (t) card.addEventListener('focusin', () => this.open(t.id));
        card.addEventListener('mouseenter', () => this.light(anchor));
        card.addEventListener('mouseleave', () => this.light());
        return card;
    }

    /** The anchored words of the open thread, or of the one under the pointer, read stronger. */
    private light(hover?: string): void {
        const dom = this.view()?.dom;
        if (!dom) return;
        const ids = new Set([this.active, ...(hover ? this.threads.filter(t => t.anchor === hover).map(t => t.id) : [])]);
        dom.querySelectorAll('[data-comment]').forEach(e => e.classList.toggle('is-active', ids.has((e as HTMLElement).dataset.comment ?? '')));
    }

    /** Hang each thread beside its words, stacking the ones that would overlap,
     *  or, when the page has no room beside the text, show the open one under
     *  its words. Runs on every change to the page, in the next frame, so a
     *  thread stays with its line while anyone types above it. */
    layout(): void {
        if (this.frame) return;
        this.frame = requestAnimationFrame(() => { this.frame = 0; this.place(); });
    }

    private place(): void {
        const v = this.view();
        if (!v) return;
        const box = this.page.getBoundingClientRect();
        const ox = box.left - this.page.scrollLeft, oy = box.top - this.page.scrollTop;
        const column = v.dom.getBoundingClientRect();
        const room = box.right - column.right >= WIDTH + GAP + 16;
        const left = column.right - ox + GAP;
        let floor = 0;
        const seen = new Set<string>();
        for (const card of Array.from(this.el.children) as HTMLElement[]) {
            const id = card.dataset.thread ?? '';
            // Any mark inside a comment's words (bold, a link, a citation) cuts
            // them into spans: the card answers to all of them, first to last.
            const spans = id ? Array.from(v.dom.querySelectorAll(`[data-comment=${attr(id)}]`)) : [];
            const anchor = v.dom.querySelector(`[data-bid=${attr(card.dataset.anchor ?? '')}]`);
            const rects = (spans.length ? spans : anchor ? [anchor] : []).map(e => e.getBoundingClientRect());
            const r = rects.length ? { top: Math.min(...rects.map(x => x.top)), bottom: Math.max(...rects.map(x => x.bottom)) } : null;
            const key = id || `draft:${card.dataset.anchor ?? ''}`;
            seen.add(key);
            const pop = !room;
            const shown = room || card.classList.contains('is-draft') || id === this.active;
            card.hidden = !shown;
            card.classList.toggle('is-pop', pop);
            if (!shown || !pop) this.above.delete(key);
            if (!shown) continue;
            if (pop) {
                card.style.left = `${Math.max(column.left - ox, 8)}px`;
                if (r) {
                    const t = r.top - oy, b = r.bottom - oy, h = card.offsetHeight;
                    let up = this.above.get(key);
                    if (up === undefined) this.above.set(key, up = popAbove(t, b, h, { top: box.top - oy, bottom: box.bottom - oy }));
                    card.style.top = `${popTop(t, b, h, up)}px`;
                } else card.style.top = `${floor + 6}px`;
                continue;
            }
            const y = Math.max(r ? r.top - oy : floor, floor);
            card.style.left = `${left}px`;
            card.style.top = `${y}px`;
            floor = y + card.offsetHeight + 16;
        }
        // A thread that went away (resolved, deleted) takes its side with it.
        for (const key of [...this.above.keys()]) if (!seen.has(key)) this.above.delete(key);
    }
}

function btn(parent: HTMLElement, label: string, onClick: () => void, cls = '', title = ''): void {
    const b = document.createElement('button');
    b.className = `codoc-btn ${cls}`.trim();
    b.textContent = label;
    if (title) b.title = title;
    b.addEventListener('click', onClick);
    parent.append(b);
}
