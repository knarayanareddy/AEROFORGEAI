#!/usr/bin/env node
// Fail-closed verification for the third-party assets staged for production.
//
// Checks the vendored CADAM/OpenSCAD runtime, the bundled Solidcraft render
// catalog excerpts, the separately fetched OpenCADStudio web build, and the
// root third-party notices. Run after `npm run fetch:opencadstudio-web`:
//   npm run verify:production-assets
/* global console, process */
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';
import { join, resolve } from 'node:path';

import {
  OCS_RELEASE_BYTES,
  OCS_RELEASE_SHA256,
  OCS_RELEASE_TAG,
  OCS_RELEASE_URL,
  OCS_SOURCE_COMMIT,
  OCS_SOURCE_URL,
} from './fetch-opencadstudio-web.mjs';

const root = resolve(import.meta.dirname, '..');
const args = process.argv.slice(2);
const option = (name, fallback) => {
  const flag = `--${name}`;
  const index = args.findIndex((arg) => arg === flag || arg.startsWith(`${flag}=`));
  if (index === -1) return fallback;
  if (args[index].includes('=')) return args[index].slice(flag.length + 1);
  return args[index + 1] ?? fallback;
};

const cadamDir = resolve(root, option('cadam-dir', 'public/vendor/cadam'));
const solidcraftDir = resolve(root, option('solidcraft-dir', 'src/assets/solidcraft/render-catalog'));
const ocsDir = resolve(root, option('ocs-dir', process.env.AEROFORGE_OCS_WEB_DIR || 'vendor/opencadstudio-web'));
const ocsCacheZip = resolve(root, option('ocs-cache-zip', `vendor/opencadstudio-web-cache/OpenCADStudio-${OCS_RELEASE_TAG}-web.zip`));

const failures = [];
const passes = [];
const fail = (section, message) => failures.push(`${section}: ${message}`);
const pass = (section, message) => passes.push(`${section}: ${message}`);

async function sha256File(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}

async function readText(path) {
  return readFile(path, 'utf8');
}

async function checkFile(section, baseDir, relative, expected = {}) {
  const full = join(baseDir, relative);
  let info;
  try {
    info = await stat(full);
  } catch {
    fail(section, `missing ${relative}`);
    return null;
  }
  if (!info.isFile()) {
    fail(section, `${relative} is not a regular file`);
    return null;
  }
  if (expected.size !== undefined && info.size !== expected.size) {
    fail(section, `${relative} size is ${info.size}, expected ${expected.size}`);
  }
  if (expected.sha256) {
    const actual = await sha256File(full);
    if (actual !== expected.sha256) {
      fail(section, `${relative} SHA-256 is ${actual}, expected ${expected.sha256}`);
    }
  }
  let text = null;
  if (expected.contains?.length || expected.forbid?.length || expected.json) {
    text = await readText(full);
    for (const needle of expected.contains ?? []) {
      if (!text.includes(needle)) fail(section, `${relative} does not contain ${JSON.stringify(needle)}`);
    }
    for (const needle of expected.forbid ?? []) {
      if (text.includes(needle)) fail(section, `${relative} must not contain ${JSON.stringify(needle)}`);
    }
  }
  if (expected.json) {
    try {
      JSON.parse(text);
    } catch (error) {
      fail(section, `${relative} is not valid JSON: ${error.message}`);
    }
  }
  return { full, text };
}

function collectIds(value, out = new Set()) {
  if (Array.isArray(value)) {
    for (const item of value) collectIds(item, out);
  } else if (value && typeof value === 'object') {
    if (typeof value.id === 'string') out.add(value.id);
    for (const nested of Object.values(value)) collectIds(nested, out);
  }
  return out;
}

