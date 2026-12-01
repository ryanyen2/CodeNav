// Builds the three bundles in `dist/`. `--watch` rebuilds on change.
import esbuild from 'esbuild';
import { dirname, join } from 'path';
import { fileURLToPath } from 'url';

const here = dirname(fileURLToPath(import.meta.url));
const watch = process.argv.includes('--watch');

const bundles = [
    // The extension host; VS Code provides `vscode`.
    { entryPoints: [join(here, 'src', 'extension.ts')], outfile: join(here, 'dist', 'extension.js'),
      format: 'cjs', platform: 'node', external: ['vscode'] },
    // The editor page; its CSS import is emitted as dist/webview/app.css.
    { entryPoints: [join(here, 'src', 'web', 'editor', 'app.ts')], outfile: join(here, 'dist', 'webview', 'app.js'),
      format: 'iife', platform: 'browser', loader: { '.woff2': 'file' }, assetNames: 'fonts/[name]' },
    // The hub's host shim, loaded before app.js.
    { entryPoints: [join(here, 'src', 'web', 'hub.ts')], outfile: join(here, 'dist', 'webview', 'hub.js'),
      format: 'iife', platform: 'browser' },
];

async function build() {
    const contexts = await Promise.all(bundles.map(b => esbuild.context({ ...b, bundle: true, sourcemap: true })));
    if (watch) {
        await Promise.all(contexts.map(c => c.watch()));
        console.log('Watching...');
    } else {
        await Promise.all(contexts.map(c => c.rebuild()));
        await Promise.all(contexts.map(c => c.dispose()));
    }
}

build().catch(() => process.exit(1));
