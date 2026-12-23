import { describe, expect, it } from 'vitest';
import {
  ADVANCED_CAD_TEMPLATES,
  ADVANCED_CAM_PROCESSES,
  ADVANCED_MACHINE_SAMPLE_JSON,
  ADVANCED_PROCESS_SAMPLE_JSON,
  ADVANCED_TEMPLATE_SAMPLE_JSON,
  MAX_STEP_BYTES,
  SAMPLE_ASSEMBLY_PARAMETERS,
  SAMPLE_GENERAL_PARAMETERS,
  SAMPLE_INDEXED_5_AXIS_PARAMETERS,
  SAMPLE_INDEXED_PARAMETERS,
  SAMPLE_MACHINE_PROFILES,
  SAMPLE_SURFACE_PARAMETERS,
  SAMPLE_TURNING_PARAMETERS,
  buildAdvancedCadJob,
  bytesToBase64,
  isAdvancedCadTemplate,
  parseJsonObject,
  validateAdvancedCamInput,
  validateAdvancedTemplateParameters,
  validateDrawingConfig,
  validateMachineProfile,
  validateProcessParameters,
  validateStepBase64,
  validateStepBytes,
} from './advancedCadCam';
import { isServerEngineJobV1, toServerBody } from './jobContract';

const SAMPLE_STEP_TEXT =
  'ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((""),"2;1");\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n';
const SAMPLE_STEP_BYTES = new TextEncoder().encode(SAMPLE_STEP_TEXT);

function cam(process: 'turning' | 'surface_3d' | 'indexed_4_axis' | 'indexed_5_axis') {
  return {
    process,
    processParameters:
      process === 'turning'
        ? SAMPLE_TURNING_PARAMETERS
        : process === 'surface_3d'
          ? SAMPLE_SURFACE_PARAMETERS
          : process === 'indexed_4_axis'
            ? SAMPLE_INDEXED_PARAMETERS
            : SAMPLE_INDEXED_5_AXIS_PARAMETERS,
    machine: SAMPLE_MACHINE_PROFILES[process] as unknown as Record<string, unknown>,
  };
}

