import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CADJobPanel, { readStepFileForUpload } from './CADJobPanel';

const projectId = '11111111-1111-4111-8111-111111111111';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CADJobPanel job service wiring', () => {
  it('uses a configured same-origin host adapter', () => {
    vi.stubGlobal('window', {
      aeroforgeJobService: {
        projectId,
        getAccessToken: async () => 'header.payload.signature',
      },
    });
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('signed-in same-origin service');
    expect(html).toMatch(/data-testid="cad-submit"(?![^>]*disabled)/);
  });

  it('disables job actions for a malformed host adapter', () => {
    vi.stubGlobal('window', { aeroforgeJobService: { projectId: 'not-a-uuid' } });
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('Job service unavailable');
    expect(html).toMatch(/<button[^>]*data-testid="cad-submit"[^>]*disabled/);
  });

  it('renders the CAM gate waiting state and describes G-code export', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('data-testid="cad-cam-status"');
    expect(html).toContain('CAM gate waiting for job artifacts');
    expect(html).toContain('G-code');
  });

  it('renders optional per-job CAM settings inputs', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('data-testid="cad-cam-settings"');
    expect(html).toContain('data-testid="cad-cam-stock-thickness"');
    expect(html).toContain('data-testid="cad-cam-tool-diameter"');
    expect(html).toContain('data-testid="cad-cam-feed"');
    expect(html).toContain('data-testid="cad-cam-plunge"');
    expect(html).toContain('data-testid="cad-cam-spindle"');
    expect(html).toContain('CAM settings (optional)');
  });

  it('offers all six templates and describes drawings and advanced CAM limits', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('value="wedge-2d"');
    expect(html).toContain('value="mounting-bracket-3d"');
    expect(html).toContain('value="flange-3d"');
    expect(html).toContain('value="general-3d"');
    expect(html).toContain('value="step-import-3d"');
    expect(html).toContain('value="assembly-3d"');
    expect(html).toContain('Six templates only');
    expect(html).toContain('drawing sheet artifacts');
    expect(html).toContain('configured licensed converter');
    expect(html).toContain('Advanced CAM adds turning');
    expect(html).toContain('indexed 5-axis drilling');
  });

  it('renders optional drawing sheet metadata inputs for every template', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('data-testid="cad-drawing-settings"');
    expect(html).toContain('data-testid="cad-drawing-title"');
    expect(html).toContain('data-testid="cad-drawing-number"');
    expect(html).toContain('data-testid="cad-drawing-revision"');
    expect(html).toContain('data-testid="cad-drawing-material"');
    expect(html).toContain('data-testid="cad-drawing-sheet-size"');
    expect(html).toContain('value="A3"');
    expect(html).toContain('value="A4"');
    expect(html).toContain('Drawing sheet metadata (optional)');
  });

  it('renders feature-tree JSON and advanced CAM fields for general-3d', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel initialTemplate="general-3d" />);
    expect(html).toContain('data-testid="cad-advanced-cad-parameters"');
    expect(html).toContain('data-testid="cad-advanced-parameters"');
    expect(html).toContain('data-testid="cad-advanced-process"');
    expect(html).toContain('data-testid="cad-advanced-process-parameters"');
    expect(html).toContain('data-testid="cad-advanced-machine"');
    expect(html).toContain('Advanced CAM (required)');
    expect(html).toContain('surface_3d');
    expect(html).toContain('indexed_5_axis');
    expect(html).toContain('Indexed 5-axis drilling (A + C)');
    expect(html).not.toContain('data-testid="cad-cam-stock-thickness"');
    expect(html).toContain('Feature-tree parameters');
    expect(html).toContain('mirror');
    expect(html).toContain('linear_pattern');
    expect(html).toContain('circular_pattern');
  });

  it('renders STEP upload and base64 fields for step-import-3d', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel initialTemplate="step-import-3d" />);
    expect(html).toContain('data-testid="cad-step-file"');
    expect(html).toContain('data-testid="cad-step-name"');
    expect(html).toContain('data-testid="cad-step-base64"');
    expect(html).toContain('accept=".step,.stp"');
    expect(html).toContain('data-testid="cad-advanced-process"');
    expect(html).not.toContain('data-testid="cad-advanced-parameters"');
    expect(html).toContain('STEP import');
  });

  it('renders assembly JSON and advanced CAM fields for assembly-3d', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel initialTemplate="assembly-3d" />);
    expect(html).toContain('data-testid="cad-advanced-parameters"');
    expect(html).toContain('Assembly parameters');
    expect(html).toContain('data-testid="cad-advanced-machine"');
    expect(html).not.toContain('data-testid="cad-step-file"');
  });

  it('rejects invalid STEP uploads without returning stale payload data', async () => {
    const empty = await readStepFileForUpload({ size: 0, arrayBuffer: async () => new ArrayBuffer(0) });
    expect(empty).toEqual({ ok: false, error: 'Selected STEP file is empty.' });
    const invalid = await readStepFileForUpload({
      size: 4,
      arrayBuffer: async () => new TextEncoder().encode('NOPE').buffer,
    });
    expect(invalid.ok).toBe(false);
    if (!invalid.ok) expect(invalid.error).toMatch(/ISO-10303-21/);
  });
});
