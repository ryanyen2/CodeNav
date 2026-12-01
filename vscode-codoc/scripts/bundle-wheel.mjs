// Builds the codoc wheel into bundled/ for the VSIX; setup installs it with `uv tool install`.
// Run by `npm run bundle-wheel` and `vscode:prepublish`; needs `uv`.
import { execFileSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { readdirSync, rmSync, mkdirSync, existsSync } from 'node:fs';

const here = dirname(fileURLToPath(import.meta.url));
const extDir = join(here, '..');
const repoRoot = join(extDir, '..'); // pyproject.toml
const bundled = join(extDir, 'bundled');

mkdirSync(bundled, { recursive: true });

// Exactly one wheel ships.
for (const f of readdirSync(bundled)) {
  if (f.endsWith('.whl')) rmSync(join(bundled, f));
}

console.log('Building codoc wheel with uv …');
execFileSync('uv', ['build', '--wheel', '--out-dir', bundled], {
  cwd: repoRoot,
  stdio: 'inherit',
});

// `uv build --out-dir` writes a `.gitignore` of `*` that would hide the tracked .gitkeep.
const uvIgnore = join(bundled, '.gitignore');
if (existsSync(uvIgnore)) rmSync(uvIgnore);

const wheels = readdirSync(bundled).filter((f) => f.endsWith('.whl'));
if (wheels.length !== 1) {
  throw new Error(
    `expected exactly one wheel in bundled/, found: ${wheels.join(', ') || '(none)'}`,
  );
}
console.log(`Bundled ${wheels[0]}`);
