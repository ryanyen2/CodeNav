/**
 * highlight.ts: syntax colours for a code preview (sources.ts), line by line.
 *
 * The languages codoc indexes are Python and the TypeScript family, so this
 * knows their comments, strings (a triple-quoted string, a template literal
 * or a block comment may run on over lines; `State` carries it), numbers,
 * keywords, decorators and the names a definition or a call gives. The
 * colours come from the VS Code theme (app.css, `.tok-*`).
 *
 * ponytail: a tokenizer for two language families, not a grammar; a
 * TextMate grammar (or a highlighting package) when a preview needs more.
 */

export type Lang = 'py' | 'ts' | 'plain';
export type Token = [cls: string, text: string];
/** What an earlier line left open: the token that closes it, and its class. */
export interface State { close: string | null; cls: string }

const PY = new Set(('and as assert async await break class continue def del elif else except finally for from global if '
    + 'import in is lambda match nonlocal not or pass raise return try while with yield None True False self cls').split(' '));
const TS = new Set(('abstract as async await break case catch class const continue default delete do else enum export '
    + 'extends false finally for from function get if implements import in instanceof interface let new null of private '
    + 'protected public readonly return set static super switch this throw true try type typeof undefined var void '
    + 'while yield').split(' '));
const DEFINES = new Set(['def', 'class', 'function', 'interface', 'type', 'enum']);

export function langOf(file: string): Lang {
    if (/\.pyi?$/.test(file)) return 'py';
    if (/\.[cm]?[jt]sx?$/.test(file)) return 'ts';
    return 'plain';
}

export const fresh = (): State => ({ close: null, cls: '' });

/** One line as tokens; `state` is read and updated for the next line. */
export function tokens(line: string, lang: Lang, state: State): Token[] {
    const out: Token[] = [];
    const push = (cls: string, text: string) => {
        if (!text) return;
        const last = out[out.length - 1];
        if (last && last[0] === cls) last[1] += text; else out.push([cls, text]);
    };
    let i = 0;
    if (state.close) {
        const end = line.indexOf(state.close);
        if (end < 0) { push(state.cls, line); return out; }
        push(state.cls, line.slice(0, end + state.close.length));
        i = end + state.close.length;
        state.close = null;
    }
    if (lang === 'plain') { push('', line.slice(i)); return out; }
    const keywords = lang === 'py' ? PY : TS;
    let defining = false;
    while (i < line.length) {
        const rest = line.slice(i);
        const ch = line[i];
        let m: RegExpExecArray | null;
        if ((lang === 'py' && ch === '#') || (lang === 'ts' && rest.startsWith('//'))) { push('tok-c', rest); break; }
        // What may run on over lines: a triple-quoted string, a block comment, a template literal.
        const open = lang === 'py' ? /^[rbfuRBFU]{0,2}(?:"""|''')/.exec(rest)?.[0]
            : rest.startsWith('/*') ? '/*' : rest.startsWith('`') ? '`' : undefined;
        if (open) {
            const close = open === '/*' ? '*/' : open === '`' ? '`' : open.slice(-3);
            const cls = close === '*/' ? 'tok-c' : 'tok-s';
            const end = line.indexOf(close, i + open.length);
            if (end < 0) { push(cls, rest); state.close = close; state.cls = cls; break; }
            push(cls, line.slice(i, end + close.length));
            i = end + close.length;
            continue;
        }
        if ((m = /^[rbfuRBFU]{0,2}(["'])(?:\\.|(?!\1).)*\1?/.exec(rest)) && /["']/.test(m[0])) { push('tok-s', m[0]); i += m[0].length; continue; }
        if ((m = /^@[\w.]+/.exec(rest))) { push('tok-d', m[0]); i += m[0].length; continue; }
        if ((m = /^\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?/.exec(rest)) && !/\w/.test(line[i - 1] ?? '')) { push('tok-n', m[0]); i += m[0].length; continue; }
        if ((m = /^[A-Za-z_$][\w$]*/.exec(rest))) {
            const w = m[0];
            if (keywords.has(w)) { push('tok-k', w); defining = DEFINES.has(w); }
            else if (defining) { push('tok-f', w); defining = false; }
            else if (/^\s*\(/.test(line.slice(i + w.length))) push('tok-f', w);
            else push('', w);
            i += w.length;
            continue;
        }
        push('', ch);
        i += 1;
    }
    return out;
}
