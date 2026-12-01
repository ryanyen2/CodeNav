/** Arguments for `codoc serve`, the hub. No `vscode` import, so vitest can load it. */

export const DEFAULT_HUB_PORT = 8787;

export interface ServeOptions {
    root: string;
    port?: number;
    /** The built editor bundle, `dist/webview`. */
    staticDir?: string;
    /** Through a cloudflared tunnel; the hub refuses without GitHub auth. */
    tunnel?: boolean;
}

export function serveArgs(opts: ServeOptions): string[] {
    const args = ['serve', '--root', opts.root, '--port', String(opts.port ?? DEFAULT_HUB_PORT)];
    if (opts.staticDir) args.push('--static-dir', opts.staticDir);
    if (opts.tunnel) args.push('--tunnel');
    return args;
}
