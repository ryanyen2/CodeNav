// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';

import type { Claim, TextField } from '../../../web/calc/projection';
import { moveBlock } from '../../../web/editor/commands';
import { block, ids, key, mount, para, perform, posIn, proj, select, texts, typeText, type Mounted } from './harness';

/** The paint classes drawn inside a block. */
const paintsIn = (m: Mounted, bid: string) =>
    Array.from((m.view.dom.querySelector(`[data-bid="${bid}"]`) as HTMLElement).querySelectorAll('.codoc-paint'))
        .map(e => Array.from(e.classList).filter(c => c !== 'codoc-paint').join(' ')).sort();

/** The daemon's ink claim on a block's first `end` characters, by the viewer. */
const ink = (bid: string, end: number, stage: 'unsent' | 'sent' = 'unsent'): Claim =>
    ({ bid, path: 'text', start: 0, end, channel: 'human', stage, actor: 'human:a', text: '' });

// A block's paints are its feature's claims, so a projection that moves a block
// to another feature has to redraw the blocks whose feature changed.
describe('paints after a structural gesture', () => {
    it('ink the paragraph an Enter created', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one two')], { claims: { h: [ink('p1', 7)] } });
        expect(paintsIn(m, 'p1')).toEqual(['codoc-ink-unsent']);
        select(m.view, posIn(m.view, 'p1', 3));
        key(m.view, 'Enter', 13);
        m.handle.flush();
        const nid = ids(m.view.state.doc)[2].split(':')[1];
        const cid = m.submitted[0].cid;
        const mine = (m.proj.blocks[1].fields.text as TextField).runs[0];
        m.handle.adopt(proj([block('h', 'heading', 'T'),
                             para('p1', 5, [['one', { op: mine.op, actor: mine.actor }]]),
                             para(nid, 5, [[' two', { op: mine.op, actor: mine.actor, k0: 3 }]])],
                            { frontier: { h: 5 }, head: 20, claims: { h: [ink('p1', 3), ink(nid, 4)] } }));
        m.handle.ack([{ cid, op: 'h:5', conflict: null }]);
        expect(texts(m.view.state.doc)).toEqual(['T', 'one', ' two']);
        expect(paintsIn(m, nid)).toEqual(['codoc-ink-unsent']);
    });

    it("paint a paragraph moved under another feature as that feature's", () => {
        const m = mount([block('h1', 'heading', 'A'),
                         para('p1', 1, [['a-body', { op: 'w:1', actor: 'human:a' }]]),
                         block('h2', 'heading', 'B'),
                         para('p2', 1, [['b-body', { op: 'w:2', actor: 'human:a' }]])],
                        { claims: { h1: [ink('p1', 6, 'sent')], h2: [ink('p2', 6)] } });
        expect(paintsIn(m, 'p1')).toEqual(['codoc-ink-sent']);       // A was handed off
        expect(paintsIn(m, 'p2')).toEqual(['codoc-ink-unsent']);     // B was not
        perform(m, s => moveBlock(s, 'p1', 'p2'));
        expect(ids(m.view.state.doc)).toEqual(['heading:h1', 'heading:h2', 'paragraph:p2', 'paragraph:p1']);
        // Until the daemon answers, the paragraph keeps the paints it had.
        expect(paintsIn(m, 'p1')).toEqual(['codoc-ink-sent']);
        // The projection that answers the move says what its ink is in B.
        m.handle.adopt(proj([block('h1', 'heading', 'A'), block('h2', 'heading', 'B'),
                             para('p2', 1, [['b-body', { op: 'w:2', actor: 'human:a' }]]),
                             para('p1', 5, [['a-body', { op: 'w:1', actor: 'human:a' }]])],
                            { head: 20, claims: { h2: [ink('p2', 6), ink('p1', 6)] } }));
        expect(paintsIn(m, 'p1')).toEqual(['codoc-ink-unsent']);     // now B's
    });

    it('keep the ink of a paragraph moved under another feature before the projection answers', () => {
        const m = mount([block('h1', 'heading', 'A'),
                         para('p1', 1, [['a-body', { op: 'w:1', actor: 'human:a' }]]),
                         block('h2', 'heading', 'B')],
                        { claims: { h1: [ink('p1', 6)] } });
        perform(m, s => moveBlock(s, 'p1', 'h2'));
        expect(ids(m.view.state.doc)).toEqual(['heading:h1', 'heading:h2', 'paragraph:p1']);
        expect(paintsIn(m, 'p1')).toEqual(['codoc-ink-unsent']);
    });

    it('keep every phase marker after a move', () => {
        const m = mount([block('h1', 'heading', 'A'), block('p1', 'paragraph', 'a'),
                         block('h2', 'heading', 'B'), block('p2', 'paragraph', 'b')],
                        { phases: { h1: 'queued', h2: 'realizing' } });
        expect(m.view.dom.querySelectorAll('.codoc-marker').length).toBe(2);
        perform(m, s => moveBlock(s, 'h2', 'START'));
        expect(ids(m.view.state.doc)).toEqual(['heading:h2', 'paragraph:p2', 'heading:h1', 'paragraph:p1']);
        // Right after the gesture, before any ack or keystroke.
        expect(m.view.dom.querySelectorAll('.codoc-marker').length).toBe(2);
    });
});

