import { describe, expect, it } from 'vitest';
import {
  applySketchOperation,
  createSketchDocument,
  createSketchState,
  type CadSketchDocument,
} from './cadSketch';
import {
  CAM_STUDIO_PLAN_SCHEMA,
  CAM_STUDIO_SCHEMA,
  CAM_STUDIO_STORAGE_KEY,
  MATERIALS,
  POSTS,
  addCamOperation,
  createDefaultCamProject,
  createDefaultMachineProfile,
  duplicateCamOperation,
  exportCamToolpathDxf,
  exportCamToolpathSvg,
  moveCamOperation,
  parseCamStudioProject,
  planCamOperations,
  removeCamOperation,
  renderCamGcode,
  renderSetupSheet,
  serializeCamStudioProject,
  simulateStockRemoval,
  updateCamOperation,
  validateCamStudioProject,
  type CamOperation,
  type CamStudioPlan,
  type CamStudioProject,
} from './camStudio';

function sketchWith(operations: Array<Record<string, unknown>>): CadSketchDocument {
  let state = createSketchState();
  operations.forEach((operation, index) => {
    const outcome = applySketchOperation(state, { request_id: `s-${index + 1}`, ...operation });
    if (!outcome.ok) throw new Error(`sketch setup failed: ${outcome.error}`);
    state = outcome.state;
  });
  return state.document;
}

function rectangleSketch(width = 120, height = 80): CadSketchDocument {
  return sketchWith([{ op: 'add_rectangle', origin: { x: 0, y: 0 }, width, height }]);
}

function projectWithSketch(sketch: CadSketchDocument): CamStudioProject {
  return createDefaultCamProject(sketch);
}

function findOperation(project: CamStudioProject, id: string): CamOperation {
  const operation = project.operations.find((item) => item.id === id);
  if (!operation) throw new Error(`missing operation ${id}`);
  return operation;
}

function distanceToSegment(
  point: { x: number; y: number },
  a: { x: number; y: number },
  b: { x: number; y: number },
): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const lengthSq = dx * dx + dy * dy;
  if (lengthSq <= 1e-12) return Math.hypot(point.x - a.x, point.y - a.y);
  const t = Math.max(0, Math.min(1, ((point.x - a.x) * dx + (point.y - a.y) * dy) / lengthSq));
  return Math.hypot(point.x - (a.x + t * dx), point.y - (a.y + t * dy));
}

function distanceToPolygonBoundary(point: { x: number; y: number }, polygon: Array<{ x: number; y: number }>): number {
  let minimum = Number.POSITIVE_INFINITY;
  for (let index = 0; index < polygon.length; index += 1) {
    minimum = Math.min(minimum, distanceToSegment(point, polygon[index], polygon[(index + 1) % polygon.length]));
  }
  return minimum;
}

function pointInPolygon(point: { x: number; y: number }, polygon: Array<{ x: number; y: number }>): boolean {
  let inside = false;
  for (let index = 0, previous = polygon.length - 1; index < polygon.length; previous = index, index += 1) {
    const a = polygon[index];
    const b = polygon[previous];
    const crosses = (a.y > point.y) !== (b.y > point.y)
      && point.x < ((b.x - a.x) * (point.y - a.y)) / (b.y - a.y) + a.x;
    if (crosses) inside = !inside;
  }
  return inside || distanceToPolygonBoundary(point, polygon) <= 1e-6;
}

