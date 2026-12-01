// The overview ruler (a tick per block holding something to look at, from the same claims
// the paints read) and the ladder (heading marks on the left edge while the outline is hidden).
// Both measure the page, so they lay out after a pause, never per keystroke.
import { attr } from '../calc/ids';
import type { Projection } from '../calc/projection';

type Tick = 'you' | 'them' | 'plan' | 'code' | 'note';

/** Which tick wins where kinds share a place: what asks for a decision first. */
const ORDER: Tick[] = ['plan', 'you', 'note', 'them', 'code'];

const LABEL: Record<Tick, string> = {
    you: 'your edits', them: 'a teammate’s edits', plan: 'a proposal', code: 'changed by the code', note: 'a comment',
};

export function ticksOf(proj: Projection, viewer: string, notes: Iterable<string>): Map<string, Set<Tick>> {
    const out = new Map<string, Set<Tick>>();
    const add = (bid: string, t: Tick) => { const s = out.get(bid); if (s) s.add(t); else out.set(bid, new Set([t])); };
    for (const cs of Object.values(proj.claims)) {
        for (const c of cs) {
            if (!c.path) continue;   // a removed block
            add(c.bid, c.channel === 'plan' ? 'plan' : c.channel === 'code' ? 'code' : c.actor === viewer ? 'you' : 'them');
        }
    }
    for (const bid of notes) add(bid, 'note');
    return out;
}

export class Ruler {
    readonly el: HTMLElement;
    private ticks = new Map<string, Set<Tick>>();
    private timer: number | undefined;

    constructor(host: HTMLElement, private readonly page: HTMLElement, private readonly title: (bid: string) => string) {
        this.el = document.createElement('div');
        this.el.className = 'codoc-ruler';
        this.el.setAttribute('aria-hidden', 'true');
        host.append(this.el);
        window.addEventListener('resize', () => this.later(100));
    }

    set(ticks: Map<string, Set<Tick>>): void {
        this.ticks = ticks;
        this.later(0);
    }

    later(ms = 400): void {
        if (this.timer !== undefined) window.clearTimeout(this.timer);
        this.timer = window.setTimeout(() => { this.timer = undefined; this.layout(); }, ms);
    }

    private layout(): void {
        const total = this.page.scrollHeight;
        const h = this.el.clientHeight;
        if (!total || !h) return;
        const top0 = this.page.getBoundingClientRect().top - this.page.scrollTop;
        // One tick per kind per 4px band, so forty marked items are one mark, not a smear.
        const seen = new Set<string>();
        const marks: HTMLElement[] = [];
        for (const [bid, kinds] of this.ticks) {
            const dom = this.page.querySelector(`[data-bid=${attr(bid)}]`) as HTMLElement | null;
            if (!dom) continue;
            const y = Math.round(((dom.getBoundingClientRect().top - top0) / total) * h);
            const kind = ORDER.find(k => kinds.has(k))!;
            const key = `${kind}:${Math.round(y / 4)}`;
            if (seen.has(key)) continue;
            seen.add(key);
            const m = document.createElement('button');
            m.className = `codoc-tick codoc-tick-${kind}`;
            m.style.top = `${Math.min(Math.max(y, 0), h - 3)}px`;
            m.tabIndex = -1;
            m.title = `${this.title(bid)} · ${[...kinds].map(k => LABEL[k]).join(', ')}`;
            m.addEventListener('click', () => dom.scrollIntoView({ block: 'center' }));
            marks.push(m);
        }
        this.el.replaceChildren(...marks);
    }
}

interface Rung { fid: string; title: string; depth: number }

/** A rung per top heading (and second-level ones when there are 40 or fewer). */
export class Ladder {
    readonly el: HTMLElement;
    private rungs: Rung[] = [];
    private timer: number | undefined;
    /** The rung being read, and what it was found from, to find it again when headings change. */
    private here: string | null = null;
    private asked: { fid: string | null; parents: (fid: string) => string | null } | null = null;

    constructor(host: HTMLElement, private readonly page: HTMLElement, private readonly go: (fid: string) => void) {
        this.el = document.createElement('div');
        this.el.className = 'codoc-ladder';
        host.append(this.el);
        window.addEventListener('resize', () => this.later(100));
    }

    set(rungs: Rung[]): void {
        const deep = rungs.filter(r => r.depth <= 1).length <= 40 ? 1 : 0;
        const next = rungs.filter(r => r.depth <= deep);
        if (next.length === this.rungs.length && next.every((r, i) => r.fid === this.rungs[i].fid && r.title === this.rungs[i].title)) return;
        this.rungs = next;
        if (this.asked) this.mark(this.asked.fid, this.asked.parents);
        this.later(0);
    }

    later(ms = 400): void {
        if (this.timer !== undefined) window.clearTimeout(this.timer);
        this.timer = window.setTimeout(() => { this.timer = undefined; this.layout(); }, ms);
    }

    /** Mark the nearest rung at or above `fid` as being read. */
    mark(fid: string | null, parents: (fid: string) => string | null): void {
        this.asked = { fid, parents };
        const on = new Set(this.rungs.map(r => r.fid));
        let at = fid;
        while (at && !on.has(at)) at = parents(at);
        this.here = at;
        for (const e of Array.from(this.el.children) as HTMLElement[]) e.classList.toggle('is-here', e.dataset.fid === at);
    }

    private layout(): void {
        const total = this.page.scrollHeight;
        const h = this.el.clientHeight;
        if (!total || !h) return;
        const top0 = this.page.getBoundingClientRect().top - this.page.scrollTop;
        let floor = -4;
        const marks: HTMLElement[] = [];
        for (const r of this.rungs) {
            const dom = this.page.querySelector(`[data-bid=${attr(r.fid)}]`) as HTMLElement | null;
            if (!dom) continue;
            // Rungs never touch: one too close to the last moves down.
            const y = Math.max(Math.round(((dom.getBoundingClientRect().top - top0) / total) * h), floor + 5);
            floor = y;
            const m = document.createElement('button');
            m.className = `codoc-rung codoc-rung-${r.depth}${r.fid === this.here ? ' is-here' : ''}`;
            m.style.top = `${Math.min(y, h - 2)}px`;
            m.tabIndex = -1;
            m.dataset.fid = r.fid;
            m.dataset.tip = r.title;
            m.setAttribute('aria-label', r.title);
            m.addEventListener('click', () => this.go(r.fid));
            marks.push(m);
        }
        this.el.replaceChildren(...marks);
    }
}
