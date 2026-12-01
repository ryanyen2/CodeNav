/**
 * provider.ts: the extension-host half of the `Codoc Tree` custom editor.
 *
 * It relays files and nothing else. It posts `projection.json` and
 * `status.json` to the page when they change, appends the page's submissions
 * to `.codoc/inbox/ide.jsonl`, tails `.codoc/inbox/ide.ack.jsonl` and posts
 * the daemon's acks back, answers a `history` request with `history.json`,
 * sets the tree's language with `codoc lang`, runs `codoc realize` in a
 * terminal, and opens the code a citation names. It holds no document model
 * and compares nothing.
 *
 * The custom editor is registered for `.codoc/tree.codoc`, the daemon's
 * Markdown export. That file is only the handle VS Code opens; the page is
 * drawn from the projection, and the export is never read or written here.
 */
import * as fsp from 'node:fs/promises';
import * as path from 'node:path';
import * as vscode from 'vscode';

import type { HostToPage, PageToHost, Peek } from '../wire';
import type { Ack, Projection, Submission } from '../web/calc/projection';
import type { HistoryWindow } from '../web/calc/window';
import { symbolRange } from './symbol';

/** This client's name in the daemon's inbox: `inbox/ide.jsonl`, `inbox/ide.ack.jsonl`. */
const CLIENT = 'ide';

export class CodocEditorProvider implements vscode.CustomTextEditorProvider {
    static readonly viewType = 'codoc.tree-editor';
    private static panels = new Map<string, vscode.WebviewPanel>();

    /** `realize` runs `codoc realize` in the given repository, in a terminal where the person can
     *  watch it; `setLanguage` runs `codoc lang <tag>` there to completion. */
    constructor(private readonly context: vscode.ExtensionContext,
                private readonly realize: (root: string) => void,
                private readonly setLanguage: (root: string, tag: string) => Promise<void>) {}

    /** Send a message to the codoc editor the person is looking at. */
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
            // `status.json` carries `actor`, the person the daemon stamps on the `ide` inbox, and
            // `doc_language`, the language the daemon writes in. `terminal`: this host can run
            // `codoc realize` where the person sees it.
            if (st) post({ kind: 'status', status: { ...st, terminal: true } });
        };

        // Acks: tail the ack file from its current end.
        const ackPath = path.join(codocDir, 'inbox', `${CLIENT}.ack.jsonl`);
        let ackOffset = await sizeOf(ackPath);
        const drainAcks = async () => {
            const { lines, end } = await readFrom(ackPath, ackOffset);
            ackOffset = end;
            const acks: Ack[] = [];
            for (const line of lines) {
                try { acks.push(JSON.parse(line)); } catch { /* torn line: the next drain sees it whole */ }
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
                    // The CLI checks and normalizes the tag, as the hub does; the
                    // daemon wakes on config.json and republishes status.json with it.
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

// ── files ────────────────────────────────────────────────────────────────────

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
            // The daemon trims this file to its newest lines when a session
            // opens, so a file shorter than the offset has been rotated. Read
            // it from the start; skipping it would leave every block held.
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
    // `at` orders this line among every client's (docs/concurrency.md, A submission's path).
    const at = Date.now();
    const body = subs.map(s => JSON.stringify({ cid: s.cid, kind: s.kind, target: s.target, payload: s.payload, batch: s.batch, plan: s.plan ?? null, at })).join('\n') + '\n';
    await fsp.appendFile(path.join(dir, `${CLIENT}.jsonl`), body, 'utf8');
}

/** The file `symbol` (`file::symbol_path`) names, under `root` and nowhere else.
 *  A symbol with no `::` names a whole file. */
function fileOf(root: string, symbol: string): string | null {
    const at = symbol.indexOf('::');
    const file = path.resolve(root, at < 0 ? symbol : symbol.slice(0, at));
    return file.startsWith(path.resolve(root) + path.sep) ? file : null;
}

/** The editor group code opens in, once one has: every later citation opens
 *  there as a tab, rather than in a new group beside whichever is active. */
let codeColumn: vscode.ViewColumn | undefined;

/** Where code opens: the group it opened in last, when that is still there and
 *  is not the tree's; else any other open group; else a new one beside the tree. */
function codeGroup(tree: vscode.ViewColumn | undefined): vscode.ViewColumn {
    const open = vscode.window.tabGroups.all.map(g => g.viewColumn).filter(c => c !== tree);
    if (codeColumn !== undefined && open.includes(codeColumn)) return codeColumn;
    return open[0] ?? vscode.ViewColumn.Beside;
}

/** Open the code `symbol` names as a tab in the code group, with its lines
 *  selected (`symbolRange`), or at the top of the file when they are not found. */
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

const PEEK_MAX = 3000;      // lines of a file the preview holds; a longer file is cut around the symbol

/** The file `symbol` is in, for the preview to show whole, and the lines that are the symbol's own. */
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
             from: r.from + 1, to: r.to + 1, more: 0 };
}
