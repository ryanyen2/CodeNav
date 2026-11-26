/**
 * claims.ts: what to draw, from what the projection says.
 *
 * The paints on the prose are the daemon's claims (`derive.feature_claims`):
 * what people wrote and removed that no build has settled, an open plan's
 * words, cuts and mark toggles, and what the code added or removed. Every
 * person's words are drawn, each named by who wrote them: the viewer's own
 * in blue, as theirs to hand off; a teammate's in orange (their ⌘S sends
 * them). History adds a paint per person and agent, read from the runs. One
 * palette on every surface: blue is you, orange a teammate, violet a plan,
 * green and red the code. Pure and
 * DOM-free; the editor turns `Paint`s into decorations at scalar → position.
 * A block's paints come from its edited field: `source` for a table, a
 * diagram or a code block, `text` otherwise.
 */
import { isBuiltin, pathOf, textField, type Claim, type Phase, type ProjectedBlock, type Projection, type TextField } from './projection';

export type Ink = 'ink-unsent' | 'ink-sent' | 'peer-unsent' | 'peer-sent' | 'cut-you' | 'cut-peer'
    | 'plan-open' | 'plan-cut' | 'plan-mark' | 'plan-unmark' | 'code-added' | 'code-removed'
    | 'author-you' | 'author-peer' | 'author-agent';

export interface Paint {
    bid: string;
    start: number;      // scalar offsets, half-open; a removed span is zero-width
    end: number;
    cls: Ink;
    title: string;      // who and what, for the hover card and aria-description
    text?: string;      // removed text, for the widget; the words a mark toggle covers
    plan?: string;      // the plan a plan paint belongs to
}

const HUMAN = 'human:';

/** An actor as the page names it: "you" for the viewer, a person by their
 *  login or the name before their email's @, Claude for the default agent,
 *  codoc for the loop. */
export function who(actor: string, viewer = ''): string {
    if (actor && actor === viewer) return 'you';
    if (actor === 'loop') return 'codoc';
    if (actor === 'agent:claude-code') return 'Claude';
    const name = actor.replace(/^human:(gh:)?/, '').replace(/^agent:/, '').replace(/^translator:.*/, 'translator');
    return name.split('@')[0] || actor;
}

/** The paint for one claim. A person's claim is the viewer's or a teammate's;
 *  a zero-width one with words is a removal, drawn as a mark at its place
 *  that shows the words on hover. */
export function paintOf(c: Claim, plans: Projection['plans'], viewer = ''): Paint {
    const at = { bid: c.bid, start: c.start, end: c.end };
    if (c.channel === 'human') {
        const peer = c.actor !== viewer;
        const name = who(c.actor, viewer);
        const state = c.stage === 'sent' ? 'handed off' : 'not handed off yet';
        if (c.end <= c.start) return { ...at, cls: peer ? 'cut-peer' : 'cut-you', text: c.text, title: `${name} removed this · ${state}` };
        return { ...at, cls: `${peer ? 'peer' : 'ink'}-${c.stage === 'sent' ? 'sent' : 'unsent'}`, title: `${name} · ${state}` };
    }
    if (c.channel === 'code') {
        return c.stage === 'removed' ? { ...at, cls: 'code-removed', text: c.text, title: 'the code no longer says this' }
            : { ...at, cls: 'code-added', title: 'the code now says this' };
    }
    const by = who(c.actor, viewer);
    const plan = c.plan;
    if (c.stage === 'open') {
        const note = plans.find(p => p.id === c.plan)?.note;
        return { ...at, plan, cls: 'plan-open', title: `${by} proposes this${note ? ` · ${note}` : ''}` };
    }
    if (c.stage === 'removed') return { ...at, plan, cls: 'plan-cut', title: `${by} proposes removing this` };
    // A mark toggle's text is `<mark>:<words>`.
    const [kind, ...rest] = c.text.split(':');
    const marked = c.stage === 'marked';
    return { ...at, plan, cls: marked ? 'plan-mark' : 'plan-unmark', text: rest.join(':'),
             title: `${by} proposes ${marked ? 'setting' : 'unsetting'} this as ${kind}` };
}

const indexes = new WeakMap<Projection, Map<string, Claim[]>>();

