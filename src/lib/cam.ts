// Deterministic 2.5D CAM planner for the two constrained CAD templates.
//
// It converts a saved CAD part design (bracket plate with four holes, or the
// planar wedge) into multi-pass profile/hole toolpaths and generic G-code.
// This is a planning aid only: no post-processor, machine simulation, stock
// collision check, or machine-specific validation is included. Units are mm,
// stock top is z=0 and cuts go to negative Z.

import {
  bracketPlanMm,
  parseCadPartDesign,
  wedgeOutlineM,
  type CadPartDesign,
  type Point2,
} from './cadPartDesign';

export const CAM_PLAN_SCHEMA = 'aeroforge.cam-plan.v1' as const;
export const CAM_RAPID_RATE_MM_PER_MIN = 4000;
export const CAM_CLEARANCE_Z_MM = 1;
export const CAM_WEDGE_DEPTH_MM = 2;

export interface CamToolInput {
  toolDiameterMm: number;
  feedRateMmPerMin: number;
  plungeRateMmPerMin: number;
  spindleRpm: number;
  safeZmm: number;
  cutDepthPerPassMm: number;
}

export const CAM_DEFAULT_TOOL: CamToolInput = {
  toolDiameterMm: 6,
  feedRateMmPerMin: 600,
  plungeRateMmPerMin: 200,
  spindleRpm: 12000,
  safeZmm: 5,
  cutDepthPerPassMm: 2,
};

export interface CamToolpathPoint {
  xMm: number;
  yMm: number;
  zMm: number;
  mode: 'rapid' | 'feed';
}

export interface CamToolpath {
  label: string;
  kind: 'profile' | 'hole';
  points: CamToolpathPoint[];
}

export interface CamStats {
  passCount: number;
  holeCount: number;
  cutLengthMm: number;
  rapidLengthMm: number;
  estimatedMinutes: number;
}

export interface CamPlan {
  schema: typeof CAM_PLAN_SCHEMA;
  template: 'wedge-2d' | 'mounting-bracket-3d';
  units: 'mm';
  tool: CamToolInput;
  toolpaths: CamToolpath[];
  gcode: string;
  stats: CamStats;
  warnings: string[];
}

const GENERIC_WARNING =
  'G-code is a generic 2.5D plan, not post-processed for a real machine; verify tool, speeds, feeds, work offsets and clearances before cutting.';
const SEGMENT_WARNING =
  'Rounded corners and holes are approximated with line segments; the G-code uses G1 moves only.';

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function validateRange(
  value: number,
  name: string,
  low: number,
  high: number,
  lowInclusive = false,
): void {
  if (!isFiniteNumber(value)) {
    throw new Error(`${name} must be a finite number.`);
  }
  const lowOk = lowInclusive ? value >= low : value > low;
  if (!lowOk || value > high) {
    throw new Error(
      `${name} must be ${lowInclusive ? 'between' : 'greater than'} ${low}${lowInclusive ? ' and' : ' and at most'} ${high}.`,
    );
  }
}

/** Validate tool inputs; throws a readable Error on any invalid value. */
export function validateCamTool(tool: CamToolInput): void {
  if (typeof tool !== 'object' || tool === null) {
    throw new Error('CAM tool settings must be an object.');
  }
  validateRange(tool.toolDiameterMm, 'Tool diameter (mm)', 0.5, 50);
  validateRange(tool.feedRateMmPerMin, 'Feed rate (mm/min)', 0, 20000);
  validateRange(tool.plungeRateMmPerMin, 'Plunge rate (mm/min)', 0, 10000);
  validateRange(tool.spindleRpm, 'Spindle speed (RPM)', 100, 60000, true);
  validateRange(tool.safeZmm, 'Safe Z (mm)', 1, 100, true);
  validateRange(tool.cutDepthPerPassMm, 'Cut depth per pass (mm)', 0, 50);
}

function roundedRectanglePath(
  lengthMm: number,
  widthMm: number,
  cornerRadiusMm: number,
  segmentsPerCorner = 12,
): Point2[] {
  const halfLength = lengthMm / 2;
  const halfWidth = widthMm / 2;
  const radius = Math.max(0, Math.min(cornerRadiusMm, halfLength, halfWidth));
  if (radius <= 1e-9) {
    return [
      { x: halfLength, y: -halfWidth },
      { x: halfLength, y: halfWidth },
      { x: -halfLength, y: halfWidth },
      { x: -halfLength, y: -halfWidth },
      { x: halfLength, y: -halfWidth },
    ];
  }
  const corners: Array<{ cx: number; cy: number; start: number }> = [
    { cx: halfLength - radius, cy: -halfWidth + radius, start: -Math.PI / 2 },
    { cx: halfLength - radius, cy: halfWidth - radius, start: 0 },
    { cx: -halfLength + radius, cy: halfWidth - radius, start: Math.PI / 2 },
    { cx: -halfLength + radius, cy: -halfWidth + radius, start: Math.PI },
  ];
  const points: Point2[] = [];
  for (const corner of corners) {
    for (let index = 0; index <= segmentsPerCorner; index += 1) {
      const angle = corner.start + (Math.PI / 2) * (index / segmentsPerCorner);
      points.push({
        x: corner.cx + radius * Math.cos(angle),
        y: corner.cy + radius * Math.sin(angle),
      });
    }
  }
  // Close the path explicitly so the tool returns to the start point.
  points.push({ ...points[0] });
  return points;
}