// A block with unanswered words differs from the projection's text, and its
// paints sit on the characters the claims name, not at the claims' offsets.
describe('paints on a block with words the daemon has not answered', () => {
    const cut: Claim = { bid: 'p', path: 'text', start: 5, end: 9, channel: 'plan', stage: 'removed', actor: 'agent:x', text: 'this', plan: 'pl' };
    const plans = [{ id: 'pl', actor: 'agent:x', kind: 'edit', target: 'p', note: '', status: 'open' }];
    const struck = (m: Mounted) => Array.from(m.view.dom.querySelectorAll('[data-bid="p"] .codoc-plan-cut')).map(e => e.textContent);

    it('stay on the words while the person types before them', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'keep this maybe')], { plans, claims: { h: [cut] } });
        expect(struck(m)).toEqual(['this']);
        select(m.view, posIn(m.view, 'p', 0));
        for (const c of 'XYZ') typeText(m.view, c);
        expect(struck(m)).toEqual(['this']);
    });

    // A click just past the words leaves the caret at their edge, outside
    // the paint; the plan is still the one under the caret.
    it('name their plan with the caret inside them or at either edge', () => {
        const seen: (string | null)[] = [];
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'keep this maybe')], { plans, claims: { h: [cut] } },
                        { onPlan: pid => seen.push(pid) });
        for (const off of [7, 5, 9, 0]) select(m.view, posIn(m.view, 'p', off));
        expect(seen).toEqual(['pl', 'pl', 'pl', null]);
    });

    it('arriving in a projection, land on the words it names', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'keep this maybe')]);
        select(m.view, posIn(m.view, 'p', 0));
        typeText(m.view, 'XYZ');
        m.handle.flush();                                              // sent, not answered: the block is held
        m.handle.adopt({ ...m.proj, head: 20, plans, claims: { h: [cut] } });
        expect(texts(m.view.state.doc)[1]).toBe('XYZkeep this maybe');
        expect(struck(m)).toEqual(['this']);
    });
});

// The words a person types are ink from the keystroke, not from the projection
// that answers it: an underline that arrived half a second later would flicker
// in under every word.
describe('ink on words the daemon has not answered yet', () => {
    const inked = (m: Mounted, bid: string) =>
        Array.from((m.view.dom.querySelector(`[data-bid="${bid}"]`) as HTMLElement).querySelectorAll('.codoc-ink-unsent')).map(e => e.textContent).join('');

    it('underlines what the viewer types at once, and keeps it through a redraw of the block', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'one two')]);
        select(m.view, posIn(m.view, 'p', 3));
        for (const c of ' and') typeText(m.view, c);
        expect(inked(m, 'p')).toBe(' and');
        m.handle.repaint();                                  // read again from the shadow
        expect(inked(m, 'p')).toBe(' and');
    });

    it("draws nothing in a group's own words: a heading that groups features is structure, not a request", () => {
        const m = mount([block('g', 'heading', 'Group', 1), block('gp', 'paragraph', 'about'), block('c', 'heading', 'Child', 2),
                         block('cp', 'paragraph', 'body')]);
        select(m.view, posIn(m.view, 'gp', 5));
        typeText(m.view, 's');
        expect(inked(m, 'gp')).toBe('');
        select(m.view, posIn(m.view, 'cp', 4));
        typeText(m.view, 's');
        expect(inked(m, 'cp')).toBe('s');
    });
});

