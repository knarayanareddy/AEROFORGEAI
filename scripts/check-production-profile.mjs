#!/usr/bin/env node
/* global console, process */
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const failures = [];

const read = async (relative) => readFile(resolve(root, relative), 'utf8');
const scope = JSON.parse(await read('config/production-scope.json'));

const expectedSections = ['dashboard', 'phase1-wedge', 'cad-agent', 'geometry-engine', 'export'];
const expectedArtifacts = ['wedge.step', 'report.md', 'cep.bundle.zip', 'sketch.dxf', 'sketch.svg', 'sketch.json'];

if (scope.scopeId !== 'cad-studio-v2') failures.push('scope identifier drifted');
if (JSON.stringify(scope.sections) !== JSON.stringify(expectedSections)) {
  failures.push('production profile sections drifted from the CAD Studio / wedge release');
}
if (scope.externalEngineExecution !== false) failures.push('external engine execution must be disabled in the static release');
if (scope.simulatedPanels !== false || scope.scaffoldPanels !== false) failures.push('simulated/scaffold panels must be disabled');
if (JSON.stringify(scope.allowedArtifacts) !== JSON.stringify(expectedArtifacts)) {
  failures.push('allowed artifacts drifted from the CAD Studio / wedge release');
}

const productionApp = await read('src/App.production.tsx');
const app = await read('src/App.tsx');
const profile = await read('src/config/productionProfile.ts');
const sidebarProduction = await read('src/components/layout/AeroForgeSidebar.production.tsx');
const banner = await read('src/components/common/ProductionProfileBanner.tsx');
const dashboard = await read('src/components/dashboard/MissionControlDashboard.production.tsx');
const scopeDoc = await read('docs/adr-002-cad-studio-v2.md');

if (!scopeDoc.includes('cad-studio-v2')) failures.push('ADR-002 must document cad-studio-v2');

for (const [needle, label] of [
  ["PRODUCTION_SCOPE_ID = 'cad-studio-v2'", 'production scope identifier'],
  ["'dashboard',", 'production section allowlist'],
  ["'phase1-wedge',", 'wedge section allowlist'],
  ["'cad-agent',", 'CAD Studio section allowlist'],
  ["'geometry-engine',", 'geometry section allowlist'],
  ["'export',", 'export section allowlist'],
  ['isAllowedInProfile', 'route guard'],
  ['visibleSections={isProductionProfile ? PRODUCTION_SECTIONS : undefined}', 'sidebar allowlist'],
  ['!isProductionProfile', 'demo-only engine boundary'],
  ['cad-studio-v2', 'scope documentation'],
]) {
  if (![app, profile, productionApp, banner, dashboard, scopeDoc].some((source) => source.includes(needle))) {
    failures.push(`missing production boundary evidence: ${label}`);
  }
}

for (const [needle, label] of [
  ['CADStudioPanel', 'CAD Studio workspace'],
  ['CADJobPanel', 'CAD job panel'],
  ['GeometryEnginePanel', 'real geometry panel'],
  ['ExportHandoffPanel', 'real export panel'],
  ['cad-production-workspace', 'production CAD workspace marker'],
]) {
  if (!productionApp.includes(needle)) failures.push(`production entrypoint missing ${label}`);
}

for (const [needle, label] of [
  ['CAD Studio', 'CAD Studio navigation label'],
  ['Geometry', 'Geometry navigation label'],
  ['Export', 'Export navigation label'],
]) {
  if (!sidebarProduction.includes(needle)) failures.push(`production sidebar missing ${label}`);
}

for (const forbidden of ['CADAgentPanel', 'DemoSectionRenderer']) {
  if (productionApp.includes(forbidden)) failures.push(`production entrypoint imports legacy ${forbidden}`);
}
if (productionApp.includes('CFDAgentPanel')) failures.push('production entrypoint imports the CFD Agent panel');

const unsupportedUiFiles = [
  'src/components/layout/AeroForgeSidebar.tsx',
  'src/components/export/ExportHandoffPanel.tsx',
  'src/components/geometry/GeometryEnginePanel.tsx',
];
for (const file of unsupportedUiFiles) {
  const source = await read(file);
  for (const format of scope.unsupportedFormats) {
    if (new RegExp(`\\b${format.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'i').test(source)) {
      failures.push(`${file} still advertises unsupported format ${format}`);
    }
  }
}

if (failures.length) {
  console.error('production profile check: FAIL');
  for (const failure of failures) console.error(`- ${failure}`);
  process.exit(1);
}

console.log(`production profile check: PASS (${scope.scopeId})`);
console.log(`exposed sections: ${scope.sections.join(', ')}`);
console.log(`allowed artifacts: ${scope.allowedArtifacts.join(', ')}`);
