// Typed request builders for the constrained deterministic CAD engine.
//
// These builders mirror the server-side `aeroforge.cad-request.v1` contract.
// The server validator remains authoritative; this client-side validation is
// only a fast feedback layer. Units: degrees for the wedge angle and
// millimetres in the bracket and flange forms, converted to metres on the wire.

import { JOB_CONTRACT_VERSION, type RegisteredEngineJobV1 } from './jobContract';
import {
  buildDrawingConfig,
  type AdvancedCadTemplate,
  type DrawingConfigInput,
} from './advancedCadCam';

export const CAD_REQUEST_SCHEMA = 'aeroforge.cad-request.v1' as const;
export const CAD_ENGINE_ID = 'cad-parametric' as const;
export type CadTemplate =
  | 'wedge-2d'
  | 'mounting-bracket-3d'
  | 'flange-3d'
  | AdvancedCadTemplate;

export interface BracketInputMm {
  lengthMm: number;
  widthMm: number;
  thicknessMm: number;
  holeDiameterMm: number;
  holeInsetMm: number;
  cornerRadiusMm: number;
}

export interface FlangeInputMm {
  outerDiameterMm: number;
  thicknessMm: number;
  boreDiameterMm: number;
  boltCircleDiameterMm: number;
  boltHoleDiameterMm: number;
  boltHoleCount: number;
}

export const WEDGE_DEFAULT_THETA_DEG = 10;

export const BRACKET_DEFAULT_MM: BracketInputMm = {
  lengthMm: 120,
  widthMm: 80,
  thicknessMm: 6,
  holeDiameterMm: 8,
  holeInsetMm: 12,
  cornerRadiusMm: 4,
};

export const FLANGE_DEFAULT_MM: FlangeInputMm = {
  outerDiameterMm: 120,
  thicknessMm: 8,
  boreDiameterMm: 40,
  boltCircleDiameterMm: 90,
  boltHoleDiameterMm: 8,
  boltHoleCount: 6,
};

export interface CadCamSettingsInput {
  stockThicknessMm: number | null;
  toolDiameterMm: number | null;
  feedMmMin: number | null;
  plungeMmMin: number | null;
  spindleRpm: number | null;
}

export const CAD_CAM_DEFAULT_INPUT: CadCamSettingsInput = {
  stockThicknessMm: null,
  toolDiameterMm: null,
  feedMmMin: null,
  plungeMmMin: null,
  spindleRpm: null,
};

export interface CadCamOverrides {
  stock_thickness_mm?: number;
  tool_diameter_mm?: number;
  feed_mm_min?: number;
  plunge_mm_min?: number;
  spindle_rpm?: number;
}

const CAM_RULES: Array<{
  key: keyof CadCamSettingsInput;
  wire: keyof CadCamOverrides;
  label: string;
  min: number;
  max: number;
  whole?: boolean;
}> = [
  { key: 'stockThicknessMm', wire: 'stock_thickness_mm', label: 'CAM stock thickness', min: 1, max: 250 },
  { key: 'toolDiameterMm', wire: 'tool_diameter_mm', label: 'CAM tool diameter', min: 0.5, max: 20 },
  { key: 'feedMmMin', wire: 'feed_mm_min', label: 'CAM cutting feed', min: 10, max: 5000 },
  { key: 'plungeMmMin', wire: 'plunge_mm_min', label: 'CAM plunge feed', min: 5, max: 2000 },
  { key: 'spindleRpm', wire: 'spindle_rpm', label: 'CAM spindle speed', min: 1000, max: 30000, whole: true },
];

export function validateCamSettings(input: CadCamSettingsInput): string | null {
  for (const rule of CAM_RULES) {
    const value = input[rule.key];
    if (value === null) continue;
    if (!FINITE(value)) return `${rule.label} must be a finite number.`;
    if (!inRange(value, rule.min, rule.max)) {
      return `${rule.label} must be between ${rule.min} and ${rule.max}.`;
    }
    if (rule.whole && !Number.isInteger(value)) {
      return `${rule.label} must be a whole number.`;
    }
  }
  return null;
}

function buildCamOverrides(input?: CadCamSettingsInput): CadCamOverrides | undefined {
  if (!input) return undefined;
  const problem = validateCamSettings(input);
  if (problem) throw new Error(problem);
  const overrides: CadCamOverrides = {};
  for (const rule of CAM_RULES) {
    const value = input[rule.key];
    if (value !== null) overrides[rule.wire] = value;
  }
  return Object.keys(overrides).length > 0 ? overrides : undefined;
}

