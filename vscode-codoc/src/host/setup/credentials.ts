/**
 * The setup step that picks the LLM provider: Claude Code (no key), or an OpenAI or Anthropic key.
 * The choice goes to `.env` (setup/env-file.ts), never onto a command line.
 */
import * as vscode from 'vscode';
import * as cp from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';

import { output } from '../output';
import { ignoreEnvFile, providerEnvVars, upsertEnvLines, type CodocProvider } from './env-file';

const CLAUDE_BILLING_CAVEAT =
    'codoc will reuse your Claude Code login (no separate API key). '
    + 'Headless Claude usage bills against your Claude subscription, and codoc pauses if your monthly credits run out. '
    + 'Switch to an API key any time with "codoc: Set up codoc".';

const CLAUDE_BILLING_URL = 'https://support.claude.com/en/articles/11145838-using-claude-code-with-your-pro-or-max-plan';

/** Whether `claude --version` answers within 5s. Login is not checked; the first model call shows it. */
function claudeCliPresent(): Promise<boolean> {
    return new Promise<boolean>(resolve => {
        let child: cp.ChildProcess;
        try {
            child = cp.spawn('claude', ['--version'], { shell: false });
        } catch {
            resolve(false);
            return;
        }
        const timer = setTimeout(() => {
            try { child.kill(); } catch { /* already gone */ }
            resolve(false);
        }, 5000);
        child.on('error', () => { clearTimeout(timer); resolve(false); });
        child.on('close', code => { clearTimeout(timer); resolve(code === 0); });
    });
}

/** Merge `vars` into `.env` by a rename, so no process reads half a file. */
function writeEnvVars(rootDir: string, vars: Record<string, string>): void {
    const target = path.join(rootDir, '.env');
    let existing = '';
    try {
        existing = fs.readFileSync(target, 'utf8');
    } catch {
        // no .env yet
    }
    const tmp = `${target}.tmp.${process.pid}`;
    fs.writeFileSync(tmp, upsertEnvLines(existing, vars), { encoding: 'utf8' });
    fs.renameSync(tmp, target);
    output().appendLine(`codoc: wrote ${Object.keys(vars).join(', ')} to ${target}`);
}

function validateKey(prefix: string, label: string): (value: string) => string | undefined {
    return value => {
        const v = value.trim();
        if (v.length === 0) return `An ${label} API key is required (or press Escape to add one later).`;
        if (!v.startsWith(prefix)) return `That does not look like an ${label} key (expected it to start with "${prefix}").`;
        if (v.length < 20) return 'That key looks too short to be valid.';
        return undefined;
    };
}

/** Ask for a provider and write it to `.env`. Dismissing the key prompt writes nothing. */
export async function bootstrapCredentials(rootDir: string): Promise<void> {
    const claudeAvailable = await claudeCliPresent();

    type Choice = vscode.QuickPickItem & { id: CodocProvider };
    const items: Choice[] = [
        {
            id: 'claude',
            label: '$(sparkle) Use Claude Code (no API key)',
            description: claudeAvailable ? 'Recommended' : 'Claude Code CLI not detected on PATH',
            detail: 'Reuses your existing Claude Code login. Usage bills against your Claude subscription.',
        },
        { id: 'openai', label: '$(key) Use an OpenAI API key', detail: 'Run codoc on OpenAI with your own key.' },
        { id: 'anthropic', label: '$(key) Use an Anthropic API key', detail: 'Run codoc on the Anthropic API with your own key.' },
    ];
    const pick = await vscode.window.showQuickPick(items, {
        title: 'codoc: choose a provider',
        placeHolder: 'Which model provider should codoc use? (Esc selects Claude Code)',
        ignoreFocusOut: true,
    });
    const chosen: CodocProvider = pick?.id ?? 'claude';

    if (chosen === 'claude') {
        writeEnvVars(rootDir, providerEnvVars('claude'));
        if (!claudeAvailable) {
            void vscode.window.showWarningMessage(
                'codoc will use Claude Code, but the `claude` CLI was not found on PATH. '
                + 'Install Claude Code, or run "codoc: Set up codoc" again and pick an API key.');
        } else {
            void vscode.window.showInformationMessage(CLAUDE_BILLING_CAVEAT, 'Learn more').then(choice => {
                if (choice === 'Learn more') void vscode.env.openExternal(vscode.Uri.parse(CLAUDE_BILLING_URL));
            });
        }
        return;
    }

    const openai = chosen === 'openai';
    const label = openai ? 'OpenAI' : 'Anthropic';
    const key = await vscode.window.showInputBox({
        title: `codoc: ${label} API key`,
        prompt: `Paste an ${label} API key for codoc.`,
        password: true,
        ignoreFocusOut: true,
        placeHolder: openai ? 'sk-…' : 'sk-ant-…',
        validateInput: validateKey(openai ? 'sk-' : 'sk-ant-', label),
    });
    if (key === undefined || key.trim().length === 0) {
        output().appendLine(`codoc: no ${chosen} key given. codoc has no provider until one is added.`);
        return;
    }
    ignoreEnvFile(rootDir);
    writeEnvVars(rootDir, providerEnvVars(chosen, key.trim()));
}