describe('CAM studio project model', () => {
  it('creates, validates, serialises, and parses a default project', () => {
    const project = createDefaultCamProject();
    expect(CAM_STUDIO_SCHEMA).toBe('aeroforge.cam-studio.v1');
    expect(CAM_STUDIO_PLAN_SCHEMA).toBe('aeroforge.cam-studio-plan.v1');
    expect(CAM_STUDIO_STORAGE_KEY).toBe('aeroforge.cadcam.studio.v1');
    expect(project.schema).toBe(CAM_STUDIO_SCHEMA);
    expect(project.name).toBe('Untitled CAD-CAM project');
    expect(project.units).toBe('mm');
    expect(project.stock).toEqual({ originXMm: -5, originYMm: -5, widthMm: 130, heightMm: 90, thicknessMm: 6 });
    expect(project.tools.map((tool) => tool.id)).toEqual(['tool-endmill-6', 'tool-endmill-3', 'tool-drill-8']);
    expect(project.tools[0]).toMatchObject({ type: 'end_mill', diameterMm: 6, flutes: 2, feedMmMin: 600, plungeMmMin: 180, spindleRpm: 12000 });
    expect(project.tools[2]).toMatchObject({ type: 'drill', diameterMm: 8, feedMmMin: 80, plungeMmMin: 80, spindleRpm: 3000 });
    expect(project.operations).toEqual([]);
    expect(project.postId).toBe('linuxcnc');
    expect(project.safeZMm).toBe(10);
    expect(project.workOffset).toBe('G54');
    expect(project.machine).toEqual({
      name: 'Generic 3-axis mill', axes: 3, travelXMm: 300, travelYMm: 200, travelZMm: 120,
      maxFeedMmMin: 5000, maxSpindleRpm: 24000, supportsToolChange: true, clearanceMm: 1,
    });
    expect(project.material).toBeUndefined();
    expect(createDefaultMachineProfile()).toEqual(project.machine);
    expect(POSTS.map((post) => post.id)).toEqual(['grbl', 'linuxcnc', 'fanuc']);
    expect(POSTS.map((post) => [post.id, post.supportsToolLengthOffset])).toEqual([
      ['grbl', false], ['linuxcnc', true], ['fanuc', true],
    ]);
    expect(MATERIALS.map((material) => material.id)).toEqual([
      'aluminum_6061', 'mild_steel_1018', 'brass_360',
    ]);
    expect(validateCamStudioProject(project)).toEqual({ ok: true, project });
    const json = serializeCamStudioProject(project);
    expect(json.endsWith('\n')).toBe(true);
    expect(parseCamStudioProject(json)).toEqual(project);
  });

  it('loads legacy projects without a machine profile or material with defaults', () => {
    const project = createDefaultCamProject();
    const legacy = JSON.parse(JSON.stringify(project)) as Record<string, unknown>;
    delete legacy.machine;
    delete legacy.material;
    const parsed = parseCamStudioProject(JSON.stringify(legacy));
    expect(parsed.machine).toEqual(createDefaultMachineProfile());
    expect(parsed.material).toBeUndefined();
    expect(parsed).toEqual(project);
  });

  it('validates explicit material profiles and rejects unknown material', () => {
    const base = createDefaultCamProject();
    for (const material of MATERIALS) {
      const parsed = parseCamStudioProject(JSON.stringify({ ...base, material: material.id }));
      expect(parsed.material).toBe(material.id);
      const plan = planCamOperations({ ...parsed, operations: [] });
      expect(plan.material).toEqual({ id: material.id, label: material.label, assumed: false });
    }
    for (const material of ['titanium', 'aluminum', '', null, 42]) {
      expect(validateCamStudioProject({ ...base, material }).ok, String(material)).toBe(false);
    }
    expect(() => parseCamStudioProject(JSON.stringify({ ...base, material: 'unknown' }))).toThrow(/material must be one of/i);
  });

  it('validates machine profile fields fail-closed', () => {
    const base = createDefaultCamProject();
    const badMachines: unknown[] = [
      null,
      {},
      { ...base.machine, extra: true },
      { ...base.machine, name: '' },
      { ...base.machine, axes: 2 },
      { ...base.machine, axes: 6 },
      { ...base.machine, axes: 3.5 },
      { ...base.machine, travelXMm: 0 },
      { ...base.machine, travelYMm: -10 },
      { ...base.machine, travelZMm: Number.NaN },
      { ...base.machine, maxFeedMmMin: 0 },
      { ...base.machine, maxSpindleRpm: -1 },
      { ...base.machine, supportsToolChange: 'yes' },
      { ...base.machine, clearanceMm: 0 },
    ];
    for (const machine of badMachines) {
      expect(validateCamStudioProject({ ...base, machine }).ok, JSON.stringify(machine)).toBe(false);
    }
  });

  it('validates end-mill, ball-end, bull-end, and drill tool types', () => {
    const base = createDefaultCamProject();
    const ball = { ...base.tools[0], type: 'ball_end_mill' };
    expect(validateCamStudioProject({ ...base, tools: [ball] }).ok).toBe(true);
    const bull = { ...base.tools[0], type: 'bull_end_mill', cornerRadiusMm: 1 };
    expect(validateCamStudioProject({ ...base, tools: [bull] }).ok).toBe(true);
    for (const badTool of [
      { ...base.tools[0], type: 'ball_end_mill', cornerRadiusMm: 1 },
      { ...base.tools[0], type: 'bull_end_mill' },
      { ...base.tools[0], type: 'bull_end_mill', cornerRadiusMm: 0 },
      { ...base.tools[0], type: 'bull_end_mill', cornerRadiusMm: 4 },
      { ...base.tools[0], type: 'drill', cornerRadiusMm: 1 },
    ]) {
      expect(validateCamStudioProject({ ...base, tools: [badTool] }).ok, JSON.stringify(badTool)).toBe(false);
    }
  });

  it('uses a provided sketch and keeps it independent from the input object', () => {
    const sketch = rectangleSketch();
    const project = createDefaultCamProject(sketch);
    expect(project.sketch).toEqual(sketch);
    expect(project.sketch).not.toBe(sketch);
    expect(project.sketch.entities).toHaveLength(1);
    expect(createDefaultCamProject().sketch).toEqual(createSketchDocument());
  });

  it('rejects malformed projects and invalid JSON in a fail-closed way', () => {
    const base = createDefaultCamProject();
    expect(() => parseCamStudioProject('{not json')).toThrow(/valid JSON/i);
    expect(() => parseCamStudioProject('{"schema":"wrong"}')).toThrow(/Invalid CAM studio project/);
    const invalid: unknown[] = [
      null,
      'project',
      { ...base, schema: 'wrong' },
      { ...base, units: 'm' },
      { ...base, name: '' },
      { ...base, extra: true },
      { ...base, safeZMm: -1 },
      { ...base, workOffset: 'G53' },
      { ...base, postId: 'unknown' },
      { ...base, stock: { ...base.stock, widthMm: 0 } },
      { ...base, stock: { ...base.stock, thicknessMm: Number.NaN } },
      { ...base, tools: [{ ...base.tools[0], diameterMm: -1 }] },
      { ...base, tools: [{ ...base.tools[0], type: 'laser' }] },
      { ...base, tools: [base.tools[0], base.tools[0]] },
    ];
    for (const candidate of invalid) {
      expect(validateCamStudioProject(candidate).ok, JSON.stringify(candidate)).toBe(false);
    }
    const validToolProject = { ...base, tools: [...base.tools.slice(0, 1)] };
    expect(validateCamStudioProject(validToolProject).ok).toBe(true);
    const unknownToolOperation = {
      id: 'op-1', name: 'Bad', type: 'facing', enabled: true, toolId: 'missing', targetEntityId: null,
      depthMm: 1, stepdownMm: 1, stepoverPercent: 50, feedMmMin: null, plungeMmMin: null, spindleRpm: null,
    };
    expect(validateCamStudioProject({ ...base, operations: [unknownToolOperation] }).ok).toBe(false);
    expect(validateCamStudioProject({ ...base, operations: [{ ...unknownToolOperation, toolId: base.tools[0].id, type: 'laser' }] }).ok).toBe(false);
    expect(validateCamStudioProject({ ...base, operations: [{ ...unknownToolOperation, toolId: base.tools[0].id, stepoverPercent: 101 }] }).ok).toBe(false);
  });

  it('adds operations with an existing project tool id for custom tool sets', () => {
    const base = createDefaultCamProject(rectangleSketch());
    const custom = {
      ...base,
      tools: [
        { ...base.tools[0], id: 'custom-endmill', name: 'Custom end mill' },
        { ...base.tools[2], id: 'custom-drill', name: 'Custom drill' },
      ],
    };
    const withFacing = addCamOperation(custom, 'facing');
    expect(findOperation(withFacing, 'op-1').toolId).toBe('custom-endmill');
    const withDrill = addCamOperation(withFacing, 'drill');
    expect(findOperation(withDrill, 'op-2').toolId).toBe('custom-drill');
  });

  it('adds, updates, and removes operations without mutating the input', () => {
    const base = createDefaultCamProject(rectangleSketch());
    const baseSnapshot = JSON.stringify(base);
    const withFacing = addCamOperation(base, 'facing');
    expect(withFacing).not.toBe(base);
    expect(base.operations).toEqual([]);
    const facing = findOperation(withFacing, 'op-1');
    expect(facing).toMatchObject({
      id: 'op-1', name: 'Facing', type: 'facing', enabled: true, toolId: 'tool-endmill-6',
      targetEntityId: null, depthMm: 0.5, stepdownMm: 0.25, stepoverPercent: 60,
      feedMmMin: null, plungeMmMin: null, spindleRpm: null,
    });
    const withProfile = addCamOperation(withFacing, 'profile');
    expect(findOperation(withProfile, 'op-2')).toMatchObject({
      type: 'profile', toolId: 'tool-endmill-3', depthMm: 6, stepdownMm: 3, stepoverPercent: 40,
    });
    const withPocket = addCamOperation(withProfile, 'pocket');
    expect(findOperation(withPocket, 'op-3')).toMatchObject({
      type: 'pocket', toolId: 'tool-endmill-3', depthMm: 3, stepdownMm: 1.5, stepoverPercent: 40,
    });
    const withDrill = addCamOperation(withPocket, 'drill');
    expect(findOperation(withDrill, 'op-4')).toMatchObject({
      type: 'drill', toolId: 'tool-drill-8', depthMm: 6, stepdownMm: 6, stepoverPercent: 100,
    });

    const updated = updateCamOperation(withDrill, 'op-2', { name: 'Rough profile', depthMm: 8, id: 'ignored' });
    expect(withDrill.operations.find((item) => item.id === 'op-2')?.name).toBe('Outer profile');
    expect(findOperation(updated, 'op-2')).toMatchObject({ id: 'op-2', name: 'Rough profile', depthMm: 8 });
    const unchanged = updateCamOperation(updated, 'missing', { name: 'Nope' });
    expect(unchanged).toEqual(updated);
    expect(unchanged).not.toBe(updated);

    const removed = removeCamOperation(withDrill, 'op-2');
    expect(removed.operations.map((item) => item.id)).toEqual(['op-1', 'op-3', 'op-4']);
    expect(addCamOperation(removed, 'facing').operations.map((item) => item.id)).toEqual(['op-1', 'op-3', 'op-4', 'op-5']);
    expect(JSON.stringify(base)).toBe(baseSnapshot);
  });

  it('moves and duplicates operations deterministically without mutating the input', () => {
    let project = addCamOperation(projectWithSketch(rectangleSketch()), 'facing');
    project = addCamOperation(project, 'profile');
    const snapshot = JSON.stringify(project);
    const movedUp = moveCamOperation(project, 'op-2', 'up');
    expect(movedUp.operations.map((item) => item.id)).toEqual(['op-2', 'op-1']);
    expect(moveCamOperation(movedUp, 'op-2', 'up').operations.map((item) => item.id)).toEqual(['op-2', 'op-1']);
    expect(moveCamOperation(movedUp, 'op-2', 'down').operations.map((item) => item.id)).toEqual(['op-1', 'op-2']);
    expect(moveCamOperation(movedUp, 'missing', 'up').operations.map((item) => item.id)).toEqual(['op-2', 'op-1']);
    const duplicated = duplicateCamOperation(project, 'op-1');
    expect(duplicated.operations.map((item) => item.id)).toEqual(['op-1', 'op-3', 'op-2']);
    expect(duplicated.operations[1]).toMatchObject({ id: 'op-3', name: 'Facing copy', type: 'facing', toolId: 'tool-endmill-6' });
    expect(duplicateCamOperation(project, 'missing')).toEqual(project);
    expect(JSON.stringify(project)).toBe(snapshot);
  });
});