describe('advanced CAD/CAM request helpers', () => {
  it('exposes the three advanced templates and processes in stable order', () => {
    expect(ADVANCED_CAD_TEMPLATES).toEqual(['general-3d', 'step-import-3d', 'assembly-3d']);
    expect(ADVANCED_CAM_PROCESSES).toEqual(['turning', 'surface_3d', 'indexed_4_axis', 'indexed_5_axis']);
    expect(isAdvancedCadTemplate('general-3d')).toBe(true);
    expect(isAdvancedCadTemplate('flange-3d')).toBe(false);
  });

  it('parses JSON objects and rejects malformed or non-object JSON', () => {
    expect(parseJsonObject('{"a": 1}', 'Test')).toEqual({ a: 1 });
    expect(() => parseJsonObject('[1, 2]', 'Test')).toThrow(/must be a JSON object/);
    expect(() => parseJsonObject('null', 'Test')).toThrow(/must be a JSON object/);
    expect(() => parseJsonObject('{bad', 'Test')).toThrow(/is not valid JSON/);
  });

  it('builds a general-3d request with required advanced CAM and server envelope fields', () => {
    const request = buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('surface_3d'));
    expect(request).toEqual({
      schema: 1,
      engine: 'cad-parametric',
      parameters: {
        schema: 'aeroforge.cad-request.v1',
        template: 'general-3d',
        units: 'm',
        parameters: SAMPLE_GENERAL_PARAMETERS,
        cam: {
          process: 'surface_3d',
          process_parameters: SAMPLE_SURFACE_PARAMETERS,
          machine: SAMPLE_MACHINE_PROFILES.surface_3d,
        },
      },
    });
    expect(isServerEngineJobV1(request)).toBe(true);
    expect(toServerBody(request)).toEqual({
      engine: 'cad-parametric',
      request: request.parameters,
    });
  });

  it('builds assembly-3d and step-import-3d requests', () => {
    const assembly = buildAdvancedCadJob('assembly-3d', SAMPLE_ASSEMBLY_PARAMETERS, cam('surface_3d'));
    expect((assembly.parameters.parameters as Record<string, unknown>).components).toBe(
      SAMPLE_ASSEMBLY_PARAMETERS.components,
    );
    expect((assembly.parameters.parameters as Record<string, unknown>).name).toBe('left-right-pair');
    expect(assembly.parameters.template).toBe('assembly-3d');

    const base64 = `  ${bytesToBase64(SAMPLE_STEP_BYTES)}\n`;
    const normalizedBase64 = `${bytesToBase64(SAMPLE_STEP_BYTES).slice(0, 12)}\n${bytesToBase64(SAMPLE_STEP_BYTES).slice(12)}`;
    const imported = buildAdvancedCadJob(
      'step-import-3d',
      { step_base64: normalizedBase64, name: 'pump housing' },
      cam('surface_3d'),
    );
    expect(imported.parameters.template).toBe('step-import-3d');
    expect(imported.parameters.parameters).toEqual({
      step_base64: bytesToBase64(SAMPLE_STEP_BYTES),
      name: 'pump housing',
    });
    expect(imported.parameters.cam).toMatchObject({ process: 'surface_3d' });
    expect(isServerEngineJobV1(imported)).toBe(true);
    expect(() => buildAdvancedCadJob(
      'step-import-3d',
      { step_base64: base64, name: '  pump housing  ' },
      cam('surface_3d'),
    )).toThrow(/leading or trailing spaces/);
  });

  it('builds turning and indexed 4-axis and 5-axis requests with matching machine samples', () => {
    const turning = buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('turning'));
    expect(turning.parameters.cam).toMatchObject({
      process: 'turning',
      process_parameters: SAMPLE_TURNING_PARAMETERS,
      machine: { name: 'bench-lathe', axes: 3 },
    });

    const indexed = buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('indexed_4_axis'));
    expect(indexed.parameters.cam).toMatchObject({
      process: 'indexed_4_axis',
      machine: { axes: 4, max_a_deg: 120 },
    });
    const indexedFive = buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('indexed_5_axis'));
    expect(indexedFive.parameters.cam).toMatchObject({
      process: 'indexed_5_axis',
      process_parameters: SAMPLE_INDEXED_5_AXIS_PARAMETERS,
      machine: { name: 'bench-5axis-indexed', axes: 5, max_a_deg: 120, max_c_deg: 360 },
    });
    expect(isServerEngineJobV1(turning)).toBe(true);
    expect(isServerEngineJobV1(indexed)).toBe(true);
    expect(isServerEngineJobV1(indexedFive)).toBe(true);
  });

  it('validates base64 STEP data and bytes', () => {
    const encoded = bytesToBase64(SAMPLE_STEP_BYTES);
    expect(validateStepBase64(encoded)).toBeNull();
    expect(validateStepBase64(` ${encoded}\n`)).toBeNull();
    expect(validateStepBase64('')).toMatch(/required/);
    expect(validateStepBase64('not-base64!')).toMatch(/valid base64/);
    expect(validateStepBase64('abc')).toMatch(/valid base64/);
    expect(() => buildAdvancedCadJob('step-import-3d', { step_base64: '' }, cam('surface_3d'))).toThrow(/STEP data/);

    expect(validateStepBytes(SAMPLE_STEP_BYTES)).toBeNull();
    expect(validateStepBytes(new Uint8Array())).toMatch(/empty/);
    expect(validateStepBytes(new TextEncoder().encode('not a step file'))).toMatch(/ISO-10303-21/);
    expect(validateStepBytes(new Uint8Array(MAX_STEP_BYTES + 1))).toMatch(/at most/);
    expect(validateStepBytes(new Uint8Array([0x49, 0x53, 0x4f, 0x00]))).toMatch(/NUL/);
    expect(validateStepBytes(new TextEncoder().encode('ISO-10303-21;\nHEADER;\n'))).toMatch(/END-ISO-10303-21/);
    const bomStep = new Uint8Array([0xef, 0xbb, 0xbf, ...SAMPLE_STEP_BYTES]);
    expect(validateStepBytes(bomStep)).toBeNull();
    expect(validateStepBase64(bytesToBase64(bomStep))).toBeNull();
    expect(validateStepBase64(bytesToBase64(new TextEncoder().encode('ISO-10303-21;\nHEADER;\n')))).toMatch(
      /END-ISO-10303-21/,
    );
    expect(validateStepBase64(bytesToBase64(new TextEncoder().encode('not a step file')))).toMatch(/ISO-10303-21/);
    const withInternalWhitespace = bytesToBase64(SAMPLE_STEP_BYTES).replace(/(.{20})/g, '$1\n');
    expect(validateStepBase64(withInternalWhitespace)).toBeNull();
  });

  it('validates template parameters and rejects malformed samples', () => {
    expect(validateAdvancedTemplateParameters('general-3d', SAMPLE_GENERAL_PARAMETERS)).toBeNull();
    expect(validateAdvancedTemplateParameters('assembly-3d', SAMPLE_ASSEMBLY_PARAMETERS)).toBeNull();
    expect(
      validateAdvancedTemplateParameters('step-import-3d', {
        step_base64: bytesToBase64(SAMPLE_STEP_BYTES),
        name: 'imported part',
      }),
    ).toBeNull();

    expect(validateAdvancedTemplateParameters('general-3d', {})).toMatch(/features/);
    expect(validateAdvancedTemplateParameters('general-3d', { features: [] })).toMatch(/1 to 24/);
    expect(validateAdvancedTemplateParameters('general-3d', { features: [{}], extra: 1 })).toMatch(/only features/);
    expect(validateAdvancedTemplateParameters('assembly-3d', { components: [] })).toMatch(/2 to 12/);
    expect(
      validateAdvancedTemplateParameters('assembly-3d', {
        ...SAMPLE_ASSEMBLY_PARAMETERS,
        name: 'bad/name',
      }),
    ).toMatch(/Assembly name/);
    const box = { type: 'box', length_m: 0.02, width_m: 0.02, height_m: 0.004 };
    expect(
      validateAdvancedTemplateParameters('assembly-3d', {
        components: [
          { name: 'same', features: [box] },
          { name: 'SAME', features: [box] },
        ],
      }),
    ).toMatch(/duplicated/);
    expect(
      validateAdvancedTemplateParameters('assembly-3d', {
        components: [
          { name: 'bad name!', features: [{}] },
          { name: 'ok', features: [{}] },
        ],
      }),
    ).toMatch(/letters, digits/);
    expect(
      validateAdvancedTemplateParameters('step-import-3d', {
        step_base64: bytesToBase64(SAMPLE_STEP_BYTES),
        name: 'bad/name',
      }),
    ).toMatch(/letters, digits/);
    expect(validateAdvancedTemplateParameters('general-3d', null)).toMatch(/JSON object/);

    const patterned = {
      features: [
        { type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.004 },
        { type: 'mirror', plane: 'yz', keep_original: false },
        { type: 'circular_pattern', axis: 'z', count: 4, angle_deg: 360 },
        { type: 'linear_pattern', direction: [1, 0, 0], spacing_m: 0.02, count: 2 },
      ],
    };
    expect(validateAdvancedTemplateParameters('general-3d', patterned)).toBeNull();
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [
        { type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.004 },
        { type: 'mirror', plane: 'xy', keep_original: 'yes' },
      ],
    })).toMatch(/keep_original/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [
        { type: 'box', length_m: 0.004, width_m: 0.02, height_m: 0.004 },
        { type: 'boolean', operation: 'cut', tool: {
          type: 'extrude', shape: 'polygon', height_m: 0.01,
          points_m: [[0, 0], [0.02, 0], [0, 0.02], [0.01, 0.01]],
        } },
      ],
    })).toMatch(/self-intersecting/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [{ type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.004 }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [{ type: 'mirror', plane: 'xy' }],
    })).toMatch(/base primitive|unknown feature/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      components: [
        { name: 'left', features: [{ type: 'box', length_m: 0.02, width_m: 0.02, height_m: 0.004 }], translation_m: [21, 0, 0] },
        { name: 'right', features: [{ type: 'box', length_m: 0.02, width_m: 0.02, height_m: 0.004 }] },
      ],
    })).toMatch(/at most 20/);
  });

  it('validates machine profiles and rejects invalid limits or fields', () => {
    for (const process of ADVANCED_CAM_PROCESSES) {
      expect(validateMachineProfile(SAMPLE_MACHINE_PROFILES[process])).toBeNull();
    }
    expect(validateMachineProfile(SAMPLE_MACHINE_PROFILES.surface_3d)).toBeNull();
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, axes: 2 })).toMatch(/3 and 5/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, axes: 3.5 })).toMatch(/whole number/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_travel_mm: { x: 1, y: 2 } })).toMatch(
      /only x, y, and z/,
    );
    expect(
      validateMachineProfile({
        ...SAMPLE_MACHINE_PROFILES.surface_3d,
        max_travel_mm: { x: 0, y: 100, z: 100 },
      }),
    ).toMatch(/positive finite/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_feed_mm_min: 0 })).toMatch(/positive/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_spindle_rpm: -1 })).toMatch(/positive/);
    expect(
      validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, supports_tool_change: 'yes' }),
    ).toMatch(/true or false/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_a_deg: 0 })).toMatch(/max_a_deg/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_c_deg: 0 })).toMatch(/max_c_deg/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.indexed_5_axis, max_c_deg: 360 })).toBeNull();
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, extra: 1 })).toMatch(/unexpected fields/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, name: 'bad.name' })).toBeNull();
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, name: 'bad..name' })).toMatch(/letters/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, name: 'bad/name' })).toMatch(/letters/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_travel_mm: { x: 1_000_001, y: 100, z: 100 } })).toMatch(/at most/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_feed_mm_min: 1_000_001 })).toMatch(/at most/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_spindle_rpm: 1_000_001 })).toMatch(/at most/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.indexed_5_axis, max_c_deg: 360_001 })).toMatch(/at most/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, axes: 4.0 })).toBeNull();
    expect(validateMachineProfile([])).toMatch(/JSON object/);
  });

  it('validates process parameters for all advanced processes', () => {
    expect(validateProcessParameters('turning', SAMPLE_TURNING_PARAMETERS)).toBeNull();
    expect(validateProcessParameters('surface_3d', SAMPLE_SURFACE_PARAMETERS)).toBeNull();
    expect(validateProcessParameters('indexed_4_axis', SAMPLE_INDEXED_PARAMETERS)).toBeNull();
    expect(validateProcessParameters('indexed_5_axis', SAMPLE_INDEXED_5_AXIS_PARAMETERS)).toBeNull();

    expect(validateProcessParameters('turning', {
      profile: [],
      stock_diameter_mm: 40,
      feed_mm_per_rev: 0.2,
      spindle_rpm: 2000,
    })).toMatch(/profile/);
    expect(validateProcessParameters('turning', { ...SAMPLE_TURNING_PARAMETERS, stock_diameter_mm: 0 })).toMatch(
      /stock_diameter_mm/,
    );
    expect(validateProcessParameters('surface_3d', { ...SAMPLE_SURFACE_PARAMETERS, surface: {} })).toMatch(/x_mm/);
    expect(validateProcessParameters('surface_3d', { ...SAMPLE_SURFACE_PARAMETERS, stepover_mm: 0 })).toMatch(
      /stepover_mm/,
    );
    expect(validateProcessParameters('indexed_4_axis', { ...SAMPLE_INDEXED_PARAMETERS, holes: [] })).toMatch(/hole/);
    expect(
      validateProcessParameters('indexed_4_axis', {
        ...SAMPLE_INDEXED_PARAMETERS,
        holes: [{ angle_deg: 0, x_mm: 0, y_mm: 0, depth_mm: 0 }],
      }),
    ).toMatch(/depth_mm/);
    expect(validateProcessParameters('indexed_5_axis', { ...SAMPLE_INDEXED_5_AXIS_PARAMETERS, holes: [] })).toMatch(/hole/);
    expect(
      validateProcessParameters('indexed_5_axis', {
        ...SAMPLE_INDEXED_5_AXIS_PARAMETERS,
        holes: [{ a_deg: 30, x_mm: 0, y_mm: 0, depth_mm: 4 }],
      }),
    ).toMatch(/c_deg/);
    expect(
      validateProcessParameters('indexed_5_axis', {
        ...SAMPLE_INDEXED_5_AXIS_PARAMETERS,
        holes: [{ a_deg: 30, c_deg: 0, x_mm: 0, y_mm: 0, depth_mm: 4, extra: 1 }],
      }),
    ).toMatch(/unexpected fields/);
    expect(
      validateProcessParameters('indexed_5_axis', {
        ...SAMPLE_INDEXED_5_AXIS_PARAMETERS,
        safe_z_mm: 0,
      }),
    ).toMatch(/safe_z_mm/);

    expect(validateProcessParameters('turning', { ...SAMPLE_TURNING_PARAMETERS, extra: 1 })).toMatch(/unexpected fields/);
    expect(validateProcessParameters('turning', {
      ...SAMPLE_TURNING_PARAMETERS,
      profile: [
        { z_mm: 0, diameter_mm: 20 },
        { z_mm: 0, diameter_mm: 25 },
      ],
    })).toMatch(/monotonic/);
    expect(validateProcessParameters('turning', { ...SAMPLE_TURNING_PARAMETERS, stock_diameter_mm: 25 })).toMatch(/cover/);
    expect(validateProcessParameters('turning', {
      ...SAMPLE_TURNING_PARAMETERS,
      profile: [{ z_mm: 0, diameter_mm: 20 }],
    })).toMatch(/2 to 200/);
    expect(validateProcessParameters('surface_3d', {
      ...SAMPLE_SURFACE_PARAMETERS,
      surface: {
        x_mm: [-20, 0, 20],
        y_mm: [-10, 0, 10],
        z_mm: [[-2, 0, 2], [-2, 0, 2]],
      },
    })).toMatch(/one row per y/);
    expect(validateProcessParameters('surface_3d', {
      ...SAMPLE_SURFACE_PARAMETERS,
      surface: {
        x_mm: [0, 0, 20],
        y_mm: [-10, 0, 10],
        z_mm: [[0, 0, 0], [0, 0, 0], [0, 0, 0]],
      },
    })).toMatch(/strictly increasing/);
    expect(validateProcessParameters('surface_3d', { ...SAMPLE_SURFACE_PARAMETERS, stepover_mm: 5 })).toMatch(/stepover/);
    expect(validateProcessParameters('surface_3d', { ...SAMPLE_SURFACE_PARAMETERS, safe_z_mm: 2 })).toMatch(/above the highest/);
    expect(validateProcessParameters('surface_3d', {
      ...SAMPLE_SURFACE_PARAMETERS,
      surface: {
        x_mm: [-1000, 1000],
        y_mm: [-1000, 1000],
        z_mm: [[0, 0], [0, 0]],
      },
      tool_diameter_mm: 1,
      stepover_mm: 0.001,
    })).toMatch(/too dense/);
    expect(validateProcessParameters('indexed_4_axis', {
      ...SAMPLE_INDEXED_PARAMETERS,
      holes: [{ angle_deg: 0, x_mm: 0, y_mm: 0, depth_mm: 4, extra: 1 }],
    })).toMatch(/unexpected fields/);
    expect(validateProcessParameters('indexed_4_axis', {
      ...SAMPLE_INDEXED_PARAMETERS,
      holes: [{ angle_deg: 360_001, x_mm: 0, y_mm: 0, depth_mm: 4 }],
    })).toMatch(/at most/);
    expect(validateProcessParameters('indexed_5_axis', {
      ...SAMPLE_INDEXED_5_AXIS_PARAMETERS,
      holes: [{ a_deg: 181, c_deg: 0, x_mm: 0, y_mm: 0, depth_mm: 4 }],
    })).toMatch(/at most 180/);
    expect(validateProcessParameters('indexed_5_axis', {
      ...SAMPLE_INDEXED_5_AXIS_PARAMETERS,
      holes: [{ a_deg: 0, c_deg: 361, x_mm: 0, y_mm: 0, depth_mm: 4 }],
    })).toMatch(/at most 360/);
    expect(validateProcessParameters('indexed_4_axis', { ...SAMPLE_INDEXED_PARAMETERS, holes: [] })).toMatch(/1 to 200/);
    expect(validateProcessParameters('indexed_4_axis', { ...SAMPLE_INDEXED_PARAMETERS, extra: 1 })).toMatch(/unexpected fields/);
  });

  it('validates advanced CAM input and requires a rotary machine for indexed 4-axis and 5-axis', () => {
    expect(validateAdvancedCamInput('surface_3d', SAMPLE_SURFACE_PARAMETERS, SAMPLE_MACHINE_PROFILES.surface_3d)).toBeNull();
    expect(
      validateAdvancedCamInput(
        'indexed_4_axis',
        SAMPLE_INDEXED_PARAMETERS,
        SAMPLE_MACHINE_PROFILES.surface_3d,
      ),
    ).toMatch(/at least 4 axes/);
    expect(
      validateAdvancedCamInput('indexed_4_axis', SAMPLE_INDEXED_PARAMETERS, {
        ...SAMPLE_MACHINE_PROFILES.indexed_4_axis,
        max_a_deg: undefined,
      }),
    ).toMatch(/max_a_deg/);
    expect(
      validateAdvancedCamInput(
        'indexed_5_axis',
        SAMPLE_INDEXED_5_AXIS_PARAMETERS,
        SAMPLE_MACHINE_PROFILES.indexed_4_axis,
      ),
    ).toMatch(/exactly 5 axes/);
    expect(
      validateAdvancedCamInput('indexed_5_axis', SAMPLE_INDEXED_5_AXIS_PARAMETERS, {
        ...SAMPLE_MACHINE_PROFILES.indexed_5_axis,
        max_a_deg: undefined,
      }),
    ).toMatch(/max_a_deg/);
    expect(
      validateAdvancedCamInput('indexed_5_axis', SAMPLE_INDEXED_5_AXIS_PARAMETERS, {
        ...SAMPLE_MACHINE_PROFILES.indexed_5_axis,
        max_c_deg: undefined,
      }),
    ).toMatch(/max_c_deg/);
    expect(
      validateAdvancedCamInput(
        'indexed_5_axis',
        SAMPLE_INDEXED_5_AXIS_PARAMETERS,
        SAMPLE_MACHINE_PROFILES.indexed_5_axis,
      ),
    ).toBeNull();
    expect(
      validateAdvancedCamInput('turning', SAMPLE_TURNING_PARAMETERS, SAMPLE_MACHINE_PROFILES.surface_3d),
    ).toBeNull();
    expect(validateAdvancedCamInput('nope' as 'turning', SAMPLE_TURNING_PARAMETERS, SAMPLE_MACHINE_PROFILES.surface_3d)).toMatch(
      /advanced CAM process/,
    );
    expect(validateAdvancedCamInput(
      'indexed_4_axis',
      SAMPLE_INDEXED_PARAMETERS,
      { ...SAMPLE_MACHINE_PROFILES.indexed_4_axis, max_a_deg: 30 },
    )).toMatch(/hole angle exceeds/);
    expect(validateAdvancedCamInput(
      'indexed_5_axis',
      SAMPLE_INDEXED_5_AXIS_PARAMETERS,
      { ...SAMPLE_MACHINE_PROFILES.indexed_5_axis, max_a_deg: 10 },
    )).toMatch(/A angle exceeds/);
    expect(validateAdvancedCamInput(
      'indexed_5_axis',
      SAMPLE_INDEXED_5_AXIS_PARAMETERS,
      { ...SAMPLE_MACHINE_PROFILES.indexed_5_axis, max_c_deg: 30 },
    )).toMatch(/C angle exceeds/);
    expect(validateAdvancedCamInput(
      'surface_3d',
      SAMPLE_SURFACE_PARAMETERS,
      { ...SAMPLE_MACHINE_PROFILES.surface_3d, max_spindle_rpm: 1000 },
    )).toMatch(/max_spindle_rpm/);
    expect(validateAdvancedCamInput(
      'surface_3d',
      SAMPLE_SURFACE_PARAMETERS,
      { ...SAMPLE_MACHINE_PROFILES.surface_3d, max_feed_mm_min: 100 },
    )).toMatch(/max_feed_mm_min/);
    expect(validateAdvancedCamInput(
      'indexed_5_axis',
      SAMPLE_INDEXED_5_AXIS_PARAMETERS,
      { ...SAMPLE_MACHINE_PROFILES.indexed_5_axis, max_feed_mm_min: 50 },
    )).toMatch(/max_feed_mm_min/);
  });

  it('ships parseable JSON samples for the UI defaults', () => {
    expect(parseJsonObject(ADVANCED_TEMPLATE_SAMPLE_JSON['general-3d'])).toEqual(SAMPLE_GENERAL_PARAMETERS);
    expect(parseJsonObject(ADVANCED_TEMPLATE_SAMPLE_JSON['assembly-3d'])).toEqual(SAMPLE_ASSEMBLY_PARAMETERS);
    expect(ADVANCED_TEMPLATE_SAMPLE_JSON['step-import-3d']).toBe('');
    for (const process of ADVANCED_CAM_PROCESSES) {
      expect(validateProcessParameters(process, parseJsonObject(ADVANCED_PROCESS_SAMPLE_JSON[process]))).toBeNull();
      expect(validateMachineProfile(parseJsonObject(ADVANCED_MACHINE_SAMPLE_JSON[process]))).toBeNull();
    }
  });

  it('validates drawing metadata and includes it on the request when provided', () => {
    expect(validateDrawingConfig(undefined)).toBeNull();
    expect(validateDrawingConfig({})).toBeNull();
    expect(validateDrawingConfig({
      title: 'Pump housing',
      drawing_number: 'AF-1001',
      revision: 'B',
      material: 'Aluminium 6061',
      sheet_size: 'A4',
    })).toBeNull();
    expect(validateDrawingConfig({ title: '' })).toMatch(/non-empty/);
    expect(validateDrawingConfig({ title: ' padded ' })).toMatch(/leading or trailing/);
    expect(validateDrawingConfig({ title: 'bad\ntitle' })).toMatch(/control characters/);
    expect(validateDrawingConfig({ title: 'bad\u00d8title' })).toMatch(/printable ASCII/);
    expect(validateDrawingConfig({ title: 'x'.repeat(81) })).toMatch(/at most 80/);
    expect(validateDrawingConfig({ drawing_number: 'x'.repeat(33) })).toMatch(/at most 32/);
    expect(validateDrawingConfig({ drawing_number: '../escape' })).toMatch(/unsupported characters/);
    expect(validateDrawingConfig({ drawing_number: 'AF..001' })).toMatch(/unsupported characters/);
    expect(validateDrawingConfig({ revision: 'ABCDEFGHI' })).toMatch(/at most 8/);
    expect(validateDrawingConfig({ revision: 'A-1' })).toMatch(/unsupported characters/);
    expect(validateDrawingConfig({ material: 'x'.repeat(41) })).toMatch(/at most 40/);
    expect(validateDrawingConfig({ material: 4 })).toMatch(/must be a string/);
    expect(validateDrawingConfig({ sheet_size: 'A2' })).toMatch(/A3 or A4/);
    expect(validateDrawingConfig({ extra: 'field' })).toMatch(/unexpected fields/);
    expect(validateDrawingConfig(null)).toMatch(/JSON object/);
    expect(validateDrawingConfig([])).toMatch(/JSON object/);
    expect(() => buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('surface_3d'), null)).toThrow(/JSON object/);

    const plain = buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('surface_3d'));
    expect(plain.parameters).not.toHaveProperty('drawing');
    const drawn = buildAdvancedCadJob(
      'general-3d',
      SAMPLE_GENERAL_PARAMETERS,
      cam('surface_3d'),
      {
        title: 'Pump housing',
        drawing_number: 'AF-1001',
        revision: 'B',
        material: 'Aluminium 6061',
        sheet_size: 'A4',
      },
    );
    expect(drawn.parameters.drawing).toEqual({
      title: 'Pump housing',
      drawing_number: 'AF-1001',
      revision: 'B',
      material: 'Aluminium 6061',
      sheet_size: 'A4',
    });
    expect(buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('surface_3d'), {}).parameters)
      .not.toHaveProperty('drawing');
    expect(() => buildAdvancedCadJob(
      'general-3d',
      SAMPLE_GENERAL_PARAMETERS,
      cam('surface_3d'),
      { sheet_size: 'A2' as 'A3' },
    )).toThrow(/A3 or A4/);
    expect(isServerEngineJobV1(drawn)).toBe(true);
  });

  it('rejects invalid build inputs before creating a job request', () => {
    expect(() => buildAdvancedCadJob('general-3d', {}, cam('surface_3d'))).toThrow(/features/);
    expect(() =>
      buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, {
        ...cam('surface_3d'),
        process: 'nope' as 'surface_3d',
      }),
    ).toThrow(/advanced CAM process/);
    expect(() =>
      buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, {
        ...cam('surface_3d'),
        machine: { ...SAMPLE_MACHINE_PROFILES.surface_3d, max_spindle_rpm: 0 },
      }),
    ).toThrow(/max_spindle_rpm/);
    expect(() =>
      buildAdvancedCadJob('step-import-3d', { step_base64: 'aaaa', name: '   ' }, cam('surface_3d')),
    ).toThrow();
  });
});
