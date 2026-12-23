import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import CADJobPanel, {
  cadWireParameters,
  describeCadPartParameters,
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