describe('CAM toolpath planning', () => {
  it('generates an outward-offset rectangle profile with depth passes', () => {
    const project = updateCamOperation(addCamOperation(projectWithSketch(rectangleSketch()), 'profile'), 'op-1', { depthMm: 6, stepdownMm: 3 });
    const plan = planCamOperations(project);
    expect(plan.schema).toBe(CAM_STUDIO_PLAN_SCHEMA);
    expect(plan.passed).toBe(true);
    expect(plan.errors).toEqual([]);
    expect(plan.operations).toHaveLength(1);
    const operation = plan.operations[0];
    expect(operation.type).toBe('profile');
    expect(operation.toolId).toBe('tool-endmill-3');
    expect(operation.holes).toEqual([]);
    expect(operation.passes.map((pass) => pass.zMm)).toEqual([-3, -6]);
    expect(operation.passes.every((pass) => pass.closed)).toBe(true);
    const points = operation.passes[0].points;
    expect(points).toHaveLength(4);
    expect(Math.min(...points.map((point) => point.x))).toBeCloseTo(-1.5, 6);
    expect(Math.max(...points.map((point) => point.x))).toBeCloseTo(121.5, 6);
    expect(Math.min(...points.map((point) => point.y))).toBeCloseTo(-1.5, 6);
    expect(Math.max(...points.map((point) => point.y))).toBeCloseTo(81.5, 6);
    expect(operation.cutLengthMm).toBeCloseTo(824, 6);
    expect(operation.estimatedTimeSec).toBeGreaterThan(5);
    expect(plan.estimatedCutLengthMm).toBeCloseTo(824, 6);
    expect(plan.bounds).toEqual({ minX: -1.5, minY: -1.5, maxX: 121.5, maxY: 81.5 });
  });

  it('offsets a circular profile by the tool radius', () => {
    const sketch = sketchWith([{ op: 'add_circle', center: { x: 60, y: 40 }, radius: 20 }]);
    const project = updateCamOperation(addCamOperation(projectWithSketch(sketch), 'profile'), 'op-1', { depthMm: 6, stepdownMm: 6 });
    const plan = planCamOperations(project);
    expect(plan.passed).toBe(true);
    const pass = plan.operations[0].passes[0];
    expect(pass.points).toHaveLength(64);
    expect(pass.closed).toBe(true);
    for (const point of pass.points) {
      expect(Math.hypot(point.x - 60, point.y - 40)).toBeCloseTo(21.5, 4);
    }
    expect(plan.bounds?.minX).toBeCloseTo(38.5, 5);
    expect(plan.bounds?.maxX).toBeCloseTo(81.5, 5);
    expect(plan.bounds?.minY).toBeCloseTo(18.5, 5);
    expect(plan.bounds?.maxY).toBeCloseTo(61.5, 5);
    expect(plan.operations[0].cutLengthMm).toBeCloseTo(64 * 2 * 21.5 * Math.sin(Math.PI / 64), 4);
  });

  it('generates a facing raster inside the stock bounds', () => {
    const project = addCamOperation(createDefaultCamProject(), 'facing');
    const plan = planCamOperations(project);
    expect(plan.passed).toBe(true);
    const operation = plan.operations[0];
    expect(operation.passes.map((pass) => pass.zMm)).toEqual([-0.25, -0.5]);
    expect(operation.passes[0].closed).toBe(false);
    expect(operation.passes[0].points).toHaveLength(50);
    expect(plan.bounds).toEqual({ minX: -2, minY: -2, maxX: 122, maxY: 82 });
    expect(operation.cutLengthMm).toBeCloseTo(6368, 6);
    expect(operation.warnings).toEqual([]);
  });

  it('fails facing when the stock is smaller than the tool', () => {
    const project = createDefaultCamProject();
    project.stock = { originXMm: 0, originYMm: 0, widthMm: 4, heightMm: 4, thicknessMm: 6 };
    const withOp = addCamOperation(project, 'facing');
    const plan = planCamOperations(withOp);
    expect(plan.passed).toBe(false);
    expect(plan.errors[0]).toMatch(/too small/i);
    expect(plan.operations).toEqual([]);
  });

  it('pockets an inner rectangle and an inner circle without touching the outer outline', () => {
    const rectangleSketchDoc = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_rectangle', origin: { x: 20, y: 20 }, width: 40, height: 30 },
    ]);
    const rectangleProject = updateCamOperation(addCamOperation(projectWithSketch(rectangleSketchDoc), 'pocket'), 'op-1', { depthMm: 3, stepdownMm: 1.5 });
    const rectanglePlan = planCamOperations(rectangleProject);
    expect(rectanglePlan.passed).toBe(true);
    expect(rectanglePlan.operations[0].passes.map((pass) => pass.zMm)).toEqual([-1.5, -3]);
    expect(rectanglePlan.bounds).toEqual({ minX: 21.5, minY: 21.5, maxX: 58.5, maxY: 48.5 });
    expect(rectanglePlan.operations[0].passes[0].closed).toBe(false);
    expect(rectanglePlan.operations[0].passes[0].points.length).toBeGreaterThan(2);

    const circleSketchDoc = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_circle', center: { x: 60, y: 40 }, radius: 15 },
    ]);
    const circleProject = updateCamOperation(addCamOperation(projectWithSketch(circleSketchDoc), 'pocket'), 'op-1', { depthMm: 3, stepdownMm: 1.5 });
    const circlePlan = planCamOperations(circleProject);
    expect(circlePlan.passed).toBe(true);
    const circleOp = circlePlan.operations[0];
    expect(circleOp.holes).toEqual([]);
    expect(circleOp.passes.every((pass) => pass.closed)).toBe(true);
    expect(circleOp.passes.length).toBeGreaterThan(2);
    for (const pass of circleOp.passes) {
      for (const point of pass.points) {
        expect(Math.hypot(point.x - 60, point.y - 40)).toBeLessThanOrEqual(13.5 + 1e-4);
      }
    }
  });

  it('rejects a pocket with no inner target or a target too small for the tool', () => {
    const noInner = addCamOperation(projectWithSketch(rectangleSketch()), 'pocket');
    expect(planCamOperations(noInner).errors[0]).toMatch(/requires a closed rectangle, circle, or closed polyline target/i);

    const tiny = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_circle', center: { x: 60, y: 40 }, radius: 1 },
    ]);
    const tooSmall = addCamOperation(projectWithSketch(tiny), 'pocket');
    expect(planCamOperations(tooSmall).errors[0]).toMatch(/too small/i);
  });

  it('drills circle entities with depth passes and warns on diameter mismatch', () => {
    const sketch = sketchWith([
      { op: 'add_circle', center: { x: 10, y: 10 }, radius: 4 },
      { op: 'add_circle', center: { x: 30, y: 20 }, radius: 5 },
    ]);
    const project = addCamOperation(projectWithSketch(sketch), 'drill');
    const plan = planCamOperations(project);
    expect(plan.passed).toBe(true);
    const operation = plan.operations[0];
    expect(operation.toolId).toBe('tool-drill-8');
    expect(operation.passes).toEqual([]);
    expect(operation.holes).toHaveLength(2);
    expect(operation.holes.map((hole) => ({ x: hole.x, y: hole.y }))).toEqual([
      { x: 10, y: 10 }, { x: 30, y: 20 },
    ]);
    expect(operation.holes.every((hole) => hole.depthMm === -6)).toBe(true);
    expect(operation.cutLengthMm).toBeCloseTo(12, 6);
    expect(operation.warnings).toHaveLength(1);
    expect(operation.warnings[0]).toMatch(/differs from hole/);
    expect(plan.warnings[0]).toMatch(/op-1:/);

    const single = updateCamOperation(project, 'op-1', { targetEntityId: 'ent-2', stepdownMm: 3 });
    const singlePlan = planCamOperations(single);
    expect(singlePlan.passed).toBe(true);
    expect(singlePlan.operations[0].holes).toHaveLength(2);
    expect(singlePlan.operations[0].holes.map((hole) => hole.depthMm)).toEqual([-3, -6]);
    expect(singlePlan.operations[0].holes.every((hole) => hole.x === 30 && hole.y === 20)).toBe(true);

    const nonDrill = updateCamOperation(project, 'op-1', { toolId: 'tool-endmill-3' });
    expect(planCamOperations(nonDrill).errors[0]).toMatch(/requires a drill tool/i);
  });

  it('skips disabled operations and reports missing geometry or tools as errors', () => {
    const disabled = updateCamOperation(addCamOperation(createDefaultCamProject(), 'facing'), 'op-1', { enabled: false });
    const disabledPlan = planCamOperations(disabled);
    expect(disabledPlan.passed).toBe(true);
    expect(disabledPlan.operations).toEqual([]);
    expect(disabledPlan.estimatedCutLengthMm).toBe(0);
    expect(disabledPlan.bounds).toBeNull();

    const emptyProfile = addCamOperation(createDefaultCamProject(), 'profile');
    const emptyPlan = planCamOperations(emptyProfile);
    expect(emptyPlan.passed).toBe(false);
    expect(emptyPlan.errors[0]).toMatch(/requires a closed sketch entity/i);

    const badTool = {
      ...addCamOperation(createDefaultCamProject(), 'facing'),
      operations: [{ ...findOperation(addCamOperation(createDefaultCamProject(), 'facing'), 'op-1'), toolId: 'missing' }],
    } as CamStudioProject;
    const badToolPlan = planCamOperations(badTool);
    expect(badToolPlan.passed).toBe(false);
    expect(badToolPlan.errors[0]).toMatch(/unknown tool/);

    const invalid = planCamOperations({ ...emptyProfile, name: '' } as CamStudioProject);
    expect(invalid.passed).toBe(false);
    expect(invalid.errors[0]).toMatch(/name/);
  });

  it('rejects mismatched tool types and honors selected profile targets', () => {
    const facingWithDrill = updateCamOperation(addCamOperation(projectWithSketch(rectangleSketch()), 'facing'), 'op-1', { toolId: 'tool-drill-8' });
    expect(planCamOperations(facingWithDrill).errors[0]).toMatch(/Facing operation requires an end_mill tool/i);
    const profileWithDrill = updateCamOperation(addCamOperation(projectWithSketch(rectangleSketch()), 'profile'), 'op-1', { toolId: 'tool-drill-8' });
    expect(planCamOperations(profileWithDrill).errors[0]).toMatch(/Profile operation requires an end_mill tool/i);
    const pocketWithDrill = updateCamOperation(addCamOperation(projectWithSketch(rectangleSketch()), 'pocket'), 'op-1', { toolId: 'tool-drill-8' });
    expect(planCamOperations(pocketWithDrill).errors[0]).toMatch(/Pocket operation requires an end_mill tool/i);

    const twoShapes = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_circle', center: { x: 60, y: 40 }, radius: 10 },
    ]);
    const targeted = updateCamOperation(addCamOperation(projectWithSketch(twoShapes), 'profile'), 'op-1', { targetEntityId: 'ent-2' });
    const targetedPlan = planCamOperations(targeted);
    expect(targetedPlan.passed).toBe(true);
    expect(targetedPlan.bounds).toEqual({ minX: 48.5, minY: 28.5, maxX: 71.5, maxY: 51.5 });
    for (const point of targetedPlan.operations[0].passes[0].points) {
      expect(Math.hypot(point.x - 60, point.y - 40)).toBeCloseTo(11.5, 4);
    }
    const missing = updateCamOperation(targeted, 'op-1', { targetEntityId: 'ent-missing' });
    expect(planCamOperations(missing).errors[0]).toMatch(/does not exist/i);
    const nonClosed = updateCamOperation(addCamOperation(projectWithSketch(rectangleSketch()), 'profile'), 'op-1', { targetEntityId: 'ent-1' });
    expect(planCamOperations(nonClosed).passed).toBe(true);
    const lineSketch = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_line', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } },
    ]);
    const lineTarget = updateCamOperation(addCamOperation(projectWithSketch(lineSketch), 'profile'), 'op-1', { targetEntityId: 'ent-2' });
    expect(planCamOperations(lineTarget).errors[0]).toMatch(/not a closed rectangle, circle, or polyline/i);
  });

  it('pockets a closed polyline target with inward offset rings and depth passes', () => {
    const sketch = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_polyline', points: [{ x: 20, y: 20 }, { x: 60, y: 20 }, { x: 60, y: 50 }, { x: 20, y: 50 }], closed: true },
    ]);
    const project = addCamOperation(projectWithSketch(sketch), 'pocket');
    const plan = planCamOperations(project);
    expect(plan.passed).toBe(true);
    expect(plan.errors).toEqual([]);
    const operation = plan.operations[0];
    expect(operation.type).toBe('pocket');
    expect(operation.passes.length).toBeGreaterThan(2);
    expect(operation.passes.every((pass) => pass.closed)).toBe(true);
    expect([...new Set(operation.passes.map((pass) => pass.zMm))]).toEqual([-1.5, -3]);
    expect([...new Set(operation.passes.map((pass) => pass.zMm))].every((z) => z < 0)).toBe(true);
    expect(operation.passes[0].points).toHaveLength(4);
    expect(plan.bounds).toEqual({ minX: 21.5, minY: 21.5, maxX: 58.5, maxY: 48.5 });
    for (const pass of operation.passes) {
      for (const point of pass.points) {
        expect(point.x).toBeGreaterThanOrEqual(21.5 - 1e-4);
        expect(point.x).toBeLessThanOrEqual(58.5 + 1e-4);
        expect(point.y).toBeGreaterThanOrEqual(21.5 - 1e-4);
        expect(point.y).toBeLessThanOrEqual(48.5 + 1e-4);
      }
    }
    const simulation = simulateStockRemoval(project, plan, 40);
    expect(simulation.gougeCount).toBe(0);
    expect(simulation.removedRatio).toBeGreaterThan(0.075);
  });

  it('pockets a concave closed polyline without crossing the target walls and accepts either orientation', () => {
    const convex = [{ x: 20, y: 20 }, { x: 70, y: 20 }, { x: 70, y: 35 }, { x: 35, y: 35 }, { x: 35, y: 60 }, { x: 20, y: 60 }];
    const makeSketch = (points: Array<{ x: number; y: number }>) => sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_polyline', points, closed: true },
    ]);
    const ccwSketch = makeSketch(convex);
    const cwSketch = makeSketch([...convex].reverse());
    const ccwProject = addCamOperation(projectWithSketch(ccwSketch), 'pocket');
    const cwProject = addCamOperation(projectWithSketch(cwSketch), 'pocket');
    const ccwPlan = planCamOperations(ccwProject);
    const cwPlan = planCamOperations(cwProject);
    expect(ccwPlan.passed).toBe(true);
    expect(cwPlan.passed).toBe(true);
    expect(ccwPlan.errors).toEqual([]);
    expect(cwPlan.errors).toEqual([]);
    const operation = ccwPlan.operations[0];
    expect(operation.passes.length).toBeGreaterThan(4);
    expect(operation.passes.every((pass) => pass.closed)).toBe(true);
    expect([...new Set(operation.passes.map((pass) => pass.zMm))]).toEqual([-1.5, -3]);
    expect(ccwPlan.bounds).toEqual(cwPlan.bounds);
    for (const pass of operation.passes) {
      for (const point of pass.points) {
        expect(pointInPolygon(point, convex)).toBe(true);
        expect(distanceToPolygonBoundary(point, convex)).toBeGreaterThanOrEqual(1.5 - 1e-4);
      }
    }
    const simulation = simulateStockRemoval(ccwProject, ccwPlan, 40);
    expect(simulation.gougeCount).toBe(0);
    expect(simulation.removedRatio).toBeGreaterThan(0.075);
  });

  it('adds bounded core clearing for a wide-base concave pocket after inward offsets collapse', () => {
    const polygon = [
      { x: 20, y: 20 }, { x: 80, y: 20 }, { x: 80, y: 70 }, { x: 65, y: 70 },
      { x: 65, y: 50 }, { x: 35, y: 50 }, { x: 35, y: 70 }, { x: 20, y: 70 },
    ];
    const sketch = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 90 },
      { op: 'add_polyline', points: polygon, closed: true },
    ]);
    const project = addCamOperation(projectWithSketch(sketch), 'pocket');
    const plan = planCamOperations(project);
    expect(plan.passed).toBe(true);
    expect(plan.errors).toEqual([]);
    const operation = plan.operations[0];
    expect([...new Set(operation.passes.map((pass) => pass.zMm))]).toEqual([-1.5, -3]);
    expect(operation.passes.some((pass) => pass.closed)).toBe(true);
    expect(operation.passes.some((pass) => !pass.closed)).toBe(true);
    for (const pass of operation.passes) {
      for (const point of pass.points) {
        expect(pointInPolygon(point, polygon)).toBe(true);
        expect(distanceToPolygonBoundary(point, polygon)).toBeGreaterThanOrEqual(1.5 - 1e-4);
      }
    }
    const simulation = simulateStockRemoval(project, plan, 40);
    expect(simulation.gougeCount).toBe(0);
    expect(simulation.removedRatio).toBeGreaterThan(0.15);
  });

  it('rejects self-intersecting, degenerate, too-small, and outer-outline polygon pockets', () => {
    const bowtie = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_polyline', points: [{ x: 20, y: 20 }, { x: 60, y: 50 }, { x: 60, y: 20 }, { x: 20, y: 50 }], closed: true },
    ]);
    const explicitBowtie = updateCamOperation(addCamOperation(projectWithSketch(bowtie), 'pocket'), 'op-1', { targetEntityId: 'ent-2' });
    expect(planCamOperations(explicitBowtie).errors[0]).toMatch(/self-intersect/i);
    const automaticBowtie = addCamOperation(projectWithSketch(bowtie), 'pocket');
    expect(planCamOperations(automaticBowtie).errors[0]).toMatch(/self-intersect/i);

    const collinear = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_polyline', points: [{ x: 20, y: 20 }, { x: 40, y: 20 }, { x: 60, y: 20 }], closed: true },
    ]);
    const degenerate = updateCamOperation(addCamOperation(projectWithSketch(collinear), 'pocket'), 'op-1', { targetEntityId: 'ent-2' });
    expect(planCamOperations(degenerate).errors[0]).toMatch(/zero area|degenerate/i);

    const tiny = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_polyline', points: [{ x: 20, y: 20 }, { x: 22, y: 20 }, { x: 20, y: 22 }], closed: true },
    ]);
    const tooSmall = updateCamOperation(addCamOperation(projectWithSketch(tiny), 'pocket'), 'op-1', { targetEntityId: 'ent-2' });
    expect(planCamOperations(tooSmall).errors[0]).toMatch(/too small/i);

    const outerSketch = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_polyline', points: [{ x: 20, y: 20 }, { x: 40, y: 20 }, { x: 30, y: 40 }], closed: true },
    ]);
    const outerTarget = updateCamOperation(addCamOperation(projectWithSketch(outerSketch), 'pocket'), 'op-1', { targetEntityId: 'ent-1' });
    expect(planCamOperations(outerTarget).errors[0]).toMatch(/outer outline/i);

    const crossing = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_polyline', points: [{ x: 100, y: 20 }, { x: 130, y: 20 }, { x: 130, y: 50 }, { x: 100, y: 50 }], closed: true },
    ]);
    const crossingTarget = updateCamOperation(addCamOperation(projectWithSketch(crossing), 'pocket'), 'op-1', { targetEntityId: 'ent-2' });
    expect(planCamOperations(crossingTarget).errors[0]).toMatch(/outer outline/i);
  });

  it('rejects self-intersecting polygon profiles with a clear error', () => {
    const sketch = sketchWith([
      { op: 'add_polyline', points: [{ x: 20, y: 20 }, { x: 80, y: 60 }, { x: 80, y: 20 }, { x: 20, y: 50 }], closed: true },
    ]);
    const project = addCamOperation(projectWithSketch(sketch), 'profile');
    expect(planCamOperations(project).errors[0]).toMatch(/self-intersect/i);
  });

  it('fails plans that cut outside stock XY bounds or below stock bottom', () => {
    const exactStock = {
      ...createDefaultCamProject(rectangleSketch()),
      stock: { originXMm: 0, originYMm: 0, widthMm: 120, heightMm: 80, thicknessMm: 6 },
    };
    const tightPlan = planCamOperations(addCamOperation(exactStock, 'profile'));
    expect(tightPlan.passed).toBe(false);
    expect(tightPlan.errors.join(' ')).toMatch(/leaves stock XY bounds/i);
    expect(tightPlan.operations).toHaveLength(1);

    const roomyPlan = planCamOperations(addCamOperation(projectWithSketch(rectangleSketch()), 'profile'));
    expect(roomyPlan.passed).toBe(true);
    expect(roomyPlan.errors).toEqual([]);

    const tooDeep = updateCamOperation(addCamOperation(createDefaultCamProject(), 'facing'), 'op-1', { depthMm: 10, stepdownMm: 10 });
    const deepPlan = planCamOperations(tooDeep);
    expect(deepPlan.passed).toBe(false);
    expect(deepPlan.errors.join(' ')).toMatch(/cuts below stock bottom/i);
  });

  it('produces deterministic plans and setup sheets', () => {
    let project = projectWithSketch(rectangleSketch());
    project = addCamOperation(project, 'facing');
    project = addCamOperation(project, 'profile');
    project = { ...project, postId: 'linuxcnc' };
    const first = planCamOperations(project);
    const second = planCamOperations(project);
    expect(JSON.stringify(first)).toBe(JSON.stringify(second));
    expect(JSON.stringify(planCamOperations(project))).toBe(JSON.stringify(first));

    const sheet = renderSetupSheet(project, first);
    expect(sheet).toContain('# CAM Setup Sheet — Untitled CAD-CAM project');
    expect(sheet).toContain('130.000 × 90.000 × 6.000 mm');
    expect(sheet).toContain('Machine: Generic 3-axis mill (3 declared axes)');
    expect(sheet).toContain('Declared travel: X ±300.000, Y ±200.000, Z ±120.000 mm');
    expect(sheet).toContain('Declared max feed: 5000.000 mm/min; max spindle: 24000 rpm');
    expect(sheet).toContain('Post: linuxcnc');
    expect(sheet).toContain('Post automatic tool change: supported by post');
    expect(sheet).toContain('Machine limit gate');
    expect(sheet).toContain('Gate result: PASSED');
    expect(sheet).toContain('Safe-Z clearance: PASS');
    expect(sheet).toContain('tool-endmill-6');
    expect(sheet).toContain('(end_mill)');
    expect(sheet).toContain('**Facing** (`op-1`, facing) — enabled');
    expect(sheet).toContain('**Outer profile** (`op-2`, profile) — enabled');
    expect(sheet).toContain('Plan status: PASSED');
    expect(sheet).toContain('checked only against the declared machine profile limits');
    expect(sheet).toContain('not machine-certified');
    expect(sheet).toBe(renderSetupSheet(project, second));
  });
});

