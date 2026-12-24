#!/usr/bin/env node
/* global console, process */
import { readFile, stat } from 'node:fs/promises';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const outDir = process.env.AEROFORGE_OUT_DIR || 'dist';
const html = await readFile(resolve(root, outDir, 'index.html'), 'utf8');
const failures = [];

for (const [pattern, label] of [
  [/\bDEMO MODE\b/i, 'demo banner'],
  [/\bIGES\b/i, 'unsupported IGES capability'],
  [/\bOpenFOAM\b/i, 'unsupported OpenFOAM capability'],
  [/\bSIMULATED\b/i, 'simulated provenance panel'],
  [/\bSCAFFOLD\b/i, 'scaffold panel'],
  [/\bCAD Agent\b/i, 'legacy CAD Agent panel'],
  [/\bCFD Agent\b/i, 'CFD Agent panel'],
  [/\bKnowledge Graph\b/i, 'knowledge graph panel'],
  [/\bOptimization Loop\b/i, 'optimization panel'],
  [/Natural Language/i, 'natural language claim'],
  [/AI-Native Aerospace/i, 'unsupported aerospace claim'],
  [/multi-agent/i, 'multi-agent claim'],
].map((entry) => Array.isArray(entry) ? entry : [entry, 'unsupported capability claim'])) {
  if (pattern.test(html)) failures.push(label);
}

for (const [pattern, label] of [
  [/PRODUCTION SCOPE/i, 'production scope banner'],
  [/cad-studio-v2/i, 'release scope identifier'],
  [/Wedge verification/i, 'wedge verification panel'],
  [/CAD Studio/i, 'CAD Studio workspace'],
  [/DXF sketch/i, 'DXF sketch export'],
  [/Export &amp; Handoff|Export & Handoff/i, 'export panel'],
]) {
  if (!pattern.test(html)) failures.push(`missing ${label}`);
}

// The browser 3-D modeller loads the vendored CADAM/OpenSCAD WASM runtime from
// the same origin. It must be staged next to index.html and must stay intact.
const vendorFiles = [
  'vendor/cadam/openscad.js',
  'vendor/cadam/openscad.wasm',
  'vendor/cadam/LICENSE',
  'vendor/cadam/SOURCE-OFFER.txt',
  'vendor/cadam/ATTRIBUTION.md',
];
for (const relative of vendorFiles) {
  try {
    const info = await stat(resolve(root, outDir, relative));
    if (!info.isFile() || info.size === 0) failures.push(`empty or invalid vendored runtime file ${relative}`);
    if (relative.endsWith('openscad.wasm') && info.size < 5_000_000) failures.push('vendored OpenSCAD WASM is unexpectedly small');
  } catch {
    failures.push(`missing vendored runtime file ${relative}`);
  }
}

if (failures.length) {
  console.error('production bundle check: FAIL');
  for (const failure of failures) console.error(`- ${failure}`);
  process.exit(1);
}

console.log('production bundle check: PASS (CAD Studio and validated wedge release only; demo previews excluded)');
