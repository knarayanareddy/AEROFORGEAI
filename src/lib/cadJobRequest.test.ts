import { describe, expect, it } from 'vitest';
import {
  BRACKET_DEFAULT_MM,
  CAD_CAM_DEFAULT_INPUT,
  CAD_REQUEST_SCHEMA,
  FLANGE_DEFAULT_MM,
  WEDGE_DEFAULT_THETA_DEG,
  buildBracketCadJob,
  buildFlangeCadJob,
  buildWedgeCadJob,
  validateBracketInput,
  validateCamSettings,
  validateFlangeInput,
  validateWedgeTheta,
  type BracketInputMm,
  type FlangeInputMm,
} from './cadJobRequest';
import { isServerEngineJobV1, toServerBody } from './jobContract';
import {
  ADVANCED_MACHINE_SAMPLE_JSON,
  ADVANCED_PROCESS_SAMPLE_JSON,
  SAMPLE_GENERAL_PARAMETERS,
  buildAdvancedCadJob,
  validateDrawingConfig,
  type DrawingConfigInput,
} from './advancedCadCam';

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

  it('adds optional CAM overrides only when values are provided', () => {
    const empty = buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, CAD_CAM_DEFAULT_INPUT);
    expect(empty.parameters).not.toHaveProperty('cam');
    const request = buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, {
      stockThicknessMm: 10,
      toolDiameterMm: 5,
      feedMmMin: 400,
      plungeMmMin: 120,
      spindleRpm: 9000,
    });
    expect(request.parameters.cam).toEqual({
      stock_thickness_mm: 10,
      tool_diameter_mm: 5,
      feed_mm_min: 400,
      plunge_mm_min: 120,
      spindle_rpm: 9000,
    });
    const partial = buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, {
      ...CAD_CAM_DEFAULT_INPUT,
      toolDiameterMm: 4,
    });
    expect(partial.parameters.cam).toEqual({ tool_diameter_mm: 4 });
    expect(validateCamSettings({ ...CAD_CAM_DEFAULT_INPUT, spindleRpm: 9000.5 })).toContain('whole number');
    expect(validateCamSettings({ ...CAD_CAM_DEFAULT_INPUT, feedMmMin: 5 })).toContain('between');
    expect(() => buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, { ...CAD_CAM_DEFAULT_INPUT, toolDiameterMm: 21 })).toThrow();
  });

  it('requires bracket CAM stock thickness to match bracket thickness', () => {
    const matching = buildBracketCadJob(BRACKET_DEFAULT_MM, {
      ...CAD_CAM_DEFAULT_INPUT,
      stockThicknessMm: 6,
      spindleRpm: 11000,
    });
    expect(matching.parameters.cam).toEqual({ stock_thickness_mm: 6, spindle_rpm: 11000 });
    expect(() => buildBracketCadJob(BRACKET_DEFAULT_MM, {
      ...CAD_CAM_DEFAULT_INPUT,
      stockThicknessMm: 8,
    })).toThrow(/match the bracket thickness/);
  });

  it('converts flange dimensions from millimetres to metres with a whole bolt count', () => {
    const request = buildFlangeCadJob(FLANGE_DEFAULT_MM);
    expect(request.engine).toBe('cad-parametric');
    expect(request.parameters).toEqual({
      schema: CAD_REQUEST_SCHEMA,
      template: 'flange-3d',
      units: 'm',
      parameters: {
        outer_diameter_m: 0.12,
        thickness_m: 0.008,
        bore_diameter_m: 0.04,
        bolt_circle_diameter_m: 0.09,
        bolt_hole_diameter_m: 0.008,
        bolt_hole_count: 6,
      },
    });
    expect(isServerEngineJobV1(request)).toBe(true);
    expect(validateFlangeInput(FLANGE_DEFAULT_MM)).toBeNull();
  });

  it('requires flange CAM stock thickness to match flange thickness', () => {
    const matching = buildFlangeCadJob(FLANGE_DEFAULT_MM, {
      ...CAD_CAM_DEFAULT_INPUT,
      stockThicknessMm: 8,
      toolDiameterMm: 2,
    });
    expect(matching.parameters.cam).toEqual({ stock_thickness_mm: 8, tool_diameter_mm: 2 });
    expect(() => buildFlangeCadJob(FLANGE_DEFAULT_MM, {
      ...CAD_CAM_DEFAULT_INPUT,
      stockThicknessMm: 10,
    })).toThrow(/match the flange thickness/);
  });

  it('rejects invalid flange dimensions and impossible hole patterns', () => {
    const badCases: Partial<FlangeInputMm>[] = [
      { outerDiameterMm: 10 },
      { thicknessMm: 1 },
      { boreDiameterMm: 600 },
      { boltCircleDiameterMm: 4 },
      { boltHoleDiameterMm: 0.5 },
      { boltHoleCount: 2 },
      { boltHoleCount: 6.5 },
      { boreDiameterMm: 90 },
      { boltCircleDiameterMm: 120 },
      { boreDiameterMm: 86 },
      { boltHoleDiameterMm: 45 },
      { boltHoleCount: 12, boltHoleDiameterMm: 25 },
      { outerDiameterMm: Number.NaN },
      { boltHoleCount: Number.POSITIVE_INFINITY },
    ];
    for (const change of badCases) {
      const candidate = { ...FLANGE_DEFAULT_MM, ...change };
      expect(validateFlangeInput(candidate)).not.toBeNull();
      expect(() => buildFlangeCadJob(candidate)).toThrow();
    }
  });

  it('adds optional drawing metadata to every template request', () => {
    const drawing: DrawingConfigInput = {
      title: 'Mounting bracket',
      drawing_number: 'AF-2001',
      revision: 'C',
      material: 'Steel 304',
      project: 'AF-Program',
      approved_by: 'J. Smith',
      notes: 'Deburr all edges',
      sheet_size: 'A4',
    };
    const requests = [
      buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, undefined, drawing),
      buildBracketCadJob(BRACKET_DEFAULT_MM, undefined, drawing),
      buildFlangeCadJob(FLANGE_DEFAULT_MM, undefined, drawing),
      buildAdvancedCadJob(
        'general-3d',
        SAMPLE_GENERAL_PARAMETERS,
        {
          process: 'surface_3d',
          processParameters: JSON.parse(ADVANCED_PROCESS_SAMPLE_JSON.surface_3d) as Record<string, unknown>,
          machine: JSON.parse(ADVANCED_MACHINE_SAMPLE_JSON.surface_3d) as Record<string, unknown>,
        },
        drawing,
      ),
    ];
    for (const request of requests) {
      expect(request.parameters.drawing).toEqual(drawing);
      expect(isServerEngineJobV1(request)).toBe(true);
    }
    const partial = buildBracketCadJob(BRACKET_DEFAULT_MM, undefined, { sheet_size: 'A3' });
    expect(partial.parameters.drawing).toEqual({ sheet_size: 'A3' });
    expect(buildBracketCadJob(BRACKET_DEFAULT_MM, undefined, {}).parameters).not.toHaveProperty('drawing');
    for (const sheetSize of ['A0', 'A1', 'A2', 'A3', 'A4']) {
      expect(validateDrawingConfig({ sheet_size: sheetSize })).toBeNull();
    }
    expect(validateDrawingConfig({ sheet_size: 'A5' })).not.toBeNull();
    expect(validateDrawingConfig(null)).not.toBeNull();
    expect(validateDrawingConfig({ title: 'Pump \u00d8' })).not.toBeNull();
    expect(validateDrawingConfig({ drawing_number: 'AF..01' })).not.toBeNull();
    expect(validateDrawingConfig({ revision: 'A-1' })).not.toBeNull();
    expect(buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, undefined, drawing).parameters.drawing).toEqual(drawing);
    expect(buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, undefined, {}).parameters).not.toHaveProperty('drawing');
    expect(() => buildWedgeCadJob(WEDGE_DEFAULT_THETA_DEG, undefined, { project: 'x'.repeat(41) })).toThrow(/at most 40/);
    expect(() => buildBracketCadJob(BRACKET_DEFAULT_MM, undefined, { drawing_number: '' })).toThrow();
    expect(() => buildFlangeCadJob(FLANGE_DEFAULT_MM, undefined, { title: ' padded ' })).toThrow();
    expect(() => buildBracketCadJob(BRACKET_DEFAULT_MM, undefined, null)).toThrow(/JSON object/);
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