/** The projection's claims on one block, whichever feature published them.
 *  Indexed once per projection. A block a gesture moved to another feature
 *  keeps its paints until the projection that answers the gesture arrives. */
function claimsOn(proj: Projection, bid: string): Claim[] {
    let index = indexes.get(proj);
    if (!index) {
        index = new Map();
        for (const cs of Object.values(proj.claims)) {
            for (const c of cs) {
                const list = index.get(c.bid);
                if (list) list.push(c); else index.set(c.bid, [c]);
            }
        }
        indexes.set(proj, index);
    }
    return index.get(bid) ?? [];
}

/** All paints for one block, from its claims. Ink wins over ground where both
 *  claim a range (a person's words are theirs, whatever the code did around
 *  them). A removed block's claim (path "") has no place on the page. */
export function paintsFor(b: ProjectedBlock, proj: Projection, history = false, viewer = ''): Paint[] {
    // A card (a kind without a node type) holds its words in text areas, which take no paints.
    const f = isBuiltin(b.kind) ? textField(b, pathOf(b.kind)) : null;
    if (!f) return [];
    const all = claimsOn(proj, b.id).filter(c => c.path).map(c => paintOf(c, proj.plans, viewer));
    const ink = all.filter(p => p.cls.startsWith('ink-') || p.cls.startsWith('peer-'));
    const ground = all.filter(p => p.cls.startsWith('code-') && !ink.some(i => i.start < p.end && p.start < i.end));
    // A plan's mark toggle on words the same plan wrote says nothing its wash
    // does not: those words are all the plan's, formatting included.
    const words = all.filter(p => p.cls === 'plan-open');
    const plan = all.filter(p => p.cls.startsWith('plan-') && !((p.cls === 'plan-mark' || p.cls === 'plan-unmark')
        && words.some(w => w.plan === p.plan && w.start <= p.start && p.end <= w.end)));
    return [...(history ? authorPaints(b, f, viewer) : []), ...ground, ...plan,
            ...all.filter(p => p.cls.startsWith('cut-')), ...ink];
}

/** What each phase means, said on hover of its glyph. */
export const PHASE_LABEL: Record<Phase, string> = {
    synced: 'in step with the code',
    edited: 'your edits, not handed off yet',
    queued: 'handed off, waiting to be built',
    realizing: 'being built now',
    proposed: 'a proposal waits for you',
    drifted: 'the code changed since this was written',
    planned: 'handed off; no code yet',
};

/** For an `edited` feature the viewer has no edits in: whose edits they are,
 *  said so the person knows their hand-off does not send them. '' for any
 *  other feature. */
export function theirEdits(proj: Projection, fid: string, viewer: string): string {
    const by = proj.editors?.[fid] ?? [];
    return proj.phases[fid] === 'edited' && !by.includes(viewer)
        ? `${by.map(a => who(a, viewer)).join(', ')}’s edits, not handed off yet; your hand-off does not send them` : '';
}

/** History: who wrote the words, drawn only where it is news: a person's
 *  (the viewer's or a teammate's) and an agent's. What the loop wrote, which
 *  is most of a tree, is left plain. */
export function authorPaints(b: ProjectedBlock, f: TextField, viewer = ''): Paint[] {
    return displayRuns(f).flatMap(r => {
        const cls: Ink | null = r.actor.startsWith(HUMAN) ? (r.actor === viewer ? 'author-you' : 'author-peer')
            : r.actor.startsWith('agent:') ? 'author-agent' : null;
        return cls ? [{ bid: b.id, start: r.start, end: r.end, cls, title: `written by ${who(r.actor, viewer)}` }] : [];
    });
}

/** Display runs for History: the field's runs, with adjacent runs by the same
 *  actor merged. Each character stays with the actor who wrote it. */
export function displayRuns(f: TextField): Array<{ start: number; end: number; actor: string }> {
    const merged: Array<{ start: number; end: number; actor: string }> = [];
    for (const r of f.runs) {
        const last = merged[merged.length - 1];
        if (last && last.actor === r.actor && last.end === r.start) last.end = r.end;
        else merged.push({ start: r.start, end: r.end, actor: r.actor });
    }
    return merged.filter(r => r.end > r.start);
}
