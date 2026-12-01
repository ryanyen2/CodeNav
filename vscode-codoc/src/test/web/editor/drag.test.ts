// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';

import { moveBlock } from '../../../web/editor/commands';
import { block, bodies, ids, kinds, mount, perform, posIn, select, shadowFaults, shape, texts, type Mounted } from './harness';

describe('moving a block', () => {
    it('takes what the heading dominates with it, as one block.move', () => {
        const m = mount([block('h1', 'heading', 'A'), block('p1', 'paragraph', 'a-body'), block('h2', 'heading', 'B'), block('p2', 'paragraph', 'b-body')]);
        perform(m, s => moveBlock(s, 'h2', 'START'));
        m.handle.flush();
        expect(ids(m.view.state.doc)).toEqual(['heading:h2', 'paragraph:p2', 'heading:h1', 'paragraph:p1']);
        expect(kinds(m.submitted)).toEqual(['block.move']);
        expect(shadowFaults(m)).toEqual([]);
    });
});

// The handle is a CSS `::before` on the block, so a drag is DOM events and no
// decoration. These deliver the events a browser does.
class FakeDataTransfer {
    private d = new Map<string, string>();
    effectAllowed = 'uninitialized';
    dropEffect = 'none';
    files: File[] = [];
    get types(): string[] { return [...this.d.keys()]; }
    setData(t: string, v: string): void { this.d.set(t, v); }
    getData(t: string): string { return this.d.get(t) ?? ''; }
    clearData(t?: string): void { if (t) this.d.delete(t); else this.d.clear(); }
}

function domOf(m: Mounted, bid: string): Element {
    const el = m.view.dom.querySelector(`[data-bid="${bid}"]`);
    if (!el) throw new Error(`no DOM for ${bid}`);
    return el;
}

function dragEvent(type: string, target: Element, dt: FakeDataTransfer, clientY = 10): Event {
    const ev = new window.Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(ev, 'dataTransfer', { value: dt });
    Object.defineProperty(ev, 'clientX', { value: 5 });
    Object.defineProperty(ev, 'clientY', { value: clientY });
    target.dispatchEvent(ev);
    return ev;
}

/** A drag as Chrome delivers it: mousedown in the handle strip (x is negative,
 *  which is where the `::before` sits), dragstart on the block, dragover and
 *  drop on the target, dragend on the source. jsdom lays nothing out, so every
 *  block's box is empty at 0: a drop at y 10 is on its lower half, at 0 on its upper. */
function dragBlock(m: Mounted, from: string, to: string, below = true, pressX = -30): FakeDataTransfer {
    const src = domOf(m, from);
    src.dispatchEvent(new window.MouseEvent('mousedown',
        { bubbles: true, cancelable: true, button: 0, clientX: pressX, clientY: 5 }));
    const dt = new FakeDataTransfer();
    dragEvent('dragstart', src, dt);
    const tgt = domOf(m, to);
    dragEvent('dragover', tgt, dt, below ? 10 : 0);
    dragEvent('drop', tgt, dt, below ? 10 : 0);
    dragEvent('dragend', src, dt);
    return dt;
}

describe('the drag handle', () => {
    it('is wherever app.css draws it left of the block, and a press on the words is not a drag', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one'), block('p2', 'paragraph', 'two')]);
        dragBlock(m, 'p1', 'p2', true, 5);                                   // on the words
        expect(ids(m.view.state.doc)).toEqual(['heading:h', 'paragraph:p1', 'paragraph:p2']);
        dragBlock(m, 'p1', 'p2', true, -38);                                 // on the handle, wherever it sits
        expect(ids(m.view.state.doc)).toEqual(['heading:h', 'paragraph:p2', 'paragraph:p1']);
    });

    it('moves the block, and the payload survives ProseMirror\'s own dragstart', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one'), block('p2', 'paragraph', 'two')]);
        const dt = dragBlock(m, 'p1', 'p2');
        expect(dt.getData('application/x-codoc-bid')).toBe('p1');
        expect(ids(m.view.state.doc)).toEqual(['heading:h', 'paragraph:p2', 'paragraph:p1']);
        expect(m.view.dragging).toBeNull();               // ProseMirror did not take the drag as its own
        m.handle.flush();
        expect(kinds(m.submitted)).toEqual(['block.move']);
        expect(shadowFaults(m)).toEqual([]);
    });

    it('with words selected elsewhere, is still a block move and not a move of those words', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one'), block('p2', 'paragraph', 'two')]);
        select(m.view, posIn(m.view, 'p2', 0), posIn(m.view, 'p2', 3));        // "two" selected
        dragBlock(m, 'p1', 'p2');
        expect(texts(m.view.state.doc)).toEqual(['T', 'two', 'one']);
        expect(m.view.dragging).toBeNull();
        m.handle.flush();
        expect(kinds(m.submitted)).toEqual(['block.move']);
        expect(shadowFaults(m)).toEqual([]);
    });

    it('does nothing when the pointer went down in the text rather than the handle', () => {
        const m = mount([block('h', 'heading', 'T'), block('p1', 'paragraph', 'one'), block('p2', 'paragraph', 'two')]);
        const src = domOf(m, 'p1');
        src.dispatchEvent(new window.MouseEvent('mousedown',
            { bubbles: true, cancelable: true, button: 0, clientX: 20, clientY: 5 }));
        const dt = new FakeDataTransfer();
        dragEvent('dragstart', src, dt);
        expect(dt.getData('application/x-codoc-bid')).toBe('');
        expect((src as HTMLElement).draggable).toBe(false);
    });
});

