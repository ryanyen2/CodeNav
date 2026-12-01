// ⌘Z and ⇧⌘Z: submit the recorded inverses of the newest batch this page sent and has
// not undone (`nextUndo`, calc/window.ts); ProseMirror's history is not installed.
import { newCid } from '../calc/ids';
import type { Ack, Submission } from '../calc/projection';
import { nextUndo, type HistoryWindow } from '../calc/window';

const SENT_KEPT = 500;
/** Ops that can take away the block between a split's two halves. */
const REORDER = new Set(['block.delete', 'block.move', 'block.merge']);
/** Refusals no later change can answer. */
const FINAL = new Set(['authority', 'verdict_folded', 'not_current_verdict', 'plan_not_open']);
/** Why an undo was refused, in the person's words; any other code is shown as is. */
const WHY_NOT: Record<string, string> = {
    verdict_folded: 'it is in a snapshot now',
    not_current_verdict: 'the plan was decided again since',
    plan_open: 'the plan is open again',
    plan_not_open: 'the plan was decided since',
    authority: 'your role does not allow it',
};

/** The blocks an entry changed: its text snapshots and the blocks its inverse names. */
const touchedBy = (e: HistoryWindow['ops'][number]): string[] => [
    ...Object.keys(e.blocks),
    ...e.inverse.flatMap(o => [o.target.bid, o.target.into, ...((o.payload as { ids?: unknown }).ids as string[] ?? [])]),
].filter((x): x is string => typeof x === 'string');

/** An undo sent and not yet answered; `pos` is the newest history position when sent. */
type Undoing = { batch: string; what: string; pos: number; blocks: Set<string> };

export class Undo {
    /** The batches this page sent, oldest first, kept in the webview state across reloads.
     *  Only these are undone: never a teammate's merged batch or a terminal `codoc accept`. */
    private readonly sent: Set<string>;
    /** Batch → its unanswered client ids; an undo waits until the window has the newest work.
     *  Cleared by acks, since a refused or old batch never shows in the window. */
    private readonly inFlight = new Map<string, Set<string>>();
    private readonly undoing = new Map<string, Undoing>();
    /** Refused undo batches, skipped until someone else changes a block they touch (or, for
     *  `not_adjacent`, reorders blocks), so writing elsewhere cannot make every ⌘Z resend one. */
    private readonly refused = new Map<string, Undoing & { conflict: string }>();
    private asked: 'undo' | 'redo' | null = null;

    constructor(private readonly state: { getState?(): unknown; setState?(s: unknown): void }) {
        const restored = state.getState?.() as { sent?: unknown } | undefined;
        this.sent = new Set(Array.isArray(restored?.sent) ? restored.sent : []);
    }

    get waiting(): boolean {
        return this.asked !== null;
    }

    /** ⌘Z or ⇧⌘Z: the next history window answers it. */
    ask(redo: boolean): void {
        this.asked = redo ? 'redo' : 'undo';
    }

    track(subs: Submission[]): void {
        for (const s of subs) {
            const cids = this.inFlight.get(s.batch) ?? new Set<string>();
            cids.add(s.cid);
            this.inFlight.set(s.batch, cids);
            this.sent.add(s.batch);
        }
        this.state.setState?.({ sent: [...this.sent].slice(-SENT_KEPT) });
    }

    /** Returns the notice for an undo the daemon refused, if any. */
    onAcks(acks: Ack[]): string | null {
        let notice: string | null = null;
        for (const a of acks) {
            for (const [b, cids] of this.inFlight) {
                if (cids.delete(a.cid) && !cids.size) this.inFlight.delete(b);
            }
            const u = this.undoing.get(a.cid);
            if (!u) continue;
            this.undoing.delete(a.cid);
            if (a.conflict && !this.refused.has(u.batch)) {
                this.refused.set(u.batch, { ...u, conflict: a.conflict });
                notice = `Could not ${u.what}: ${WHY_NOT[a.conflict] ?? a.conflict}.`;
            }
        }
        return notice;
    }

    /** The undo's submissions, a "nothing to undo" notice, or null when none was asked for or
     *  a submission is unanswered (its ack asks for a window again). Only `viewer`'s ops are undone. */
    onHistory(w: HistoryWindow, viewer: string): Submission[] | string | null {
        if (!this.asked) return null;
        for (const e of w.ops) this.inFlight.delete(e.batch);
        if (this.inFlight.size) return null;
        const redo = this.asked === 'redo';
        this.asked = null;
        for (const [b, r] of this.refused) {
            const changed = w.ops.some(e => !this.sent.has(e.batch) && e.pos > r.pos
                && (touchedBy(e).some(x => r.blocks.has(x)) || (r.conflict === 'not_adjacent' && REORDER.has(e.kind))));
            if (!FINAL.has(r.conflict) && changed) this.refused.delete(b);
        }
        const next = nextUndo(w, this.sent, viewer, redo, new Set(this.refused.keys()));
        if (!next) return redo ? 'nothing to redo' : 'nothing to undo';
        const subs = next.ops.map(op => ({ cid: newCid(), batch: next.batch, ...op }));
        // Name what the original batch did, for the notice if the daemon refuses.
        const original = next.batch.replace(/^(u-)+/, '');
        const entries = w.ops.filter(e => e.batch === original || e.batch === next.batch.slice(2));
        const kinds = new Set(entries.filter(e => e.batch === original).map(e => e.kind));
        const did = kinds.has('plan.accept') ? 'accepting the plan' : kinds.has('plan.reject') ? 'rejecting the plan'
            : kinds.has('feature.handoff') ? 'the hand-off' : 'the edit';
        const undoing = { batch: next.batch, what: `${redo ? 'redo' : 'undo'} ${did}`, pos: Math.max(0, ...w.ops.map(e => e.pos)),
                          blocks: new Set(entries.flatMap(touchedBy)) };
        for (const s of subs) this.undoing.set(s.cid, undoing);
        return subs;
    }
}
