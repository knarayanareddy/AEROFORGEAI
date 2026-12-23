import { describe, expect, it } from 'vitest';
import { BRACKET_DEFAULT_MM } from './cadJobRequest';
import type { CadPartDesign } from './cadPartDesign';
import {
  CAM_DEFAULT_TOOL,
  CAM_PLAN_SCHEMA,
  generateCamPlan,
  validateCamTool,
  type CamToolInput,
} from './cam';

const BRACKET: CadPartDesign = { template: 'mounting-bracket-3d', bracket: { ...BRACKET_DEFAULT_MM } };
const WEDGE: CadPartDesign = { template: 'wedge-2d', thetaDeg: 11 };

describe('CAM planner', () => {
  it('builds a deterministic multi-pass bracket plan with four holes and G-code', () => {
    const first = generateCamPlan(BRACKET, CAM_DEFAULT_TOOL);
    const second = generateCamPlan(BRACKET, CAM_DEFAULT_TOOL);
    expect(first).toEqual(second);
    expect(first.schema).toBe(CAM_PLAN_SCHEMA);
    expect(first.template).toBe('mounting-bracket-3d');
    expect(first.units).toBe('mm');
    expect(first.stats.passCount).toBe(3); // 6 mm / 2 mm per pass
    expect(first.stats.holeCount).toBe(4);
    expect(first.toolpaths.filter((path) => path.kind === 'profile')).toHaveLength(3);
    expect(first.toolpaths.filter((path) => path.kind === 'hole')).toHaveLength(12);
    expect(first.stats.cutLengthMm).toBeGreaterThan(0);
    expect(first.stats.rapidLengthMm).toBeGreaterThan(0);
    expect(first.stats.estimatedMinutes).toBeGreaterThan(0);

    const gcode = first.gcode;
    expect(gcode).toContain('G21');
    expect(gcode).toContain('G90');
    expect(gcode).toContain('G94');
    expect(gcode).toContain('M3 S12000');
    expect(gcode).toContain('G0 ');
    expect(gcode).toContain('G1 ');
    expect(gcode).toContain('F600');
    expect(gcode).toContain('F200');
    expect(gcode).toContain('M5');
    expect(gcode).toContain('M30');
    expect(gcode.endsWith('\n')).toBe(true);
    expect(gcode).not.toMatch(/NaN|Infinity|undefined/);
    // Deepest pass reaches the bracket thickness.
    expect(gcode).toContain('Z-6.000');
    expect(first.warnings[0]).toMatch(/not post-processed/i);
    expect(first.warnings.join(' ')).toMatch(/line segments/i);
  });

  it('rejects a tool that is too large for the bracket holes', () => {
    const tool: CamToolInput = { ...CAM_DEFAULT_TOOL, toolDiameterMm: 8 };
    expect(() => generateCamPlan(BRACKET, tool)).toThrow(/Tool diameter.*hole diameter/);
  });

  it('builds a deterministic single-pass wedge plan with honest warnings', () => {
    const first = generateCamPlan(WEDGE, CAM_DEFAULT_TOOL);
    const second = generateCamPlan(WEDGE, CAM_DEFAULT_TOOL);
    expect(first).toEqual(second);
    expect(first.template).toBe('wedge-2d');
    expect(first.stats.passCount).toBe(1);
    expect(first.stats.holeCount).toBe(0);
    expect(first.toolpaths).toHaveLength(1);
    expect(first.toolpaths[0].kind).toBe('profile');
    expect(first.gcode).toContain('G21');
    expect(first.gcode).toContain('M3 S12000');
    expect(first.gcode).toContain('M30');
    expect(first.warnings.join(' ')).toMatch(/no thickness parameter/i);
    expect(first.warnings.join(' ')).toMatch(/no cutter radius compensation/i);
  });

  it('validates tool inputs fail-closed', () => {
    expect(() => validateCamTool(CAM_DEFAULT_TOOL)).not.toThrow();
    const bad: Array<Partial<CamToolInput>> = [
      { toolDiameterMm: 0 },
      { toolDiameterMm: Number.NaN },
      { feedRateMmPerMin: 0 },
      { plungeRateMmPerMin: -1 },
      { spindleRpm: 50 },
      { safeZmm: 0.5 },
      { cutDepthPerPassMm: 0 },
      { cutDepthPerPassMm: 100 },
    ];
    for (const override of bad) {
      const tool = { ...CAM_DEFAULT_TOOL, ...override };
      expect(() => generateCamPlan(BRACKET, tool)).toThrow();
    }
    expect(() => generateCamPlan({ template: 'unknown' } as unknown as CadPartDesign, CAM_DEFAULT_TOOL)).toThrow();
  });

  it('changing tool settings changes the G-code and stats', () => {
    const base = generateCamPlan(BRACKET, CAM_DEFAULT_TOOL);
    const faster = generateCamPlan(BRACKET, {
      ...CAM_DEFAULT_TOOL,
      feedRateMmPerMin: 1200,
      toolDiameterMm: 4,
    });
    expect(faster.gcode).not.toBe(base.gcode);
    expect(faster.gcode).toContain('F1200');
    expect(faster.stats.estimatedMinutes).toBeLessThan(base.stats.estimatedMinutes);
  });
});
