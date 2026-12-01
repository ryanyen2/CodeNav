// Ops on their way to the daemon, batched `SETTLE_MS` after the last one, and which blocks
// the page holds while they travel (docs/concurrency.md, "The editor's side"). A held block
// is one the page knows more about than the projection; adoption leaves it alone.
import type { Node as PMNode } from '@tiptap/pm/model';
import type { Transaction } from '@tiptap/pm/state';

import { newBatch, newCid } from '../calc/ids';
import { inFrontier, type Ack, type OpBody, type Submission } from '../calc/projection';
import { Recorder, reconcile } from '../calc/recorder';
import type { Shadow } from '../calc/shadow';
import type { CardFields } from './card';
import { GESTURE_CIDS, MOVED, RECORDED } from './commands';

const SETTLE_MS = 350;

export class Outbox {
    private readonly unacked = new Map<string, Set<string>>();
    /** Block → the newest op the daemon applied for it. */
    private readonly lastOp = new Map<string, string>();
    private pending: Submission[] = [];
    private batch = newBatch();
    private timer: number | undefined;
    private readonly recorder: Recorder;
    /** Blocks an IME composition changed, recorded once it settles: the browser rewrites the
     *  composed text on every keystroke (n, ni, 你). */
    private readonly composed = new Set<string>();
    /** Blocks with a refused op, to be re-read from the projection. */
    private readonly stale = new Set<string>();
    /** Ops the daemon applied for this page that no adopted projection covers yet. */
    readonly applied = new Set<string>();
    /** Blocks a gesture of this page moved, while held: they keep the page's place. */
    private readonly moved = new Set<string>();
    /** Block → its newest op that changed words: the client id, and the op once applied. */
    private readonly wrote = new Map<string, { cid: string; op?: string }>();

    constructor(private readonly shadows: Map<string, Shadow>,
                private readonly submit: (subs: Submission[]) => void,
                private readonly cards: CardFields = new Map()) {
        this.recorder = new Recorder(shadows, newCid);
    }

    /** Queue the ops of a transaction the page applied. */
    record(tr: Transaction, composing = false): void {
        const tagged = tr.getMeta(RECORDED) as OpBody[] | undefined;
        if (tagged) {
            // Empty: adoption or the NFC fix-up, tagged only to pass the guard; holding would wait forever.
            if (!tagged.length) return;
            const moved = (tr.getMeta(MOVED) as string[] | undefined) ?? [];
            for (const bid of moved) this.moved.add(bid);
            this.queue(tagged, (tr.getMeta(GESTURE_CIDS) as string[]) ?? [], [...bornOrGone(tr), ...moved]);
            return;
        }
        if (!tr.docChanged) return;
        if (composing || this.composed.size) {
            // Some browsers deliver the committed text after `compositionend`.
            for (const bid of this.touched(tr, tr.steps.map((_s, i) => i))) this.composed.add(bid);
            return;
        }
        const rec = this.recorder.record(tr.steps, tr.docs);
        if (rec.unhandled.length) {
            // Fallback: compare each block the unhandled steps touched with its shadow.
            const r = this.reconcileAll(tr.doc, this.touched(tr, rec.unhandled.map(s => tr.steps.indexOf(s))));
            rec.ops.push(...r.ops);
            rec.cids.push(...r.cids);
        }
        this.queue(rec.ops, rec.cids);
    }

    /** Record what a finished composition left in each block it touched. */
    settle(doc: PMNode): void {
        if (!this.composed.size) return;
        const r = this.reconcileAll(doc, this.composed);
        this.composed.clear();
        if (r.ops.length) this.queue(r.ops, r.cids);
    }

    /** The shadowed blocks the steps at `indices` changed, in the transaction's final doc. */
    private touched(tr: Transaction, indices: number[]): Set<string> {
        const out = new Set<string>();
        for (const i of indices) {
            const rest = tr.mapping.slice(i + 1);
            tr.steps[i].getMap().forEach((_a, _b, fromB, toB) => {
                const from = rest.map(fromB, -1), to = rest.map(toB, 1);
                tr.doc.nodesBetween(Math.max(0, from - 1), Math.min(tr.doc.content.size, to + 1), (n, _pos, parent) => {
                    if (parent === tr.doc && n.attrs.bid && this.shadows.has(n.attrs.bid)) out.add(n.attrs.bid);
                    return false;
                });
            });
        }
        return out;
    }

    private reconcileAll(doc: PMNode, bids: Iterable<string>): { ops: OpBody[]; cids: string[] } {
        const out = { ops: [] as OpBody[], cids: [] as string[] };
        for (const bid of bids) {
            let node: PMNode | null = null;
            doc.forEach(n => { if (n.attrs.bid === bid) node = n; });
            const shadow = this.shadows.get(bid);
            if (!node || !shadow) continue;
            const r = reconcile(node, shadow, newCid);
            out.ops.push(...r.ops);
            out.cids.push(...r.cids);
        }
        return out;
    }

