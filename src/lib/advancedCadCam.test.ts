import { describe, expect, it } from 'vitest';
import {
  ADVANCED_CAD_TEMPLATES,
  ADVANCED_CAM_PROCESSES,
  ADVANCED_MACHINE_SAMPLE_JSON,
  ADVANCED_PROCESS_SAMPLE_JSON,
  ADVANCED_TEMPLATE_SAMPLE_JSON,
  MAX_STEP_BYTES,
  SAMPLE_ASSEMBLY_PARAMETERS,
  SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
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
  type AdvancedCamProcess,
} from './advancedCadCam';
import { isServerEngineJobV1, toServerBody } from './jobContract';

const SAMPLE_STEP_TEXT =
  'ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((""),"2;1");\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n';
const SAMPLE_STEP_BYTES = new TextEncoder().encode(SAMPLE_STEP_TEXT);

function cam(process: AdvancedCamProcess) {
  return {
    process,
    processParameters:
      process === 'turning'
        ? SAMPLE_TURNING_PARAMETERS
        : process === 'surface_3d'
          ? SAMPLE_SURFACE_PARAMETERS
          : process === 'indexed_4_axis'
            ? SAMPLE_INDEXED_PARAMETERS
            : process === 'indexed_5_axis'
              ? SAMPLE_INDEXED_5_AXIS_PARAMETERS
              : SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
    machine: SAMPLE_MACHINE_PROFILES[process] as unknown as Record<string, unknown>,
  };
}

