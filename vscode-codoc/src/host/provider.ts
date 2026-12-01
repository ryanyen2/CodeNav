/**
 * The extension-host half of the tree editor. It relays files and nothing else: daemon output to
 * the page, the page's submissions to `inbox/ide.jsonl`. `tree.codoc` is only the handle VS Code opens.
 */
import * as fsp from 'node:fs/promises';
import * as path from 'node:path';
import * as vscode from 'vscode';

import type { HostToPage, PageToHost, Peek } from '../wire';
import type { Ack, Projection, Submission } from '../web/calc/projection';
import type { HistoryWindow } from '../web/calc/window';
import { symbolRange } from './symbol';

/** This client's inbox name: `inbox/ide.jsonl`, `inbox/ide.ack.jsonl`. */
const CLIENT = 'ide';

export class CodocEditorProvider implements vscode.CustomTextEditorProvider {
    static readonly viewType = 'codoc.tree-editor';
    private static panels = new Map<string, vscode.WebviewPanel>();

    constructor(private readonly context: vscode.ExtensionContext,
                private readonly realize: (root: string) => void,
                private readonly setLanguage: (root: string, tag: string) => Promise<void>) {}

    static toActive(m: HostToPage): void {
        for (const p of CodocEditorProvider.panels.values()) if (p.active) void p.webview.postMessage(m);
    }

    static find(replace = false): void {
        for (const p of CodocEditorProvider.panels.values()) void p.webview.postMessage({ kind: 'find', replace } satisfies HostToPage);
    }

    async resolveCustomTextEditor(document: vscode.TextDocument, panel: vscode.WebviewPanel): Promise<void> {
        const codocDir = path.dirname(document.uri.fsPath);
        const root = path.dirname(codocDir);
        panel.webview.options = { enableScripts: true, localResourceRoots: [vscode.Uri.joinPath(this.context.extensionUri, 'dist')] };
        panel.webview.html = this.html(panel.webview);
        CodocEditorProvider.panels.set(document.uri.toString(), panel);

        const post = (m: HostToPage) => void panel.webview.postMessage(m);
        const postProjection = async () => {
            const proj = await readJson<Projection>(path.join(codocDir, 'projection.json'));
            if (proj) post({ kind: 'projection', proj });
        };
        const postStatus = async () => {
            const st = await readJson<Record<string, unknown>>(path.join(codocDir, 'status.json'));
            // `terminal`: this host can run `codoc realize` where the person sees it.
            if (st) post({ kind: 'status', status: { ...st, terminal: true } });
        };

        // Tail the ack file from its current end.
        const ackPath = path.join(codocDir, 'inbox', `${CLIENT}.ack.jsonl`);
        let ackOffset = await sizeOf(ackPath);
        const drainAcks = async () => {
            const { lines, end } = await readFrom(ackPath, ackOffset);
            ackOffset = end;
            const acks: Ack[] = [];
            for (const line of lines) {
                try { acks.push(JSON.parse(line)); } catch { /* malformed: skipped (readFrom returns only whole lines) */ }
            }
            if (acks.length) post({ kind: 'acks', acks });
        };

        const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(vscode.Uri.file(codocDir), `{projection.json,status.json,inbox/${CLIENT}.ack.jsonl}`));
        const onChange = (uri: vscode.Uri) => {
            const name = path.basename(uri.fsPath);
            if (name === 'projection.json') void postProjection();
            else if (name === 'status.json') void postStatus();
            else if (name.endsWith('.ack.jsonl')) void drainAcks();
        };
        const subs = [watcher, watcher.onDidChange(onChange), watcher.onDidCreate(onChange)];
        panel.onDidDispose(() => {
            subs.forEach(s => s.dispose());
            if (CodocEditorProvider.panels.get(document.uri.toString()) === panel) CodocEditorProvider.panels.delete(document.uri.toString());
        });