const FINITE = (value: number): boolean => typeof value === 'number' && Number.isFinite(value);

function inRange(value: number, low: number, high: number, lowInclusive = true): boolean {
  if (!FINITE(value)) return false;
  const lowOk = lowInclusive ? value >= low : value > low;
  return lowOk && value <= high;
}

/** Return an error message, or null when the wedge angle fits the contract. */
export function validateWedgeTheta(thetaDeg: number): string | null {
  if (!FINITE(thetaDeg)) return 'Wedge angle must be a finite number.';
  if (!(thetaDeg > 0 && thetaDeg < 25)) {
    return 'Wedge angle must be greater than 0 degrees and less than 25 degrees.';
  }
  return null;
}

/** Return an error message, or null when the bracket dimensions fit the contract. */
export function validateBracketInput(input: BracketInputMm): string | null {
  const names: Array<keyof BracketInputMm> = [
    'lengthMm',
    'widthMm',
    'thicknessMm',
    'holeDiameterMm',
    'holeInsetMm',
    'cornerRadiusMm',
  ];
  for (const name of names) {
    if (!FINITE(input[name])) return `${name} must be a finite number.`;
  }
  if (!inRange(input.lengthMm, 20, 2000)) return 'Length must be between 20 mm and 2000 mm.';
  if (!inRange(input.widthMm, 20, 2000)) return 'Width must be between 20 mm and 2000 mm.';
  if (!inRange(input.thicknessMm, 2, 200)) return 'Thickness must be between 2 mm and 200 mm.';
  const shortestMm = Math.min(input.lengthMm, input.widthMm);
  if (!inRange(input.cornerRadiusMm, 0, shortestMm / 4)) {
    return 'Corner radius must be between 0 mm and one quarter of the shorter side.';
  }
  if (!inRange(input.holeDiameterMm, 1, shortestMm / 4)) {
    return 'Hole diameter must be between 1 mm and one quarter of the shorter side.';
  }
  const holeRadiusMm = input.holeDiameterMm / 2;
  const lower = input.cornerRadiusMm + holeRadiusMm + 0.1;
  const upper = shortestMm / 2 - holeRadiusMm - 0.1;
  if (!inRange(input.holeInsetMm, lower, upper)) {
    return `Hole inset must be between ${lower.toFixed(2)} mm and ${upper.toFixed(2)} mm for these dimensions.`;
  }
  return null;
}

/** Return an error message, or null when the flange dimensions fit the contract. */
export function validateFlangeInput(input: FlangeInputMm): string | null {
  const dimensionNames: Array<keyof FlangeInputMm> = [
    'outerDiameterMm',
    'thicknessMm',
    'boreDiameterMm',
    'boltCircleDiameterMm',
    'boltHoleDiameterMm',
    'boltHoleCount',
  ];
  for (const name of dimensionNames) {
    if (!FINITE(input[name])) return `${name} must be a finite number.`;
  }
  if (!inRange(input.outerDiameterMm, 20, 1000)) return 'Outer diameter must be between 20 mm and 1000 mm.';
  if (!inRange(input.thicknessMm, 2, 200)) return 'Thickness must be between 2 mm and 200 mm.';
  if (!inRange(input.boreDiameterMm, 2, 500)) return 'Center bore diameter must be between 2 mm and 500 mm.';
  if (!inRange(input.boltCircleDiameterMm, 5, 950)) return 'Bolt circle diameter must be between 5 mm and 950 mm.';
  if (!inRange(input.boltHoleDiameterMm, 1, 100)) return 'Bolt hole diameter must be between 1 mm and 100 mm.';
  if (!Number.isInteger(input.boltHoleCount) || !inRange(input.boltHoleCount, 3, 12)) {
    return 'Bolt hole count must be a whole number between 3 and 12.';
  }
  if (!(input.boreDiameterMm < input.boltCircleDiameterMm && input.boltCircleDiameterMm < input.outerDiameterMm)) {
    return 'Flange diameters must satisfy bore < bolt circle < outer diameter.';
  }
  const minimumWeb = 0.5;
  if (input.boltCircleDiameterMm / 2 - input.boltHoleDiameterMm / 2 - input.boreDiameterMm / 2 < minimumWeb - 1e-9) {
    return 'Flange web between bore and bolt holes must be at least 0.5 mm.';
  }
  if (input.outerDiameterMm / 2 - (input.boltCircleDiameterMm / 2 + input.boltHoleDiameterMm / 2) < minimumWeb - 1e-9) {
    return 'Flange edge margin outside bolt holes must be at least 0.5 mm.';
  }
  const chord = input.boltCircleDiameterMm * Math.sin(Math.PI / input.boltHoleCount);
  if (chord - input.boltHoleDiameterMm < minimumWeb - 1e-9) {
    return 'Flange bolt holes must have at least 0.5 mm between adjacent holes.';
  }
  return null;
}

