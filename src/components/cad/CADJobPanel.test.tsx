import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CADJobPanel, {
  cadWireParameters,
  createStepUploadGate,
  describeCadPartParameters,
  readStepFileForUpload,
  restoreCadInputs,
} from './CADJobPanel';
import {
  BRACKET_DEFAULT_MM,
  buildBracketCadJob,
  buildWedgeCadJob,
} from '../../lib/cadJobRequest';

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

  it('shows the current part parameters and keeps job actions available with a valid adapter', () => {
    vi.stubGlobal('window', {
      aeroforgeJobService: {
        projectId,
        getAccessToken: async () => 'header.payload.signature',
      },
    });
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('data-testid="cad-part-parameters"');
    expect(html).toContain('wedge-2d');
    expect(html).toContain('10 deg');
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
    expect(html).toContain('contour 5-axis machining');
  });

  it('renders optional drawing sheet metadata inputs for every template', () => {
    vi.stubGlobal('window', {});
    const html = renderToStaticMarkup(<CADJobPanel />);
    expect(html).toContain('data-testid="cad-drawing-settings"');
    expect(html).toContain('data-testid="cad-drawing-title"');
    expect(html).toContain('data-testid="cad-drawing-number"');
    expect(html).toContain('data-testid="cad-drawing-revision"');
    expect(html).toContain('data-testid="cad-drawing-material"');
    expect(html).toContain('data-testid="cad-drawing-project"');
    expect(html).toContain('data-testid="cad-drawing-approved-by"');
    expect(html).toContain('data-testid="cad-drawing-notes"');
    expect(html).toContain('data-testid="cad-drawing-sheet-size"');
    expect(html).toContain('value="A0"');
    expect(html).toContain('value="A1"');
    expect(html).toContain('value="A2"');
    expect(html).toContain('value="A3"');
    expect(html).toContain('value="A4"');
    expect(html).toContain('A0 landscape');
    expect(html).toContain('including wedge');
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
    expect(html).toContain('contour_5_axis');
    expect(html).toContain('Contour 5-axis (A + C)');
    expect(html).not.toContain('data-testid="cad-cam-stock-thickness"');
    expect(html).toContain('Feature-tree parameters');
    expect(html).toContain('data-testid="cad-structured-editor"');
    expect(html).toContain('Feature tree editor');
    expect(html).toContain('data-testid="cad-feature-0"');
    expect(html).toContain('data-testid="cad-feature-add"');
    expect(html).toContain('mirror');
    expect(html).toContain('linear_pattern');
    expect(html).toContain('circular_pattern');
    expect(html).toContain('torus');
    expect(html).toContain('hole');
    expect(html).toContain('direction (x or y)');
    expect(html).toContain('ball_end_mill');
    expect(html).toContain('min_clearance_mm');
    expect(html).toContain('max_tool_length_mm');
    expect(html).toContain('max_rotary_speed_deg_min');
    expect(html).toContain('rapid-clearance');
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
    expect(html).toContain('coincident, distance, or angle mates');
    expect(html).toContain('data-testid="cad-structured-editor"');
    expect(html).toContain('Assembly component and mate editor');
    expect(html).toContain('data-testid="cad-assembly-name"');
    expect(html).toContain('data-testid="cad-mate-add"');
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

  it('invalidates stale STEP reads when a newer upload, template change, or unmount occurs', () => {
    const gate = createStepUploadGate();
    const first = gate.begin();
    expect(gate.isCurrent(first)).toBe(true);
    const second = gate.begin();
    expect(gate.isCurrent(first)).toBe(false);
    expect(gate.isCurrent(second)).toBe(true);
    gate.cancel();
    expect(gate.isCurrent(second)).toBe(false);
  });

});

describe('CAD part parameter persistence helpers', () => {
  it('extracts wire parameters from built wedge and bracket requests', () => {
    expect(cadWireParameters(buildWedgeCadJob(11))).toEqual({ theta_deg: 11 });
    expect(cadWireParameters(buildBracketCadJob(BRACKET_DEFAULT_MM))).toEqual({
      length_m: 0.12,
      width_m: 0.08,
      thickness_m: 0.006,
      hole_diameter_m: 0.008,
      hole_inset_m: 0.012,
      corner_radius_m: 0.004,
    });
    expect(cadWireParameters({ schema: 1, engine: 'cad-parametric', parameters: {} })).toBeNull();
    expect(cadWireParameters({
      schema: 1,
      engine: 'cad-parametric',
      parameters: { schema: 'x', template: 'wedge-2d', units: 'm', parameters: { theta_deg: Number.NaN } },
    })).toBeNull();
  });

  it('restores wedge and bracket inputs from saved parameters', () => {
    expect(restoreCadInputs({ template: 'wedge-2d', parameters: { theta_deg: 11 } })).toEqual({
      template: 'wedge-2d',
      thetaDeg: 11,
      bracket: BRACKET_DEFAULT_MM,
    });
    const wire = cadWireParameters(buildBracketCadJob(BRACKET_DEFAULT_MM));
    const restored = restoreCadInputs({ template: 'mounting-bracket-3d', parameters: wire ?? {} });
    expect(restored).toEqual({
      template: 'mounting-bracket-3d',
      thetaDeg: 10,
      bracket: BRACKET_DEFAULT_MM,
    });
    if (restored) expect(restored.bracket).not.toBe(BRACKET_DEFAULT_MM);
  });

  it('ignores missing, incomplete, invalid, or unknown saved parameters', () => {
    expect(restoreCadInputs(undefined)).toBeNull();
    expect(restoreCadInputs({})).toBeNull();
    expect(restoreCadInputs({ template: 'wedge-2d' })).toBeNull();
    expect(restoreCadInputs({ template: 'wedge-2d', parameters: {} })).toBeNull();
    expect(restoreCadInputs({ template: 'wedge-2d', parameters: { theta_deg: 25 } })).toBeNull();
    expect(restoreCadInputs({ template: 'wedge-2d', parameters: { theta_deg: '11' as unknown as number } })).toBeNull();
    expect(restoreCadInputs({ template: 'mounting-bracket-3d', parameters: { length_m: 0.12 } })).toBeNull();
    expect(restoreCadInputs({
      template: 'mounting-bracket-3d',
      parameters: { length_m: 0.01, width_m: 0.08, thickness_m: 0.006, hole_diameter_m: 0.008, hole_inset_m: 0.012, corner_radius_m: 0.004 },
    })).toBeNull();
    expect(restoreCadInputs({ template: 'unknown', parameters: { theta_deg: 11 } })).toBeNull();
  });

  it('describes the current part parameters for the readout', () => {
    expect(describeCadPartParameters('wedge-2d', 11, BRACKET_DEFAULT_MM)).toBe('wedge-2d · θ 11 deg');
    const bracketText = describeCadPartParameters('mounting-bracket-3d', 10, BRACKET_DEFAULT_MM);
    expect(bracketText).toContain('120 × 80 × 6 mm');
    expect(bracketText).toContain('holes Ø 8 mm');
    expect(describeCadPartParameters('wedge-2d', Number.NaN, BRACKET_DEFAULT_MM)).toContain('—');
  });
});
