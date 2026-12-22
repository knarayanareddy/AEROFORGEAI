// Typed request builders for the constrained deterministic CAD engine.
//
// These builders mirror the server-side `aeroforge.cad-request.v1` contract.
// The server validator remains authoritative; this client-side validation is
// only a fast feedback layer. Units: degrees for the wedge angle and
// millimetres in the bracket form, converted to metres on the wire.

import { JOB_CONTRACT_VERSION, type RegisteredEngineJobV1 } from './jobContract';

export const CAD_REQUEST_SCHEMA = 'aeroforge.cad-request.v1' as const;
export const CAD_ENGINE_ID = 'cad-parametric' as const;

export type CadTemplate = 'wedge-2d' | 'mounting-bracket-3d';

export interface BracketInputMm {
  lengthMm: number;
  widthMm: number;
  thicknessMm: number;
  holeDiameterMm: number;
  holeInsetMm: number;
  cornerRadiusMm: number;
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

function toMetres(mm: number): number {
  return mm / 1000;
}

export function buildWedgeCadJob(thetaDeg: number): RegisteredEngineJobV1 {
  const problem = validateWedgeTheta(thetaDeg);
  if (problem) throw new Error(problem);
  return {
    schema: JOB_CONTRACT_VERSION,
    engine: CAD_ENGINE_ID,
    parameters: {
      schema: CAD_REQUEST_SCHEMA,
      template: 'wedge-2d',
      units: 'm',
      parameters: { theta_deg: thetaDeg },
    },
  };
}

export function buildBracketCadJob(input: BracketInputMm): RegisteredEngineJobV1 {
  const problem = validateBracketInput(input);
  if (problem) throw new Error(problem);
  return {
    schema: JOB_CONTRACT_VERSION,
    engine: CAD_ENGINE_ID,
    parameters: {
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
    },
  };
}