function toMetres(mm: number): number {
  return mm / 1000;
}

export function buildWedgeCadJob(
  thetaDeg: number,
  camSettings?: CadCamSettingsInput,
  drawing?: DrawingConfigInput | null,
): RegisteredEngineJobV1 {
  const problem = validateWedgeTheta(thetaDeg);
  if (problem) throw new Error(problem);
  if (drawing !== undefined && drawing !== null) {
    throw new Error('Drawing settings are not supported for wedge-2d; use a 3D template for drawing sheets.');
  }
  const cam = buildCamOverrides(camSettings);
  const drawingConfig = buildDrawingConfig(drawing);
  const parameters: Record<string, unknown> = {
    schema: CAD_REQUEST_SCHEMA,
    template: 'wedge-2d',
    units: 'm',
    parameters: { theta_deg: thetaDeg },
  };
  if (cam) parameters.cam = cam;
  if (drawingConfig) parameters.drawing = drawingConfig;
  return {
    schema: JOB_CONTRACT_VERSION,
    engine: CAD_ENGINE_ID,
    parameters,
  };
}

export function buildFlangeCadJob(
  input: FlangeInputMm,
  camSettings?: CadCamSettingsInput,
  drawing?: DrawingConfigInput | null,
): RegisteredEngineJobV1 {
  const problem = validateFlangeInput(input);
  if (problem) throw new Error(problem);
  const cam = buildCamOverrides(camSettings);
  const drawingConfig = buildDrawingConfig(drawing);
  if (cam?.stock_thickness_mm !== undefined && Math.abs(cam.stock_thickness_mm - input.thicknessMm) > 1e-6) {
    throw new Error('CAM stock thickness must match the flange thickness.');
  }
  const parameters: Record<string, unknown> = {
    schema: CAD_REQUEST_SCHEMA,
    template: 'flange-3d',
    units: 'm',
    parameters: {
      outer_diameter_m: toMetres(input.outerDiameterMm),
      thickness_m: toMetres(input.thicknessMm),
      bore_diameter_m: toMetres(input.boreDiameterMm),
      bolt_circle_diameter_m: toMetres(input.boltCircleDiameterMm),
      bolt_hole_diameter_m: toMetres(input.boltHoleDiameterMm),
      bolt_hole_count: input.boltHoleCount,
    },
  };
  if (cam) parameters.cam = cam;
  if (drawingConfig) parameters.drawing = drawingConfig;
  return {
    schema: JOB_CONTRACT_VERSION,
    engine: CAD_ENGINE_ID,
    parameters,
  };
}

export function buildBracketCadJob(
  input: BracketInputMm,
  camSettings?: CadCamSettingsInput,
  drawing?: DrawingConfigInput | null,
): RegisteredEngineJobV1 {
  const problem = validateBracketInput(input);
  if (problem) throw new Error(problem);
  const cam = buildCamOverrides(camSettings);
  const drawingConfig = buildDrawingConfig(drawing);
  if (cam?.stock_thickness_mm !== undefined && Math.abs(cam.stock_thickness_mm - input.thicknessMm) > 1e-6) {
    throw new Error('CAM stock thickness must match the bracket thickness.');
  }
  const parameters: Record<string, unknown> = {
    schema: CAD_REQUEST_SCHEMA,
    template: 'mounting-bracket-3d',
    units: 'm',
    parameters: {
      length_m: toMetres(input.lengthMm),
      width_m: toMetres(input.widthMm),
      thickness_m: toMetres(input.thicknessMm),
      hole_diameter_m: toMetres(input.holeDiameterMm),
      hole_inset_m: toMetres(input.holeInsetMm),
      corner_radius_m: toMetres(input.cornerRadiusMm),
    },
  };
  if (cam) parameters.cam = cam;
  if (drawingConfig) parameters.drawing = drawingConfig;
  return {
    schema: JOB_CONTRACT_VERSION,
    engine: CAD_ENGINE_ID,
    parameters,
  };
}
