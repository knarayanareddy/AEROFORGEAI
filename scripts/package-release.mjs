#!/usr/bin/env node
// Stage the static production release and write SHA-256 checksums.
// Output: release/<scopeId>/{index.html,_headers,vercel.json,vendor/cadam/*,SHA256SUMS}
// Run after `npm run build:production`.
/* global console, process */
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const outDir = resolve(root, process.env.AEROFORGE_OUT_DIR || 'dist');
const scopeConfig = JSON.parse(await readFile(resolve(root, 'config/production-scope.json'), 'utf8'));
const scope = String(scopeConfig.scopeId || '');
if (!/^[a-z0-9][a-z0-9-]{1,63}$/.test(scope)) {
  console.error(`package release: FAIL — invalid scope identifier ${JSON.stringify(scope)}`);
  process.exit(1);
}
const releaseDir = resolve(root, 'release', scope);
const vendorFiles = [
  'vendor/cadam/openscad.js',
  'vendor/cadam/openscad.wasm',
  'vendor/cadam/openscad.d.ts',
  'vendor/cadam/LICENSE',
  'vendor/cadam/SOURCE-OFFER.txt',
  'vendor/cadam/ATTRIBUTION.md',
];
const files = ['index.html', '_headers', 'vercel.json', ...vendorFiles];

const contents = new Map();
for (const name of files) {
  try {
    contents.set(name, await readFile(resolve(outDir, name)));
  } catch {
    console.error(`package release: FAIL — missing ${outDir}/${name}. Run npm run build:production first.`);
    process.exit(1);
  }
}

const html = contents.get('index.html').toString('utf8');
if (!html.includes(scope)) {
  console.error(`package release: FAIL — index.html does not identify ${scope}`);
  process.exit(1);
}

// Refuse to stage headers whose CSP hashes do not match this index.html.
const headersCheck = spawnSync(process.execPath, ['scripts/generate-static-headers.mjs', '--check'], {
  cwd: root,
  env: { ...process.env, AEROFORGE_OUT_DIR: outDir },
  stdio: 'inherit',
});
if (headersCheck.status !== 0) {
  console.error('package release: FAIL — headers do not match index.html. Run npm run build:production first.');
  process.exit(1);
}

const checksumLines = files.map((name) => {
  const digest = createHash('sha256').update(contents.get(name)).digest('hex');
  return `${digest}  ${name}`;
});

await rm(releaseDir, { recursive: true, force: true });
await mkdir(releaseDir, { recursive: true });
for (const name of files) {
  const target = resolve(releaseDir, name);
  await mkdir(dirname(target), { recursive: true });
  await writeFile(target, contents.get(name));
}
await writeFile(resolve(releaseDir, 'SHA256SUMS'), `${checksumLines.join('\n')}\n`, 'utf8');

console.log(`release staged: release/${scope}`);
for (const line of checksumLines) console.log(`  ${line}`);