    private queue(ops: OpBody[], cids: string[], holds: string[] = []): void {
        let ci = 0;
        let first = '';
        const hold = (bid: unknown, cid: string) => {
            if (typeof bid !== 'string' || !bid) return;
            this.unacked.set(bid, (this.unacked.get(bid) ?? new Set()).add(cid));
        };
        for (const op of ops) {
            const cid = op.kind === 'text.insert' ? (cids[ci++] ?? newCid()) : newCid();
            first ||= cid;
            // Every block the op names: a merge's dying block, a split's new one.
            for (const bid of [op.target.bid, op.target.into, op.target.fid, op.payload?.new]) hold(bid, cid);
            if (writes(op) && typeof op.target.bid === 'string') this.wrote.set(op.target.bid, { cid });
            this.pending.push({ cid, batch: this.batch, ...op });
        }
        for (const bid of holds) hold(bid, first || newCid());
        if (this.timer) window.clearTimeout(this.timer);
        this.timer = window.setTimeout(() => this.flush(), SETTLE_MS);
    }

    flush(): void {
        if (this.timer) { window.clearTimeout(this.timer); this.timer = undefined; }
        if (!this.pending.length) return;
        this.submit(this.pending);
        this.pending = [];
        this.batch = newBatch();
    }

    /** Take the daemon's answers: resolve provisional refs; return refused blocks and why. */
    ack(acks: Ack[]): Map<string, string> {
        const refused = new Map<string, string>();
        for (const a of acks) {
            const waiting: string[] = [];
            for (const [bid, set] of this.unacked) {
                if (set.delete(a.cid)) {
                    waiting.push(bid);
                    if (a.conflict) { refused.set(bid, a.conflict); this.stale.add(bid); }
                    if (set.size === 0) this.unacked.delete(bid);
                }
            }
            for (const [bid, w] of this.wrote) {
                if (w.cid !== a.cid) continue;
                if (a.op && !a.conflict) w.op = a.op;
                else this.wrote.delete(bid);
            }
            if (a.op && !a.conflict) {
                this.applied.add(a.op);
                for (const bid of waiting) {
                    this.shadows.get(bid)?.resolve(a.cid, a.op);
                    for (const sh of this.cards.get(bid)?.shadows.values() ?? []) sh.resolve(a.cid, a.op);
                    this.lastOp.set(bid, a.op);
                }
            }
        }
        return refused;
    }

    private composing(): Set<string> {
        const out = new Set<string>(this.composed);
        for (const [bid, card] of this.cards) if (card.composing) out.add(bid);
        return out;
    }

    /** The blocks a projection with this frontier must leave alone. */
    held(frontier: Record<string, number>): Set<string> {
        const out = this.composing();
        for (const bid of new Set([...this.unacked.keys(), ...this.lastOp.keys()])) {
            const op = this.lastOp.get(bid);
            if ((this.unacked.get(bid)?.size ?? 0) > 0 || (op !== undefined && !inFrontier(op, frontier))) out.add(bid);
        }
        return out;
    }

    /** Of the `held` blocks, the ones the page moved; others are forgotten. */
    placed(held: ReadonlySet<string>): Set<string> {
        for (const bid of this.moved) if (!held.has(bid)) this.moved.delete(bid);
        return new Set(this.moved);
    }

    /** Blocks with words of the page's own this frontier does not show, so their feature is
     *  `edited` at once. A move, split or change of kind is layout, not writing. */
    writing(frontier: Record<string, number>): Set<string> {
        const out = this.composing();
        for (const [bid, w] of this.wrote) if (!w.op || !inFrontier(w.op, frontier)) out.add(bid);
        return out;
    }

    /** Refused blocks this frontier may now replace (none of their ops in flight), each once:
     *  re-reading earlier would drop the words their other ops carry. */
    reloadable(frontier: Record<string, number>): Set<string> {
        const held = this.held(frontier);
        const out = new Set([...this.stale].filter(bid => !held.has(bid)));
        for (const bid of out) this.stale.delete(bid);
        return out;
    }

    /** A projection with this frontier was adopted; its runs now cover these ops. */
    covered(frontier: Record<string, number>): void {
        for (const op of this.applied) if (inFrontier(op, frontier)) this.applied.delete(op);
        for (const [bid, w] of this.wrote) if (w.op && inFrontier(w.op, frontier)) this.wrote.delete(bid);
    }

    /** The daemon rebuilt its store: forget applied ops; ops in flight still hold their blocks. */
    rebuilt(): void {
        this.lastOp.clear();
        this.stale.clear();
        for (const [bid, w] of this.wrote) if (w.op) this.wrote.delete(bid);
    }

    forget(bid: string): void {
        this.lastOp.delete(bid);
    }
}

/** Whether an op changes a block's words. */
function writes(op: OpBody): boolean {
    if (op.kind === 'text.insert' || op.kind === 'text.delete') return true;
    const content = op.kind === 'block.add' ? op.payload?.content as Record<string, unknown> | undefined : undefined;
    return !!content && Object.values(content).some(v => !!v);
}

/** The blocks a gesture added or removed: held, since an older projection still disagrees. */
function bornOrGone(tr: Transaction): string[] {
    const before = new Set<string>(), after = new Set<string>();
    tr.before.forEach(n => { if (n.attrs.bid) before.add(n.attrs.bid as string); });
    tr.doc.forEach(n => { if (n.attrs.bid) after.add(n.attrs.bid as string); });
    return [...before, ...after].filter(b => before.has(b) !== after.has(b));
}
