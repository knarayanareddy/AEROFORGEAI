// Typed, validated CAD part design model derived from CAD job parameters.
//
// A design is a small editable description of one of the two constrained CAD
// templates. It lets the browser preview a created part from its saved
// parameters and lets the user reopen the parameters for editing. It is only a
// parametric preview; the manifest artifacts (STEP/STL/DXF and QA reports) stay
// authoritative.

import {
  validateBracketInput,
  validateWedgeTheta,
  type BracketInputMm,
} from './cadJobRequest';

export type CadPartDesign =
  | { template: 'wedge-2d'; thetaDeg: number }
  | { template: 'mounting-bracket-3d'; bracket: BracketInputMm };

export interface Point2 {
  x: number;
  y: number;
}

export interface BracketHoleMm {
  xMm: number;
  yMm: number;
  radiusMm: number;
}

export interface BracketPlanMm {
  lengthMm: number;
  widthMm: number;
  thicknessMm: number;
  cornerRadiusMm: number;
  holes: BracketHoleMm[];
}

const BRACKET_KEYS: Array<keyof BracketInputMm> = [
  'lengthMm',
  'widthMm',
  'thicknessMm',
  'holeDiameterMm',
  'holeInsetMm',
  'cornerRadiusMm',
];

const BRACKET_KEY_SET = new Set<string>(BRACKET_KEYS);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function parseWedgeDesign(value: Record<string, unknown>): CadPartDesign | null {
  for (const key of Object.keys(value)) {
    if (key !== 'template' && key !== 'thetaDeg') return null;
  }
  const thetaDeg = value.thetaDeg;
  if (!isFiniteNumber(thetaDeg)) return null;
  if (validateWedgeTheta(thetaDeg) !== null) return null;
  return { template: 'wedge-2d', thetaDeg };
}

function parseBracketDesign(value: Record<string, unknown>): CadPartDesign | null {
  for (const key of Object.keys(value)) {
    if (key !== 'template' && key !== 'bracket') return null;
  }
  const raw = value.bracket;
  if (!isRecord(raw)) return null;
  const rawKeys = Object.keys(raw);
  if (rawKeys.length !== BRACKET_KEYS.length) return null;
  for (const key of rawKeys) {
    if (!BRACKET_KEY_SET.has(key)) return null;
  }
  const bracket = {} as BracketInputMm;
  for (const key of BRACKET_KEYS) {
    const entry = raw[key];
    if (!isFiniteNumber(entry)) return null;
    bracket[key] = entry;
  }
  if (validateBracketInput(bracket) !== null) return null;
  return { template: 'mounting-bracket-3d', bracket };
}

/**
 * Validate and copy a stored design. Unknown fields, non-finite values, and
 * parameter combinations outside the CAD contract fail closed (return null).
 */
export function parseCadPartDesign(value: unknown): CadPartDesign | null {
  if (!isRecord(value)) return null;
  if (value.template === 'wedge-2d') return parseWedgeDesign(value);
  if (value.template === 'mounting-bracket-3d') return parseBracketDesign(value);
  return null;
}

function wireNumber(parameters: Record<string, unknown>, key: string): number | null {
  const value = parameters[key];
  if (!isFiniteNumber(value)) return null;
  return value;
}

/**
 * Convert a submitted CAD request (template + wire parameters in metres) into a
 * validated UI design in millimetres/degrees. Missing or malformed parameters
 * return null.
 */
export function designFromWireRequest(
  template: unknown,
  parameters: unknown,
): CadPartDesign | null {
  if (!isRecord(parameters)) return null;
  if (template === 'wedge-2d') {
    const thetaDeg = wireNumber(parameters, 'theta_deg');
    if (thetaDeg === null) return null;
    if (validateWedgeTheta(thetaDeg) !== null) return null;
    return { template: 'wedge-2d', thetaDeg };
  }
  if (template === 'mounting-bracket-3d') {
    const lengthM = wireNumber(parameters, 'length_m');
    const widthM = wireNumber(parameters, 'width_m');
    const thicknessM = wireNumber(parameters, 'thickness_m');
    const holeDiameterM = wireNumber(parameters, 'hole_diameter_m');
    const holeInsetM = wireNumber(parameters, 'hole_inset_m');
    const cornerRadiusM = wireNumber(parameters, 'corner_radius_m');
    if (
      lengthM === null ||
      widthM === null ||
      thicknessM === null ||
      holeDiameterM === null ||
      holeInsetM === null ||
      cornerRadiusM === null
    ) {
      return null;
    }
    const bracket: BracketInputMm = {
      lengthMm: lengthM * 1000,
      widthMm: widthM * 1000,
      thicknessMm: thicknessM * 1000,
      holeDiameterMm: holeDiameterM * 1000,
      holeInsetMm: holeInsetM * 1000,
      cornerRadiusMm: cornerRadiusM * 1000,
    };
    if (validateBracketInput(bracket) !== null) return null;
    return { template: 'mounting-bracket-3d', bracket };
  }
  return null;
}

/**
 * Wedge outline in metres, matching the server-side CadQuery template:
 * (-1,0) -> (0,0) -> (1,tan(theta)) -> (3,tan(theta)) -> (3,1) -> (-1,1).
 */
export function wedgeOutlineM(thetaDeg: number): Point2[] {
  const problem = validateWedgeTheta(thetaDeg);
  if (problem) throw new Error(problem);
  const x0 = -1;
  const noseX = 0;
  const rampEndX = 1;
  const x1 = 3;
  const height = 1;
  const rampY = Math.tan((thetaDeg * Math.PI) / 180) * (rampEndX - noseX);
  return [
    { x: x0, y: 0 },
    { x: noseX, y: 0 },
    { x: rampEndX, y: rampY },
    { x: x1, y: rampY },
    { x: x1, y: height },
    { x: x0, y: height },
  ];
}

/**
 * Mounting bracket top-plan geometry in millimetres, matching the server-side
 * CadQuery template: plate centred at the origin with four symmetric holes.
 */
export function bracketPlanMm(bracket: BracketInputMm): BracketPlanMm {
  const problem = validateBracketInput(bracket);
  if (problem) throw new Error(problem);
  const holes: BracketHoleMm[] = [];
  for (const sx of [-1, 1]) {
    for (const sy of [-1, 1]) {
      holes.push({
        xMm: sx * (bracket.lengthMm / 2 - bracket.holeInsetMm),
        yMm: sy * (bracket.widthMm / 2 - bracket.holeInsetMm),
        radiusMm: bracket.holeDiameterMm / 2,
      });
    }
  }
  return {
    lengthMm: bracket.lengthMm,
    widthMm: bracket.widthMm,
    thicknessMm: bracket.thicknessMm,
    cornerRadiusMm: bracket.cornerRadiusMm,
    holes,
  };
}
