/** Where in a file the symbol a citation names is. No `vscode` import, so vitest can load it. */

/**
 * Offset of `symbol` (`file::symbol_path`) in `text`: its definition, else its first occurrence;
 * -1 when absent or a whole file. Lookarounds, not `\b`, so `#run` and `$el` match whole.
 */
export function symbolOffset(text: string, symbol: string): number {
    const at = symbol.indexOf('::');
    const leaf = at < 0 ? '' : symbol.slice(at + 2).split('.').pop();
    if (!leaf) return -1;
    const name = `(?<![\\w$#])${leaf.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?![\\w$])`;
    const m = new RegExp(`\\b(?:def|class|function|const|let|var|async function)\\s+${name}`).exec(text)
        ?? new RegExp(name).exec(text);
    return m ? m.index : -1;
}

const indentOf = (line: string) => line.length - line.trimStart().length;
const TOP_DEF = /^(?:@|def |async def |class |function |async function |export |const \w+ = (?:async )?\()/;

/**
 * Lines (0-based, inclusive) `symbol` spans: its decorators to the last line indented under it,
 * plus a closing bracket at its indent. `__module__` is the file's top. Null when not found.
 */
export function symbolRange(text: string, symbol: string): { from: number; to: number } | null {
    const lines = text.split('\n');
    const last = () => { let i = lines.length - 1; while (i > 0 && !lines[i].trim()) i--; return i; };
    if (symbol.endsWith('::__module__')) {
        const end = lines.findIndex((l, i) => i > 0 && TOP_DEF.test(l));
        let to = (end < 0 ? last() + 1 : end) - 1;
        while (to > 0 && !lines[to].trim()) to--;
        return { from: 0, to: Math.max(0, to) };
    }
    const off = symbolOffset(text, symbol);
    if (off < 0) return null;
    const at = text.slice(0, off).split('\n').length - 1;
    const ind = indentOf(lines[at]);
    let from = at, to = at;
    while (from > 0 && lines[from - 1].trim().startsWith('@') && indentOf(lines[from - 1]) === ind) from--;
    for (let i = to + 1; i < lines.length; i++) {
        const l = lines[i];
        if (!l.trim()) continue;
        if (indentOf(l) > ind) { to = i; continue; }
        if (indentOf(l) === ind && /^[)}\]]/.test(l.trimStart())) {
            to = i;
            if (/[:{]\s*$/.test(l)) continue;          // `) -> int:`, `} else {`: the definition goes on
        }
        break;
    }
    return { from, to };
}
