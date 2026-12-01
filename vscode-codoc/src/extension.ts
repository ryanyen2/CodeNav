/**
 * Activation: registers the tree editor and the commands, keeps a daemon running, paints the
 * status bar. `reconcileDaemon` runs on activation, a timer, a trust grant and every `.codoc` change.
 */
import * as cp from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';
import * as vscode from 'vscode';

import { resetDaemonBackoff, startDaemon, stopDaemon } from './host/daemon-manager';
import { output } from './host/output';
import { CodocEditorProvider } from './host/provider';
import { serveArgs } from './host/serve-manager';
import { bootstrapCredentials } from './host/setup/credentials';
import { ProvisionCancelledError, WorkspaceUntrustedError, cachedCodoc, ensureUv, provisionCodoc } from './host/setup/provision';
import { runInTerminal } from './host/terminal';
import { Workspace, statusBarView } from './host/workspace';

const DAEMON_RECONCILE_MS = 15_000;

/** Run a codoc command to completion, copying its output to the channel. */
function runCodoc(codocPath: string, args: readonly string[], rootDir: string): Promise<void> {
    return new Promise((resolve, reject) => {
        const child = cp.spawn(codocPath, args, { cwd: rootDir, env: { ...process.env, PYTHONUNBUFFERED: '1' } });
        child.stdout.on('data', d => output().append(String(d)));
        child.stderr.on('data', d => output().append(String(d)));
        child.on('error', reject);
        child.on('close', code => (code === 0 ? resolve() : reject(new Error(`codoc ${args[0]} exited with ${code}`))));
    });
}

/** uv, the Python core, the provider (building the tree calls the model), the first tree, the daemon. */
async function runSetup(context: vscode.ExtensionContext, state: Workspace): Promise<void> {
    if (!vscode.workspace.isTrusted) {
        const choice = await vscode.window.showWarningMessage('codoc installs and runs a Python core, so it needs a trusted workspace.', 'Trust Workspace');
        if (choice === 'Trust Workspace') await vscode.commands.executeCommand('workbench.trust.manage');
        return;
    }
    const rootDir = state.rootDir;
    if (!rootDir) { void vscode.window.showInformationMessage('Open a folder before setting up codoc.'); return; }
    const log = output();
    state.setProvisioning(true);
    try {
        log.appendLine('codoc: checking for uv…');
        const uv = await ensureUv();
        log.appendLine('codoc: installing the codoc core…');
        const codoc = await provisionCodoc(context, uv);
        log.appendLine('codoc: choosing the provider…');
        await bootstrapCredentials(rootDir);
        log.appendLine('codoc: indexing the repo and building the feature tree…');
        if (!state.initialized) {
            await vscode.window.withProgress(
                { location: vscode.ProgressLocation.Notification, title: 'codoc: indexing your repo and building the feature tree…' },
                () => runCodoc(codoc, ['init', '--root', rootDir], rootDir),
            );
        }
        log.appendLine('codoc: starting the daemon…');
        await startDaemon(codoc, rootDir);
        await vscode.commands.executeCommand('setContext', 'codoc.ready', true);
        void vscode.window.showInformationMessage('codoc is set up.', 'Open Tree').then(c => { if (c === 'Open Tree') void vscode.commands.executeCommand('codoc.open'); });
    } catch (err) {
        if (err instanceof ProvisionCancelledError) return;
        const msg = err instanceof WorkspaceUntrustedError ? err.message : `codoc setup failed: ${(err as Error).message}`;
        log.appendLine(`codoc: ${msg}`);
        const choice = await vscode.window.showErrorMessage(msg, 'Retry', 'View Log');
        if (choice === 'Retry') await runSetup(context, state);
        else if (choice === 'View Log') log.show();
    } finally {
        state.setProvisioning(false);
    }
}

