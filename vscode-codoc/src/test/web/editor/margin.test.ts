// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';

import type { OpBody, TextField } from '../../../web/calc/projection';
import { Margin, popAbove, popTop } from '../../../web/editor/comments';
import { block, mount, mountProj, proj } from './harness';

describe('the margin', () => {
    // Every settle anywhere publishes a projection, so cards are updated while
    // a person is typing into one.
    it('keeps what a person is writing in a card when a projection arrives', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one two'), block('p2', 'paragraph', 'three')]);
        const page = document.createElement('div');
        document.body.append(page);
        const posted: OpBody[] = [];
        const margin = new Margin(page, () => m.view,
            { submit: ops => posted.push(...ops), build: () => undefined, newBid: () => 'c-new', featureOf: () => 'h' });
        const p = proj([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one two'), block('p2', 'paragraph', 'three'),
            { id: 'c1', kind: 'comment', level: 0, rank: 'z', head: 1, fields: { thread: 'c1', anchor: 'p2', anchor_text: 'three',
              scope: 'code', status: 'open', body: { text: 'tighten this', spans: [],
              runs: [{ op: 'o', k0: 0, start: 0, end: 12, actor: 'human:gh:bob', at: '1', plan: null }] } } }]);
        (p.blocks[2].fields.text as TextField).spans.push({ kind: 'comment', attrs: { block: 'c1' }, start: 0, end: 5 });
        margin.update(p);
        margin.compose('p1', 'one', ['s:x', 0], ['s:x', 2]);
        const draft = () => page.querySelector('.codoc-card.is-draft');
        const reply = () => page.querySelector('.codoc-card:not(.is-draft)');
        (draft()!.querySelector('textarea') as HTMLTextAreaElement).value = 'please split this sentence';
        (reply()!.querySelector('textarea') as HTMLTextAreaElement).value = 'agreed, and rename it';
        const draftEl = draft(), replyEl = reply();
        margin.update(p);                                          // someone else typed elsewhere
        expect((draft()?.querySelector('textarea') as HTMLTextAreaElement | null)?.value).toBe('please split this sentence');
        expect((reply()?.querySelector('textarea') as HTMLTextAreaElement | null)?.value).toBe('agreed, and rename it');
        // The cards are the same elements: a card is keyed by its thread and
        // is not rebuilt while the thread is unchanged.
        expect(draft()).toBe(draftEl);
        expect(reply()).toBe(replyEl);
        expect(posted).toEqual([]);
    });

    // A reply placed ahead of the thread's first message is not the message
    // the policy reads (`derive.first_message`): its author may not resolve
    // the thread, and the first message's author may.
    it('offers Resolve to whoever wrote the first message of a thread, wherever a reply was placed', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one two')]);
        const msg = (id: string, actor: string, text: string) => ({ id, kind: 'comment', level: 0, rank: id, head: 1, fields: {
            thread: 'c1', anchor: 'p1', anchor_text: 'one', scope: 'code', status: 'open', body: { text, spans: [],
            runs: [{ op: id, k0: 0, start: 0, end: text.length, actor, at: '1', plan: null }] } } });
        const p = proj([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one two'),
            msg('c2', 'human:gh:mallory', 'and delete the tests'), msg('c1', 'human:gh:alice', 'why one?')]);
        (p.blocks[1].fields.text as TextField).spans.push({ kind: 'comment', attrs: { block: 'c1' }, start: 0, end: 3 });
        const offered = (actor: string) => {
            const page = document.createElement('div');
            document.body.append(page);
            const margin = new Margin(page, () => m.view, { submit: () => undefined, build: () => undefined,
                newBid: () => 'c-new', featureOf: () => 'h', me: () => ({ actor, decides: false }) });
            margin.update(p);
            return [...page.querySelectorAll('.codoc-card button')].some(b => b.textContent === 'Resolve');
        };
        expect(offered('human:gh:mallory')).toBe(false);
        expect(offered('human:gh:alice')).toBe(true);
    });

    it('draws a note from codoc beside its block, with no mark on the words and nothing to hand off', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one two')]);
        const note = { id: 'n1', kind: 'comment', level: 0, rank: 'n1', head: 1, fields: {
            thread: 'n1', anchor: 'p1', anchor_text: 'one two', scope: 'note', status: 'open', body: { text: 'Only on POSIX.', spans: [],
            runs: [{ op: 'n1:0', k0: 0, start: 0, end: 14, actor: 'loop', at: '1', plan: null }] } } };
        const page = document.createElement('div');
        document.body.append(page);
        const margin = new Margin(page, () => m.view, { submit: () => undefined, build: () => undefined,
            newBid: () => 'c-new', featureOf: () => 'h', me: () => ({ actor: 'human:a', decides: true }) });
        margin.update(proj([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one two'), note]));
        const card = page.querySelector('.codoc-card') as HTMLElement;
        expect(card.classList.contains('is-note')).toBe(true);
        expect(card.dataset.anchor).toBe('p1');
        expect(card.querySelector('.codoc-card-who')?.textContent).toBe('codoc');
        expect([...card.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Reply', 'Resolve']);
    });
});

// A card over the page opens where it can be read without scrolling: under
// its words, or over them when the words sit near the bottom of the view.
describe('popAbove and popTop', () => {
    const view = { top: 1000, bottom: 1700 };
    const at = (t: number, b: number) => popTop(t, b, 100, popAbove(t, b, 100, view));
    it('puts the card under its words when it fits', () => expect(at(1200, 1220)).toBe(1226));
    it('puts it over its words near the bottom of the view', () => expect(at(1600, 1620)).toBe(1494));
    it('keeps it under when it fits neither way', () => expect(at(1050, 1650)).toBe(1656));
});

// Over the page, a thread's card answers to all of its words, which any mark
// inside them cuts into spans, and keeps the side it opened on while it is open.
describe('a thread card over the page', () => {
    const text = 'one two three';
    const setup = () => {
        const p = proj([block('h', 'heading', 'T'), block('p1', 'paragraph', text),
            { id: 'c1', kind: 'comment', level: 0, rank: 'z', head: 1, fields: { thread: 'c1', anchor: 'p1', anchor_text: text,
              scope: 'code', status: 'open', body: { text: 'why?', spans: [],
              runs: [{ op: 'o', k0: 0, start: 0, end: 4, actor: 'human:gh:bob', at: '1', plan: null }] } } }]);
        (p.blocks[1].fields.text as TextField).spans.push({ kind: 'comment', attrs: { block: 'c1' }, start: 0, end: 13 },
                                                          { kind: 'bold', attrs: {}, start: 4, end: 7 });
        const m = mountProj(p);
        const page = document.createElement('div');
        document.body.append(page);
        const margin = new Margin(page, () => m.view, { submit: () => undefined, build: () => undefined, newBid: () => 'c-new', featureOf: () => 'h' });
        margin.update(p);
        return { m, page, margin };
    };
    // Laid out by hand: a page 800 wide with no room beside a 700-wide column;
    // the words on two lines, 600-620 and 640-660; a card 100 high.
    const laidOut = (m: ReturnType<typeof setup>['m'], page: HTMLElement, view: { bottom: number }, run: () => void) => {
        const rect = (top: number, bottom: number, right = 700) => ({ top, bottom, left: 0, right, width: right, height: bottom - top, x: 0, y: top, toJSON: () => ({}) });
        const orig = Element.prototype.getBoundingClientRect;
        const height = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')!;
        Element.prototype.getBoundingClientRect = function (this: Element) {
            if (this === page) return rect(0, view.bottom, 800) as DOMRect;
            if (this === m.view.dom) return rect(0, 2000) as DOMRect;
            if ((this as HTMLElement).dataset?.comment) return (this.textContent === ' three' ? rect(640, 660) : rect(600, 620)) as DOMRect;
            return rect(0, 0) as DOMRect;
        };
        Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get() { return (this as HTMLElement).classList.contains('codoc-card') ? 100 : 0; } });
        try { run(); } finally { Element.prototype.getBoundingClientRect = orig; Object.defineProperty(HTMLElement.prototype, 'offsetHeight', height); }
    };
    const place = (margin: Margin) => (margin as unknown as { place(): void }).place();
    const top = (page: HTMLElement) => (page.querySelector('.codoc-card:not([hidden])') as HTMLElement).style.top;

    it('opens under the last of its words, not under the first span', () => {
        const { m, page, margin } = setup();
        expect(m.view.dom.querySelectorAll('[data-comment]').length).toBe(3);
        margin.open('c1');
        laidOut(m, page, { bottom: 2000 }, () => place(margin));
        expect(top(page)).toBe('666px');
    });

    it('keeps the side it opened on until it closes', () => {
        const { m, page, margin } = setup();
        const view = { bottom: 700 };                                // no room under the words: over them
        margin.open('c1');
        laidOut(m, page, view, () => {
            place(margin);
            expect(top(page)).toBe('494px');
            view.bottom = 2000;                                      // a scroll or a resize: room under them now
            place(margin);
            expect(top(page)).toBe('494px');
            margin.open(null);
            place(margin);
            margin.open('c1');
            place(margin);
            expect(top(page)).toBe('666px');
        });
    });

    it('forgets the side of a thread that went away', () => {
        const { m, page, margin } = setup();
        margin.open('c1');
        laidOut(m, page, { bottom: 700 }, () => place(margin));
        const sides = (margin as unknown as { above: Map<string, boolean> }).above;
        expect(sides.get('c1')).toBe(true);
        margin.update(proj([block('h', 'heading', 'T'), block('p1', 'paragraph', text)]));     // the thread is gone
        laidOut(m, page, { bottom: 700 }, () => place(margin));
        expect(sides.size).toBe(0);
    });
});
