import { describe, expect, it } from 'vitest';

import { fresh, langOf, tokens } from '../../../web/editor/highlight';

const kinds = (line: string, lang: 'py' | 'ts', st = fresh()) =>
    tokens(line, lang, st).filter(([c]) => c).map(([c, t]) => `${c.slice(4)}:${t}`);

describe('highlight', () => {
    it('colours Python keywords, a definition, a call, strings, numbers and a comment', () => {
        expect(kinds('def to_base(amount, base="USD"):  # convert', 'py')).toEqual(
            ['k:def', 'f:to_base', 's:"USD"', 'c:# convert']);
        expect(kinds('    return round(x * 1.08, 2)', 'py')).toEqual(['k:return', 'f:round', 'n:1.08', 'n:2']);
        expect(kinds('@dataclass', 'py')).toEqual(['d:@dataclass']);
    });

    it('carries a triple-quoted string and a block comment over lines', () => {
        const st = fresh();
        expect(kinds('    """Opens a', 'py', st)).toEqual(['s:"""Opens a']);
        expect(kinds('    ledger."""  ', 'py', st)).toEqual(['s:    ledger."""']);
        expect(st.close).toBeNull();
        const ts = fresh();
        expect(kinds('/* a', 'ts', ts)).toEqual(['c:/* a']);
        expect(kinds(' b */ const x = `t`;', 'ts', ts)).toEqual(['c: b */', 'k:const', 's:`t`']);
    });

    it('reads the language from the file name, and leaves other files plain', () => {
        expect([langOf('a/b.py'), langOf('x.tsx'), langOf('x.mjs'), langOf('README.md')]).toEqual(['py', 'ts', 'ts', 'plain']);
        expect(tokens('def x', 'plain', fresh())).toEqual([['', 'def x']]);
    });
});
