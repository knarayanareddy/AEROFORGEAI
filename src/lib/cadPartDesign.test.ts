import { describe, expect, it } from 'vitest';
import { BRACKET_DEFAULT_MM } from './cadJobRequest';
import {
  bracketPlanMm,
  designFromWireRequest,
  parseCadPartDesign,
  wedgeOutlineM,
} from './cadPartDesign';

describe('cadPartDesign', () => {
  it('parses valid wedge and bracket designs', () => {
    expect(parseCadPartDesign({ template: 'wedge-2d', thetaDeg: 12 })).toEqual({
      template: 'wedge-2d',
      thetaDeg: 12,
    });
    expect(
      parseCadPartDesign({ template: 'mounting-bracket-3d', bracket: { ...BRACKET_DEFAULT_MM } }),
    ).toEqual({
      template: 'mounting-bracket-3d',
      bracket: { ...BRACKET_DEFAULT_MM },
    });
  });

  it('rejects invalid, incomplete, or extra-field designs', () => {
    expect(parseCadPartDesign(null)).toBeNull();
    expect(parseCadPartDesign({ template: 'unknown' })).toBeNull();
    expect(parseCadPartDesign({ template: 'wedge-2d', thetaDeg: 0 })).toBeNull();
    expect(parseCadPartDesign({ template: 'wedge-2d', thetaDeg: 25 })).toBeNull();
    expect(parseCadPartDesign({ template: 'wedge-2d', thetaDeg: Number.NaN })).toBeNull();
    expect(parseCadPartDesign({ template: 'wedge-2d', thetaDeg: 10, extra: true })).toBeNull();
    expect(parseCadPartDesign({ template: 'mounting-bracket-3d' })).toBeNull();
    expect(
      parseCadPartDesign({
        template: 'mounting-bracket-3d',
        bracket: { ...BRACKET_DEFAULT_MM, holeInsetMm: Number.POSITIVE_INFINITY },
      }),
    ).toBeNull();
    expect(
      parseCadPartDesign({
        template: 'mounting-bracket-3d',
        bracket: { ...BRACKET_DEFAULT_MM, holeInsetMm: 1 },
      }),
    ).toBeNull();
    expect(
      parseCadPartDesign({
        template: 'mounting-bracket-3d',
        bracket: { ...BRACKET_DEFAULT_MM, extraMm: 1 },
      }),
    ).toBeNull();
  });

  it('converts wire requests in metres into UI designs', () => {
    expect(designFromWireRequest('wedge-2d', { theta_deg: 11 })).toEqual({
      template: 'wedge-2d',
      thetaDeg: 11,
    });
    expect(
      designFromWireRequest('mounting-bracket-3d', {
        length_m: 0.12,
        width_m: 0.08,
        thickness_m: 0.006,
        hole_diameter_m: 0.008,
        hole_inset_m: 0.012,
        corner_radius_m: 0.004,
      }),
    ).toEqual({ template: 'mounting-bracket-3d', bracket: { ...BRACKET_DEFAULT_MM } });
  });

  it('fails closed for missing or malformed wire parameters', () => {
    expect(designFromWireRequest('wedge-2d', undefined)).toBeNull();
    expect(designFromWireRequest('wedge-2d', {})).toBeNull();
    expect(designFromWireRequest('wedge-2d', { theta_deg: '11' })).toBeNull();
    expect(designFromWireRequest('wedge-2d', { theta_deg: 30 })).toBeNull();
    expect(designFromWireRequest('mounting-bracket-3d', { length_m: 0.12 })).toBeNull();
    expect(
      designFromWireRequest('mounting-bracket-3d', {
        length_m: 0.12,
        width_m: 0.08,
        thickness_m: 0.006,
        hole_diameter_m: 0.008,
        hole_inset_m: 0.001,
        corner_radius_m: 0.004,
      }),
    ).toBeNull();
    expect(designFromWireRequest('other', { theta_deg: 10 })).toBeNull();
  });

  it('derives the wedge outline matching the server template', () => {
    const points = wedgeOutlineM(10);
    expect(points).toHaveLength(6);
    expect(points[0]).toEqual({ x: -1, y: 0 });
    expect(points[1]).toEqual({ x: 0, y: 0 });
    expect(points[2].x).toBe(1);
    expect(points[2].y).toBeCloseTo(Math.tan((10 * Math.PI) / 180), 12);
    expect(points[3]).toEqual({ x: 3, y: points[2].y });
    expect(points[4]).toEqual({ x: 3, y: 1 });
    expect(points[5]).toEqual({ x: -1, y: 1 });
    expect(() => wedgeOutlineM(0)).toThrow();
  });

  it('derives four symmetric bracket holes at the expected centres', () => {
    const plan = bracketPlanMm({
      lengthMm: 120,
      widthMm: 80,
      thicknessMm: 6,
      holeDiameterMm: 8,
      holeInsetMm: 12,
      cornerRadiusMm: 4,
    });
    expect(plan.lengthMm).toBe(120);
    expect(plan.widthMm).toBe(80);
    expect(plan.cornerRadiusMm).toBe(4);
    expect(plan.holes).toHaveLength(4);
    expect(plan.holes).toEqual(
      expect.arrayContaining([
        { xMm: 48, yMm: 28, radiusMm: 4 },
        { xMm: 48, yMm: -28, radiusMm: 4 },
        { xMm: -48, yMm: 28, radiusMm: 4 },
        { xMm: -48, yMm: -28, radiusMm: 4 },
      ]),
    );
  });
});
