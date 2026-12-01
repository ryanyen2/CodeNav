// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';

import type { ProjectedBlock, Span } from '../../../web/calc/projection';
import { byFile, chipLabel } from '../../../web/editor/sources';
import type { Peek } from '../../../wire';
import { block, mount, posIn, select, typeText } from './harness';

const cited = (id: string, text: string, spans: Array<[string, number, number]>): ProjectedBlock => {
    const b = block(id, 'paragraph', text);
    (b.fields.text as { spans: Span[] }).spans = spans.map(([symbol, start, end]) => ({ kind: 'cite', attrs: { symbol }, start, end }));
    return b;
};

const FILE = ['import x', '', 'class Ledger:', '    def add(self):', '        pass', '', '    def balances(self):', '        return 1'];
const peekOf = (symbol: string): Peek | null => {
    const at: Record<string, [number, number]> = { 't/ledger.py::Ledger.add': [4, 5], 't/ledger.py::Ledger.balances': [7, 8] };
    const r = at[symbol];
    return r ? { symbol, file: 't/ledger.py', first: 1, lines: FILE, from: r[0], to: r[1], more: 0 } : null;
};

describe('the order and names of sources', () => {
    it('groups symbols by file in the order of the file tree, each symbol after the one containing it', () => {
        expect(byFile(['t/ledger.py::Ledger.balances', 't/cli.py::main', 't/ledger.py::Ledger', 't/ledger.py::__module__']))
            .toEqual([{ file: 't/cli.py', symbols: ['t/cli.py::main'] },
                      { file: 't/ledger.py', symbols: ['t/ledger.py::__module__', 't/ledger.py::Ledger', 't/ledger.py::Ledger.balances'] }]);
    });

    it('names what the section does not already say: a folder, a file, or a function', () => {
        expect(chipLabel(['b/x.py::f', 'b/x.py::g'], { level: 'heading' })).toEqual({ text: 'x.py', more: 0 });
        expect(chipLabel(['b/y.py::f', 'a/x.py::g', 'b/y.py::h'], { level: 'heading' })).toEqual({ text: 'x.py', more: 1 });
        expect(chipLabel(['codoc/calculus/a.py::f', 'codoc/calculus/b.py::g', 'codoc/loops/c.py::h'], { level: 'theme' }))
            .toEqual({ text: 'codoc/calculus/', more: 1 });
        expect(chipLabel(['t/ledger.py::load', 't/ledger.py::save'], { level: 'theme' })).toEqual({ text: 'ledger.py', more: 0 });
        const one = { level: 'statement', within: new Set(['t/ledger.py']) } as const;
        expect(chipLabel(['t/ledger.py::Ledger.balances', 't/ledger.py::Ledger.add'], one)).toEqual({ text: 'Ledger.add', more: 1 });
        expect(chipLabel(['t/ledger.py::__module__'], one)).toEqual({ text: 'ledger.py', more: 0 });
        expect(chipLabel(['t/cli.py::main'], one)).toEqual({ text: 'cli.py › main', more: 0 });
        expect(chipLabel(['t/ledger.py::Ledger.balances'], { level: 'statement', within: new Set(['t/ledger.py', 't/cli.py']) }))
            .toEqual({ text: 'ledger.py › Ledger.balances', more: 0 });
        expect(chipLabel(['a/b/c/deep.py::Outer.Inner.go'], one)).toEqual({ text: 'deep.py › Inner.go', more: 0 });
    });
});