function circlePath(centerX: number, centerY: number, radius: number, segments = 48): Point2[] {
  const points: Point2[] = [];
  for (let index = 0; index <= segments; index += 1) {
    const angle = (Math.PI * 2 * (index % segments)) / segments;
    points.push({
      x: centerX + radius * Math.cos(angle),
      y: centerY + radius * Math.sin(angle),
    });
  }
  return points;
}

function formatCoordinate(value: number): string {
  const rounded = Math.round(value * 1000) / 1000;
  const safe = Object.is(rounded, -0) ? 0 : rounded;
  return safe.toFixed(3);
}

function formatRate(value: number): string {
  return String(Math.round(value));
}

function distance3(a: CamToolpathPoint, b: CamToolpathPoint): number {
  return Math.hypot(b.xMm - a.xMm, b.yMm - a.yMm, b.zMm - a.zMm);
}

interface PassSpec {
  label: string;
  kind: 'profile' | 'hole';
  path: Point2[];
  zMm: number;
}

function buildToolpath(spec: PassSpec, tool: CamToolInput): CamToolpath {
  const first = spec.path[0];
  const points: CamToolpathPoint[] = [
    { xMm: first.x, yMm: first.y, zMm: tool.safeZmm, mode: 'rapid' },
    { xMm: first.x, yMm: first.y, zMm: CAM_CLEARANCE_Z_MM, mode: 'rapid' },
    { xMm: first.x, yMm: first.y, zMm: spec.zMm, mode: 'feed' },
  ];
  for (let index = 1; index < spec.path.length; index += 1) {
    points.push({
      xMm: spec.path[index].x,
      yMm: spec.path[index].y,
      zMm: spec.zMm,
      mode: 'feed',
    });
  }
  points.push({ xMm: points[points.length - 1].xMm, yMm: points[points.length - 1].yMm, zMm: tool.safeZmm, mode: 'rapid' });
  return { label: spec.label, kind: spec.kind, points };
}

function generateGcode(
  template: CamPlan['template'],
  tool: CamToolInput,
  toolpaths: CamToolpath[],
): string {
  const lines: string[] = [
    '( AeroForge CAM plan - aeroforge.cam-plan.v1 )',
    `( Template: ${template} )`,
    `( Tool diameter: ${formatCoordinate(tool.toolDiameterMm)} mm )`,
    `( Feed: ${formatRate(tool.feedRateMmPerMin)} mm/min, plunge: ${formatRate(tool.plungeRateMmPerMin)} mm/min, spindle: ${formatRate(tool.spindleRpm)} RPM )`,
    '( Units: mm, absolute coordinates, generic 2.5D profile/hole path )',
    'G21',
    'G90',
    'G94',
    `G0 Z${formatCoordinate(tool.safeZmm)}`,
    `M3 S${formatRate(tool.spindleRpm)}`,
  ];
  let previous: CamToolpathPoint = { xMm: 0, yMm: 0, zMm: tool.safeZmm, mode: 'rapid' };
  for (const toolpath of toolpaths) {
    lines.push(`( ${toolpath.label} )`);
    for (const point of toolpath.points) {
      const words: string[] = [];
      const dx = point.xMm - previous.xMm;
      const dy = point.yMm - previous.yMm;
      const dz = point.zMm - previous.zMm;
      if (Math.abs(dx) > 1e-9) words.push(`X${formatCoordinate(point.xMm)}`);
      if (Math.abs(dy) > 1e-9) words.push(`Y${formatCoordinate(point.yMm)}`);
      if (Math.abs(dz) > 1e-9 || words.length === 0) words.push(`Z${formatCoordinate(point.zMm)}`);
      if (point.mode === 'rapid') {
        lines.push(`G0 ${words.join(' ')}`);
      } else {
        const zOnly = words.length === 1 && words[0].startsWith('Z');
        const rate = zOnly ? tool.plungeRateMmPerMin : tool.feedRateMmPerMin;
        lines.push(`G1 ${words.join(' ')} F${formatRate(rate)}`);
      }
      previous = point;
    }
  }
  lines.push('M5');
  lines.push(`G0 Z${formatCoordinate(tool.safeZmm)}`);
  lines.push('M30');
  return `${lines.join('\n')}\n`;
}