describe('advanced CAD/CAM request helpers', () => {
  it('exposes the three advanced templates and processes in stable order', () => {
    expect(ADVANCED_CAD_TEMPLATES).toEqual(['general-3d', 'step-import-3d', 'assembly-3d']);
    expect(ADVANCED_CAM_PROCESSES).toEqual([
      'turning',
      'surface_3d',
      'indexed_4_axis',
      'indexed_5_axis',
      'contour_5_axis',
    ]);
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

  it('ships visible sample defaults for torus, hole, mates, turning allowance, and surface options', () => {
    const generalJson = JSON.stringify(SAMPLE_GENERAL_PARAMETERS);
    expect(generalJson).toContain('"torus"');
    expect(generalJson).toContain('"hole"');
    expect(validateAdvancedTemplateParameters('general-3d', SAMPLE_GENERAL_PARAMETERS)).toBeNull();
    const assemblyJson = JSON.stringify(SAMPLE_ASSEMBLY_PARAMETERS);
    expect(assemblyJson).toContain('"mates"');
    expect(assemblyJson).toContain('"coincident"');
    expect(validateAdvancedTemplateParameters('assembly-3d', SAMPLE_ASSEMBLY_PARAMETERS)).toBeNull();
    const machineJson = JSON.stringify(SAMPLE_MACHINE_PROFILES);
    expect(machineJson).toContain('"min_clearance_mm"');
    expect(machineJson).toContain('"max_tool_length_mm"');
    expect(machineJson).toContain('"max_rotary_speed_deg_min"');
    expect(JSON.stringify(SAMPLE_TURNING_PARAMETERS)).toContain('"finish_allowance_mm"');
    expect(validateProcessParameters('turning', SAMPLE_TURNING_PARAMETERS)).toBeNull();
    expect(JSON.stringify(SAMPLE_SURFACE_PARAMETERS)).toContain('"direction"');
    expect(JSON.stringify(SAMPLE_SURFACE_PARAMETERS)).toContain('"tool_type"');
    expect(validateProcessParameters('surface_3d', SAMPLE_SURFACE_PARAMETERS)).toBeNull();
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

  it('validates torus and hole features', () => {
    const box = { type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.004 };
    const validTorus = validateAdvancedTemplateParameters('general-3d', {
      features: [{ type: 'torus', major_radius_m: 0.03, minor_radius_m: 0.01, translate_m: [0, 0, 0], rotate_deg: [0, 0, 0] }],
    });
    expect(validTorus).toBeNull();
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [{ type: 'torus', major_radius_m: 0.01, minor_radius_m: 0.01 }],
    })).toMatch(/greater than minor_radius_m/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [{ type: 'torus', major_radius_m: 0.02, minor_radius_m: 0 }],
    })).toMatch(/minor_radius_m/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [{ type: 'torus', major_radius_m: 0.02, minor_radius_m: 0.01, extra: 1 }],
    })).toMatch(/unexpected fields/);

    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0.002], through: true }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0.002], depth_m: 0.002 }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, {
        type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0.002], depth_m: 0.002,
        axis: 'x', direction: 'positive', through: false,
      }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0.002], through: true, depth_m: 0.002 }],
    })).toMatch(/omitted when through is true/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0.002] }],
    })).toMatch(/depth_m is required/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0.002], depth_m: 0 }],
    })).toMatch(/depth_m/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [21, 0, 0], through: true }],
    })).toMatch(/at most 20/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0], through: true, axis: 'w' }],
    })).toMatch(/axis must be one of x, y, z/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0], through: true, direction: 'up' }],
    })).toMatch(/direction must be one of positive, negative/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [box, { type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0], through: 'yes' }],
    })).toMatch(/through must be true or false/);
    expect(validateAdvancedTemplateParameters('general-3d', {
      features: [{ type: 'hole', diameter_m: 0.008, position_m: [0, 0, 0], through: true }],
    })).toMatch(/base primitive/);
  });

  it('validates assembly mates including references, geometry, and cycles', () => {
    const components = SAMPLE_ASSEMBLY_PARAMETERS.components;
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'right', target: 'left' }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{
        type: 'coincident', component: 'right', target: 'left',
        component_point_m: [0, 0, 0], target_point_m: [0.01, 0, 0],
      }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'distance', component: 'right', target: 'left', axis: [1, 0, 0], offset_m: 0.02 }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'missing', target: 'left' }],
    })).toMatch(/component must name an existing component/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'right', target: 'missing' }],
    })).toMatch(/target must name an existing component/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'right', target: 'right' }],
    })).toMatch(/component and target must differ/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'RIGHT', target: 'left' }],
    })).toMatch(/component must name an existing component/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'distance', component: 'right', target: 'left', offset_m: 0.02 }],
    })).toMatch(/axis is required/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'distance', component: 'right', target: 'left', axis: [0, 0, 0], offset_m: 0.02 }],
    })).toMatch(/non-zero vector/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'distance', component: 'right', target: 'left', axis: [1, 0, 0] }],
    })).toMatch(/offset_m is required/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'distance', component: 'right', target: 'left', axis: [1, 0, 0], offset_m: 21 }],
    })).toMatch(/at most 20/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'right', target: 'left', axis: [1, 0, 0] }],
    })).toMatch(/must not set axis, offset_m, or angle_deg/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'right', target: 'left', offset_m: 0 }],
    })).toMatch(/must not set axis, offset_m, or angle_deg/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'angle', component: 'right', target: 'left', axis: 'z', angle_deg: 90 }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'angle', component: 'right', target: 'left', axis: 'z', angle_deg: -360 }],
    })).toBeNull();
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'angle', component: 'right', target: 'left', axis: 'z' }],
    })).toMatch(/angle_deg is required/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'angle', component: 'right', target: 'left', axis: 'w', angle_deg: 90 }],
    })).toMatch(/axis must be one of x, y, z for an angle mate/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'angle', component: 'right', target: 'left', axis: 'z', angle_deg: 361 }],
    })).toMatch(/angle_deg/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{
        type: 'angle', component: 'right', target: 'left', axis: 'z', angle_deg: 90,
        component_point_m: [0, 0, 0],
      }],
    })).toMatch(/angle mates must not set component_point_m/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'angle', component: 'right', target: 'left', axis: 'z', angle_deg: 90, offset_m: 0 }],
    })).toMatch(/angle mates must not set offset_m/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'distance', component: 'right', target: 'left', axis: [1, 0, 0], offset_m: 0, angle_deg: 30 }],
    })).toMatch(/distance mates must not set angle_deg/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'right', target: 'left', angle_deg: 30 }],
    })).toMatch(/must not set axis, offset_m, or angle_deg/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'coincident', component: 'right', target: 'left', component_point_m: [21, 0, 0] }],
    })).toMatch(/at most 20/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [
        { type: 'coincident', component: 'right', target: 'left' },
        { type: 'coincident', component: 'left', target: 'right' },
      ],
    })).toMatch(/dependency cycle/);
    const box = { type: 'box', length_m: 0.01, width_m: 0.01, height_m: 0.004 };
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      components: [
        { name: 'a', features: [box] },
        { name: 'b', features: [box] },
        { name: 'c', features: [box] },
      ],
      mates: [
        { type: 'coincident', component: 'a', target: 'b' },
        { type: 'coincident', component: 'b', target: 'c' },
        { type: 'coincident', component: 'c', target: 'a' },
      ],
    })).toMatch(/dependency cycle/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [],
    })).toMatch(/1 to 24/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: 'none',
    })).toMatch(/1 to 24/);
    expect(validateAdvancedTemplateParameters('assembly-3d', {
      ...SAMPLE_ASSEMBLY_PARAMETERS,
      mates: [{ type: 'parallel', component: 'right', target: 'left' }],
    })).toMatch(/coincident, distance/);
    expect(components).toHaveLength(2);
  });

  it('defaults contour_5_axis safe_z_mm to a positive value for negative-Z paths', () => {
    const samplePath = SAMPLE_CONTOUR_5_AXIS_PARAMETERS.path as Array<{
      x_mm: number; y_mm: number; z_mm: number; a_deg: number; c_deg: number;
    }>;
    const parameters = {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      path: samplePath.map((point) => ({
        ...point,
        z_mm: point.z_mm - 80,
      })),
    };
    delete (parameters as { safe_z_mm?: number }).safe_z_mm;
    expect(validateProcessParameters('contour_5_axis', parameters)).toBeNull();
    expect(validateProcessParameters('contour_5_axis', { ...parameters, safe_z_mm: -5 })).toMatch(/safe_z_mm/);
  });

  it('validates contour_5_axis parameters and machine limits', () => {
    expect(validateProcessParameters('contour_5_axis', SAMPLE_CONTOUR_5_AXIS_PARAMETERS)).toBeNull();
    expect(validateProcessParameters('contour_5_axis', {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      path: [{ x_mm: 0, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 0 }],
    })).toMatch(/2 to 500/);
    expect(validateProcessParameters('contour_5_axis', {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      path: [
        { x_mm: 0, y_mm: 0, z_mm: 1, a_deg: 10, c_deg: 20 },
        { x_mm: 0, y_mm: 0, z_mm: 1, a_deg: 10, c_deg: 20 },
      ],
    })).toMatch(/repeat the same pose/);
    expect(validateProcessParameters('contour_5_axis', {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      path: [
        { x_mm: 0, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 0 },
        { x_mm: 0, y_mm: 0, z_mm: 0, a_deg: 181, c_deg: 0 },
      ],
    })).toMatch(/a_deg/);
    expect(validateProcessParameters('contour_5_axis', {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      path: [
        { x_mm: 0, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 0 },
        { x_mm: 0, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 361 },
      ],
    })).toMatch(/c_deg/);
    expect(validateProcessParameters('contour_5_axis', {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      path: [
        { x_mm: 0, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 0 },
        { x_mm: 1_000_001, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 0 },
      ],
    })).toMatch(/x_mm/);
    expect(validateProcessParameters('contour_5_axis', {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      safe_z_mm: 2,
    })).toMatch(/above the highest path z/);
    expect(validateProcessParameters('contour_5_axis', {
      ...SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      tool_diameter_mm: 0,
    })).toMatch(/tool_diameter_mm/);
    expect(validateProcessParameters('contour_5_axis', {
      path: SAMPLE_CONTOUR_5_AXIS_PARAMETERS.path,
      tool_diameter_mm: 3,
      spindle_rpm: 8000,
    })).toMatch(/missing required fields: feed_mm_min/);
    expect(validateAdvancedCamInput(
      'contour_5_axis',
      SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      SAMPLE_MACHINE_PROFILES.contour_5_axis,
    )).toBeNull();
    expect(validateAdvancedCamInput(
      'contour_5_axis',
      SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      SAMPLE_MACHINE_PROFILES.indexed_4_axis,
    )).toMatch(/exactly 5 axes/);
    expect(validateAdvancedCamInput('contour_5_axis', SAMPLE_CONTOUR_5_AXIS_PARAMETERS, {
      ...SAMPLE_MACHINE_PROFILES.contour_5_axis,
      max_a_deg: undefined,
    })).toMatch(/max_a_deg/);
    expect(validateAdvancedCamInput('contour_5_axis', SAMPLE_CONTOUR_5_AXIS_PARAMETERS, {
      ...SAMPLE_MACHINE_PROFILES.contour_5_axis,
      max_c_deg: undefined,
    })).toMatch(/max_c_deg/);
    expect(validateAdvancedCamInput('contour_5_axis', SAMPLE_CONTOUR_5_AXIS_PARAMETERS, {
      ...SAMPLE_MACHINE_PROFILES.contour_5_axis,
      max_a_deg: 10,
    })).toMatch(/A angle exceeds/);
    expect(validateAdvancedCamInput('contour_5_axis', SAMPLE_CONTOUR_5_AXIS_PARAMETERS, {
      ...SAMPLE_MACHINE_PROFILES.contour_5_axis,
      max_c_deg: 30,
    })).toMatch(/C angle exceeds/);
    expect(validateAdvancedCamInput('contour_5_axis', SAMPLE_CONTOUR_5_AXIS_PARAMETERS, {
      ...SAMPLE_MACHINE_PROFILES.contour_5_axis,
      max_feed_mm_min: 100,
    })).toMatch(/max_feed_mm_min/);
    const request = buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('contour_5_axis'));
    expect(request.parameters.cam).toMatchObject({
      process: 'contour_5_axis',
      process_parameters: SAMPLE_CONTOUR_5_AXIS_PARAMETERS,
      machine: { name: 'bench-5axis-contour', axes: 5, max_a_deg: 120, max_c_deg: 360 },
    });
    expect(isServerEngineJobV1(request)).toBe(true);
  });

  it('validates turning allowance, surface options, and turning machine feed rate', () => {
    expect(validateProcessParameters('turning', {
      ...SAMPLE_TURNING_PARAMETERS,
      finish_allowance_mm: 2,
    })).toBeNull();
    expect(validateProcessParameters('turning', {
      ...SAMPLE_TURNING_PARAMETERS,
      finish_allowance_mm: 0,
    })).toBeNull();
    expect(validateProcessParameters('turning', {
      ...SAMPLE_TURNING_PARAMETERS,
      finish_allowance_mm: -1,
    })).toMatch(/finish_allowance_mm/);
    expect(validateProcessParameters('turning', {
      ...SAMPLE_TURNING_PARAMETERS,
      finish_allowance_mm: 21,
    })).toMatch(/finish_allowance_mm/);
    expect(validateProcessParameters('turning', {
      ...SAMPLE_TURNING_PARAMETERS,
      finish_allowance_mm: 15,
    })).toMatch(/cover the profile and finish allowance/);

    expect(validateProcessParameters('surface_3d', {
      ...SAMPLE_SURFACE_PARAMETERS,
      direction: 'y',
      tool_type: 'ball_end_mill',
    })).toBeNull();
    expect(validateProcessParameters('surface_3d', {
      ...SAMPLE_SURFACE_PARAMETERS,
      direction: 'z',
    })).toMatch(/direction/);
    expect(validateProcessParameters('surface_3d', {
      ...SAMPLE_SURFACE_PARAMETERS,
      tool_type: 'drill',
    })).toMatch(/tool_type/);

    expect(validateAdvancedCamInput(
      'turning',
      { ...SAMPLE_TURNING_PARAMETERS, feed_mm_per_rev: 2, spindle_rpm: 2000 },
      SAMPLE_MACHINE_PROFILES.turning,
    )).toMatch(/max_feed_mm_min/);
    expect(validateAdvancedCamInput(
      'turning',
      { ...SAMPLE_TURNING_PARAMETERS, feed_mm_per_rev: 0.2, spindle_rpm: 2000 },
      SAMPLE_MACHINE_PROFILES.turning,
    )).toBeNull();
  });

  it('requires an explicit advanced CAM object for general templates', () => {
    expect(() => buildAdvancedCadJob(
      'general-3d',
      SAMPLE_GENERAL_PARAMETERS,
      undefined as unknown as Parameters<typeof buildAdvancedCadJob>[2],
    )).toThrow(/Advanced CAM settings are required/);
    expect(() => buildAdvancedCadJob(
      'assembly-3d',
      SAMPLE_ASSEMBLY_PARAMETERS,
      null as unknown as Parameters<typeof buildAdvancedCadJob>[2],
    )).toThrow(/Advanced CAM settings are required/);
    expect(() => buildAdvancedCadJob(
      'general-3d',
      SAMPLE_GENERAL_PARAMETERS,
      {} as unknown as Parameters<typeof buildAdvancedCadJob>[2],
    )).toThrow(/advanced CAM process/);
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
    expect(validateMachineProfile({
      ...SAMPLE_MACHINE_PROFILES.surface_3d,
      min_clearance_mm: 2.5,
      max_tool_length_mm: 40,
      max_rotary_speed_deg_min: 1800,
    })).toBeNull();
    expect(validateMachineProfile({
      ...SAMPLE_MACHINE_PROFILES.contour_5_axis,
      max_tool_length_mm: null,
      max_rotary_speed_deg_min: null,
    })).toBeNull();
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, min_clearance_mm: 0 })).toMatch(/min_clearance_mm/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, min_clearance_mm: null })).toMatch(/min_clearance_mm/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, min_clearance_mm: 1_000_001 })).toMatch(/at most/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_tool_length_mm: 0 })).toMatch(/max_tool_length_mm/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.surface_3d, max_tool_length_mm: 1_000_001 })).toMatch(/at most/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.contour_5_axis, max_rotary_speed_deg_min: 0 })).toMatch(/max_rotary_speed_deg_min/);
    expect(validateMachineProfile({ ...SAMPLE_MACHINE_PROFILES.contour_5_axis, max_rotary_speed_deg_min: 1_000_001 })).toMatch(/at most/);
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
      project: 'AF-Program',
      approved_by: 'J. Smith',
      notes: 'Deburr all edges',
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
    expect(validateDrawingConfig({ project: 'x'.repeat(41) })).toMatch(/at most 40/);
    expect(validateDrawingConfig({ project: ' padded ' })).toMatch(/leading or trailing/);
    expect(validateDrawingConfig({ approved_by: 'x'.repeat(41) })).toMatch(/at most 40/);
    expect(validateDrawingConfig({ approved_by: 'bad\u00d8name' })).toMatch(/printable ASCII/);
    expect(validateDrawingConfig({ notes: 'x'.repeat(81) })).toMatch(/at most 80/);
    expect(validateDrawingConfig({ notes: 'bad\nnote' })).toMatch(/control characters/);
    expect(validateDrawingConfig({ notes: 7 })).toMatch(/must be a string/);
    for (const sheetSize of ['A0', 'A1', 'A2', 'A3', 'A4']) {
      expect(validateDrawingConfig({ sheet_size: sheetSize })).toBeNull();
    }
    expect(validateDrawingConfig({ sheet_size: 'A5' })).toMatch(/A0, A1, A2, A3, or A4/);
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
        project: 'AF-Program',
        approved_by: 'J. Smith',
        notes: 'Deburr all edges',
        sheet_size: 'A4',
      },
    );
    expect(drawn.parameters.drawing).toEqual({
      title: 'Pump housing',
      drawing_number: 'AF-1001',
      revision: 'B',
      material: 'Aluminium 6061',
      project: 'AF-Program',
      approved_by: 'J. Smith',
      notes: 'Deburr all edges',
      sheet_size: 'A4',
    });
    expect(buildAdvancedCadJob('general-3d', SAMPLE_GENERAL_PARAMETERS, cam('surface_3d'), {}).parameters)
      .not.toHaveProperty('drawing');
    expect(() => buildAdvancedCadJob(
      'general-3d',
      SAMPLE_GENERAL_PARAMETERS,
      cam('surface_3d'),
      { sheet_size: 'A5' as 'A3' },
    )).toThrow(/A0, A1, A2, A3, or A4/);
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