async function verifyCadam() {
  const section = 'CADAM';
  const before = failures.length;
  await checkFile(section, cadamDir, 'openscad.js', {
    size: 124567,
    sha256: '904a47f29e63afb597bedef747da3b457d8ea17cc793c462c6c8b444e918a62e',
  });
  await checkFile(section, cadamDir, 'openscad.wasm', {
    size: 9603115,
    sha256: 'f72ce246c02c0e501990837102be383326b153fd761774ebfacce5c80c5ecf26',
  });
  await checkFile(section, cadamDir, 'openscad.d.ts', {
    size: 891,
    sha256: '80646b3d7b0ca0dbf50e324acbc9772674603765b5ca094dc3837db8529ebe70',
  });
  await checkFile(section, cadamDir, 'LICENSE', {
    size: 31941,
    sha256: '26afaefb6936a6b85701504779c443a85d3c58cb0f1b9b26410dfd3b4ad26c06',
    contains: ['GNU GENERAL PUBLIC LICENSE', 'Version 3'],
  });
  await checkFile(section, cadamDir, 'SOURCE-OFFER.txt', {
    size: 606,
    sha256: 'cc5bfe683c1e6ca9c4e1d4d088ce7a5f0eed330841937c93389437a09f0394ca',
    contains: ['OpenSCAD', 'Source distribution', 'GPL'],
  });
  await checkFile(section, cadamDir, 'ATTRIBUTION.md', {
    contains: ['CADAM', 'OpenSCAD', 'GPL', 'not a separate legal opinion'],
  });
  if (failures.length === before) pass(section, 'vendored OpenSCAD runtime, license, source offer, and attribution verified');
}

async function verifySolidcraft() {
  const section = 'Solidcraft';
  const before = failures.length;
  const files = {
    'materials.json': ['MAT-001', 'MAT-021', 'MAT-041'],
    'lighting.json': ['LUZ-001', 'LUZ-002', 'LUZ-003'],
    'quality-presets.json': ['Q-001'],
    'capabilities.json': ['CAP-001'],
  };
  for (const [name, requiredIds] of Object.entries(files)) {
    const result = await checkFile(section, solidcraftDir, name, { json: true });
    if (!result) continue;
    try {
      const ids = collectIds(JSON.parse(result.text));
      for (const id of requiredIds) {
        if (!ids.has(id)) fail(section, `${name} is missing selected catalog id ${id}`);
      }
    } catch {
      // The JSON parse failure is already recorded by checkFile.
    }
  }
  await checkFile(section, solidcraftDir, 'NOTICE.md', {
    contains: ['tangency-labs/solidcraft', 'd6788740ea3ed1576cd618538128109ee891b7ad', 'MIT OR Apache-2.0'],
  });
  await checkFile(section, solidcraftDir, 'LICENSE-MIT.txt', {
    contains: ['MIT', 'Permission is hereby granted'],
  });
  await checkFile(section, solidcraftDir, 'LICENSE-APACHE.txt', {
    contains: ['Apache License', 'Version 2.0'],
  });
  if (failures.length === before) pass(section, 'render-catalog excerpts, MIT/Apache license texts, and notice verified');
}