export function activate(context: vscode.ExtensionContext): void {
    const state = new Workspace();
    context.subscriptions.push(state);

    const term = (name: string, args: string[], cwd = state.rootDir) => {
        const codoc = cachedCodoc(context);
        if (!codoc || !cwd) { void vscode.window.showWarningMessage('codoc is not set up yet. Run "codoc: Set up codoc".'); return; }
        void runInTerminal(codoc, name, args, cwd);
    };

    const setLanguage = (root: string, tag: string): Promise<void> => {
        const codoc = cachedCodoc(context);
        return codoc ? runCodoc(codoc, ['lang', tag, '--root', root], root) : Promise.reject(new Error('codoc is not set up yet'));
    };
    context.subscriptions.push(vscode.window.registerCustomEditorProvider(
        CodocEditorProvider.viewType, new CodocEditorProvider(context, root => term('realize', ['realize'], root), setLanguage),
        { webviewOptions: { retainContextWhenHidden: true }, supportsMultipleEditorsPerDocument: false }));

    const bar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
    const paint = () => {
        const v = statusBarView(state, !!cachedCodoc(context));
        bar.text = v.text; bar.tooltip = v.tooltip; bar.command = v.command;
        bar.backgroundColor = v.warn ? new vscode.ThemeColor('statusBarItem.warningBackground') : undefined;
        bar.show();
    };
    paint();
    context.subscriptions.push(bar, state.onDidChange(paint));

    const reconcileDaemon = (): void => {
        if (!vscode.workspace.isTrusted || !state.rootDir || !state.initialized) return;
        const codoc = cachedCodoc(context);
        if (codoc) void startDaemon(codoc, state.rootDir);
    };
    reconcileDaemon();
    // Repaint on the tick too: a daemon that exits writes no file we watch.
    const daemonTicker = setInterval(() => { reconcileDaemon(); void state.probe(); paint(); }, DAEMON_RECONCILE_MS);
    context.subscriptions.push({ dispose: () => clearInterval(daemonTicker) },
        vscode.workspace.onDidGrantWorkspaceTrust(() => reconcileDaemon()),
        state.onDidChange(() => reconcileDaemon()),
        { dispose: () => stopDaemon() });

    const staticDir = vscode.Uri.joinPath(context.extensionUri, 'dist', 'webview').fsPath;
    const serve = (tunnel: boolean) => { if (state.rootDir) term('serve', serveArgs({ root: state.rootDir, staticDir, tunnel })); };
    context.subscriptions.push(
        vscode.commands.registerCommand('codoc.setup', () => runSetup(context, state)),
        vscode.commands.registerCommand('codoc.startDaemon', () => {
            if (!state.rootDir) return;
            // A person asked: retry whatever the crash budget says.
            resetDaemonBackoff();
            const codoc = cachedCodoc(context);
            if (!codoc) { void vscode.commands.executeCommand('codoc.setup'); return; }
            void startDaemon(codoc, state.rootDir).then(started => {
                if (!started) void vscode.window.showInformationMessage('A codoc daemon is already running for this repo.');
            });
        }),
        vscode.commands.registerCommand('codoc.open', async () => {
            if (!state.codocDir) { void vscode.window.showInformationMessage('Open a folder with a .codoc workspace, or run "codoc: Set up codoc".'); return; }
            // The editor opens on tree.codoc; an empty one stands in until the daemon exports it.
            const uri = vscode.Uri.file(path.join(state.codocDir, 'tree.codoc'));
            if (!fs.existsSync(uri.fsPath)) fs.writeFileSync(uri.fsPath, '', 'utf8');
            await vscode.commands.executeCommand('vscode.openWith', uri, CodocEditorProvider.viewType);
        }),
        vscode.commands.registerCommand('codoc.realize', () => term('realize', ['realize'])),
        vscode.commands.registerCommand('codoc.serve.start', () => serve(false)),
        vscode.commands.registerCommand('codoc.serve.startTunnel', () => serve(true)),
        vscode.commands.registerCommand('codoc.find', () => CodocEditorProvider.find(false)),
        vscode.commands.registerCommand('codoc.replace', () => CodocEditorProvider.find(true)),
        vscode.commands.registerCommand('codoc.toggleOutline', () => CodocEditorProvider.toActive({ kind: 'outline' })),
        vscode.commands.registerCommand('codoc.goTo', () => CodocEditorProvider.toActive({ kind: 'go-to' })),
        // Swallows keys the page handles itself (⌘B, ⌘K) so VS Code does not act on them too.
        vscode.commands.registerCommand('codoc.pageKey', () => undefined),
        vscode.window.registerUriHandler({ handleUri(uri) { if (uri.path === '/setup') void vscode.commands.executeCommand('codoc.setup'); } }),
    );

    if (state.rootDir && !state.initialized && !cachedCodoc(context) && vscode.workspace.isTrusted) {
        void vscode.window.showInformationMessage('codoc can index this repo and build a feature tree for it.', 'Set up codoc')
            .then(c => { if (c === 'Set up codoc') void vscode.commands.executeCommand('codoc.setup'); });
    }
}

export function deactivate(): void {
    stopDaemon();
}
