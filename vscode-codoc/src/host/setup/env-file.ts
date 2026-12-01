/**
 * The repository's `.env`, where setup writes the provider: every codoc process (daemon, hooks,
 * MCP server) loads it, and the extension starts few of them. No `vscode` import, so vitest can load it.
 */
import * as cp from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';

export type CodocProvider = 'claude' | 'openai' | 'anthropic';

/** Merge `vars` into `.env` text: a present key is rewritten in place, a new one appended, every other line kept. */
export function upsertEnvLines(existingText: string, vars: Record<string, string>): string {
    const keys = Object.keys(vars);
    if (keys.length === 0) return existingText;

    const pending = new Set(keys);
    const lines = existingText.length > 0 ? existingText.split(/\r?\n/) : [];
    // Drop the empty element a final newline leaves, or each upsert adds a blank line.
    if (/\r?\n$/.test(existingText)) lines.pop();

    const updated = lines.map(rawLine => {
        const trimmed = rawLine.trim();
        if (trimmed.length === 0 || trimmed.startsWith('#')) return rawLine;
        const body = trimmed.startsWith('export ') ? trimmed.slice('export '.length).trimStart() : trimmed;
        const eq = body.indexOf('=');
        if (eq <= 0) return rawLine;
        const key = body.slice(0, eq).trim();
        if (!pending.has(key)) return rawLine;
        pending.delete(key);
        return `${key}=${quoteValue(vars[key])}`;
    });
    for (const key of keys) {
        if (pending.has(key)) updated.push(`${key}=${quoteValue(vars[key])}`);
    }
    return updated.join('\n') + '\n';
}

/** `CODOC_PROVIDER`, plus the API key `openai` and `anthropic` require (`claude` reuses the Claude Code login). */
export function providerEnvVars(provider: CodocProvider, key?: string): Record<string, string> {
    const vars: Record<string, string> = { CODOC_PROVIDER: provider };
    if (provider === 'openai' || provider === 'anthropic') {
        if (!key || key.trim().length === 0) {
            throw new Error(`providerEnvVars('${provider}', …) requires an API key.`);
        }
        vars[provider === 'openai' ? 'OPENAI_API_KEY' : 'ANTHROPIC_API_KEY'] = key.trim();
    }
    return vars;
}

/**
 * Add `.env` to `.gitignore` unless git already ignores it, so a key is never committed.
 * `check-ignore` exits 1 only for a path inside a repository that is not ignored.
 */
export function ignoreEnvFile(rootDir: string): void {
    if (cp.spawnSync('git', ['-C', rootDir, 'check-ignore', '-q', '.env']).status !== 1) return;
    const gitignore = path.join(rootDir, '.gitignore');
    let text = '';
    try { text = fs.readFileSync(gitignore, 'utf8'); } catch { /* no .gitignore yet */ }
    fs.writeFileSync(gitignore, text + (text && !text.endsWith('\n') ? '\n' : '') + '.env\n', 'utf8');
}

/** Bare when a plain token, otherwise double-quoted with `\` and `"` escaped. */
function quoteValue(value: string): string {
    if (value.length === 0) return '';
    if (/^[A-Za-z0-9_./:@+-]+$/.test(value)) return value;
    return `"${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
}
