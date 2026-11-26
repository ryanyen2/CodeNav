// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';

import { attr } from '../../../web/calc/ids';

// Plan and block ids come from clients, and the page puts them in selectors
// and in a style rule: no id may end the string, open a rule, or throw.
describe('attr', () => {
    it('quotes an id so a selector finds exactly that element, whatever the id holds', () => {
        const ids = ['p-abc_1', 'x\n]{}*{background:url(//evil)}', 'a"b\\c', '中文', 'a😀b'];
        for (const id of ids) {
            const el = document.createElement('span');
            el.dataset.plan = id;
            document.body.append(el);
            expect(document.querySelector(`[data-plan=${attr(id)}]`)).toBe(el);
            el.remove();
        }
        expect(attr('x\n]{}*{a:b}')).not.toMatch(/[\n{}\]]/);
    });
});
