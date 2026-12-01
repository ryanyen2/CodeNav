/**
 * `.codoc/watch.pid`. The daemon's lock on it is the truth and Node cannot take that lock, so the
 * pid here is only a hint. The file is never removed: removing it under a running daemon would let a
 * second daemon lock a new file at the same path. No `vscode` import, so vitest can load it.
 */
import * as cp from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';

export function parsePid(text: string): number | undefined {
    const t = text.trim();
    return /^[1-9]\d*$/.test(t) ? Number(t) : undefined;
}

export function readPid(codocDir: string): number | undefined {
    try {
        return parsePid(fs.readFileSync(path.join(codocDir, 'watch.pid'), 'utf8'));
    } catch {
        return undefined;
    }
}

/** `ps` verdicts per pid, trusted for VERDICT_MS: bounds how long a recycled pid reads as a daemon. */
const verdicts = new Map<number, { ok: boolean; at: number }>();
const VERDICT_MS = 30_000;

/**
 * Whether the pidfile names a live `codoc watch` (EPERM still means alive; Windows has no `ps`).
 * `ps` runs async: this is asked on every `.codoc` change, on the thread that relays acks.
 */
export async function daemonRunning(codocDir: string): Promise<boolean> {
    const pid = readPid(codocDir);
    if (pid === undefined) return false;
    try {
        process.kill(pid, 0);
    } catch (e) {
        if ((e as NodeJS.ErrnoException).code !== 'EPERM') return false;
    }
    if (process.platform === 'win32') return true;
    const seen = verdicts.get(pid);
    if (seen && Date.now() - seen.at < VERDICT_MS) return seen.ok;
    const ok = await new Promise<boolean>(resolve => {
        cp.execFile('ps', ['-p', String(pid), '-o', 'command='], { encoding: 'utf8', timeout: 5_000 },
                    (err, command) => resolve(!err && command.includes('codoc') && command.includes('watch')));
    });
    verdicts.set(pid, { ok, at: Date.now() });
    return ok;
}