describe('CAM G-code posts', () => {
  function richProject(postId: CamStudioProject['postId']): CamStudioProject {
    const sketch = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_circle', center: { x: 60, y: 40 }, radius: 4 },
    ]);
    let project = projectWithSketch(sketch);
    project = addCamOperation(project, 'facing');
    project = addCamOperation(project, 'profile');
    project = addCamOperation(project, 'drill');
    return { ...project, postId };
  }

  it('renders LinuxCNC and Fanuc-style output with offsets, coolant, and safe retracts', () => {
    const linuxcnc = renderCamGcode(richProject('linuxcnc'));
    const fanuc = renderCamGcode(richProject('fanuc'));
    for (const gcode of [linuxcnc, fanuc]) {
      for (const token of ['G21', 'G90', 'G94', 'G17', 'G40', 'G49', 'G54', 'G0 Z10.000', 'G1 Z', 'M30', '(STARTING PLAN - DECLARED MACHINE LIMITS ONLY, NOT CERTIFIED)']) {
        expect(gcode).toContain(token);
      }
      expect(gcode).not.toMatch(/\b(?:NaN|Infinity)\b/);
      expect(gcode.endsWith('\n')).toBe(true);
      expect(gcode).toContain('M8');
      expect(gcode).toContain('M9');
      expect(gcode).toContain('G43 H1');
      expect(gcode).toContain('G43 H2');
      expect(gcode).toContain('G43 H3');
      const lines = gcode.trimEnd().split('\n');
      const bodyLines = lines.filter((line) => line !== '%');
      const programEnd = bodyLines.slice(-4).join('\n');
      expect(programEnd).toMatch(/M9[\s\S]*M0?5[\s\S]*G49[\s\S]*M30/);
      for (const tool of [1, 2, 3]) {
        const toolLine = lines.findIndex((line) => line.includes(`T${tool} M`));
        expect(toolLine).toBeGreaterThan(0);
        expect(lines.slice(0, toolLine).some((line) => line.includes('G0 Z10.000'))).toBe(true);
        expect(lines[toolLine + 1]).toContain(`G43 H${tool}`);
        const spindleLine = lines.findIndex((line, index) => index > toolLine && /M0?3 S/.test(line));
        expect(lines[spindleLine + 1].endsWith('M8')).toBe(true);
      }
    }
    expect(linuxcnc.startsWith('%\n')).toBe(true);
    expect(linuxcnc).toContain('\nT1 M6\n');
    expect(linuxcnc).toContain('\nT2 M6\n');
    expect(linuxcnc).toContain('\nT3 M6\n');
    expect(linuxcnc).toContain('\nM3 S12000\n');
    expect(linuxcnc.trimEnd().endsWith('%')).toBe(true);

    expect(fanuc.startsWith('%\n')).toBe(true);
    expect(fanuc).toMatch(/\nN10 G21\n/);
    expect(fanuc).toContain('T1 M06');
    expect(fanuc).toContain('T3 M06');
    expect(fanuc).toContain('M03 S12000');
    expect(fanuc).toContain('M05');
    expect(fanuc.trimEnd().endsWith('%')).toBe(true);
    expect(linuxcnc).not.toBe(fanuc);
  });

  it('fails closed for GRBL posts that cannot safely emit G43 H/G49 tool length offsets', () => {
    const grblSingle = { ...addCamOperation(projectWithSketch(rectangleSketch()), 'profile'), postId: 'grbl' as const };
    expect(planCamOperations(grblSingle).passed).toBe(true);
    expect(() => renderCamGcode(grblSingle)).toThrow(/cannot safely emit G43 H tool length offsets/i);
    expect(() => renderCamGcode(grblSingle)).toThrow(/choose linuxcnc or fanuc/i);

    const grblMulti = planCamOperations(richProject('grbl'));
    expect(grblMulti.passed).toBe(false);
    expect(grblMulti.errors.join(' ')).toMatch(/grbl cannot execute automatic tool changes/i);
    expect(() => renderCamGcode(richProject('grbl'))).toThrow(/CAM plan has errors/);
    const bypassed = {
      ...grblMulti,
      errors: [],
      passed: true,
      machineValidation: { ...grblMulti.machineValidation, errors: [], passed: true },
    };
    expect(() => renderCamGcode(richProject('grbl'), bypassed)).toThrow(/cannot safely emit G43 H/i);
  });

  it('uses explicit material profiles and records a default material assumption', () => {
    const assumed = renderCamGcode(richProject('linuxcnc'));
    const assumedPlan = planCamOperations(richProject('linuxcnc'));
    expect(assumedPlan.material).toEqual({ id: 'aluminum_6061', label: 'Aluminum 6061', assumed: true });
    expect(assumedPlan.warnings).toContain('Material not specified; using aluminum_6061 feeds/speeds as a recorded default assumption. Select a material profile before machining.');
    expect(assumed).toContain('(MATERIAL: ALUMINUM_6061 - NOT SPECIFIED; DEFAULT ASSUMPTION)');
    expect(renderSetupSheet(richProject('linuxcnc'), assumedPlan)).toContain('Material: Aluminum 6061 (NOT SPECIFIED — default assumption)');

    const mildSteel = renderCamGcode({ ...richProject('linuxcnc'), material: 'mild_steel_1018' });
    expect(mildSteel).not.toContain('NOT SPECIFIED; DEFAULT ASSUMPTION');
    expect(mildSteel).toContain('(MATERIAL: MILD_STEEL_1018 - SPECIFIED)');
    expect(mildSteel).toContain('M3 S6000');
    expect(mildSteel).toContain('M3 S1500');
    expect(mildSteel).toContain('F72.000');
    expect(mildSteel).toContain('F240.000');
    expect(mildSteel).toContain('F40.000');
    expect(mildSteel).toContain('F120.000');
    expect(mildSteel).toContain('F32.000');
    expect(renderSetupSheet({ ...richProject('linuxcnc'), material: 'mild_steel_1018' })).toContain('Material: Mild steel 1018 (specified)');

    const brass = planCamOperations({ ...richProject('linuxcnc'), material: 'brass_360' });
    expect(brass.material).toEqual({ id: 'brass_360', label: 'Brass 360', assumed: false });
    const brassGcode = renderCamGcode({ ...richProject('linuxcnc'), material: 'brass_360' }, brass);
    expect(brassGcode).toContain('M3 S10800');
    expect(brassGcode).toContain('F135.000');
    expect(brassGcode).toContain('F480.000');
    expect(brass.warnings.some((warning) => warning.includes('Material not specified'))).toBe(false);

    const overridden = renderCamGcode({ ...richProject('linuxcnc'), material: 'mild_steel_1018' });
    expect(overridden).not.toContain('M3 S9000');
    const explicit = renderCamGcode(updateCamOperation({ ...richProject('linuxcnc'), material: 'mild_steel_1018' }, 'op-1', {
      feedMmMin: 450, plungeMmMin: 150, spindleRpm: 9000,
    }));
    expect(explicit).toContain('M3 S9000');
    expect(explicit).toContain('F150.000');
    expect(explicit).toContain('F450.000');
  });

  it('blocks invalid, empty, and out-of-stock plans from all exports', () => {
    const emptyProfile = addCamOperation(createDefaultCamProject(), 'profile');
    const badPlan = planCamOperations(emptyProfile);
    expect(() => renderCamGcode(emptyProfile, badPlan)).toThrow(/CAM plan has errors/);

    const disabled = { ...updateCamOperation(emptyProfile, 'op-1', { enabled: false }), postId: 'linuxcnc' as const };
    const disabledPlan = { ...planCamOperations(disabled), schema: CAM_STUDIO_PLAN_SCHEMA };
    expect(disabledPlan.operations).toEqual([]);
    expect(() => renderCamGcode(disabled, disabledPlan)).toThrow(/no toolpaths/i);
    expect(() => exportCamToolpathSvg(disabled, disabledPlan)).toThrow(/no toolpaths/i);
    expect(() => exportCamToolpathDxf(disabled, disabledPlan)).toThrow(/no toolpaths/i);
    expect(() => renderCamGcode({ ...emptyProfile, postId: 'bad' as CamStudioProject['postId'] })).toThrow(/Invalid CAM studio project/i);

    const valid = { ...addCamOperation(projectWithSketch(rectangleSketch()), 'profile'), postId: 'linuxcnc' as const };
    const validPlan = planCamOperations(valid);
    expect(validPlan.passed).toBe(true);
    const fabricatedStockPlan: CamStudioPlan = {
      ...validPlan,
      operations: validPlan.operations.map((operation) => ({
        ...operation,
        passes: operation.passes.map((pass) => ({
          ...pass,
          points: pass.points.map((point) => ({ x: point.x + 500, y: point.y })),
        })),
      })),
    };
    expect(() => renderCamGcode(valid, fabricatedStockPlan)).toThrow(/leaves stock XY bounds/i);
    expect(() => exportCamToolpathSvg(valid, fabricatedStockPlan)).toThrow(/leaves stock XY bounds/i);
    expect(() => exportCamToolpathDxf(valid, fabricatedStockPlan)).toThrow(/leaves stock XY bounds/i);

    const deepProject = { ...updateCamOperation(valid, 'op-1', { depthMm: 10, stepdownMm: 10 }) };
    const failedSimulation = simulateStockRemoval(deepProject, undefined, 20);
    expect(failedSimulation.gougeCount).toBeGreaterThan(0);
    expect(() => renderCamGcode(deepProject)).toThrow(/cuts below stock bottom/i);
    expect(() => exportCamToolpathSvg(deepProject)).toThrow(/cuts below stock bottom/i);
    expect(() => exportCamToolpathDxf(deepProject)).toThrow(/cuts below stock bottom/i);
  });
});

