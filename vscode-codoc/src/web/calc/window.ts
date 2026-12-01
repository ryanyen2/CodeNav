/**
 * `history.json` (docs/model.md, "Views") and pure readers over it. Undo submits a batch's recorded
 * inverses, newest first, as batch `u-<batch>`; redo undoes that (`u-u-<batch>`).
 */
import type { OpBody } from './projection';

export interface WindowEntry {
    pos: number;
    id: string;
    at: string;
    actor: string;
    kind: string;
    batch: string;
    /** Where this batch began, so one reaching back past the window is recognisable. */
    batch_first?: number;
    plan: string | null;
    caused_by: string | null;
    /** Each touched block right after the op: Text field path → text. */
    blocks: Record<string, Record<string, string>>;
    inverse: OpBody[];
    /** Blocks this op put on (true) or took off the page. */
    live?: Record<string, boolean>;
    ranks?: Record<string, string>;
    shape?: Record<string, { kind?: string; level?: number }>;
}

export interface HistoryWindow {
    start: number;
    head: number;
    /** Each touched block entering the window, like `blocks`. */
    before: Record<string, Record<string, string>>;
    /** Blocks created inside the window. */
    born?: string[];
    /** Blocks already off the page entering the window. */
    dead?: string[];
    /** Rank per block entering the window, so a past page draws in its own order. */
    ranks?: Record<string, string>;
    /** Kind and level per block entering the window, so a since-deleted heading still draws as one. */
    shape?: Record<string, { kind: string; level: number }>;
    ops: WindowEntry[];
}

/** The page at window position `pos`: which blocks were off it, and each one's rank and shape, folded forward. */
export function shapeAt(w: HistoryWindow, pos: number): {
    dead: Set<string>; rank: Map<string, string>; shape: Map<string, { kind: string; level: number }>;
} {
    const dead = new Set(w.dead ?? []);
    const rank = new Map(Object.entries(w.ranks ?? {}));
    const shape = new Map(Object.entries(w.shape ?? {}));
    for (let i = 0; i <= Math.min(pos, w.ops.length - 1); i++) {
        for (const [bid, there] of Object.entries(w.ops[i].live ?? {})) { if (there) dead.delete(bid); else dead.add(bid); }
        for (const [bid, r] of Object.entries(w.ops[i].ranks ?? {})) rank.set(bid, r);
        for (const [bid, s] of Object.entries(w.ops[i].shape ?? {})) shape.set(bid, { ...shape.get(bid), ...s } as { kind: string; level: number });
    }
    return { dead, rank, shape };
}

function depth(batch: string): number {
    let d = 0;
    while (batch.startsWith('u-', d * 2)) d++;
    return d;
}

/**
 * The next undo (or redo) of a `mine` batch: its ops and batch id, or null. Only the viewer's own
 * entries count, since batch ids are readable; a batch with no inverse or a `refused` undo is skipped.
 */
export function nextUndo(w: HistoryWindow, mine: ReadonlySet<string>, viewer: string, redo = false, refused: ReadonlySet<string> = new Set()): { batch: string; ops: OpBody[] } | null {
    const batches = new Map<string, WindowEntry[]>();
    for (const e of w.ops) if (mine.has(e.batch) && e.actor === viewer) (batches.get(e.batch) ?? batches.set(e.batch, []).get(e.batch)!).push(e);
    const undone = new Set([...batches.keys()].filter(b => b.startsWith('u-')).map(b => b.slice(2)));
    const candidates = [...batches.entries()]
        .filter(([b]) => (depth(b) % 2 === 1) === redo && !undone.has(b) && !refused.has(`u-${b}`))
        .sort((a, b) => b[1][b[1].length - 1].pos - a[1][a[1].length - 1].pos);
    for (const [batch, entries] of candidates) {
        // A batch that began before the window is only half here; undoing half leaves the rest standing.
        const first = entries[0].batch_first ?? (entries[0].pos === w.start ? w.start - 1 : entries[0].pos);
        if (w.start > 0 && first < w.start) continue;
        const ops = [...entries].reverse().flatMap(e => e.inverse);
        if (ops.length) return { batch: `u-${batch}`, ops };
    }
    return null;
}

const BIRTHS = new Set(['block.add', 'block.split']);

/** Field `path` of `bid` right after window position `pos` (-1: before the window); null before its birth. */
export function textAt(w: HistoryWindow, bid: string, path: string, pos: number, live: string): string | null {
    for (let i = Math.min(pos, w.ops.length - 1); i >= 0; i--) {
        const t = w.ops[i].blocks[bid]?.[path];
        if (t !== undefined) return t;
    }
    // Nothing at or before `pos`: born later in the window, or untouched since before it.
    const born = new Set(w.born ?? []);
    const laterBirth = w.ops.slice(pos + 1).some(e => BIRTHS.has(e.kind) && bid in e.blocks
                                                 && (born.has(bid) || !(bid in w.before)));
    if (laterBirth) return null;
    return w.before[bid]?.[path] ?? live;
}

/** Word segmentation for every script, including ones written without spaces. */
const WORDS = new Intl.Segmenter(undefined, { granularity: 'word' });
const words = (s: string): string[] => Array.from(WORDS.segment(s), w => w.segment);

/** A display-only word diff between two texts: [kind, text] pieces. */
export function wordDiff(a: string, b: string): Array<['eq' | 'del' | 'ins', string]> {
    const A = words(a), B = words(b);
    const n = A.length, m = B.length;
    const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i][j] = A[i] === B[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    const out: Array<['eq' | 'del' | 'ins', string]> = [];
    let i = 0, j = 0;
    const push = (k: 'eq' | 'del' | 'ins', t: string) => { const last = out[out.length - 1]; if (last && last[0] === k) last[1] += t; else out.push([k, t]); };
    while (i < n && j < m) {
        if (A[i] === B[j]) { push('eq', A[i]); i++; j++; }
        else if (dp[i + 1][j] >= dp[i][j + 1]) push('del', A[i++]);
        else push('ins', B[j++]);
    }
    while (i < n) push('del', A[i++]);
    while (j < m) push('ins', B[j++]);
    return out;
}
