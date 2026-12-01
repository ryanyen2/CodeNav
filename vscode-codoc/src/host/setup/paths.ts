/** Provisioning's commands and paths as plain values. No `vscode` import and no spawning, so vitest can load it. */
import * as path from 'node:path';

export const CODOC_PYTHON_VERSION = '3.11';

/** `shell` is true only for the uv installer, which is a pipeline. */
export interface CommandSpec {
    readonly command: string;
    readonly args: readonly string[];
    readonly shell: boolean;
}

function exeSuffix(platform: NodeJS.Platform): string {
    return platform === 'win32' ? '.exe' : '';
}

/** The `codoc` script inside the directory `uv tool dir --bin` printed. */
export function codocPath(binDir: string, platform: NodeJS.Platform): string {
    const dir = binDir.trim();
    if (dir.length === 0) {
        throw new Error('uv tool dir --bin returned an empty path, so the codoc executable cannot be found.');
    }
    return path.join(dir, `codoc${exeSuffix(platform)}`);
}

/** uv's standalone installer: constant pipelines, so nothing from the workspace reaches the shell. */
export function uvInstallerCommand(platform: NodeJS.Platform): CommandSpec {
    if (platform === 'win32') {
        return {
            command: 'powershell',
            args: ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', 'irm https://astral.sh/uv/install.ps1 | iex'],
            shell: true,
        };
    }
    return { command: 'sh', args: ['-c', 'curl -LsSf https://astral.sh/uv/install.sh | sh'], shell: true };
}

/** Where the installer puts `uv`; used directly, since the host's PATH changes only on restart. */
export function uvInstalledPath(home: string, platform: NodeJS.Platform): string {
    return path.join(home, '.local', 'bin', `uv${exeSuffix(platform)}`);
}

/**
 * `uv tool install` for the bundled wheel. `--with claude-agent-sdk`: `codoc realize`'s SDK engine
 * needs it and a wheel path cannot ask for an extra. `--reinstall`: the wheel is rebuilt without a version bump.
 */
export function uvToolInstallArgs(wheelPath: string): string[] {
    if (wheelPath.trim().length === 0) {
        throw new Error('uvToolInstallArgs: a wheel path is required.');
    }
    return ['tool', 'install', '--reinstall', '--python', CODOC_PYTHON_VERSION, '--with', 'claude-agent-sdk', wheelPath];
}

/** The one `codoc-*.whl` in a listing of `bundled/`. None, or more than one, is a packaging error. */
export function findBundledWheel(listing: readonly string[]): string {
    const wheels = listing.filter(name => name.startsWith('codoc') && name.endsWith('.whl'));
    if (wheels.length === 0) {
        throw new Error('No bundled codoc wheel found (expected exactly one codoc-*.whl). Run `npm run bundle-wheel`.');
    }
    if (wheels.length > 1) {
        throw new Error(`Multiple bundled codoc wheels found (${wheels.join(', ')}); expected exactly one.`);
    }
    return wheels[0];
}
