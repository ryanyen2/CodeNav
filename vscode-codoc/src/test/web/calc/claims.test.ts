import { describe, expect, it } from 'vitest';

import { authorPaints, displayRuns, paintsFor } from '../../../web/calc/claims';
import type { Claim, Projection, ProjectedBlock, Run, TextField } from '../../../web/calc/projection';

const run = (op: string, start: number, end: number, actor: string, plan: string | null = null): Run =>
    ({ op, k0: 0, start, end, actor, at: '1', plan });

function paragraph(text: string, runs: Run[]): { b: ProjectedBlock; f: TextField } {
    const f: TextField = { text, runs, spans: [] };
    return { b: { id: 'p', kind: 'paragraph', level: 0, rank: 'a', head: 1, fields: { text: f } }, f };
}

const claim = (start: number, end: number, channel: Claim['channel'], stage: Claim['stage'], actor: string,
               text = '', plan?: string): Claim => ({ bid: 'p', path: 'text', start, end, channel, stage, actor, text, plan });

/** The paints for paragraph `p` of feature `h`, given the feature's claims. */
function paints(claims: Claim[], viewer = 'human:a', plans: Projection['plans'] = []) {
    const { b } = paragraph('keep this maybe', []);
    const proj: Projection = { head: 1, frontier: {}, blocks: [b], phases: {}, plans, bindings: { by_feature: {} }, claims: { h: claims } };
    return paintsFor(b, proj, false, viewer);
}

describe('ink', () => {
    it("is everyone's words, the viewer's as theirs and a teammate's as a teammate's, each named", () => {
        const claims = [claim(0, 5, 'human', 'unsent', 'human:a@x.org'), claim(5, 11, 'human', 'sent', 'human:bob@x.org')];
        expect(paints(claims, 'human:a@x.org').map(p => [p.start, p.end, p.cls, p.title]))
            .toEqual([[0, 5, 'ink-unsent', 'you · not handed off yet'], [5, 11, 'peer-sent', 'bob · handed off']]);
        expect(paints(claims, 'human:bob@x.org').map(p => [p.start, p.end, p.cls, p.title]))
            .toEqual([[0, 5, 'peer-unsent', 'a · not handed off yet'], [5, 11, 'ink-sent', 'you · handed off']]);
    });

    it('draws a removal as a mark at its place that holds the words, by who removed them', () => {
        const claims = [claim(4, 4, 'human', 'unsent', 'human:gh:maya', ' in the ledger'), claim(9, 9, 'human', 'sent', 'human:a', 'old')];
        expect(paints(claims).map(p => [p.cls, p.start, p.end, p.text, p.title])).toEqual([
            ['cut-peer', 4, 4, ' in the ledger', 'maya removed this · not handed off yet'],
            ['cut-you', 9, 9, 'old', 'you removed this · handed off']]);
    });

    it('leaves out a removed block, which has no place on the page', () => {
        expect(paints([{ ...claim(0, 0, 'human', 'unsent', 'human:a', 'gone'), path: '' }])).toEqual([]);
    });

    it('wins over what the code did on the same words', () => {
        const claims = [claim(0, 4, 'code', 'added', 'loop', 'keep'), claim(2, 6, 'human', 'unsent', 'human:a'),
                        claim(9, 9, 'code', 'removed', 'loop', ' gone')];
        expect(paints(claims).map(p => [p.cls, p.start, p.end, p.text])).toEqual([
            ['code-removed', 9, 9, ' gone'], ['ink-unsent', 2, 6, undefined]]);
    });
});

describe('plan paints', () => {
    it("plan words and cuts carry their plan, and name the proposer and the plan's note", () => {
        const plans = [{ id: 'pl', actor: 'agent:x', kind: 'edit', target: 'p', note: 'n', status: 'open' }];
        const claims = [claim(10, 15, 'plan', 'open', 'agent:x', 'maybe', 'pl'), claim(5, 9, 'plan', 'removed', 'agent:x', 'this', 'pl')];
        expect(paints(claims, 'human:a', plans).map(p => [p.cls, p.plan, p.title])).toEqual([
            ['plan-open', 'pl', 'x proposes this · n'], ['plan-cut', 'pl', 'x proposes removing this']]);
    });

    it("drops a plan's mark toggle on words the same plan wrote", () => {
        const claims = [claim(0, 9, 'plan', 'open', 'agent:x', 'keep this', 'pl'), claim(5, 9, 'plan', 'marked', 'agent:x', 'code:this', 'pl'),
                        claim(10, 15, 'plan', 'marked', 'agent:x', 'code:maybe', 'pl')];
        expect(paints(claims).map(p => [p.cls, p.start])).toEqual([['plan-open', 0], ['plan-mark', 10]]);
    });

    it('a proposed mark toggle is its own paint, not the mark itself', () => {
        const claims = [
            claim(8, 12, 'plan', 'unmarked', 'loop', 'bold:once', 'p1'),
            claim(0, 7, 'plan', 'marked', 'agent:x', 'bold:Retries', 'p2'),
        ];
        expect(paints(claims).map(p => [p.cls, p.start, p.end, p.text, p.title])).toEqual([
            ['plan-unmark', 8, 12, 'once', 'codoc proposes unsetting this as bold'],
            ['plan-mark', 0, 7, 'Retries', 'x proposes setting this as bold'],
        ]);
    });
});

describe('history paints', () => {
    it('display runs keep each character with its author, in any script', () => {
        // An agent changed one character of a person's Chinese sentence: 两 → 三.
        const zh = paragraph('重试三次后放弃', [run('s:1', 0, 2, 'human:a'), run('a:1', 2, 3, 'agent:x'), run('s:2', 3, 7, 'human:a')]);
        expect(displayRuns(zh.f)).toEqual([
            { start: 0, end: 2, actor: 'human:a' }, { start: 2, end: 3, actor: 'agent:x' }, { start: 3, end: 7, actor: 'human:a' },
        ]);
        // A boundary inside an English word stays where it is too.
        const en = paragraph('keep this maybe', [run('s:1', 0, 7, 'human:a'), run('l:1', 7, 15, 'loop')]);
        expect(displayRuns(en.f)).toEqual([{ start: 0, end: 7, actor: 'human:a' }, { start: 7, end: 15, actor: 'loop' }]);
    });

    it('adjacent display runs by one author merge', () => {
        const { f } = paragraph('keep this', [run('s:1', 0, 5, 'human:a'), run('s:2', 5, 9, 'human:a')]);
        expect(displayRuns(f)).toEqual([{ start: 0, end: 9, actor: 'human:a' }]);
    });

    it("marks a person's and an agent's words, and leaves the loop's plain", () => {
        const { b, f } = paragraph('ab cd ef gh', [run('x:1', 0, 3, 'human:a'), run('y:1', 3, 5, 'loop'), run('z:1', 5, 8, 'human:gh:bob'),
                                                    run('w:1', 8, 11, 'agent:claude-code')]);
        expect(authorPaints(b, f, 'human:a').map(p => [p.cls, p.start, p.end, p.title])).toEqual([
            ['author-you', 0, 3, 'written by you'], ['author-peer', 5, 8, 'written by bob'], ['author-agent', 8, 11, 'written by Claude']]);
    });
});