describe("the viewer's own removals", () => {
    const cuts = (m: Mounted, bid: string) =>
        Array.from(m.view.dom.querySelectorAll(`[data-bid="${bid}"] .codoc-cut-you`)).map(e => [(e as HTMLElement).dataset.tip, e.querySelector('.codoc-gone')?.textContent]);

    it('are marked in the frame the words go, as the next projection will draw them', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'one two three')]);
        select(m.view, posIn(m.view, 'p', 3), posIn(m.view, 'p', 7));
        m.view.dispatch(m.view.state.tr.deleteSelection());
        expect(texts(m.view.state.doc)[1]).toBe('one three');
        expect(cuts(m, 'p')).toEqual([['you removed this · not handed off yet', ' two']]);
    });

    it('leave no trace when they take back words the viewer typed and has not handed off', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'one')]);
        select(m.view, posIn(m.view, 'p', 3));
        for (const c of ' two') typeText(m.view, c);
        for (let i = 0; i < 4; i++) { const at = m.view.state.selection.from; m.view.dispatch(m.view.state.tr.delete(at - 1, at)); }
        expect(texts(m.view.state.doc)[1]).toBe('one');
        expect(cuts(m, 'p')).toEqual([]);
    });

    it('grow one mark as Backspace or Delete is held, in reading order', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'one two three')]);
        for (let i = 0; i < 3; i++) { const at = posIn(m.view, 'p', 7 - i); m.view.dispatch(m.view.state.tr.delete(at - 1, at)); }   // Backspace over "two"
        expect(cuts(m, 'p').map(c => c[1])).toEqual(['two']);
        const at = posIn(m.view, 'p', 4);
        for (let i = 0; i < 3; i++) m.view.dispatch(m.view.state.tr.delete(at, at + 1));                                        // Delete over " th"
        expect(cuts(m, 'p').map(c => c[1])).toEqual(['two th']);
    });

    it('marks each removal of a transaction of many steps, as Replace All makes', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'aa bb aa')]);
        const tr = m.view.state.tr;
        tr.insertText('cccc', posIn(m.view, 'p', 0), posIn(m.view, 'p', 2));                       // first, so the second's positions shift
        tr.insertText('cccc', tr.mapping.map(posIn(m.view, 'p', 6)), tr.mapping.map(posIn(m.view, 'p', 8)));
        m.view.dispatch(tr);
        expect(texts(m.view.state.doc)[1]).toBe('cccc bb cccc');
        expect(cuts(m, 'p').map(c => c[1])).toEqual(['aa', 'aa']);
    });

    it('keep only the words that were not the viewer\'s own when a cut takes both', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'one')]);
        select(m.view, posIn(m.view, 'p', 3));
        typeText(m.view, 'X');
        select(m.view, posIn(m.view, 'p', 1), posIn(m.view, 'p', 4));
        m.view.dispatch(m.view.state.tr.deleteSelection());
        expect(cuts(m, 'p')).toEqual([['you removed this · not handed off yet', 'ne']]);
    });
});

describe('removals and fresh ink across an ack', () => {
    it("draws a teammate's removal as a mark with no width that holds the words and who removed them", () => {
        const cut: Claim = { bid: 'p', path: 'text', start: 3, end: 3, channel: 'human', stage: 'unsent', actor: 'human:gh:maya', text: ' in the ledger' };
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'one two')], { claims: { h: [cut] } });
        const mark = m.view.dom.querySelector('[data-bid="p"] .codoc-cut-peer') as HTMLElement;
        expect(mark.dataset.tip).toBe('maya removed this · not handed off yet');
        expect(mark.querySelector('del.codoc-gone')?.textContent).toBe(' in the ledger');
        expect(m.view.state.doc.textContent).toBe('Tone two');                 // the words are not in the document
    });

    it('keeps the underline on typed words once they are acked, before the projection that contains them', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'one')]);
        select(m.view, posIn(m.view, 'p', 3));
        for (const c of ' two') typeText(m.view, c);
        m.handle.flush();
        m.handle.ack(m.submitted.map((s, i) => ({ cid: s.cid, op: `zz:${100 + i}`, conflict: null })));
        m.handle.repaint();
        const inked = Array.from(m.view.dom.querySelectorAll('[data-bid="p"] .codoc-ink-unsent')).map(e => e.textContent).join('');
        expect(inked).toBe(' two');
    });
});
