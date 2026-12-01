import { describe, expect, it } from 'vitest';

import { symbolOffset, symbolRange } from '../../host/symbol';

describe('symbolOffset', () => {
    const ts = 'class Ky {\n    async #run() {}\n    go() { this.#run(); }\n}\n';

    it('finds a private member, whose name starts with #', () => {
        expect(symbolOffset(ts, 'ky.ts::Ky.#run')).toBe(ts.indexOf('#run'));
    });

    it('does not take a private member for a public one of the same name', () => {
        expect(symbolOffset(ts, 'ky.ts::Ky.run')).toBe(-1);
    });

    it('finds a name that starts with $', () => {
        const js = 'const a = 1;\nconst $el = a;\n';
        expect(symbolOffset(js, 'a.js::$el')).toBe(js.indexOf('const $el'));
    });

    it('prefers the definition and matches the name whole', () => {
        const py = 'x = resend\ny = send\ndef send(): ...\n';
        expect(symbolOffset(py, 'c.py::Client.send')).toBe(py.indexOf('def send'));
        expect(symbolOffset('x = resend\n', 'c.py::send')).toBe(-1);
    });

    it('a whole file has no offset', () => {
        expect(symbolOffset(ts, 'ky.ts')).toBe(-1);
    });
});

describe('symbolRange', () => {
    const py = [
        'import x',                      // 0
        '',                              // 1
        'RATES = {',                     // 2
        '    "USD": 1,',                 // 3
        '}',                             // 4
        '',                              // 5
        'class Ledger:',                 // 6
        '    @property',                 // 7
        '    def people(self):',         // 8
        '        return self._p',        // 9
        '',                              // 10
        '    def balances(',             // 11
        '        self,',                 // 12
        '    ) -> dict:',                // 13
        '        out = {}',              // 14
        '',                              // 15
        '        return out',            // 16
        '',                              // 17
        'def load(path):',               // 18
        '    return Ledger()',           // 19
    ].join('\n');

    it('takes a method with its decorator and stops at the next member', () => {
        expect(symbolRange(py, 'l.py::Ledger.people')).toEqual({ from: 7, to: 9 });
    });

    it('goes on past a signature closed at the def\'s own indent, and across blank lines', () => {
        expect(symbolRange(py, 'l.py::Ledger.balances')).toEqual({ from: 11, to: 16 });
    });

    it('takes a whole class, a bracketed constant, and a file\'s top', () => {
        expect(symbolRange(py, 'l.py::Ledger')).toEqual({ from: 6, to: 16 });
        expect(symbolRange(py, 'l.py::RATES')).toEqual({ from: 2, to: 4 });
        expect(symbolRange(py, 'l.py::__module__')).toEqual({ from: 0, to: 4 });
    });

    it('takes a brace-delimited function to its closing brace', () => {
        const ts = 'export function go(a: number) {\n    if (a) {\n        run();\n    }\n}\nconst b = 1;\n';
        expect(symbolRange(ts, 'g.ts::go')).toEqual({ from: 0, to: 4 });
    });

    it('is null for a symbol that is not there', () => {
        expect(symbolRange(py, 'l.py::Ledger.missing')).toBeNull();
    });
});
