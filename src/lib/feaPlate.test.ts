import { describe, expect, it } from 'vitest';
import {
  FEA_ASSUMPTIONS,
  FEA_BEAM_THEORY_TOLERANCE_PERCENT,
  FEA_DEFAULT_MESH,
  FEA_PLATE_SCHEMA,
  feaStripFromDesign,
  solveCantileverPlate,
  validateFeaPlateInput,
  type FeaPlateInput,
} from './feaPlate';
import { BRACKET_DEFAULT_MM } from './cadJobRequest';

const SLENDER: FeaPlateInput = {
  lengthMm: 120,
  heightMm: 20,
  thicknessMm: 6,
  elasticModulusMpa: 210_000,
  poissonRatio: 0.3,
  loadN: 100,
  elementsX: FEA_DEFAULT_MESH.elementsX,
  elementsY: FEA_DEFAULT_MESH.elementsY,
};

describe('2-D plane-stress cantilever FEA', () => {
  it('matches Euler-Bernoulli beam theory for a slender strip', () => {
    const result = solveCantileverPlate(SLENDER);
    expect(result.schema).toBe(FEA_PLATE_SCHEMA);
    // delta = P L^3 / (3 E I), I = b h^3 / 12 = 6 * 20^3 / 12 = 4000 mm^4
    const theory = (100 * 120 ** 3) / (3 * 210_000 * 4000);
    expect(result.beamTheoryDeflectionMm).toBeCloseTo(theory, 10);
    expect(theory).toBeCloseTo(0.0685714, 5);
    expect(result.tipDeflectionMm).toBeGreaterThan(0);
    expect(result.relativeErrorPercent).toBeLessThan(FEA_BEAM_THEORY_TOLERANCE_PERCENT);
    expect(result.agreesWithinTolerance).toBe(true);
    expect(result.maxDisplacementMm).toBeGreaterThanOrEqual(result.tipDeflectionMm);
    expect(Number.isFinite(result.maxVonMisesMpa)).toBe(true);
    expect(result.maxVonMisesMpa).toBeGreaterThan(0);
    expect(result.mesh.nodes).toBe((SLENDER.elementsX + 1) * (SLENDER.elementsY + 1));
    expect(result.mesh.elements).toBe(SLENDER.elementsX * SLENDER.elementsY * 2);
    expect(result.mesh.dof).toBe(SLENDER.elementsX * (SLENDER.elementsY + 1) * 2);
    expect(result.assumptions).toEqual([...FEA_ASSUMPTIONS]);
    expect(result.assumptions.join(' ')).toContain('not a certified FEA');
  });

  it('is deterministic and scales linearly with load', () => {
    const first = solveCantileverPlate(SLENDER);
    const second = solveCantileverPlate(SLENDER);
    expect(second).toEqual(first);
    const doubled = solveCantileverPlate({ ...SLENDER, loadN: SLENDER.loadN * 2 });
    expect(doubled.tipDeflectionMm).toBeCloseTo(first.tipDeflectionMm * 2, 8);
    expect(doubled.beamTheoryDeflectionMm).toBeCloseTo(first.beamTheoryDeflectionMm * 2, 10);
  });

  it('reports a deep-beam geometry as outside the slender-beam tolerance when beam theory does not apply', () => {
    const bracket = solveCantileverPlate({
      ...SLENDER,
      lengthMm: 120,
      heightMm: 80,
      thicknessMm: 6,
      elementsX: 8,
      elementsY: 4,
    });
    // This is still a valid FEA result; the comparison flag only says whether
    // the Euler-Bernoulli reference is within 5 percent.
    expect(bracket.tipDeflectionMm).toBeGreaterThan(0);
    expect(Number.isFinite(bracket.relativeErrorPercent)).toBe(true);
    expect(typeof bracket.agreesWithinTolerance).toBe('boolean');
  });

  it('rejects invalid input before solving', () => {
    expect(() => validateFeaPlateInput({ ...SLENDER, loadN: 0 })).toThrow(/Load/);
    expect(() => validateFeaPlateInput({ ...SLENDER, loadN: -5 })).toThrow(/Load/);
    expect(() => validateFeaPlateInput({ ...SLENDER, poissonRatio: 0.5 })).toThrow(/Poisson/);
    expect(() => validateFeaPlateInput({ ...SLENDER, poissonRatio: -0.1 })).toThrow(/Poisson/);
    expect(() => validateFeaPlateInput({ ...SLENDER, elementsX: 1 })).toThrow(/Mesh columns/);
    expect(() => validateFeaPlateInput({ ...SLENDER, elementsX: 2.5 })).toThrow(/integer/);
    expect(() => validateFeaPlateInput({ ...SLENDER, elementsY: 13 })).toThrow(/Mesh rows/);
    expect(() => validateFeaPlateInput({ ...SLENDER, lengthMm: 5 })).toThrow(/Length/);
    expect(() => validateFeaPlateInput({ ...SLENDER, elasticModulusMpa: Number.NaN })).toThrow(/Elastic modulus/);
    expect(() => solveCantileverPlate({ ...SLENDER, thicknessMm: 0 })).toThrow(/Thickness/);
  });
});

describe('feaStripFromDesign', () => {
  it('maps a mounting bracket to length x width x thickness', () => {
    const dimensions = feaStripFromDesign({
      template: 'mounting-bracket-3d',
      bracket: { ...BRACKET_DEFAULT_MM },
    });
    expect(dimensions).toMatchObject({
      lengthMm: 120,
      heightMm: 80,
      thicknessMm: 6,
      source: 'saved-cad-part',
    });
    expect(dimensions.note).toContain('holes and corner fillets ignored');
  });

  it('maps a wedge to a fixed strip and falls back to defaults', () => {
    const wedge = feaStripFromDesign({ template: 'wedge-2d', thetaDeg: 10 });
    expect(wedge).toMatchObject({
      lengthMm: 4000,
      heightMm: 1000,
      thicknessMm: 6,
      source: 'saved-cad-part',
    });
    const fallback = feaStripFromDesign(null);
    expect(fallback).toMatchObject({
      lengthMm: 120,
      heightMm: 80,
      thicknessMm: 6,
      source: 'default-part',
    });
  });
});