        panel.webview.onDidReceiveMessage(async (msg: PageToHost) => {
            switch (msg.kind) {
                case 'ready':
                    await postProjection();
                    await postStatus();
                    return;
                case 'submit':
                    if (msg.subs?.length) await appendSubmissions(codocDir, msg.subs);
                    return;
                case 'open-cite':
                    if (msg.symbol) await openSymbol(root, msg.symbol, panel.viewColumn);
                    return;
                case 'peek':
                    if (msg.symbol) post({ kind: 'peek', symbol: msg.symbol, peek: await peekSymbol(root, msg.symbol) });
                    return;
                case 'history': {
                    const history = await readJson<HistoryWindow>(path.join(codocDir, 'history.json'));
                    if (history) post({ kind: 'history', history });
                    return;
                }
                case 'set-language':
                    // The CLI normalizes the tag; the daemon republishes status.json with it.
                    if (msg.tag) await this.setLanguage(root, msg.tag)
                        .catch(err => post({ kind: 'notice', text: `The language was not set: ${(err as Error).message}` }));
                    return;
                case 'realize':
                    this.realize(root);
                    return;
            }
        });
    }

    private html(webview: vscode.Webview): string {
        const nonce = Math.random().toString(36).slice(2) + Date.now().toString(36);
        const asset = (...p: string[]) => webview.asWebviewUri(vscode.Uri.joinPath(this.context.extensionUri, 'dist', 'webview', ...p));
        return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${webview.cspSource} 'unsafe-inline'; script-src 'nonce-${nonce}'; font-src ${webview.cspSource}; img-src ${webview.cspSource};" />
<link rel="stylesheet" href="${asset('app.css')}" /><title>codoc</title></head>
<body><div id="app"></div><script nonce="${nonce}" src="${asset('app.js')}"></script></body></html>`;
    }
}

async function readJson<T>(p: string): Promise<T | null> {
    try {
        return JSON.parse(await fsp.readFile(p, 'utf8')) as T;
    } catch {
        return null;
    }
}

async function sizeOf(p: string): Promise<number> {
    try { return (await fsp.stat(p)).size; } catch { return 0; }
}

/** The complete lines of `p` from byte `offset` on, and the offset past their end. */
async function readFrom(p: string, offset: number): Promise<{ lines: string[]; end: number }> {
    try {
        const fh = await fsp.open(p, 'r');
        try {
            const st = await fh.stat();
            // Shorter than the offset: the daemon rotated it. Re-read it, or every block stays held.
            if (st.size < offset) offset = 0;
            if (st.size <= offset) return { lines: [], end: offset };
            const buf = Buffer.alloc(st.size - offset);
            await fh.read(buf, 0, buf.length, offset);
            const text = buf.toString('utf8');
            const last = text.lastIndexOf('\n');
            if (last < 0) return { lines: [], end: offset };
            return { lines: text.slice(0, last).split('\n').filter(Boolean), end: offset + Buffer.byteLength(text.slice(0, last + 1)) };
        } finally {
            await fh.close();
        }
    } catch {
        return { lines: [], end: offset };
    }
}

async function appendSubmissions(codocDir: string, subs: Submission[]): Promise<void> {
    const dir = path.join(codocDir, 'inbox');
    await fsp.mkdir(dir, { recursive: true });
    // `at` orders this line among every client's (docs/concurrency.md).
    const at = Date.now();
    const body = subs.map(s => JSON.stringify({ cid: s.cid, kind: s.kind, target: s.target, payload: s.payload, batch: s.batch, plan: s.plan ?? null, at })).join('\n') + '\n';
    await fsp.appendFile(path.join(dir, `${CLIENT}.jsonl`), body, 'utf8');
}

/** The file `symbol` names, only when it is under `root`; a symbol without `::` is a whole file. */
function fileOf(root: string, symbol: string): string | null {
    const at = symbol.indexOf('::');
    const file = path.resolve(root, at < 0 ? symbol : symbol.slice(0, at));
    return file.startsWith(path.resolve(root) + path.sep) ? file : null;
}

/** The group code last opened in; later citations open there as tabs, not in a new group. */
let codeColumn: vscode.ViewColumn | undefined;

/** The last code group if still open and not the tree's; else any other group; else beside. */
function codeGroup(tree: vscode.ViewColumn | undefined): vscode.ViewColumn {
    const open = vscode.window.tabGroups.all.map(g => g.viewColumn).filter(c => c !== tree);
    if (codeColumn !== undefined && open.includes(codeColumn)) return codeColumn;
    return open[0] ?? vscode.ViewColumn.Beside;
}

/** Open the code `symbol` names in the code group, its lines selected when found. */
async function openSymbol(root: string, symbol: string, tree: vscode.ViewColumn | undefined): Promise<void> {
    const file = fileOf(root, symbol);
    if (!file) return;
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(file));
    const editor = await vscode.window.showTextDocument(doc, { preview: false, viewColumn: codeGroup(tree) });
    codeColumn = editor.viewColumn;
    const r = symbolRange(doc.getText(), symbol);
    if (!r) return;
    const range = new vscode.Range(r.from, 0, r.to, doc.lineAt(r.to).text.length);
    editor.selection = new vscode.Selection(range.start, range.end);
    editor.revealRange(range, vscode.TextEditorRevealType.InCenterIfOutsideViewport);
}

const PEEK_MAX = 3000;

/** The symbol's file for the preview (cut to PEEK_MAX lines around it), and its own lines. */
async function peekSymbol(root: string, symbol: string): Promise<Peek | null> {
    const file = fileOf(root, symbol);
    if (!file) return null;
    let text: string;
    try { text = await fsp.readFile(file, 'utf8'); } catch { return null; }
    const r = symbolRange(text, symbol);
    if (!r) return null;
    const lines = text.split('\n');
    const first = lines.length <= PEEK_MAX ? 0 : Math.max(0, Math.min(r.from - PEEK_MAX / 2, lines.length - PEEK_MAX));
    return { symbol, file: path.relative(root, file), first: first + 1, lines: lines.slice(first, first + PEEK_MAX),
             from: r.from + 1, to: r.to + 1 };
}
