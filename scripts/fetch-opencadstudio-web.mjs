#!/usr/bin/env node
// Fetch and verify the pinned OpenCADStudio web release into vendor/.
//
// The web build is large (~104 MiB zipped, ~304 MiB extracted, with a 223 MB
// WASM file). It is NOT committed to git: run `npm run fetch:opencadstudio-web`
// on a machine or server that needs the /opencadstudio/ workspace.
//
// The zip is verified against the SHA-256 recorded in docs/cad-studio-research.md
// before extraction. OpenCADStudio is GPL-3.0; see third_party/opencadstudio/.
/* global console, fetch, process */
import { createHash } from 'node:crypto';
import { createWriteStream } from 'node:fs';
import {
  cp,
  lstat,
  mkdir,
  readdir,
  readFile,
  rename,
  rm,
  stat,
  writeFile,
} from 'node:fs/promises';
import { dirname, join, relative, resolve } from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { spawnSync } from 'node:child_process';

export const OCS_RELEASE_TAG = 'v2026.52';
export const OCS_SOURCE_URL = 'https://github.com/HakanSeven12/OpenCADStudio';
export const OCS_SOURCE_COMMIT = 'a9f1cba740f1cf0665d356f4d4ab710a8258600b';
export const OCS_RELEASE_URL =
  'https://github.com/HakanSeven12/OpenCADStudio/releases/download/v2026.52/OpenCADStudio-v2026.52-web.zip';
export const OCS_RELEASE_SHA256 =
  '4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4';
export const OCS_RELEASE_BYTES = 109257693;

const root = resolve(import.meta.dirname, '..');
const vendorDir = join(root, 'vendor');
const cacheDir = join(vendorDir, 'opencadstudio-web-cache');
const zipPath = join(cacheDir, `OpenCADStudio-${OCS_RELEASE_TAG}-web.zip`);
const outDir = join(vendorDir, 'opencadstudio-web');
const tmpDir = join(vendorDir, `opencadstudio-web.extract-${process.pid}`);

async function sha256File(path) {
  const data = await readFile(path);
  return createHash('sha256').update(data).digest('hex');
}

async function download(url, dest) {
  console.log(`downloading ${url}`);
  const response = await fetch(url, { redirect: 'follow' });
  if (!response.ok || !response.body) {
    throw new Error(`download failed: HTTP ${response.status}`);
  }
  await mkdir(dirname(dest), { recursive: true });
  const temp = `${dest}.part`;
  await pipeline(Readable.fromWeb(response.body), createWriteStream(temp));
  await rename(temp, dest);
}

async function ensureZip() {
  await mkdir(cacheDir, { recursive: true });
  if (await stat(zipPath).then(() => true).catch(() => false)) {
    const existing = await sha256File(zipPath);
    const info = await stat(zipPath);
    if (existing === OCS_RELEASE_SHA256 && info.size === OCS_RELEASE_BYTES) {
      console.log(`cache hit: ${relative(root, zipPath)} (${info.size} bytes, sha256 ok)`);
      return;
    }
    console.log('cached zip does not match the pinned release; downloading again');
    await rm(zipPath, { force: true });
  }
  await download(OCS_RELEASE_URL, zipPath);
  const info = await stat(zipPath);
  const digest = await sha256File(zipPath);
  if (digest !== OCS_RELEASE_SHA256) {
    await rm(zipPath, { force: true });
    throw new Error(
      `SHA-256 mismatch for ${OCS_RELEASE_URL}: expected ${OCS_RELEASE_SHA256}, got ${digest}`,
    );
  }
  if (info.size !== OCS_RELEASE_BYTES) {
    await rm(zipPath, { force: true });
    throw new Error(
      `size mismatch for ${OCS_RELEASE_URL}: expected ${OCS_RELEASE_BYTES}, got ${info.size}`,
    );
  }
  console.log(`downloaded ${info.size} bytes, sha256 ${digest}`);
}