describe('CAM stock-removal simulation', () => {
  it('marks stock cells removed by facing and reports a capped aspect grid', () => {
    const project = addCamOperation(createDefaultCamProject(), 'facing');
    const before = JSON.stringify(project);
    const simulation = simulateStockRemoval(project, undefined, 40);
    expect(simulation.cols).toBe(40);
    expect(simulation.rows).toBe(28);
    expect(simulation.removedCells).toHaveLength(40 * 28);
    expect(simulation.gridWidthMm).toBe(130);
    expect(simulation.gridHeightMm).toBe(90);
    expect(simulation.removedRatio).toBeGreaterThan(0.5);
    expect(simulation.removedRatio).toBeLessThanOrEqual(1);
    expect(simulation.gougeCount).toBe(0);
    expect(JSON.stringify(project)).toBe(before);
  });

  it('counts out-of-stock or below-stock feed points as gouges and handles failed plans', () => {
    const project = updateCamOperation(addCamOperation(createDefaultCamProject(), 'facing'), 'op-1', {
      depthMm: 10, stepdownMm: 10,
    });
    const deep = simulateStockRemoval(project, undefined, 20);
    expect(deep.gougeCount).toBeGreaterThan(0);
    expect(deep.removedRatio).toBeGreaterThan(0);

    const bad = addCamOperation(createDefaultCamProject(), 'profile');
    const badPlan = planCamOperations(bad);
    const zero = simulateStockRemoval(bad, badPlan, 20);
    expect(zero.removedRatio).toBe(0);
    expect(zero.gougeCount).toBe(0);
    expect(zero.removedCells.every((cell) => cell === false)).toBe(true);

    const invalid = simulateStockRemoval({ ...project, name: '' } as CamStudioProject);
    expect(invalid.removedRatio).toBe(0);
    expect(invalid.gougeCount).toBe(0);
  });

  it('keeps the simulation deterministic and supports small explicit resolutions', () => {
    let project = projectWithSketch(rectangleSketch());
    project = addCamOperation(project, 'profile');
    const first = simulateStockRemoval(project, undefined, 24);
    const second = simulateStockRemoval(project, undefined, 24);
    expect(first).toEqual(second);
    expect(first.cols).toBe(24);
    expect(first.rows).toBe(17);
    expect(first.removedRatio).toBeGreaterThan(0);
  });
});

