import { describe, expect, it } from 'vitest';
import {
  BRACKET_DEFAULT_MM,
  CAD_REQUEST_SCHEMA,
  WEDGE_DEFAULT_THETA_DEG,
  buildBracketCadJob,
  buildWedgeCadJob,
  validateBracketInput,
  validateWedgeTheta,
  type BracketInputMm,
} from './cadJobRequest';
import { isServerEngineJobV1, toServerBody } from './jobContract';

describe('CAD job request builders', () => {
  it('builds a typed wedge request with no extra envelope fields', () => {
    const request = buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG);
    expect(request).toEqual({
      schema: 1,
      engine: 'cad-parametric',
      parameters: {
        schema: CAD_REQUEST_SCHEMA,
        template: 'wedge-2d',
        units: 'm',
        parameters: { theta_deg: 10 },
      },
    });
    expect(isServerEngineJobV1(request)).toBe(true);
    expect(toServerBody(request)).toEqual({
      engine: 'cad-parametric',
      request: request.parameters,
    });
  });

  it('converts bracket dimensions from millimetres to metres', () => {
    const request = buildBracketCadJob(BRACKET_DEFAULT_MM);
    expect(request.engine).toBe('cad-parametric');
    expect(request.parameters).toEqual({
      schema: CAD_REQUEST_SCHEMA,
      template: 'mounting-bracket-3d',
      units: 'm',
      parameters: {
        length_m: 0.12,
        width_m: 0.08,
        thickness_m: 0.006,
        hole_diameter_m: 0.008,
        hole_inset_m: 0.012,
        corner_radius_m: 0.004,
      },
    });
    expect(isServerEngineJobV1(request)).toBe(true);
  });

  it('accepts zero corner radius and boundary values', () => {
    const zeroFillet: BracketInputMm = { ...BRACKET_DEFAULT_MM, cornerRadiusMm: 0, holeInsetMm: 4.2 };
    expect(validateBracketInput(zeroFillet)).toBeNull();
    const request = buildBracketCadJob(zeroFillet);
    const parameters = request.parameters.parameters as Record<string, number>;
    expect(parameters.corner_radius_m).toBe(0);
    expect(validateWedgeTheta(0.1)).toBeNull();
    expect(validateWedgeTheta(24.9)).toBeNull();
  });

  it('rejects wedge angles outside the backend range and non-finite values', () => {
    for (const bad of [0, -1, 25, 30, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      expect(validateWedgeTheta(bad)).not.toBeNull();
      expect(() => buildWedgeCadJob(bad)).toThrow();
    }
  });

  it('rejects invalid bracket dimensions and impossible hole placement', () => {
    const badCases: Partial<BracketInputMm>[] = [
      { lengthMm: 10 },
      { widthMm: 3000 },
      { thicknessMm: 1 },
      { holeDiameterMm: 0.5 },
      { cornerRadiusMm: 30 },
      { holeInsetMm: 2 },
      { holeInsetMm: 39.5 },
      { lengthMm: Number.NaN },
      { holeDiameterMm: Number.POSITIVE_INFINITY },
    ];
    for (const change of badCases) {
      const candidate = { ...BRACKET_DEFAULT_MM, ...change };
      expect(validateBracketInput(candidate)).not.toBeNull();
      expect(() => buildBracketCadJob(candidate)).toThrow();
    }
    expect(validateBracketInput({ ...BRACKET_DEFAULT_MM, holeInsetMm: 4.1 })).not.toBeNull();
  });
});
