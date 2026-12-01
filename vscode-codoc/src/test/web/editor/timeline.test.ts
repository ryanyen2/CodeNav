// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';

import type { Projection } from '../../../web/calc/projection';
import type { HistoryWindow } from '../../../web/calc/window';
import { Timeline, runsOf } from '../../../web/editor/timeline';

describe('the History scrubber', () => {
    it('sitting at now stays at now when the window grows', () => {
        const parent = document.createElement('div');
        document.body.append(parent);
        const dom = document.createElement('div');
        parent.append(dom);
        const tl = new Timeline(parent, () => dom);
        const p: Projection = { head: 9, frontier: {}, phases: {}, plans: [], bindings: { by_feature: {} }, claims: {}, blocks: [
            { id: 'p1', kind: 'paragraph', level: 0, rank: 'a', head: 1, fields: { text: { text: 'one', runs: [], spans: [] } } }] };
        const entry = (pos: number): HistoryWindow['ops'][number] => ({ pos, id: `s:${pos}`, at: `2026-09-18T00:00:0${pos}`,
            actor: 'human:gh:bob', kind: 'text.insert', batch: `b${pos}`, plan: null, caused_by: null, blocks: { p1: { text: `one${pos}` } }, inverse: [] });
        tl.setWindow({ start: 0, head: 2, before: { p1: { text: 'one' } }, ops: [entry(0), entry(1)] }, p);
        tl.toggle(true);
        expect(tl.past.hidden).toBe(true);                         // at "now"
        tl.setWindow({ start: 0, head: 3, before: { p1: { text: 'one' } }, ops: [entry(0), entry(1), entry(2)] }, p);
        expect(tl.past.hidden).toBe(true);                         // still now: nobody dragged the scrubber
        expect(dom.hidden).toBe(false);
    });

    it('groups one writer\'s changes a few minutes apart into a run', () => {
        const at = (min: number) => String(Date.UTC(2026, 10, 26, 12, min) / 1000);
        const ops = [{ actor: 'a', at: at(0) }, { actor: 'a', at: at(1) }, { actor: 'b', at: at(1) }, { actor: 'b', at: at(9) }, { actor: 'b', at: at(10) }];
        expect(runsOf(ops)).toEqual([[0, 1], [2, 2], [3, 4]]);
    });

    it('steps a run at a time with Shift and an arrow, and goes back to now with Escape', () => {
        const parent = document.createElement('div');
        document.body.append(parent);
        const dom = document.createElement('div');
        parent.append(dom);
        const tl = new Timeline(parent, () => dom);
        const p: Projection = { head: 9, frontier: {}, phases: {}, plans: [], bindings: { by_feature: {} }, claims: {}, blocks: [
            { id: 'p1', kind: 'paragraph', level: 0, rank: 'a', head: 1, fields: { text: { text: 'one', runs: [], spans: [] } } }] };
        const entry = (pos: number, actor: string): HistoryWindow['ops'][number] => ({ pos, id: `s:${pos}`, at: String(1764158400 + pos * 30),
            actor, kind: 'text.insert', batch: `b${pos}`, plan: null, caused_by: null, blocks: { p1: { text: `one${pos}` } }, inverse: [] });
        tl.setWindow({ start: 0, head: 4, before: { p1: { text: 'one' } }, ops: [entry(0, 'human:a'), entry(1, 'human:a'), entry(2, 'human:b'), entry(3, 'human:b')] }, p);
        tl.toggle(true);
        const range = tl.bar.querySelector('input') as HTMLInputElement;
        const press = (key: string, shiftKey = false) => range.dispatchEvent(new window.KeyboardEvent('keydown', { key, shiftKey, bubbles: true, cancelable: true }));
        press('ArrowLeft', true);
        expect(range.value).toBe('2');                                     // from now to the start of b's run
        expect(tl.past.hidden).toBe(false);
        press('ArrowLeft', true);
        expect(range.value).toBe('0');                                     // the start of a's run
        press('ArrowRight', true);
        expect(range.value).toBe('2');
        press('Escape');
        expect(range.value).toBe('4');
        expect(tl.past.hidden).toBe(true);
        expect(dom.hidden).toBe(false);
    });
});
