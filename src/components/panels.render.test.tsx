// Render-level regression tests.
//
// The Phase 0 audit found fabricated numbers in the *rendered* DOM that a grep
// over the data file would never catch, because they lived as JSX literals.
// These tests assert on real server-rendered markup, which is the only reliable
// way to keep them from coming back.

import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { renderToStaticMarkup } from 'react-dom/server';
import CFDAgentPanel from '../components/cfd/CFDAgentPanel';
import ExportHandoffPanel from '../components/export/ExportHandoffPanel';
import GeometryEnginePanel, { selectStlArtifact } from '../components/geometry/GeometryEnginePanel';
import CADAgentPanel from '../components/cad/CADAgentPanel';
import CADJobPanel from '../components/cad/CADJobPanel';
import KnowledgeGraphPanel from '../components/knowledge/KnowledgeGraphPanel';

const strip = (h: string) => h.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

// Tab content that is not on the default tab still has to be checked, so read
// the source for those assertions instead of pretending render() covered them.
const cfdSource = readFileSync(
  new URL('../components/cfd/CFDAgentPanel.tsx', import.meta.url),
  'utf8',
);
const exportSource = readFileSync(
  new URL('../components/export/ExportHandoffPanel.tsx', import.meta.url),
  'utf8',
);

describe('CFD panel', () => {
  const text = strip(renderToStaticMarkup(<CFDAgentPanel />));

  it('reports the derived isolator Mach, not the fictional 2.8', () => {
    expect(text).toContain('4.13');
    expect(text).toContain('ISOLATOR M≈4.1');
    expect(text).not.toContain('ISOLATOR M≈2.8');
  });

  it('does not print sea-level pressure as a total condition', () => {
    expect(text).not.toContain('101325');
    expect(text).not.toContain('216.65');
  });

  it('does not claim convergence', () => {
    expect(text).not.toContain('CONVERGED');
    // The header used to read "487 / 500 ITER", i.e. a solve in progress.
    expect(text).not.toContain('487 / 500');
    expect(text).toContain('no solve');
  });

  it('does not name a solver that does not exist', () => {
    // The solver list lives on the Config tab, so assert the bad name is gone
    // from the module rather than from the default-tab markup.
    expect(cfdSource).not.toContain('pisoCFD');
    expect(cfdSource).toContain('SU2_CFD');
  });

  it('carries no fabricated drag or residual values', () => {
    expect(text).not.toContain('0.0283');
    expect(text).not.toContain('2.4×10⁻⁶');
  });
});

describe('Export panel', () => {
  const text = strip(renderToStaticMarkup(<ExportHandoffPanel />));

  it('does not assert a certification it does not hold', () => {
    expect(text).not.toContain('AS9100D COMPLIANT');
    expect(text).not.toContain('ITAR/EAR compliant');
    expect(exportSource).not.toContain('Category VIII');
    expect(exportSource).not.toContain('Preview Only');
  });

  it('shows honest empty states instead of fake export data', () => {
    expect(text).not.toContain('7/8 VALIDATED');
    expect(text).not.toContain('87.3%');
    expect(text).toContain('No sketch yet');
    expect(text).toContain('No CAD job yet');
    expect(text).not.toContain('no file has been generated');
  });

  it('offers real sketch formats and manifest job downloads', () => {
    expect(text).toContain('DXF sketch');
    expect(text).toContain('SVG sketch');
    expect(text).toContain('Sketch JSON');
    expect(text).toContain('CAD job artifacts');
    expect(exportSource).toContain('native DIMENSION entities');
    expect(text).not.toContain('llama3.2');
  });
});

describe('Geometry panel', () => {
  const text = strip(renderToStaticMarkup(<GeometryEnginePanel />));

  it('shows real-data empty states, not static preview claims', () => {
    expect(text).toContain('No CAD Studio sketch yet');
    expect(text).toContain('No CAD job yet');
    expect(text).not.toContain('Illustrative sketches');
    expect(text).not.toContain('No model, mesh or data exists in this build');
    expect(text).not.toContain('no CAD kernel attached');
  });

  it('names the real sketch and CAD job sources', () => {
    expect(text).toContain('CAD Studio Sketch');
    expect(text).toContain('CAD Job Geometry');
    expect(text).toContain('manifest-verified');
  });

  it('selects the real STL artifact name for flange and advanced templates', () => {
    expect(selectStlArtifact([
      { name: 'manifest.json' }, { name: 'flange.step' }, { name: 'flange.stl' },
    ], 'flange-3d')?.name).toBe('flange.stl');
    expect(selectStlArtifact([{ name: 'model.stl' }, { name: 'model.step' }], 'general-3d')?.name).toBe('model.stl');
    expect(selectStlArtifact([{ name: 'assembly.stl' }], 'assembly-3d')?.name).toBe('assembly.stl');
    expect(selectStlArtifact([{ name: 'flange.step' }, { name: 'faces.json' }])).toBeNull();
  });
});

describe('Knowledge panel', () => {
  const text = strip(renderToStaticMarkup(<KnowledgeGraphPanel />));

  it('does not claim live corpus counts or unverified standard values', () => {
    expect(text).toContain('no backend');
    expect(text).toContain('0');
    expect(text).toContain('UNVERIFIED');
    expect(text).not.toContain('14,820');
    expect(text).not.toContain('38,410');
    expect(text).not.toContain('1750K');
    expect(text).not.toContain('0.92 (subsonic)');
  });
});

describe('CAD panel', () => {
  const text = strip(renderToStaticMarkup(<CADAgentPanel />));

  it('shows the derived KPI chain', () => {
    expect(text).toContain('90.5%');
    expect(text).toContain('4.13');
    expect(text).not.toContain('87.3%');
    expect(text).not.toContain('±3.2mm');
  });

  it('shows the Ti-6Al-4V failure rather than a pass', () => {
    expect(text).toContain('1443 K');
    expect(text).toContain('870 K');
  });

  it('embeds the real CAD job panel with all six templates', () => {
    expect(text).toContain('CAD job');
    expect(text).toContain('wedge-2d');
    expect(text).toContain('mounting-bracket-3d');
    expect(text).toContain('flange-3d');
    expect(text).toContain('general-3d');
    expect(text).toContain('step-import-3d');
    expect(text).toContain('assembly-3d');
    expect(text).not.toContain('no CAD kernel attached');
  });
});

describe('CAD job panel', () => {
  const html = renderToStaticMarkup(<CADJobPanel />);
  const text = strip(html);

  it('starts bounded and does not claim a result before a job runs', () => {
    expect(html).toContain('data-testid="cad-job-panel"');
    expect(text).toContain('STEP QA waiting for job artifacts');
    expect(text).toContain('Mesh gate waiting for job artifacts');
    expect(text).toContain('CAM gate waiting for job artifacts');
    expect(text).toContain('G-code');
    expect(text).toContain('Submit CAD job');
    expect(text).toContain('local dev proxy');
    expect(text).not.toContain('hash verified');
  });
});