describe('dropping a heading', () => {
    const order = (m: Mounted) => ids(m.view.state.doc).map(i => i.split(':')[1]);
    const moves = (m: Mounted) => { m.handle.flush(); return bodies(m.submitted); };

    it("never parts a feature's heading from its body: below a heading's line is after its prose", () => {
        const m = mount([block('a', 'heading', 'A'), block('pa', 'paragraph', 'a-body'), block('b', 'heading', 'B'),
                         block('pb', 'paragraph', 'b-body'), block('c', 'heading', 'C'), block('pc', 'paragraph', 'c-body')]);
        dragBlock(m, 'c', 'a');
        expect(order(m)).toEqual(['a', 'pa', 'c', 'pc', 'b', 'pb']);
        dragBlock(m, 'b', 'pa', false);                         // on A's prose, either half: after A's prose too
        expect(order(m)).toEqual(['a', 'pa', 'b', 'pb', 'c', 'pc']);
        expect(moves(m)).toEqual([
            { kind: 'block.move', target: { bid: 'c' }, payload: { after: 'pa', level_delta: 0 } },
            { kind: 'block.move', target: { bid: 'b' }, payload: { after: 'pa', level_delta: 0 } },
        ]);
        expect(shadowFaults(m)).toEqual([]);
    });

    it("goes in as the first child of a feature with children, and before a heading dropped on its upper half", () => {
        const m = mount([block('p', 'heading', 'P'), block('pp', 'paragraph', 'p-body'), block('c1', 'heading', 'C1', 3),
                         block('m', 'heading', 'M'), block('pm', 'paragraph', 'm-body'), block('d', 'heading', 'D', 2)]);
        dragBlock(m, 'm', 'p');
        expect(order(m)).toEqual(['p', 'pp', 'm', 'pm', 'd', 'c1']);
        expect(shape(m.view.state.doc)).toEqual(['heading:1', 'paragraph', 'heading:3', 'paragraph', 'heading:4', 'heading:3']);
        dragBlock(m, 'm', 'p', false);                          // the upper half of P's line: P's previous sibling
        expect(order(m)).toEqual(['m', 'pm', 'd', 'p', 'pp', 'c1']);
        expect(shape(m.view.state.doc)).toEqual(['heading:1', 'paragraph', 'heading:2', 'heading:1', 'paragraph', 'heading:3']);
        expect(moves(m)).toEqual([
            { kind: 'block.move', target: { bid: 'm' }, payload: { after: 'pp', level_delta: 2 } },
            { kind: 'block.move', target: { bid: 'm' }, payload: { after: 'START', level_delta: -2 } },
        ]);
        expect(shadowFaults(m)).toEqual([]);
    });

    it('draws the drop line where the heading will land, not under the line it is over', () => {
        const m = mount([block('a', 'heading', 'A'), block('pa', 'paragraph', 'a-body'), block('b', 'heading', 'B')]);
        const src = domOf(m, 'b');
        src.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0, clientX: -30, clientY: 5 }));
        const dt = new FakeDataTransfer();
        dragEvent('dragstart', src, dt);
        dragEvent('dragover', domOf(m, 'a'), dt);                // the lower half of A's line
        expect(domOf(m, 'pa').classList.contains('is-drop-below')).toBe(true);
        expect(domOf(m, 'a').classList.contains('is-drop-below')).toBe(false);
        dragEvent('dragover', domOf(m, 'a'), dt, 0);             // its upper half: before A
        expect(domOf(m, 'a').classList.contains('is-drop-above')).toBe(true);
        dragEvent('dragend', src, dt);
        expect(m.view.dom.querySelector('.is-drop-above, .is-drop-below')).toBeNull();
    });

    it('sends nothing for a drop where it already stands, or into its own range', () => {
        const m = mount([block('a', 'heading', 'A'), block('pa', 'paragraph', 'a-body'), block('b', 'heading', 'B'),
                         block('c', 'heading', 'C', 2), block('pc', 'paragraph', 'c-body')]);
        dragBlock(m, 'b', 'a');                                 // A has no children: B is already its next sibling
        dragBlock(m, 'b', 'pc');
        expect(order(m)).toEqual(['a', 'pa', 'b', 'c', 'pc']);
        expect(moves(m)).toEqual([]);
    });
});
