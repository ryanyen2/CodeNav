// History: a band under the bar over the history window, and a read-only page as it read at
// the chosen op. It never touches the live editor, which would record past text as an edit.
// Every part of the band has a fixed width, so nothing moves under a dragged handle.
import { SOURCE, textPaths, type Projection } from '../calc/projection';
import { shapeAt, textAt, wordDiff, type HistoryWindow } from '../calc/window';
import { who } from '../calc/claims';
import { icon } from './icons';

/** What an op did, as a person would say it. */
const VERB: Record<string, string> = {
    'text.insert': 'wrote', 'text.delete': 'deleted', 'text.restore': 'restored', 'text.mark': 'formatted',
    'block.add': 'added a block', 'block.split': 'split a block', 'block.merge': 'joined two blocks', 'block.move': 'moved',
    'block.delete': 'removed a block', 'block.restore': 'restored a block', 'block.set': 'changed a block',
    'plan.open': 'proposed', 'plan.accept': 'accepted a proposal', 'plan.reject': 'rejected a proposal', 'plan.reopen': 'reopened a proposal',
    'feature.handoff': 'handed off', 'feature.realized': 'finished a build',
    'bind.attach': 'linked code', 'bind.detach': 'unlinked code', 'bind.refresh': 'saw the code change',
};

function dateOf(at: string): Date {
    const ms = Number(at.split(/[.:-]/)[0]);
    const d = new Date(ms > 1e12 ? ms : ms * 1000);
    return Number.isNaN(d.getTime()) ? new Date(at) : d;
}