describe('CAM machine profile gate, tool types, and path exports', () => {
  function withFirstTool(project: CamStudioProject, patch: Partial<CamStudioProject['tools'][number]>): CamStudioProject {
    return { ...project, tools: project.tools.map((tool, index) => (index === 0 ? { ...tool, ...patch } : tool)) };
  }

  it('supports ball-end and bull-end facing with bounded stepover and depth', () => {
    const ballProject = withFirstTool(projectWithSketch(rectangleSketch()), { type: 'ball_end_mill' });
    const ballFacing = addCamOperation(ballProject, 'facing');
    const tooWide = planCamOperations(ballFacing);
    expect(tooWide.passed).toBe(false);
    expect(tooWide.errors.join(' ')).toMatch(/Ball-end facing stepover/i);
    const bounded = updateCamOperation(ballFacing, 'op-1', { stepoverPercent: 40, stepdownMm: 0.25 });
    const boundedPlan = planCamOperations(bounded);
    expect(boundedPlan.passed).toBe(true);
    expect(boundedPlan.operations[0].warnings.join(' ')).toMatch(/cusp height/i);
    expect(boundedPlan.warnings.join(' ')).toMatch(/cusp height/i);
    expect(simulateStockRemoval(bounded, boundedPlan, 20)).toMatchObject({
      machineGatePassed: true,
      toolTypes: ['ball_end_mill'],
    });
    const tooDeep = updateCamOperation(bounded, 'op-1', { stepdownMm: 4, depthMm: 4 });
    expect(planCamOperations(tooDeep).errors.join(' ')).toMatch(/stepdown.*radius/i);

    const bullProject = withFirstTool(projectWithSketch(rectangleSketch()), { type: 'bull_end_mill', cornerRadiusMm: 1 });
    const bullFacing = addCamOperation(bullProject, 'facing');
    const bullPlan = planCamOperations(bullFacing);
    expect(bullPlan.passed).toBe(true);
    expect(bullPlan.operations[0].warnings.join(' ')).toMatch(/scallop height/i);
    const bullTooWide = planCamOperations(updateCamOperation(bullFacing, 'op-1', { stepoverPercent: 65 }));
    expect(bullTooWide.passed).toBe(false);
    expect(bullTooWide.errors.join(' ')).toMatch(/Bull-end facing stepover/i);

    const ballProfile = updateCamOperation(addCamOperation(ballProject, 'profile'), 'op-1', { toolId: 'tool-endmill-6' });
    expect(planCamOperations(ballProfile).errors.join(' ')).toMatch(/Profile operation requires an end_mill tool type/i);
    const ballPocket = updateCamOperation(addCamOperation(ballProject, 'pocket'), 'op-1', { toolId: 'tool-endmill-6' });
    expect(planCamOperations(ballPocket).errors.join(' ')).toMatch(/Pocket operation requires an end_mill tool type/i);
  });

  it('fails closed when a plan exceeds declared machine limits', () => {
    const facing = addCamOperation(projectWithSketch(rectangleSketch()), 'facing');
    expect(planCamOperations(facing).passed).toBe(true);
    const withMachine = (patch: Partial<CamStudioProject['machine']>) => ({
      ...facing,
      machine: { ...facing.machine, ...patch },
    });

    const feedLimited = planCamOperations(withMachine({ maxFeedMmMin: 500 }));
    expect(feedLimited.passed).toBe(false);
    expect(feedLimited.errors.join(' ')).toMatch(/cutting feed 600\.000 mm\/min exceeds machine max feed 500\.000/i);
    expect(feedLimited.machineValidation.passed).toBe(false);
    expect(feedLimited.machineValidation.maxCuttingFeedMmMin).toBe(600);
    expect(feedLimited.machineValidation.checks.find((check) => check.id === 'feed')).toMatchObject({ passed: false });

    const spindleLimited = planCamOperations(withMachine({ maxSpindleRpm: 10000 }));
    expect(spindleLimited.errors.join(' ')).toMatch(/spindle 12000 rpm exceeds machine max spindle 10000/i);
    expect(spindleLimited.machineValidation.checks.find((check) => check.id === 'spindle')).toMatchObject({ passed: false });

    const shortTravel = planCamOperations(withMachine({ travelXMm: 100 }));
    expect(shortTravel.errors.join(' ')).toMatch(/machine travel: op-1: X 122\.000 mm exceeds declared machine travel/i);
    expect(shortTravel.machineValidation.checks.find((check) => check.id === 'travel')).toMatchObject({ passed: false });
    const shortZTravel = planCamOperations(withMachine({ travelZMm: 5 }));
    expect(shortZTravel.errors.join(' ')).toMatch(/Z 10\.000 mm exceeds declared machine travel/i);

    const lowClearance = planCamOperations(withMachine({ clearanceMm: 11 }));
    expect(lowClearance.errors.join(' ')).toMatch(/safe Z 10\.000 mm is below declared clearance 11\.000 mm/i);
    expect(lowClearance.machineValidation.checks.find((check) => check.id === 'clearance')).toMatchObject({ passed: false });

    expect(() => renderCamGcode(withMachine({ maxFeedMmMin: 500 }))).toThrow(/CAM plan has errors/);
    const bypassed = { ...feedLimited, errors: [], passed: true };
    expect(() => renderCamGcode(withMachine({ maxFeedMmMin: 500 }), bypassed)).toThrow(/CAM machine limit gate failed/i);

    const sheet = renderSetupSheet(withMachine({ maxSpindleRpm: 10000 }), spindleLimited);
    expect(sheet).toContain('Gate result: FAILED');
    expect(sheet).toContain('Spindle limit: FAIL');
    expect(simulateStockRemoval(withMachine({ maxFeedMmMin: 500 }), feedLimited, 20).machineGatePassed).toBe(false);
  });

  it('requires both machine and post automatic tool change support for multi-tool plans', () => {
    let project = projectWithSketch(rectangleSketch());
    project = addCamOperation(project, 'facing');
    project = addCamOperation(project, 'profile');
    project = { ...project, postId: 'linuxcnc' };
    expect(planCamOperations(project).passed).toBe(true);

    const noAtc = { ...project, machine: { ...project.machine, supportsToolChange: false } };
    const noAtcPlan = planCamOperations(noAtc);
    expect(noAtcPlan.passed).toBe(false);
    expect(noAtcPlan.errors.join(' ')).toMatch(/requires automatic tool change.*supportsToolChange=false/i);
    expect(noAtcPlan.machineValidation.checks.find((check) => check.id === 'tool_change')).toMatchObject({ passed: false });
    expect(() => renderCamGcode(noAtc, { ...noAtcPlan, errors: [], passed: true })).toThrow(/CAM machine limit gate failed/i);

    const grblPlan = planCamOperations({ ...project, postId: 'grbl' });
    expect(grblPlan.passed).toBe(false);
    expect(grblPlan.errors.join(' ')).toMatch(/grbl cannot execute automatic tool changes/i);
    expect(grblPlan.machineValidation.checks.find((check) => check.id === 'tool_change')).toMatchObject({ passed: false });
  });

  it('exports deterministic SVG and dimension-free R12 DXF toolpath previews', () => {
    const sketch = sketchWith([
      { op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80 },
      { op: 'add_circle', center: { x: 60, y: 40 }, radius: 4 },
    ]);
    let project = projectWithSketch(sketch);
    project = addCamOperation(project, 'facing');
    project = addCamOperation(project, 'profile');
    project = addCamOperation(project, 'drill');
    project = { ...project, postId: 'linuxcnc' };
    const plan = planCamOperations(project);
    expect(plan.passed).toBe(true);

    const svg = exportCamToolpathSvg(project, plan);
    expect(svg.startsWith('<?xml version="1.0" encoding="UTF-8"?>')).toBe(true);
    expect(svg).toContain('<svg xmlns="http://www.w3.org/2000/svg"');
    expect(svg).toContain('data-operation="op-1"');
    expect(svg).toContain('data-type="drill"');
    expect(svg).toContain('data-stock="true"');
    expect(svg).toContain('Machine limit gate: PASSED');
    expect(svg).toContain('<polyline');
    expect(svg).toContain('<circle');
    expect(svg).not.toMatch(/NaN|Infinity/);
    expect(exportCamToolpathSvg(project, plan)).toBe(svg);

    const dxf = exportCamToolpathDxf(project, plan);
    expect(dxf).toContain('\n$ACADVER\n1\nAC1009\n');
    expect(dxf).toContain('\n$INSUNITS\n70\n4\n');
    expect(dxf).toContain('\n2\nSTOCK\n');
    expect(dxf).toContain('\n2\nTOOLPATH\n');
    expect(dxf).toContain('\n2\nHOLES\n');
    expect(dxf).toContain('\n0\nLINE\n');
    expect(dxf).toContain('\n0\nCIRCLE\n');
    expect(dxf).not.toContain('DIMENSION');
    expect(dxf.endsWith('0\nEOF\n')).toBe(true);
    expect(exportCamToolpathDxf(project, plan)).toBe(dxf);

    expect(() => exportCamToolpathSvg(createDefaultCamProject())).toThrow(/no toolpaths/i);
    expect(() => exportCamToolpathDxf({ ...project, name: '' })).toThrow(/Invalid CAM studio project/i);
    const failed = planCamOperations({ ...project, postId: 'grbl' });
    expect(() => exportCamToolpathSvg(project, failed)).toThrow(/CAM plan has errors/i);
  });
});