describe('the source chip', () => {
    const chips = (root: HTMLElement) => [...root.querySelectorAll('.codoc-src')].map(c => {
        const b = c.closest('[data-bid]') as HTMLElement;
        return `${b.dataset.bid}:${c.textContent}`;
    });

    it('ends a heading with its files and a statement with what its section does not already name', () => {
        const m = mount([block('t', 'heading', 'Theme'), block('h', 'heading', 'Ledger', 2),
                         cited('p', 'Splits each expense by weight.', [['t/ledger.py::Ledger.balances', 0, 6]]),
                         cited('q', 'Prints transfers.', [['t/cli.py::main', 0, 6]]),
                         block('k', 'heading', 'Both', 2), cited('r', 'Adds a person.', [['t/ledger.py::Ledger.add', 0, 4]])],
                        { bindings: { by_feature: { h: ['t/ledger.py::Ledger', 't/ledger.py::Ledger.balances'],
                                                    k: ['t/ledger.py::Ledger.add', 't/cli.py::main'] } } });
        expect(chips(m.view.dom as HTMLElement)).toEqual(['t:t/', 'h:ledger.py', 'p:Ledger.balances', 'q:cli.py › main',
                                                          'k:cli.py+1', 'r:ledger.py › Ledger.add']);
    });

    it('lists the code an open plan proposes to cite, before its verdict', () => {
        const m = mount([block('h', 'heading', 'T'), block('p', 'paragraph', 'Refuses a negative amount.')], {
            claims: { h: [{ bid: 'p', path: 'text', start: 0, end: 25, channel: 'plan', stage: 'marked', actor: 'loop',
                            text: 'cite:Refuses a negative amount', plan: 'p-1', symbol: 't/money.py::parse' }] } });
        expect(chips(m.view.dom as HTMLElement)).toEqual(['p:money.py › parse']);
    });

    it('is not part of the words, so typing at the end of the block goes before it', () => {
        const m = mount([block('h', 'heading', 'T'), cited('p', 'Splits it', [['a.py::f', 0, 6]])]);
        select(m.view, posIn(m.view, 'p', 9));
        typeText(m.view, '.');
        expect(m.view.state.doc.child(1).textContent).toBe('Splits it.');
        expect(chips(m.view.dom as HTMLElement)).toEqual(['p:a.py › f']);
    });

    it('opens a magnifier over the whole file: cited lines bright, the rest dimmed, a click opens the code', async () => {
        const opened: string[] = [];
        const m = mount([block('h', 'heading', 'T'), cited('p', 'Adds and balances.', [['t/ledger.py::Ledger.add', 0, 4],
                                                                                      ['t/ledger.py::Ledger.balances', 9, 17]])],
                        {}, { openCite: s => opened.push(s), peek: async s => peekOf(s) });
        m.view.dom.querySelector('.codoc-src')!.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true, cancelable: true }));
        await new Promise(r => setTimeout(r, 0));
        const card = m.container.querySelector('.codoc-peek') as HTMLElement;
        expect(card.hidden).toBe(false);
        const lines = [...card.querySelectorAll('.codoc-peek-line')] as HTMLElement[];
        expect(lines.length).toBe(FILE.length);                                         // the whole file
        expect(lines.filter(l => l.classList.contains('is-cited')).map(l => l.dataset.n)).toEqual(['4', '5', '7', '8']);
        expect(card.querySelector('.tok-k')?.textContent).toBe('import');                // coloured as code
        expect(card.querySelector('.codoc-peek-path')?.textContent).toBe('t/ledger.py');
        expect([...m.view.dom.querySelectorAll('.codoc-lit')].map(e => e.textContent)).toEqual(['Adds', 'balances']);
        lines[6].click();                                                                  // line 7: balances
        expect(opened).toEqual(['t/ledger.py::Ledger.balances']);
        expect(card.hidden).toBe(true);
    });

    it('gives a chip over several files a tab per file, in the same card', async () => {
        const asked: string[] = [];
        const m = mount([block('h', 'heading', 'T'), cited('p', 'Reads and adds.', [['t/cli.py::main', 0, 5], ['t/ledger.py::Ledger.add', 10, 14]])],
                        {}, { peek: async s => { asked.push(s); return peekOf(s) ?? { symbol: s, file: 't/cli.py', first: 1, lines: ['def main():', '    pass'], from: 1, to: 2, more: 0 }; } });
        m.view.dom.querySelector('.codoc-src')!.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true, cancelable: true }));
        await new Promise(r => setTimeout(r, 0));
        const card = m.container.querySelector('.codoc-peek') as HTMLElement;
        const tabs = [...card.querySelectorAll('.codoc-peek-tab')] as HTMLElement[];
        expect(tabs.map(t => `${t.textContent}${t.classList.contains('is-on') ? '*' : ''}`)).toEqual(['cli.py*', 'ledger.py']);
        tabs[1].click();
        await new Promise(r => setTimeout(r, 0));
        expect(card.querySelector('.codoc-peek-path')?.textContent).toBe('t/ledger.py');
        expect(asked).toEqual(['t/cli.py::main', 't/ledger.py::Ledger.add']);
    });

    it('opens no card from the cited words, and a ⌘-click on them opens their code without selecting the block', async () => {
        vi.useFakeTimers();
        try {
            const opened: string[] = [];
            const m = mount([block('h', 'heading', 'T'), cited('p', 'Splits it', [['a.py::f', 0, 6]])], {},
                            { openCite: s => opened.push(s), peek: async () => null });
            const words = m.view.dom.querySelector('[data-cite]') as HTMLElement;
            words.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true }));
            await vi.advanceTimersByTimeAsync(600);
            expect((m.container.querySelector('.codoc-peek') as HTMLElement).hidden).toBe(true);
            const ev = new window.MouseEvent('click', { metaKey: true });
            Object.defineProperty(ev, 'target', { value: words });
            const p = posIn(m.view, 'p', 2);
            expect(m.view.someProp('handleClickOn', f => f(m.view, p, m.view.state.doc.child(1), p - 3, ev, true))).toBe(true);
            expect(opened).toEqual(['a.py::f']);
        } finally {
            vi.useRealTimers();
        }
    });
});