async function verifyOpenCadStudioWeb() {
  const section = 'OpenCADStudio web';
  const before = failures.length;
  const versionFile = await checkFile(section, ocsDir, 'VERSION.json', { json: true });
  if (versionFile) {
    try {
      const version = JSON.parse(versionFile.text);
      if (version.schema !== 'aeroforge.opencadstudio-web.v1') fail(section, 'VERSION.json schema mismatch');
      if (version.tag !== OCS_RELEASE_TAG) fail(section, `VERSION.json tag is ${version.tag}, expected ${OCS_RELEASE_TAG}`);
      if (version.assetUrl !== OCS_RELEASE_URL) fail(section, 'VERSION.json assetUrl does not match the pinned release');
      if (version.bytes !== OCS_RELEASE_BYTES) fail(section, `VERSION.json bytes is ${version.bytes}, expected ${OCS_RELEASE_BYTES}`);
      if (version.sha256 !== OCS_RELEASE_SHA256) fail(section, 'VERSION.json SHA-256 does not match the pinned release');
      if (version.license !== 'GPL-3.0-or-later') fail(section, 'VERSION.json license is not GPL-3.0-or-later');
      if (version.sourceUrl !== OCS_SOURCE_URL) fail(section, 'VERSION.json sourceUrl does not match upstream');
      if (version.sourceCommit !== OCS_SOURCE_COMMIT) fail(section, 'VERSION.json sourceCommit does not match the pinned release commit');
      if (!Number.isFinite(Date.parse(version.fetchedAt))) fail(section, 'VERSION.json fetchedAt is not an ISO timestamp');
    } catch {
      // The JSON parse failure is already recorded by checkFile.
    }
  }

  await checkFile(section, ocsDir, 'release.json', {
    size: 83,
    sha256: '635830cd27495f42539d057d35e64985c5ff91fc153874058915d1bf1a107db7',
    contains: ['"version": "2026.52"', `"commit": "${OCS_SOURCE_COMMIT}"`],
  });
  await checkFile(section, ocsDir, 'LICENSE', {
    size: 35149,
    sha256: '3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986',
    contains: ['GNU GENERAL PUBLIC LICENSE', 'Version 3'],
  });
  await checkFile(section, ocsDir, 'index.html', {
    size: 5116,
    sha256: 'd061dac3c52320c9eafa5f969df11f1c052e551edc081bea744ece09474ed44e',
    contains: [
      '/app/OpenCADStudio-f763b3077cd7131a.js',
      '/app/OpenCADStudio-9cdebe0cd833f9b0_bg.wasm',
      'Content-Security-Policy',
    ],
  });
  await checkFile(section, ocsDir, 'OpenCADStudio-f763b3077cd7131a.js', {
    size: 195530,
    sha256: '4e0ac8fb83c6ae45adbad5a3c9208685628f56fed8da4fd54ad281e021e08164',
  });
  await checkFile(section, ocsDir, 'OpenCADStudio-9cdebe0cd833f9b0_bg.wasm', {
    size: 233582735,
    sha256: '9150b44d76d3f00b3c95b9d30d06cd319ad6355d2569bd2828f6f190c6e42359',
  });
  await checkFile(section, ocsDir, 'SOURCE-OFFER.txt', {
    contains: [
      OCS_SOURCE_URL,
      `tree/${OCS_RELEASE_TAG}`,
      OCS_SOURCE_COMMIT,
      OCS_RELEASE_URL,
      OCS_RELEASE_SHA256,
      'GPL-3.0-or-later',
      'THIRD-PARTY-NOTICES.md',
    ],
  });

  const noticesCopy = await checkFile(section, ocsDir, 'THIRD-PARTY-NOTICES.md', {
    contains: ['OpenCADStudio', 'GPL-3.0-or-later', 'Solidcraft', 'MIT OR Apache-2.0'],
  });
  const rootNotices = await checkFile('Notices', root, 'THIRD-PARTY-NOTICES.md', {
    contains: [
      'CADAM',
      'OpenCADStudio',
      'Solidcraft',
      'GPL-3.0-or-later',
      'MIT OR Apache-2.0',
      '2026-12-24',
      'reaffirmed on 2026-12-24',
      'not a legal opinion',
    ],
  });
  if (noticesCopy && rootNotices && noticesCopy.text !== rootNotices.text) {
    fail(section, 'THIRD-PARTY-NOTICES.md copy differs from the root notice; rerun npm run fetch:opencadstudio-web');
  }
  await checkFile('OpenCADStudio reference', root, 'third_party/opencadstudio/LICENSE', {
    contains: ['GNU GENERAL PUBLIC LICENSE', 'Version 3'],
  });
  await checkFile('OpenCADStudio reference', root, 'third_party/opencadstudio/NOTICE.md', {
    contains: ['GPL-3.0', 'c7165823ef078bdf88359cefcdc5b3467cd27bee', 'npm run fetch:opencadstudio-web'],
  });

  // The download cache is not shipped in runtime images. If it exists, it must
  // still match the pinned archive.
  try {
    const zipInfo = await stat(ocsCacheZip);
    if (!zipInfo.isFile()) {
      fail(section, 'cached archive path is not a file');
    } else {
      if (zipInfo.size !== OCS_RELEASE_BYTES) {
        fail(section, `cached archive size is ${zipInfo.size}, expected ${OCS_RELEASE_BYTES}`);
      }
      const zipHash = await sha256File(ocsCacheZip);
      if (zipHash !== OCS_RELEASE_SHA256) {
        fail(section, `cached archive SHA-256 is ${zipHash}, expected ${OCS_RELEASE_SHA256}`);
      }
    }
  } catch {
    // Cache is optional once the extracted build is present.
  }

  if (failures.length === before) pass(section, 'web build files, release identity, license, source offer, and notices verified');
}

await verifyCadam();
await verifySolidcraft();
await verifyOpenCadStudioWeb();

for (const line of passes) console.log(`PASS ${line}`);
for (const line of failures) console.error(`FAIL ${line}`);
if (failures.length > 0) {
  console.error(`verify-production-assets: FAIL — ${failures.length} problem(s) found`);
  process.exit(1);
}
console.log(`verify-production-assets: PASS — ${passes.length} asset groups verified`);