function listZipEntries() {
  const result = spawnSync('unzip', ['-Z1', zipPath], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  if (result.status !== 0) {
    throw new Error(`unzip -Z1 failed: ${result.stderr || result.error?.message || 'unknown error'}`);
  }
  return result.stdout.split(/\r?\n/).filter(Boolean);
}

async function assertNoSymlinks(dir) {
  const entries = await readdir(dir, { withFileTypes: true });
  for (const entry of entries) {
    const full = join(dir, entry.name);
    const info = await lstat(full);
    if (info.isSymbolicLink()) throw new Error(`refusing symlink in archive: ${entry.name}`);
    if (entry.isDirectory()) await assertNoSymlinks(full);
  }
}

async function extract() {
  const entries = listZipEntries();
  for (const entry of entries) {
    const clean = entry.replace(/\\/g, '/');
    if (clean.startsWith('/') || clean.split('/').includes('..')) {
      throw new Error(`refusing unsafe archive path: ${entry}`);
    }
  }
  await rm(tmpDir, { recursive: true, force: true });
  await mkdir(tmpDir, { recursive: true });
  const unzip = spawnSync('unzip', ['-q', '-o', zipPath, '-d', tmpDir], { encoding: 'utf8' });
  if (unzip.status !== 0) {
    throw new Error(`unzip failed: ${unzip.stderr || unzip.error?.message || 'unknown error'}`);
  }
  await assertNoSymlinks(tmpDir);

  // Archives often wrap files in a single top-level folder. Find the folder
  // that actually contains index.html.
  let sourceRoot = tmpDir;
  const top = await readdir(tmpDir, { withFileTypes: true });
  const hasIndex = top.some((entry) => entry.isFile() && entry.name.toLowerCase() === 'index.html');
  if (!hasIndex) {
    const dirs = top.filter((entry) => entry.isDirectory());
    if (dirs.length === 1) {
      sourceRoot = join(tmpDir, dirs[0].name);
    }
  }
  await stat(join(sourceRoot, 'index.html')).catch(() => {
    throw new Error('extracted web release has no index.html');
  });

  // The archive ships its own release identity. Refuse an unexpected build
  // before replacing a working extracted copy.
  let release;
  try {
    release = JSON.parse(await readFile(join(sourceRoot, 'release.json'), 'utf8'));
  } catch {
    throw new Error('extracted web release has no valid release.json');
  }
  if (release?.version !== '2026.52' || release?.commit !== OCS_SOURCE_COMMIT) {
    throw new Error(
      `extracted web release identity mismatch: expected 2026.52 at ${OCS_SOURCE_COMMIT}, got ${JSON.stringify(release)}`,
    );
  }

  await rm(outDir, { recursive: true, force: true });
  await mkdir(outDir, { recursive: true });
  for (const entry of await readdir(sourceRoot)) {
    await cp(join(sourceRoot, entry), join(outDir, entry), { recursive: true });
  }
  // Ensure the GPL license text travels with the extracted copy.
  const licensePath = join(outDir, 'LICENSE');
  if (!(await stat(licensePath).then(() => true).catch(() => false))) {
    const fallback = join(root, 'third_party', 'opencadstudio', 'LICENSE');
    await cp(fallback, licensePath).catch(() => {});
  }
  await rm(tmpDir, { recursive: true, force: true });

  const zipInfo = await stat(zipPath);
  const version = {
    schema: 'aeroforge.opencadstudio-web.v1',
    tag: OCS_RELEASE_TAG,
    assetUrl: OCS_RELEASE_URL,
    bytes: zipInfo.size,
    sha256: OCS_RELEASE_SHA256,
    license: 'GPL-3.0-or-later',
    sourceUrl: OCS_SOURCE_URL,
    sourceCommit: OCS_SOURCE_COMMIT,
    fetchedAt: new Date().toISOString(),
  };
  await writeFile(join(outDir, 'VERSION.json'), `${JSON.stringify(version, null, 2)}\n`, 'utf8');

  // A redistributed copy must carry the GPL license, source offer, and
  // third-party notices. These files are generated/copied by AeroForge; the
  // upstream release files remain unmodified.
  await writeFile(
    join(outDir, 'SOURCE-OFFER.txt'),
    [
      `OpenCADStudio ${OCS_RELEASE_TAG} web build - source offer and notices`,
      '',
      `Upstream project: ${OCS_SOURCE_URL}`,
      `Upstream source release: ${OCS_SOURCE_URL}/tree/${OCS_RELEASE_TAG}`,
      `Release commit: ${OCS_SOURCE_COMMIT}`,
      `Pinned release asset: ${OCS_RELEASE_URL}`,
      `Asset size: ${zipInfo.size} bytes`,
      `Asset SHA-256: ${OCS_RELEASE_SHA256}`,
      'License: GNU General Public License version 3 or later (GPL-3.0-or-later)',
      'License text: LICENSE in this directory (also third_party/opencadstudio/LICENSE)',
      'Third-party notices: THIRD-PARTY-NOTICES.md in this directory and the AeroForge repository',
      '',
      'The upstream web release files in this directory are unmodified. VERSION.json',
      'and SOURCE-OFFER.txt are generated by AeroForge for provenance;',
      'THIRD-PARTY-NOTICES.md is copied from the AeroForge repository.',
      'Keep the license text, notices, and this source offer with any redistributed copy.',
      '',
    ].join('\n'),
    'utf8',
  );
  await cp(join(root, 'THIRD-PARTY-NOTICES.md'), join(outDir, 'THIRD-PARTY-NOTICES.md'));
  return version;
}

async function main() {
  await ensureZip();
  const version = await extract();
  const files = await readdir(outDir);
  const biggest = [];
  for (const name of files) {
    const full = join(outDir, name);
    const info = await stat(full);
    if (info.isFile()) biggest.push({ name, bytes: info.size });
  }
  biggest.sort((a, b) => b.bytes - a.bytes);
  console.log(`extracted to ${relative(root, outDir)} (${files.length} top-level entries)`);
  for (const entry of biggest.slice(0, 8)) {
    console.log(`  ${entry.name} (${entry.bytes} bytes)`);
  }
  console.log(`version ${version.tag} sha256 ${version.sha256}`);
  console.log('OpenCADStudio is GPL-3.0-or-later; keep LICENSE with the assets.');
}

if (process.argv[1] && resolve(process.argv[1]) === resolve(import.meta.filename)) {
  await main();
}