function computeStats(toolpaths: CamToolpath[], tool: CamToolInput, passCount: number, holeCount: number): CamStats {
  let cutLengthMm = 0;
  let rapidLengthMm = 0;
  let cutMinutes = 0;
  for (const toolpath of toolpaths) {
    for (let index = 1; index < toolpath.points.length; index += 1) {
      const from = toolpath.points[index - 1];
      const to = toolpath.points[index];
      const distance = distance3(from, to);
      if (to.mode === 'rapid') {
        rapidLengthMm += distance;
      } else {
        cutLengthMm += distance;
        const zOnly = Math.abs(to.xMm - from.xMm) <= 1e-9 && Math.abs(to.yMm - from.yMm) <= 1e-9;
        cutMinutes += distance / (zOnly ? tool.plungeRateMmPerMin : tool.feedRateMmPerMin);
      }
    }
  }
  const rapidMinutes = rapidLengthMm / CAM_RAPID_RATE_MM_PER_MIN;
  return {
    passCount,
    holeCount,
    cutLengthMm,
    rapidLengthMm,
    estimatedMinutes: cutMinutes + rapidMinutes,
  };
}

/**
 * Build a deterministic 2.5D CAM plan and generic G-code for a CAD part.
 * Invalid inputs or a tool too large for a bracket hole throw a readable Error.
 */
export function generateCamPlan(design: CadPartDesign, tool: CamToolInput): CamPlan {
  const parsed = parseCadPartDesign(design);
  if (!parsed) {
    throw new Error('CAD part parameters are invalid for CAM planning.');
  }
  validateCamTool(tool);

  const warnings: string[] = [GENERIC_WARNING];
  const toolRadius = tool.toolDiameterMm / 2;
  const passes: PassSpec[] = [];
  let passCount = 1;
  let holeCount = 0;

  if (parsed.template === 'mounting-bracket-3d') {
    const bracket = parsed.bracket;
    const plan = bracketPlanMm(bracket);
    if (tool.toolDiameterMm >= bracket.holeDiameterMm) {
      throw new Error(
        `Tool diameter (${tool.toolDiameterMm} mm) must be smaller than the bracket hole diameter (${bracket.holeDiameterMm} mm).`,
      );
    }
    const passTotal = Math.max(1, Math.ceil((bracket.thicknessMm - 1e-9) / tool.cutDepthPerPassMm));
    passCount = passTotal;
    holeCount = plan.holes.length;
    const outerPath = roundedRectanglePath(
      plan.lengthMm + 2 * toolRadius,
      plan.widthMm + 2 * toolRadius,
      plan.cornerRadiusMm + toolRadius,
    );
    const holePaths = plan.holes.map((hole) =>
      circlePath(hole.xMm, hole.yMm, hole.radiusMm - toolRadius),
    );
    for (let passIndex = 1; passIndex <= passTotal; passIndex += 1) {
      const depth = Math.min(passIndex * tool.cutDepthPerPassMm, bracket.thicknessMm);
      const zMm = -depth;
      passes.push({
        label: `Profile pass ${passIndex}/${passTotal} at Z ${formatCoordinate(zMm)}`,
        kind: 'profile',
        path: outerPath,
        zMm,
      });
      holePaths.forEach((path, holeIndex) => {
        passes.push({
          label: `Hole ${holeIndex + 1}/${holePaths.length} pass ${passIndex}/${passTotal} at Z ${formatCoordinate(zMm)}`,
          kind: 'hole',
          path,
          zMm,
        });
      });
    }
    warnings.push(SEGMENT_WARNING);
  } else {
    const outlineMm = wedgeOutlineM(parsed.thetaDeg).map((point) => ({
      x: point.x * 1000,
      y: point.y * 1000,
    }));
    const closed = [...outlineMm, { ...outlineMm[0] }];
    passes.push({
      label: `Wedge profile pass 1/1 at Z ${formatCoordinate(-CAM_WEDGE_DEPTH_MM)}`,
      kind: 'profile',
      path: closed,
      zMm: -CAM_WEDGE_DEPTH_MM,
    });
    passCount = 1;
    holeCount = 0;
    warnings.push(
      `2-D wedge has no thickness parameter; a single pass at cut depth ${CAM_WEDGE_DEPTH_MM} mm is generated.`,
    );
    warnings.push(
      'Tool centre follows the wedge outline directly; no cutter radius compensation is applied.',
    );
  }

  const toolpaths = passes.map((pass) => buildToolpath(pass, tool));
  const stats = computeStats(toolpaths, tool, passCount, holeCount);
  const gcode = generateGcode(parsed.template, tool, toolpaths);
  return {
    schema: CAM_PLAN_SCHEMA,
    template: parsed.template,
    units: 'mm',
    tool: { ...tool },
    toolpaths,
    gcode,
    stats,
    warnings,
  };
}