/** A time of day, with the date when it is not today. */
function when(at: string): string {
    const d = dateOf(at);
    if (Number.isNaN(d.getTime())) return at.slice(0, 16);
    const today = new Date().toDateString() === d.toDateString();
    return today ? d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
        : d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

const RUN_GAP_MS = 2 * 60 * 1000;

/** The window's ops as `[first, last]` runs: one writer, no pause of `RUN_GAP_MS`. */
export function runsOf(ops: ReadonlyArray<{ actor: string; at: string }>): Array<[number, number]> {
    const out: Array<[number, number]> = [];
    ops.forEach((o, i) => {
        const prev = ops[i - 1];
        const joins = prev && prev.actor === o.actor && Math.abs(dateOf(o.at).getTime() - dateOf(prev.at).getTime()) < RUN_GAP_MS;
        if (joins) out[out.length - 1][1] = i;
        else out.push([i, i]);
    });
    return out;
}

const cap = (t: string) => t.charAt(0).toUpperCase() + t.slice(1);

export class Timeline {
    readonly bar: HTMLElement;
    readonly past: HTMLElement;
    private readonly range: HTMLInputElement;
    private readonly what: HTMLElement;
    private readonly ago: HTMLElement;
    private readonly start: HTMLElement;
    private readonly stops: HTMLElement;
    private readonly now: HTMLButtonElement;
    private window: HistoryWindow | null = null;
    private proj: Projection | null = null;
    private runs: Array<[number, number]> = [];

    constructor(private readonly page: HTMLElement, private readonly editorDom: () => HTMLElement | null,
                private readonly viewer: () => string = () => '', private readonly titleOf: (bid: string) => string | null = () => null) {
        const el = (tag: string, cls: string) => { const e = document.createElement(tag); e.className = cls; return e; };
        this.bar = el('div', 'codoc-timeline');
        this.bar.hidden = true;
        const caption = el('div', 'codoc-tl-caption');
        this.what = el('span', 'codoc-tl-what');
        this.ago = el('span', 'codoc-tl-ago');
        caption.append(this.what, this.ago);
        const track = el('div', 'codoc-tl-track');
        this.start = el('span', 'codoc-tl-start');
        const rail = el('div', 'codoc-tl-rail');
        this.stops = el('div', 'codoc-tl-stops');
        this.range = document.createElement('input');
        this.range.type = 'range';
        this.range.min = '0';
        this.range.className = 'codoc-tl-range';
        this.range.setAttribute('aria-label', 'Go back to an earlier version');
        rail.append(this.stops, this.range);
        this.now = document.createElement('button');
        this.now.className = 'codoc-btn codoc-tl-now';
        this.now.innerHTML = icon('arrow-right-to-line', 14);
        this.now.append('Now');
        this.now.title = 'Back to the page as it is now (End)';
        this.now.addEventListener('click', () => this.go(this.window?.ops.length ?? 0, true));
        track.append(this.start, rail, this.now);
        this.bar.append(caption, track);
        this.past = el('div', 'codoc-past');
        this.past.hidden = true;
        page.before(this.bar);
        page.append(this.past);
        this.range.addEventListener('input', () => this.show(Number(this.range.value)));
        this.range.addEventListener('change', () => this.reveal());
        this.range.addEventListener('keydown', ev => {
            const n = this.window?.ops.length ?? 0, p = Number(this.range.value);
            if (ev.key === 'Escape') { ev.preventDefault(); this.go(n, true); }
            else if (ev.shiftKey && (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight')) {
                // A run at a time: back to this run's start (or the one before), on to the next's.
                ev.preventDefault();
                const i = this.runs.findIndex(([a, b]) => p >= a && p <= b);
                const target = ev.key === 'ArrowLeft'
                    ? (i < 0 ? this.runs.at(-1)?.[0] ?? 0 : p > this.runs[i][0] ? this.runs[i][0] : this.runs[Math.max(0, i - 1)][0])
                    : (i < 0 || i + 1 >= this.runs.length ? n : this.runs[i + 1][0]);
                this.go(target, true);
            }
        });
    }

    setWindow(w: HistoryWindow, proj: Projection): void {
        // The window slides, so the handle holds an op id: stay at now, or find that op again
        // (back to now once it slid out).
        const at = Number(this.range.value);
        const was = this.window;
        const pinned = was && at < was.ops.length ? was.ops[at].id : null;
        this.window = w;
        this.proj = proj;
        this.range.max = String(w.ops.length);
        this.runs = runsOf(w.ops);
        const found = pinned === null ? -1 : w.ops.findIndex(o => o.id === pinned);
        const p = pinned === null || found < 0 ? w.ops.length : found;
        this.range.value = String(p);
        this.start.textContent = w.ops.length ? when(w.ops[0].at) : '';
        this.drawStops();
        if (!this.bar.hidden || p >= w.ops.length) this.show(p);
    }

    toggle(on: boolean): void {
        this.bar.hidden = !on;
        if (!on) this.go(this.window?.ops.length ?? 0, false);
    }

    private go(p: number, reveal: boolean): void {
        this.range.value = String(p);
        this.show(p);
        if (reveal) this.reveal();
    }

    /** A segment per run (darker past the handle) and a taller tick where a day begins. */
    private drawStops(): void {
        const w = this.window;
        if (!w) return;
        const n = Math.max(1, w.ops.length);
        const p = Number(this.range.value);
        const pct = (i: number) => `${(i / n) * 100}%`;
        const parts: HTMLElement[] = [];
        for (const [a, b] of this.runs) {
            const seg = document.createElement('span');
            seg.className = `codoc-tl-run${a > p ? ' is-after' : ''}`;
            seg.style.left = pct(a);
            seg.style.width = `calc(${((b - a + 1) / n) * 100}% - 2px)`;
            seg.title = `${cap(who(w.ops[a].actor, this.viewer()))} · ${b - a + 1} change${b > a ? 's' : ''} · ${when(w.ops[a].at)}`;
            parts.push(seg);
        }
        let lastDay = '', lastLabel = -1;
        w.ops.forEach((o, i) => {
            const d = dateOf(o.at), day = d.toDateString();
            if (i && day !== lastDay) {
                const tick = document.createElement('span');
                tick.className = 'codoc-tl-day';
                tick.style.left = pct(i);
                if (i / n - lastLabel > 0.08) { tick.textContent = d.toLocaleDateString([], { weekday: 'short' }); lastLabel = i / n; }
                parts.push(tick);
            }
            lastDay = day;
        });
        this.stops.replaceChildren(...parts);
    }

    /** The first block in view and where it sits, to keep it there. */
    private anchor(): { bid: string; top: number } | null {
        const box = this.page.getBoundingClientRect();
        for (const e of Array.from(this.page.querySelectorAll('[data-bid]')) as HTMLElement[]) {
            if (e.closest('[hidden]')) continue;
            const r = e.getBoundingClientRect();
            if (r.bottom > box.top) return { bid: e.dataset.bid!, top: r.top - box.top };
        }
        return null;
    }

    private keep(a: { bid: string; top: number } | null): void {
        if (!a) return;
        const e = Array.from(this.page.querySelectorAll(`[data-bid="${a.bid}"]`)).find(x => !x.closest('[hidden]')) as HTMLElement | undefined;
        if (e) this.page.scrollTop += e.getBoundingClientRect().top - this.page.getBoundingClientRect().top - a.top;
    }

    /** Scroll the change a third of the way down the page when it is out of view. */
    private reveal(): void {
        if (this.past.hidden) return;
        // The changed words; else (a move, a kind) the first block the op names.
        const op = this.window?.ops[Number(this.range.value)];
        const e = (this.past.querySelector('ins, del')?.closest('[data-bid]')
            ?? Object.keys(op?.blocks ?? {}).map(b => this.past.querySelector(`[data-bid="${b}"]`)).find(Boolean)) as HTMLElement | null | undefined;
        if (!e) return;
        const box = this.page.getBoundingClientRect(), r = e.getBoundingClientRect();
        if (r.top >= box.top && r.bottom <= box.bottom) return;
        this.page.scrollTop += r.top - box.top - this.page.clientHeight / 3;
    }

    /** Position `p` = after the p-th op of the window; `p == ops.length` is now. */
    private show(p: number): void {
        const w = this.window, proj = this.proj, dom = this.editorDom();
        if (!w || !proj || !dom) return;
        const held = this.anchor();
        const n = w.ops.length;
        this.drawStops();
        this.now.disabled = p >= n;
        if (p >= n) {
            this.past.hidden = true;
            this.page.classList.remove('is-past');
            dom.hidden = false;
            this.what.textContent = 'Now';
            this.ago.textContent = n ? `${n} change${n === 1 ? '' : 's'} since ${when(w.ops[0].at)}` : '';
            this.range.setAttribute('aria-valuetext', 'Now');
            this.keep(held);
            return;
        }
        const e = w.ops[p];
        const title = Object.keys(e.blocks).map(b => this.titleOf(b)).find(Boolean);
        this.what.textContent = `${cap(who(e.actor, this.viewer()))} ${VERB[e.kind] ?? 'changed this'}${title ? ` in ${title}` : ''}`;
        this.ago.textContent = `${when(e.at)} · ${n - p} change${n - p === 1 ? '' : 's'} ago`;
        this.range.setAttribute('aria-valuetext', `${this.what.textContent}, ${this.ago.textContent}`);
        this.past.replaceChildren();
        // The live blocks, plus any the window names that have since gone.
        const live = new Map(proj.blocks.filter(b => b.kind !== 'comment').map(b => [b.id, b]));
        const gone = new Set<string>();
        for (const entry of w.ops) for (const bid of Object.keys(entry.blocks)) if (!live.has(bid)) gone.add(bid);
        const shape = shapeAt(w, p);
        const rankOf = (id: string) => shape.rank.get(id) ?? live.get(id)?.rank ?? id;
        // Ranks compare by code point; `localeCompare` would put 'a' before 'V'.
        const order = [...live.keys(), ...gone].sort((a, b2) => (rankOf(a) < rankOf(b2) ? -1 : rankOf(a) > rankOf(b2) ? 1 : 0));
        let num = 0;
        for (const bid of order) {
            if (shape.dead.has(bid)) continue;
            const was = shape.shape.get(bid);
            const b = live.get(bid) ?? { id: bid, kind: was?.kind ?? 'paragraph', level: was?.level ?? 0,
                                         rank: '', head: 0, fields: {} };
            const path = textPaths(b)[0] ?? 'text';
            const f = b.fields[path] as { text?: string } | undefined;
            const now = textAt(w, bid, path, p, f?.text ?? '');
            if (now === null) continue;
            const kind = was?.kind ?? b.kind;
            const level = was?.level ?? b.level;
            const el = document.createElement(kind === 'heading' ? 'div' : 'p');
            el.dataset.bid = bid;
            num = kind === 'numbered' ? num + 1 : 0;
            if (kind === 'heading') el.className = `codoc-heading codoc-h${level}`;
            else if (kind === 'bullet' || kind === 'numbered') {
                el.className = `codoc-item codoc-${kind}`;
                el.style.setProperty('--codoc-level', String(Math.max(1, level)));
                if (kind === 'numbered') el.dataset.n = `${num}.`;
            } else if (SOURCE.has(kind)) el.className = 'codoc-source';
            else el.className = 'codoc-paragraph';
            if (!live.has(bid)) el.classList.add('codoc-past-gone');
            if (bid in e.blocks) {
                const before = (p > 0 && shapeAt(w, p - 1).dead.has(bid)) ? '' : (textAt(w, bid, path, p - 1, f?.text ?? '') ?? '');
                for (const [k, t] of wordDiff(before, now)) {
                    const span = document.createElement(k === 'eq' ? 'span' : k);
                    span.textContent = t;
                    el.append(span);
                }
            } else {
                el.textContent = now;
            }
            this.past.append(el);
        }
        dom.hidden = true;
        this.past.hidden = false;
        this.page.classList.add('is-past');
        this.keep(held);
    }
}
