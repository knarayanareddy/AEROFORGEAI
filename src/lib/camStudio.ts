// Deterministic browser CAD-CAM planning library.
//
// This is an original, self-contained 2.5-D CAM engine for millimetre sketches.
// It has no dependency on any external CAD/CAM project or service. It turns a
// typed sketch plus stock, tool, operation, and post settings into deterministic
// toolpath passes, G-code, a setup sheet, and a coarse stock-removal preview.
// It is a starting CAM planner, not a machine-validated post-processor.

import {
  createSketchDocument,
  rectangleCorners,
  validateSketchDocument,
  type CadSketchDocument,
  type CircleEntity,
  type Point,
  type PolylineEntity,
  type RectangleEntity,
  type SketchEntity,
} from './cadSketch';

export const CAM_STUDIO_SCHEMA = 'aeroforge.cam-studio.v1' as const;
export const CAM_STUDIO_PLAN_SCHEMA = 'aeroforge.cam-studio-plan.v1' as const;
export const CAM_STUDIO_STORAGE_KEY = 'aeroforge.cadcam.studio.v1' as const;

export type PostId = 'grbl' | 'linuxcnc' | 'fanuc';
export type MillingToolType = 'end_mill' | 'ball_end_mill' | 'bull_end_mill';
export type ToolType = MillingToolType | 'drill';
export type CamOperationType = 'facing' | 'profile' | 'pocket' | 'drill';
export type MachineGateCheckId = 'axes' | 'travel' | 'feed' | 'spindle' | 'tool_change' | 'clearance';
export type CamMaterialId = 'aluminum_6061' | 'mild_steel_1018' | 'brass_360';

export interface CamMaterialProfile {
  id: CamMaterialId;
  label: string;
  /** Multipliers applied to the tool feed, plunge, and spindle defaults. */
  feedScale: number;
  plungeScale: number;
  spindleScale: number;
}

export interface CamMaterialSelection {
  id: CamMaterialId;
  label: string;
  assumed: boolean;
}

export interface CamMachineProfile {
  name: string;
  axes: number;
  travelXMm: number;
  travelYMm: number;
  travelZMm: number;
  maxFeedMmMin: number;
  maxSpindleRpm: number;
  supportsToolChange: boolean;
  clearanceMm: number;
}

export interface MachineGateCheck {
  id: MachineGateCheckId;
  label: string;
  passed: boolean;
  detail: string;
}

export interface MachineValidationResult {
  passed: boolean;
  checks: MachineGateCheck[];
  errors: string[];
  usedToolCount: number;
  maxCuttingFeedMmMin: number | null;
  maxPlungeMmMin: number | null;
  maxSpindleRpm: number | null;
}

export interface ToolDefinition {
  id: string;
  name: string;
  type: ToolType;
  diameterMm: number;
  flutes: number;
  feedMmMin: number;
  plungeMmMin: number;
  spindleRpm: number;
  cornerRadiusMm?: number;
}

export interface StockDefinition {
  originXMm: number;
  originYMm: number;
  widthMm: number;
  heightMm: number;
  thicknessMm: number;
}

export interface CamOperation {
  id: string;
  name: string;
  type: CamOperationType;
  enabled: boolean;
  toolId: string;
  targetEntityId: string | null;
  depthMm: number;
  stepdownMm: number;
  stepoverPercent: number;
  feedMmMin: number | null;
  plungeMmMin: number | null;
  spindleRpm: number | null;
}

export interface CamStudioProject {
  schema: typeof CAM_STUDIO_SCHEMA;
  name: string;
  units: 'mm';
  sketch: CadSketchDocument;
  stock: StockDefinition;
  tools: ToolDefinition[];
  operations: CamOperation[];
  postId: PostId;
  safeZMm: number;
  workOffset: string;
  machine: CamMachineProfile;
  material?: CamMaterialId;
}

export interface ToolpathPass {
  zMm: number;
  points: Array<{ x: number; y: number }>;
  closed: boolean;
}

export interface ToolpathHole {
  x: number;
  y: number;
  depthMm: number;
}

export interface ToolpathOperation {
  operationId: string;
  name: string;
  type: CamOperationType;
  toolId: string;
  passes: ToolpathPass[];
  holes: ToolpathHole[];
  cutLengthMm: number;
  estimatedTimeSec: number;
  warnings: string[];
}

export interface CamStudioPlan {
  schema: typeof CAM_STUDIO_PLAN_SCHEMA;
  passed: boolean;
  errors: string[];
  warnings: string[];
  operations: ToolpathOperation[];
  bounds: { minX: number; minY: number; maxX: number; maxY: number } | null;
  estimatedCutLengthMm: number;
  estimatedTimeSec: number;
  machineValidation: MachineValidationResult;
  material: CamMaterialSelection;
}

export interface StockSimulation {
  cols: number;
  rows: number;
  removedRatio: number;
  gougeCount: number;
  removedCells: boolean[];
  gridWidthMm: number;
  gridHeightMm: number;
  machineGatePassed: boolean;
  toolTypes: ToolType[];
}

export const POSTS: ReadonlyArray<{
  id: PostId;
  name: string;
  description: string;
  automaticToolChange: boolean;
  supportsToolLengthOffset: boolean;
}> = [
  { id: 'grbl', name: 'GRBL', description: 'GRBL-style mill output. Tool changes are comments only and G43 H is not supported; rendering fails closed until you choose LinuxCNC or Fanuc-style.', automaticToolChange: false, supportsToolLengthOffset: false },
  { id: 'linuxcnc', name: 'LinuxCNC', description: 'LinuxCNC-style output with % program markers, G43 H tool length offsets, coolant, and T/M6 tool changes.', automaticToolChange: true, supportsToolLengthOffset: true },
  { id: 'fanuc', name: 'Fanuc-style', description: 'Fanuc-style output with N line numbers, G43 H offsets, coolant, M06 tool changes, and M03/M05 spindle codes.', automaticToolChange: true, supportsToolLengthOffset: true },
];

export const MATERIALS: ReadonlyArray<CamMaterialProfile> = [
  { id: 'aluminum_6061', label: 'Aluminum 6061', feedScale: 1, plungeScale: 1, spindleScale: 1 },
  { id: 'mild_steel_1018', label: 'Mild steel 1018', feedScale: 0.4, plungeScale: 0.4, spindleScale: 0.5 },
  { id: 'brass_360', label: 'Brass 360', feedScale: 0.8, plungeScale: 0.75, spindleScale: 0.9 },
];
export const DEFAULT_MATERIAL_ID: CamMaterialId = 'aluminum_6061';

const MATERIAL_IDS: readonly CamMaterialId[] = MATERIALS.map((material) => material.id);
const PROJECT_KEYS = ['schema', 'name', 'units', 'sketch', 'stock', 'tools', 'operations', 'postId', 'safeZMm', 'workOffset', 'machine', 'material'] as const;
const STOCK_KEYS = ['originXMm', 'originYMm', 'widthMm', 'heightMm', 'thicknessMm'] as const;
const MACHINE_KEYS = [
  'name', 'axes', 'travelXMm', 'travelYMm', 'travelZMm',
  'maxFeedMmMin', 'maxSpindleRpm', 'supportsToolChange', 'clearanceMm',
] as const;
const TOOL_KEYS = ['id', 'name', 'type', 'diameterMm', 'flutes', 'feedMmMin', 'plungeMmMin', 'spindleRpm', 'cornerRadiusMm'] as const;
const TOOL_TYPES: readonly ToolType[] = ['end_mill', 'ball_end_mill', 'bull_end_mill', 'drill'];
const MILLING_TOOL_TYPES: readonly MillingToolType[] = ['end_mill', 'ball_end_mill', 'bull_end_mill'];
const MAX_MACHINE_TRAVEL_MM = 1_000_000;
const MAX_MACHINE_FEED_MM_MIN = 1_000_000;
const MAX_MACHINE_SPINDLE_RPM = 1_000_000;
const MAX_MACHINE_CLEARANCE_MM = 10_000;
const MAX_TOOL_DIAMETER_MM = 1_000;
const BALL_FACING_MAX_STEPOVER_PERCENT = 50;
const BULL_FACING_MAX_STEPOVER_PERCENT = 60;
const DEFAULT_MACHINE_PROFILE: CamMachineProfile = {
  name: 'Generic 3-axis mill',
  axes: 3,
  travelXMm: 300,
  travelYMm: 200,
  travelZMm: 120,
  maxFeedMmMin: 5000,
  maxSpindleRpm: 24000,
  supportsToolChange: true,
  clearanceMm: 1,
};
const OPERATION_KEYS = [
  'id', 'name', 'type', 'enabled', 'toolId', 'targetEntityId', 'depthMm', 'stepdownMm',
  'stepoverPercent', 'feedMmMin', 'plungeMmMin', 'spindleRpm',
] as const;
const OPERATION_TYPES: readonly CamOperationType[] = ['facing', 'profile', 'pocket', 'drill'];
const POST_IDS: readonly PostId[] = ['grbl', 'linuxcnc', 'fanuc'];
const WORK_OFFSET_PATTERN = /^G5[4-9]$/;
const DEFAULT_TOOLS: ToolDefinition[] = [
  { id: 'tool-endmill-6', name: '6 mm end mill', type: 'end_mill', diameterMm: 6, flutes: 2, feedMmMin: 600, plungeMmMin: 180, spindleRpm: 12000 },
  { id: 'tool-endmill-3', name: '3 mm end mill', type: 'end_mill', diameterMm: 3, flutes: 2, feedMmMin: 300, plungeMmMin: 100, spindleRpm: 12000 },
  { id: 'tool-drill-8', name: '8 mm drill', type: 'drill', diameterMm: 8, flutes: 2, feedMmMin: 80, plungeMmMin: 80, spindleRpm: 3000 },
];
const TOOL_CHANGE_OVERHEAD_SEC = 5;
const CIRCLE_SEGMENTS = 64;
const EPSILON = 1e-9;
const GEOMETRY_TOLERANCE_MM = 1e-6;
const POCKET_CLEARANCE_TOLERANCE_MM = 1e-4;
const MAX_POCKET_RINGS = 2000;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function assertOnlyKeys(value: Record<string, unknown>, allowed: readonly string[], label: string): void {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) throw new Error(`${label} has unknown field "${key}".`);
  }
}

function requireFinite(value: unknown, label: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error(`${label} must be a finite number.`);
  return value;
}

function requirePositive(value: unknown, label: string): number {
  const number = requireFinite(value, label);
  if (!(number > 0)) throw new Error(`${label} must be greater than zero.`);
  return number;
}

function requirePositiveInteger(value: unknown, label: string): number {
  const number = requirePositive(value, label);
  if (!Number.isInteger(number)) throw new Error(`${label} must be a whole number.`);
  return number;
}

function requireNonEmptyString(value: unknown, label: string, maxLength = 200): string {
  if (typeof value !== 'string') throw new Error(`${label} must be a string.`);
  const trimmed = value.trim();
  if (!trimmed) throw new Error(`${label} must not be empty.`);
  if (trimmed.length > maxLength) throw new Error(`${label} is too long.`);
  if (/[\r\n]/.test(trimmed)) throw new Error(`${label} must not contain a newline.`);
  return trimmed;
}

function requireBoolean(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') throw new Error(`${label} must be true or false.`);
  return value;
}

function requireNullablePositive(value: unknown, label: string): number | null {
  if (value === null) return null;
  return requirePositive(value, label);
}

function roundMm(value: number, digits = 6): number {
  if (!Number.isFinite(value)) throw new Error('Non-finite coordinate in CAM calculation.');
  const rounded = Number(value.toFixed(digits));
  return Object.is(rounded, -0) ? 0 : rounded;
}

function formatMm(value: number): string {
  if (!Number.isFinite(value)) throw new Error('Non-finite G-code coordinate.');
  const rounded = Number(value.toFixed(3));
  const normalized = Object.is(rounded, -0) ? 0 : rounded;
  return normalized.toFixed(3);
}

function sanitizeComment(value: string): string {
  return value.replace(/[()\r\n]/g, ' ').replace(/\s+/g, ' ').trim();
}

export function createDefaultMachineProfile(): CamMachineProfile {
  return { ...DEFAULT_MACHINE_PROFILE };
}

export function createDefaultCamProject(sketch?: CadSketchDocument): CamStudioProject {
  return {
    schema: CAM_STUDIO_SCHEMA,
    name: 'Untitled CAD-CAM project',
    units: 'mm',
    sketch: sketch ? clone(sketch) : createSketchDocument(),
    stock: { originXMm: -5, originYMm: -5, widthMm: 130, heightMm: 90, thicknessMm: 6 },
    tools: clone(DEFAULT_TOOLS),
    operations: [],
    postId: 'linuxcnc',
    safeZMm: 10,
    workOffset: 'G54',
    machine: createDefaultMachineProfile(),
  };
}

function materialProfileFor(id: CamMaterialId | undefined): CamMaterialProfile {
  const resolved = id ?? DEFAULT_MATERIAL_ID;
  const profile = MATERIALS.find((material) => material.id === resolved);
  if (!profile) throw new Error(`Unknown CAM material "${String(id)}".`);
  return profile;
}

function materialSelectionFor(project: Pick<CamStudioProject, 'material'>): CamMaterialSelection {
  const profile = materialProfileFor(project.material);
  return { id: profile.id, label: profile.label, assumed: project.material === undefined };
}

function materialSelectionForInvalidProject(value: unknown): CamMaterialSelection {
  if (isRecord(value) && typeof value.material === 'string' && MATERIAL_IDS.includes(value.material as CamMaterialId)) {
    return materialSelectionFor({ material: value.material as CamMaterialId });
  }
  return materialSelectionFor({ material: undefined });
}

function roundRate(value: number): number {
  if (!Number.isFinite(value)) throw new Error('Non-finite feed or spindle rate in CAM calculation.');
  const rounded = Number(value.toFixed(3));
  return Object.is(rounded, -0) ? 0 : rounded;
}

function validateMachineProfile(raw: unknown): CamMachineProfile {
  if (!isRecord(raw)) throw new Error('machine must be an object.');
  assertOnlyKeys(raw, MACHINE_KEYS, 'machine');
  const name = requireNonEmptyString(raw.name, 'machine.name', 80);
  const axes = requirePositiveInteger(raw.axes, 'machine.axes');
  if (axes < 3 || axes > 5) throw new Error('machine.axes must be a whole number between 3 and 5.');
  const travelXMm = requirePositive(raw.travelXMm, 'machine.travelXMm');
  const travelYMm = requirePositive(raw.travelYMm, 'machine.travelYMm');
  const travelZMm = requirePositive(raw.travelZMm, 'machine.travelZMm');
  for (const [label, value] of [['travelXMm', travelXMm], ['travelYMm', travelYMm], ['travelZMm', travelZMm]] as const) {
    if (value > MAX_MACHINE_TRAVEL_MM) throw new Error(`machine.${label} must not exceed ${MAX_MACHINE_TRAVEL_MM} mm.`);
  }
  const maxFeedMmMin = requirePositive(raw.maxFeedMmMin, 'machine.maxFeedMmMin');
  if (maxFeedMmMin > MAX_MACHINE_FEED_MM_MIN) throw new Error(`machine.maxFeedMmMin must not exceed ${MAX_MACHINE_FEED_MM_MIN}.`);
  const maxSpindleRpm = requirePositive(raw.maxSpindleRpm, 'machine.maxSpindleRpm');
  if (maxSpindleRpm > MAX_MACHINE_SPINDLE_RPM) throw new Error(`machine.maxSpindleRpm must not exceed ${MAX_MACHINE_SPINDLE_RPM}.`);
  const supportsToolChange = requireBoolean(raw.supportsToolChange, 'machine.supportsToolChange');
  const clearanceMm = requirePositive(raw.clearanceMm, 'machine.clearanceMm');
  if (clearanceMm > MAX_MACHINE_CLEARANCE_MM) throw new Error(`machine.clearanceMm must not exceed ${MAX_MACHINE_CLEARANCE_MM} mm.`);
  return { name, axes, travelXMm, travelYMm, travelZMm, maxFeedMmMin, maxSpindleRpm, supportsToolChange, clearanceMm };
}

function isMillingToolType(type: ToolType): type is MillingToolType {
  return MILLING_TOOL_TYPES.includes(type as MillingToolType);
}

export function validateCamStudioProject(value: unknown): { ok: true; project: CamStudioProject } | { ok: false; error: string } {
  try {
    if (!isRecord(value)) throw new Error('CAM studio project must be an object.');
    assertOnlyKeys(value, PROJECT_KEYS, 'project');
    if (value.schema !== CAM_STUDIO_SCHEMA) throw new Error(`Unsupported CAM studio schema "${String(value.schema)}".`);
    const name = requireNonEmptyString(value.name, 'name', 200);
    if (value.units !== 'mm') throw new Error('CAM studio units must be "mm".');
    const sketchResult = validateSketchDocument(value.sketch);
    if (!sketchResult.ok) throw new Error(`sketch: ${sketchResult.error}`);
    const sketch = sketchResult.document;

    if (!isRecord(value.stock)) throw new Error('stock must be an object.');
    assertOnlyKeys(value.stock, STOCK_KEYS, 'stock');
    const stock: StockDefinition = {
      originXMm: requireFinite(value.stock.originXMm, 'stock.originXMm'),
      originYMm: requireFinite(value.stock.originYMm, 'stock.originYMm'),
      widthMm: requirePositive(value.stock.widthMm, 'stock.widthMm'),
      heightMm: requirePositive(value.stock.heightMm, 'stock.heightMm'),
      thicknessMm: requirePositive(value.stock.thicknessMm, 'stock.thicknessMm'),
    };

    if (!Array.isArray(value.tools)) throw new Error('tools must be an array.');
    const toolIds = new Set<string>();
    const tools: ToolDefinition[] = value.tools.map((raw, index) => {
      if (!isRecord(raw)) throw new Error(`tools[${index}] must be an object.`);
      assertOnlyKeys(raw, TOOL_KEYS, `tools[${index}]`);
      const id = requireNonEmptyString(raw.id, `tools[${index}].id`, 128);
      if (toolIds.has(id)) throw new Error(`Duplicate tool id "${id}".`);
      toolIds.add(id);
      if (typeof raw.type !== 'string' || !TOOL_TYPES.includes(raw.type as ToolType)) {
        throw new Error(`tools[${index}].type must be end_mill, ball_end_mill, bull_end_mill, or drill.`);
      }
      const type = raw.type as ToolType;
      const diameterMm = requirePositive(raw.diameterMm, `tools[${index}].diameterMm`);
      if (diameterMm > MAX_TOOL_DIAMETER_MM) throw new Error(`tools[${index}].diameterMm must not exceed ${MAX_TOOL_DIAMETER_MM} mm.`);
      let cornerRadiusMm: number | undefined;
      if (type === 'bull_end_mill') {
        cornerRadiusMm = requirePositive(raw.cornerRadiusMm, `tools[${index}].cornerRadiusMm`);
        if (cornerRadiusMm > diameterMm / 2 + 1e-9) {
          throw new Error(`tools[${index}].cornerRadiusMm must not exceed half of diameterMm.`);
        }
      } else if (raw.cornerRadiusMm !== undefined) {
        throw new Error(`tools[${index}].cornerRadiusMm is only valid for bull_end_mill tools.`);
      }
      const tool: ToolDefinition = {
        id,
        name: requireNonEmptyString(raw.name, `tools[${index}].name`, 120),
        type,
        diameterMm,
        flutes: requirePositiveInteger(raw.flutes, `tools[${index}].flutes`),
        feedMmMin: requirePositive(raw.feedMmMin, `tools[${index}].feedMmMin`),
        plungeMmMin: requirePositive(raw.plungeMmMin, `tools[${index}].plungeMmMin`),
        spindleRpm: requirePositive(raw.spindleRpm, `tools[${index}].spindleRpm`),
      };
      if (cornerRadiusMm !== undefined) tool.cornerRadiusMm = cornerRadiusMm;
      return tool;
    });

    if (!Array.isArray(value.operations)) throw new Error('operations must be an array.');
    const operationIds = new Set<string>();
    const operations: CamOperation[] = value.operations.map((raw, index) => {
      if (!isRecord(raw)) throw new Error(`operations[${index}] must be an object.`);
      assertOnlyKeys(raw, OPERATION_KEYS, `operations[${index}]`);
      const id = requireNonEmptyString(raw.id, `operations[${index}].id`, 128);
      if (operationIds.has(id)) throw new Error(`Duplicate operation id "${id}".`);
      operationIds.add(id);
      if (typeof raw.type !== 'string' || !OPERATION_TYPES.includes(raw.type as CamOperationType)) {
        throw new Error(`operations[${index}].type is not a supported CAM operation.`);
      }
      const toolId = requireNonEmptyString(raw.toolId, `operations[${index}].toolId`, 128);
      if (!toolIds.has(toolId)) throw new Error(`operations[${index}].toolId references unknown tool "${toolId}".`);
      let targetEntityId: string | null = null;
      if (raw.targetEntityId !== null) {
        targetEntityId = requireNonEmptyString(raw.targetEntityId, `operations[${index}].targetEntityId`, 128);
      }
      const stepoverPercent = requirePositive(raw.stepoverPercent, `operations[${index}].stepoverPercent`);
      if (stepoverPercent > 100) throw new Error(`operations[${index}].stepoverPercent must be at most 100.`);
      return {
        id,
        name: requireNonEmptyString(raw.name, `operations[${index}].name`, 120),
        type: raw.type as CamOperationType,
        enabled: requireBoolean(raw.enabled, `operations[${index}].enabled`),
        toolId,
        targetEntityId,
        depthMm: requirePositive(raw.depthMm, `operations[${index}].depthMm`),
        stepdownMm: requirePositive(raw.stepdownMm, `operations[${index}].stepdownMm`),
        stepoverPercent: roundMm(stepoverPercent, 6),
        feedMmMin: requireNullablePositive(raw.feedMmMin, `operations[${index}].feedMmMin`),
        plungeMmMin: requireNullablePositive(raw.plungeMmMin, `operations[${index}].plungeMmMin`),
        spindleRpm: requireNullablePositive(raw.spindleRpm, `operations[${index}].spindleRpm`),
      };
    });

    if (typeof value.postId !== 'string' || !POST_IDS.includes(value.postId as PostId)) {
      throw new Error('postId must be grbl, linuxcnc, or fanuc.');
    }
    let material: CamMaterialId | undefined;
    if (value.material !== undefined) {
      if (typeof value.material !== 'string' || !MATERIAL_IDS.includes(value.material as CamMaterialId)) {
        throw new Error(`material must be one of: ${MATERIAL_IDS.join(', ')}.`);
      }
      material = value.material as CamMaterialId;
    }
    const safeZMm = requireFinite(value.safeZMm, 'safeZMm');
    if (safeZMm < 0) throw new Error('safeZMm must be zero or greater.');
    const workOffset = requireNonEmptyString(value.workOffset, 'workOffset', 16);
    if (!WORK_OFFSET_PATTERN.test(workOffset)) throw new Error('workOffset must be G54 through G59.');
    // Older saved projects predate the machine profile. Supply backward-compatible defaults.
    const machine = value.machine === undefined
      ? createDefaultMachineProfile()
      : validateMachineProfile(value.machine);

    return {
      ok: true,
      project: {
        schema: CAM_STUDIO_SCHEMA,
        name,
        units: 'mm',
        sketch,
        stock,
        tools,
        operations,
        postId: value.postId as PostId,
        safeZMm,
        workOffset,
        machine,
        ...(material === undefined ? {} : { material }),
      },
    };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

export function parseCamStudioProject(json: string): CamStudioProject {
  let parsed: unknown;
  try {
    parsed = JSON.parse(json);
  } catch (error) {
    throw new Error(`CAM studio project is not valid JSON: ${error instanceof Error ? error.message : String(error)}`);
  }
  const result = validateCamStudioProject(parsed);
  if (!result.ok) throw new Error(`Invalid CAM studio project: ${result.error}`);
  return result.project;
}

export function serializeCamStudioProject(project: CamStudioProject): string {
  const result = validateCamStudioProject(project);
  if (!result.ok) throw new Error(`Invalid CAM studio project: ${result.error}`);
  return `${JSON.stringify(result.project, null, 2)}\n`;
}

function nextOperationId(operations: CamOperation[]): string {
  let max = 0;
  for (const operation of operations) {
    const match = /^op-(\d+)$/.exec(operation.id);
    if (match) max = Math.max(max, Number(match[1]));
  }
  let candidate = max + 1;
  const used = new Set(operations.map((operation) => operation.id));
  while (used.has(`op-${candidate}`)) candidate += 1;
  return `op-${candidate}`;
}

function defaultToolIdFor(type: CamOperationType, tools: ToolDefinition[]): string {
  const desiredId = type === 'facing'
    ? 'tool-endmill-6'
    : type === 'drill'
      ? 'tool-drill-8'
      : 'tool-endmill-3';
  const exact = tools.find((tool) => tool.id === desiredId && (type === 'drill' ? tool.type === 'drill' : isMillingToolType(tool.type)));
  if (exact) return exact.id;
  if (type === 'drill') {
    const drill = tools.find((tool) => tool.type === 'drill');
    if (drill) return drill.id;
  } else {
    const flatEndMill = tools.find((tool) => tool.type === 'end_mill');
    if (flatEndMill) return flatEndMill.id;
    const milling = tools.find((tool) => isMillingToolType(tool.type));
    if (milling) return milling.id;
  }
  return tools[0]?.id ?? desiredId;
}

export function addCamOperation(project: CamStudioProject, type: CamOperationType): CamStudioProject {
  const next = clone(project);
  const id = nextOperationId(next.operations);
  const throughDepth = roundMm(next.stock.thicknessMm, 6);
  const toolId = defaultToolIdFor(type, next.tools);
  let operation: CamOperation;
  switch (type) {
    case 'facing':
      operation = { id, name: 'Facing', type, enabled: true, toolId, targetEntityId: null, depthMm: 0.5, stepdownMm: 0.25, stepoverPercent: 60, feedMmMin: null, plungeMmMin: null, spindleRpm: null };
      break;
    case 'profile':
      operation = { id, name: 'Outer profile', type, enabled: true, toolId, targetEntityId: null, depthMm: throughDepth, stepdownMm: 3, stepoverPercent: 40, feedMmMin: null, plungeMmMin: null, spindleRpm: null };
      break;
    case 'pocket':
      operation = { id, name: 'Pocket', type, enabled: true, toolId, targetEntityId: null, depthMm: 3, stepdownMm: 1.5, stepoverPercent: 40, feedMmMin: null, plungeMmMin: null, spindleRpm: null };
      break;
    case 'drill':
      operation = { id, name: 'Drill holes', type, enabled: true, toolId, targetEntityId: null, depthMm: throughDepth, stepdownMm: throughDepth, stepoverPercent: 100, feedMmMin: null, plungeMmMin: null, spindleRpm: null };
      break;
  }
  next.operations = [...next.operations, operation];
  return next;
}

export function removeCamOperation(project: CamStudioProject, operationId: string): CamStudioProject {
  const next = clone(project);
  next.operations = next.operations.filter((operation) => operation.id !== operationId);
  return next;
}

export function updateCamOperation(project: CamStudioProject, operationId: string, patch: Partial<CamOperation>): CamStudioProject {
  const next = clone(project);
  next.operations = next.operations.map((operation) => (
    operation.id === operationId ? { ...operation, ...patch, id: operation.id } : operation
  ));
  return next;
}

export function moveCamOperation(
  project: CamStudioProject,
  operationId: string,
  direction: 'up' | 'down',
): CamStudioProject {
  const next = clone(project);
  const index = next.operations.findIndex((operation) => operation.id === operationId);
  if (index < 0) return next;
  const targetIndex = direction === 'up' ? index - 1 : index + 1;
  if (targetIndex < 0 || targetIndex >= next.operations.length) return next;
  const reordered = [...next.operations];
  [reordered[index], reordered[targetIndex]] = [reordered[targetIndex], reordered[index]];
  next.operations = reordered;
  return next;
}

export function duplicateCamOperation(project: CamStudioProject, operationId: string): CamStudioProject {
  const next = clone(project);
  const index = next.operations.findIndex((operation) => operation.id === operationId);
  if (index < 0) return next;
  const source = next.operations[index];
  const suffix = ' copy';
  const copy: CamOperation = {
    ...clone(source),
    id: nextOperationId(next.operations),
    name: `${source.name.slice(0, 120 - suffix.length)}${suffix}`,
  };
  next.operations = [
    ...next.operations.slice(0, index + 1),
    copy,
    ...next.operations.slice(index + 1),
  ];
  return next;
}

// ── Geometry helpers ────────────────────────────────────────────────────────

type ClosedShapeKind = 'rectangle' | 'circle' | 'polyline';

interface ClosedShape {
  id: string;
  kind: ClosedShapeKind;
  entity: SketchEntity;
  area: number;
}

function signedArea(points: Point[]): number {
  let total = 0;
  for (let index = 0; index < points.length; index += 1) {
    const a = points[index];
    const b = points[(index + 1) % points.length];
    total += a.x * b.y - b.x * a.y;
  }
  return total / 2;
}

function normalizePolygon(points: Point[]): Point[] {
  const result: Point[] = [];
  for (const point of points) {
    if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) throw new Error('Polygon contains a non-finite point.');
    const previous = result[result.length - 1];
    if (!previous || Math.hypot(point.x - previous.x, point.y - previous.y) > EPSILON) {
      result.push({ x: roundMm(point.x, 6), y: roundMm(point.y, 6) });
    }
  }
  if (result.length > 1 && Math.hypot(result[0].x - result[result.length - 1].x, result[0].y - result[result.length - 1].y) <= EPSILON) {
    result.pop();
  }
  if (result.length < 3) throw new Error('Polygon needs at least three distinct points.');
  return result;
}

function circlePoints(center: Point, radius: number, segments = CIRCLE_SEGMENTS): Point[] {
  if (!(radius > 0)) throw new Error('Circle radius must be greater than zero.');
  const points: Point[] = [];
  for (let index = 0; index < segments; index += 1) {
    const angle = (index * Math.PI * 2) / segments;
    points.push({
      x: roundMm(center.x + radius * Math.cos(angle), 6),
      y: roundMm(center.y + radius * Math.sin(angle), 6),
    });
  }
  return points;
}

function closedShapeOf(entity: SketchEntity): ClosedShape | null {
  if (entity.type === 'rectangle') {
    const area = Math.abs(entity.width * entity.height);
    return area > EPSILON ? { id: entity.id, kind: 'rectangle', entity, area } : null;
  }
  if (entity.type === 'circle') {
    const area = Math.PI * entity.radius * entity.radius;
    return area > EPSILON ? { id: entity.id, kind: 'circle', entity, area } : null;
  }
  if (entity.type === 'polyline' && entity.closed && entity.points.length >= 3) {
    try {
      const points = normalizePolygon(entity.points);
      const area = Math.abs(signedArea(points));
      return area > EPSILON ? { id: entity.id, kind: 'polyline', entity, area } : null;
    } catch {
      return null;
    }
  }
  return null;
}

function closedShapes(sketch: CadSketchDocument): ClosedShape[] {
  return sketch.entities
    .map(closedShapeOf)
    .filter((shape): shape is ClosedShape => shape !== null)
    .sort((a, b) => (b.area - a.area) || a.id.localeCompare(b.id));
}

function findOuterShape(sketch: CadSketchDocument): ClosedShape | null {
  return closedShapes(sketch)[0] ?? null;
}

function shapeOutlinePoints(shape: ClosedShape): Point[] {
  if (shape.kind === 'rectangle') return rectangleCorners(shape.entity as RectangleEntity);
  if (shape.kind === 'circle') {
    const circle = shape.entity as CircleEntity;
    return circlePoints(circle.center, circle.radius);
  }
  return normalizePolygon((shape.entity as PolylineEntity).points);
}

function offsetPolygon(points: Point[], distance: number): Point[] {
  const source = normalizePolygon(points);
  const oriented = signedArea(source) < 0 ? [...source].reverse() : source;
  const count = oriented.length;
  const normals: Point[] = [];
  const directions: Point[] = [];
  for (let index = 0; index < count; index += 1) {
    const a = oriented[index];
    const b = oriented[(index + 1) % count];
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const length = Math.hypot(dx, dy);
    if (length <= 1e-12) throw new Error('Polygon has a zero-length edge.');
    directions.push({ x: dx / length, y: dy / length });
    normals.push({ x: dy / length, y: -dx / length });
  }
  const result: Point[] = [];
  for (let index = 0; index < count; index += 1) {
    const point = oriented[index];
    const previousNormal = normals[(index - 1 + count) % count];
    const currentNormal = normals[index];
    const a = { x: point.x + previousNormal.x * distance, y: point.y + previousNormal.y * distance };
    const b = { x: point.x + currentNormal.x * distance, y: point.y + currentNormal.y * distance };
    const d1 = directions[(index - 1 + count) % count];
    const d2 = directions[index];
    const denominator = d1.x * d2.y - d1.y * d2.x;
    if (Math.abs(denominator) <= 1e-12) {
      result.push({ x: roundMm((a.x + b.x) / 2, 6), y: roundMm((a.y + b.y) / 2, 6) });
      continue;
    }
    const t = ((b.x - a.x) * d2.y - (b.y - a.y) * d2.x) / denominator;
    const x = a.x + d1.x * t;
    const y = a.y + d1.y * t;
    if (!Number.isFinite(x) || !Number.isFinite(y)) throw new Error('Polygon offset produced a non-finite point.');
    result.push({ x: roundMm(x, 6), y: roundMm(y, 6) });
  }
  return result;
}

function pointDistance(a: Point, b: Point): number {
  return Math.hypot(b.x - a.x, b.y - a.y);
}

function orientation(a: Point, b: Point, c: Point): number {
  return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
}

function distancePointToSegment(point: Point, a: Point, b: Point): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const lengthSq = dx * dx + dy * dy;
  if (lengthSq <= EPSILON * EPSILON) return pointDistance(point, a);
  const t = Math.max(0, Math.min(1, ((point.x - a.x) * dx + (point.y - a.y) * dy) / lengthSq));
  return Math.hypot(point.x - (a.x + t * dx), point.y - (a.y + t * dy));
}

function pointOnSegment(point: Point, a: Point, b: Point, tolerance = GEOMETRY_TOLERANCE_MM): boolean {
  const length = pointDistance(a, b);
  if (length <= EPSILON) return pointDistance(point, a) <= tolerance;
  const t = ((point.x - a.x) * (b.x - a.x) + (point.y - a.y) * (b.y - a.y)) / (length * length);
  if (t < -tolerance / length || t > 1 + tolerance / length) return false;
  return distancePointToSegment(point, a, b) <= tolerance;
}

function segmentsIntersect(a: Point, b: Point, c: Point, d: Point): boolean {
  const o1 = orientation(a, b, c);
  const o2 = orientation(a, b, d);
  const o3 = orientation(c, d, a);
  const o4 = orientation(c, d, b);
  const crosses = ((o1 > EPSILON && o2 < -EPSILON) || (o1 < -EPSILON && o2 > EPSILON))
    && ((o3 > EPSILON && o4 < -EPSILON) || (o3 < -EPSILON && o4 > EPSILON));
  if (crosses) return true;
  if (Math.abs(o1) <= EPSILON && pointOnSegment(c, a, b)) return true;
  if (Math.abs(o2) <= EPSILON && pointOnSegment(d, a, b)) return true;
  if (Math.abs(o3) <= EPSILON && pointOnSegment(a, c, d)) return true;
  if (Math.abs(o4) <= EPSILON && pointOnSegment(b, c, d)) return true;
  return false;
}

function polygonEdgesCross(points: Point[]): boolean {
  const count = points.length;
  for (let i = 0; i < count; i += 1) {
    const a = points[i];
    const b = points[(i + 1) % count];
    for (let j = i + 1; j < count; j += 1) {
      if (j === i + 1 || (i === 0 && j === count - 1)) continue;
      const c = points[j];
      const d = points[(j + 1) % count];
      if (segmentsIntersect(a, b, c, d)) return true;
    }
  }
  return false;
}

function polygonHasCollinearReversal(points: Point[]): boolean {
  const count = points.length;
  for (let index = 0; index < count; index += 1) {
    const previous = points[(index - 1 + count) % count];
    const current = points[index];
    const next = points[(index + 1) % count];
    const v1x = current.x - previous.x;
    const v1y = current.y - previous.y;
    const v2x = next.x - current.x;
    const v2y = next.y - current.y;
    const cross = v1x * v2y - v1y * v2x;
    const scale = Math.hypot(v1x, v1y) * Math.hypot(v2x, v2y);
    if (scale > EPSILON && Math.abs(cross) <= scale * 1e-9 && v1x * v2x + v1y * v2y < 0) {
      return true;
    }
  }
  return false;
}

function normalizeSimplePolygon(points: Point[], label: string): Point[] {
  const normalized = normalizePolygon(points);
  if (polygonEdgesCross(normalized)) throw new Error(`${label} is self-intersecting.`);
  const area = signedArea(normalized);
  if (Math.abs(area) <= 1e-7) throw new Error(`${label} has zero area and is degenerate.`);
  if (polygonHasCollinearReversal(normalized)) throw new Error(`${label} has a degenerate collinear spike.`);
  return area < 0 ? [...normalized].reverse() : normalized;
}

function pointInPolygon(point: Point, points: Point[]): boolean {
  for (let index = 0; index < points.length; index += 1) {
    if (pointOnSegment(point, points[index], points[(index + 1) % points.length])) return true;
  }
  let inside = false;
  for (let index = 0, previous = points.length - 1; index < points.length; previous = index, index += 1) {
    const a = points[index];
    const b = points[previous];
    const crosses = (a.y > point.y) !== (b.y > point.y)
      && point.x < ((b.x - a.x) * (point.y - a.y)) / (b.y - a.y) + a.x;
    if (crosses) inside = !inside;
  }
  return inside;
}

function distancePointToPolygonBoundary(point: Point, points: Point[]): number {
  let minimum = Number.POSITIVE_INFINITY;
  for (let index = 0; index < points.length; index += 1) {
    minimum = Math.min(minimum, distancePointToSegment(point, points[index], points[(index + 1) % points.length]));
  }
  return minimum;
}

function inwardOffsetRing(points: Point[], offset: number, label: string): Point[] {
  let candidate: Point[];
  try {
    candidate = normalizePolygon(offsetPolygon(points, -offset));
  } catch {
    throw new Error(`${label} has no valid inward offset at ${formatMm(offset)} mm.`);
  }
  const area = signedArea(candidate);
  if (area <= 1e-7) throw new Error(`${label} collapses at inward offset ${formatMm(offset)} mm.`);
  if (polygonEdgesCross(candidate) || polygonHasCollinearReversal(candidate)) {
    throw new Error(`${label} produces a self-intersecting inward offset at ${formatMm(offset)} mm.`);
  }
  for (let index = 0; index < candidate.length; index += 1) {
    const point = candidate[index];
    const next = candidate[(index + 1) % candidate.length];
    const midpoint = {
      x: roundMm((point.x + next.x) / 2, 6),
      y: roundMm((point.y + next.y) / 2, 6),
    };
    for (const sample of [point, midpoint]) {
      if (
        !pointInPolygon(sample, points)
        || distancePointToPolygonBoundary(sample, points) < offset - POCKET_CLEARANCE_TOLERANCE_MM
      ) {
        throw new Error(`${label} inward offset leaves the pocket boundary at ${formatMm(offset)} mm.`);
      }
    }
  }
  return candidate;
}

function pocketPolygonRings(points: Point[], radius: number, stepover: number, label: string): Point[][] {
  let firstRing: Point[];
  try {
    firstRing = inwardOffsetRing(points, radius, label);
  } catch {
    throw new Error(`${label} is too small for the tool radius.`);
  }
  const rings: Point[][] = [firstRing];
  let offset = radius;
  let minX = Number.POSITIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const point of points) {
    minX = Math.min(minX, point.x);
    maxX = Math.max(maxX, point.x);
    minY = Math.min(minY, point.y);
    maxY = Math.max(maxY, point.y);
  }
  const span = Math.hypot(maxX - minX, maxY - minY);
  while (offset + stepover <= span) {
    offset = roundMm(offset + stepover, 6);
    if (offset <= radius + EPSILON) break;
    try {
      rings.push(inwardOffsetRing(points, offset, label));
    } catch {
      break;
    }
    if (rings.length > MAX_POCKET_RINGS) {
      throw new Error(`${label} pocket toolpath is too dense; increase the tool diameter or stepover.`);
    }
  }
  return rings;
}

function polygonHasUncoveredCore(points: Point[], radius: number): boolean {
  let minX = Number.POSITIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const point of points) {
    minX = Math.min(minX, point.x);
    maxX = Math.max(maxX, point.x);
    minY = Math.min(minY, point.y);
    maxY = Math.max(maxY, point.y);
  }
  const sampleCount = 24;
  for (let col = 0; col < sampleCount; col += 1) {
    const x = roundMm(minX + ((maxX - minX) * (col + 0.5)) / sampleCount, 6);
    for (let row = 0; row < sampleCount; row += 1) {
      const y = roundMm(minY + ((maxY - minY) * (row + 0.5)) / sampleCount, 6);
      const sample = { x, y };
      if (
        pointInPolygon(sample, points)
        && distancePointToPolygonBoundary(sample, points) > radius + POCKET_CLEARANCE_TOLERANCE_MM
      ) {
        return true;
      }
    }
  }
  return false;
}

function polygonCoreRaster(polygon: Point[], stepover: number, label: string): Point[][] {
  let minY = Number.POSITIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const point of polygon) {
    minY = Math.min(minY, point.y);
    maxY = Math.max(maxY, point.y);
  }
  if (!(maxY > minY)) return [];
  const rows = Math.max(1, Math.ceil((maxY - minY) / stepover));
  if (rows > MAX_POCKET_RINGS) {
    throw new Error(`${label} pocket toolpath is too dense; increase the tool diameter or stepover.`);
  }
  const passes: Point[][] = [];
  for (let row = 0; row <= rows; row += 1) {
    const y = roundMm(minY + ((maxY - minY) * row) / rows, 6);
    const intersections: number[] = [];
    for (let index = 0; index < polygon.length; index += 1) {
      const a = polygon[index];
      const b = polygon[(index + 1) % polygon.length];
      if ((a.y > y) !== (b.y > y)) {
        const t = (y - a.y) / (b.y - a.y);
        const x = a.x + t * (b.x - a.x);
        if (Number.isFinite(x)) intersections.push(x);
      }
    }
    intersections.sort((left, right) => left - right);
    for (let index = 0; index + 1 < intersections.length; index += 2) {
      const x0 = roundMm(intersections[index], 6);
      const x1 = roundMm(intersections[index + 1], 6);
      if (x1 - x0 <= GEOMETRY_TOLERANCE_MM) continue;
      const reverse = ((row + index / 2) % 2) === 1;
      passes.push(reverse
        ? [{ x: x1, y }, { x: x0, y }]
        : [{ x: x0, y }, { x: x1, y }]);
    }
  }
  return passes;
}

function shapeContainsWithClearance(shape: ClosedShape, point: Point, clearance: number): boolean {
  if (shape.kind === 'rectangle') {
    const rectangle = shape.entity as RectangleEntity;
    const angle = -((rectangle.rotationDeg ?? 0) * Math.PI) / 180;
    const dx = point.x - rectangle.origin.x;
    const dy = point.y - rectangle.origin.y;
    const localX = dx * Math.cos(angle) - dy * Math.sin(angle);
    const localY = dx * Math.sin(angle) + dy * Math.cos(angle);
    return Math.min(localX, rectangle.width - localX, localY, rectangle.height - localY)
      >= clearance - POCKET_CLEARANCE_TOLERANCE_MM;
  }
  if (shape.kind === 'circle') {
    const circle = shape.entity as CircleEntity;
    return circle.radius - pointDistance(point, circle.center) >= clearance - POCKET_CLEARANCE_TOLERANCE_MM;
  }
  const polygon = normalizePolygon((shape.entity as PolylineEntity).points);
  return pointInPolygon(point, polygon)
    && distancePointToPolygonBoundary(point, polygon) >= clearance - POCKET_CLEARANCE_TOLERANCE_MM;
}

function assertPocketClearsOuter(outer: ClosedShape, passes: ToolpathPass[], toolRadiusMm: number): void {
  const samples: Point[] = [];
  for (const pass of passes) {
    if (pass.points.length === 0) continue;
    samples.push(...pass.points);
    for (let index = 0; index < pass.points.length; index += 1) {
      if (index + 1 >= pass.points.length && !pass.closed) break;
      const a = pass.points[index];
      const b = pass.points[(index + 1) % pass.points.length];
      for (const fraction of [0.25, 0.5, 0.75]) {
        samples.push({
          x: roundMm(a.x + (b.x - a.x) * fraction, 6),
          y: roundMm(a.y + (b.y - a.y) * fraction, 6),
        });
      }
    }
  }
  for (const point of samples) {
    if (!shapeContainsWithClearance(outer, point, toolRadiusMm)) {
      throw new Error('Pocket toolpath approaches or crosses the outer outline; choose an inner target with enough clearance.');
    }
  }
}

function depthPasses(totalDepthMm: number, stepdownMm: number): number[] {
  const passes: number[] = [];
  let current = 0;
  while (current + stepdownMm < totalDepthMm - 1e-9) {
    current += stepdownMm;
    passes.push(roundMm(-current, 6));
  }
  passes.push(roundMm(-totalDepthMm, 6));
  return passes;
}

function pathLength(points: Point[], closed: boolean): number {
  let length = 0;
  for (let index = 1; index < points.length; index += 1) {
    length += Math.hypot(points[index].x - points[index - 1].x, points[index].y - points[index - 1].y);
  }
  if (closed && points.length > 1) {
    length += Math.hypot(points[0].x - points[points.length - 1].x, points[0].y - points[points.length - 1].y);
  }
  return length;
}

function rasterPoints(minX: number, maxX: number, minY: number, maxY: number, stepoverMm: number): Point[] {
  if (!(maxX > minX) || !(maxY > minY)) throw new Error('Area is too small for the selected tool radius.');
  if (!(stepoverMm > 0)) throw new Error('Stepover must be greater than zero.');
  const spanY = maxY - minY;
  const rows = Math.max(1, Math.ceil(spanY / stepoverMm));
  const points: Point[] = [];
  for (let row = 0; row <= rows; row += 1) {
    const y = roundMm(minY + (spanY * row) / rows, 6);
    if (row % 2 === 0) {
      points.push({ x: roundMm(minX, 6), y });
      points.push({ x: roundMm(maxX, 6), y });
    } else {
      points.push({ x: roundMm(maxX, 6), y });
      points.push({ x: roundMm(minX, 6), y });
    }
  }
  return points;
}

function transformLocalPoint(point: Point, origin: Point, rotationDeg: number): Point {
  const angle = (rotationDeg * Math.PI) / 180;
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  return {
    x: roundMm(origin.x + point.x * c - point.y * s, 6),
    y: roundMm(origin.y + point.x * s + point.y * c, 6),
  };
}

interface OperationCost {
  cutLengthMm: number;
  estimatedTimeSec: number;
}

function operationCost(passes: ToolpathPass[], holes: ToolpathHole[], feedMmMin: number, plungeMmMin: number): OperationCost {
  let cutLength = 0;
  let time = TOOL_CHANGE_OVERHEAD_SEC;
  for (const pass of passes) {
    const length = pathLength(pass.points, pass.closed);
    cutLength += length;
    time += (length / feedMmMin) * 60;
    time += (Math.abs(pass.zMm) / plungeMmMin) * 60;
  }
  for (const hole of holes) {
    const depth = Math.abs(hole.depthMm);
    cutLength += depth;
    time += (depth / plungeMmMin) * 60;
  }
  return { cutLengthMm: roundMm(cutLength, 6), estimatedTimeSec: roundMm(time, 6) };
}

function effectiveRates(
  operation: CamOperation,
  tool: ToolDefinition,
  material: CamMaterialProfile,
): { feedMmMin: number; plungeMmMin: number; spindleRpm: number } {
  // Operation-level values are explicit absolute overrides. When they are
  // absent, scale the tool's declared default rates by the selected material.
  return {
    feedMmMin: operation.feedMmMin ?? roundRate(tool.feedMmMin * material.feedScale),
    plungeMmMin: operation.plungeMmMin ?? roundRate(tool.plungeMmMin * material.plungeScale),
    spindleRpm: operation.spindleRpm ?? roundRate(tool.spindleRpm * material.spindleScale),
  };
}

function planFacing(project: CamStudioProject, operation: CamOperation, tool: ToolDefinition, material: CamMaterialProfile): ToolpathOperation {
  if (!isMillingToolType(tool.type)) {
    throw new Error('Facing operation requires an end_mill tool type (end_mill, ball_end_mill, or bull_end_mill); drill is not supported.');
  }
  const radius = tool.diameterMm / 2;
  const warnings: string[] = [];
  if (tool.type === 'ball_end_mill') {
    if (operation.stepoverPercent > BALL_FACING_MAX_STEPOVER_PERCENT + 1e-9) {
      throw new Error(`Ball-end facing stepover must be at most ${BALL_FACING_MAX_STEPOVER_PERCENT}% of tool diameter.`);
    }
    if (operation.stepdownMm > radius + 1e-9) {
      throw new Error(`Ball-end facing stepdown ${formatMm(operation.stepdownMm)} mm must not exceed the tool radius ${formatMm(radius)} mm.`);
    }
    const stepover = tool.diameterMm * (operation.stepoverPercent / 100);
    const cusp = radius - Math.sqrt(Math.max(0, radius * radius - (stepover / 2) ** 2));
    warnings.push(
      `Ball-end facing leaves an estimated cusp height of ${formatMm(cusp)} mm at ${formatMm(operation.stepoverPercent)}% stepover; use a lower stepover for finishing.`,
    );
  } else if (tool.type === 'bull_end_mill') {
    if (operation.stepoverPercent > BULL_FACING_MAX_STEPOVER_PERCENT + 1e-9) {
      throw new Error(`Bull-end facing stepover must be at most ${BULL_FACING_MAX_STEPOVER_PERCENT}% of tool diameter.`);
    }
    if (operation.stepdownMm > radius + 1e-9) {
      throw new Error(`Bull-end facing stepdown ${formatMm(operation.stepdownMm)} mm must not exceed the tool radius ${formatMm(radius)} mm.`);
    }
    const cornerRadius = tool.cornerRadiusMm ?? radius;
    const flatHalf = Math.max(0, radius - cornerRadius);
    const halfStepover = tool.diameterMm * (operation.stepoverPercent / 100) / 2;
    const engaged = Math.max(0, halfStepover - flatHalf);
    const scallop = cornerRadius - Math.sqrt(Math.max(0, cornerRadius * cornerRadius - engaged * engaged));
    warnings.push(
      `Bull-end facing uses corner radius ${formatMm(cornerRadius)} mm and leaves an estimated scallop height of ${formatMm(scallop)} mm; verify flatness against the drawing.`,
    );
  }
  const minX = project.stock.originXMm + radius;
  const maxX = project.stock.originXMm + project.stock.widthMm - radius;
  const minY = project.stock.originYMm + radius;
  const maxY = project.stock.originYMm + project.stock.heightMm - radius;
  if (!(maxX > minX) || !(maxY > minY)) throw new Error('Stock is too small for the facing tool radius.');
  const stepover = Math.max(0.01, tool.diameterMm * (operation.stepoverPercent / 100));
  const points = rasterPoints(minX, maxX, minY, maxY, stepover);
  const depths = depthPasses(operation.depthMm, operation.stepdownMm);
  const passes: ToolpathPass[] = depths.map((zMm) => ({ zMm, points: clone(points), closed: false }));
  const rates = effectiveRates(operation, tool, material);
  const cost = operationCost(passes, [], rates.feedMmMin, rates.plungeMmMin);
  return { operationId: operation.id, name: operation.name, type: operation.type, toolId: tool.id, passes, holes: [], ...cost, warnings };
}

function planProfile(project: CamStudioProject, operation: CamOperation, tool: ToolDefinition, material: CamMaterialProfile): ToolpathOperation {
  if (tool.type !== 'end_mill') {
    throw new Error('Profile operation requires an end_mill tool type; this 2.5-D vertical-wall planner rejects ball_end_mill and bull_end_mill tools.');
  }
  let outer: ClosedShape | null;
  if (operation.targetEntityId) {
    const entity = project.sketch.entities.find((item) => item.id === operation.targetEntityId);
    if (!entity) throw new Error(`Profile target entity "${operation.targetEntityId}" does not exist.`);
    outer = closedShapeOf(entity);
    if (!outer) {
      throw new Error(`Profile target entity "${operation.targetEntityId}" is not a closed rectangle, circle, or polyline.`);
    }
  } else {
    outer = findOuterShape(project.sketch);
    if (!outer) throw new Error('Profile operation requires a closed sketch entity.');
  }
  const radius = tool.diameterMm / 2;
  let points: Point[];
  if (outer.kind === 'circle') {
    const circle = outer.entity as CircleEntity;
    points = circlePoints(circle.center, circle.radius + radius);
  } else {
    const outline = shapeOutlinePoints(outer);
    if (outer.kind === 'polyline') normalizeSimplePolygon(outline, `Profile target polygon "${outer.id}"`);
    points = offsetPolygon(outline, radius);
  }
  const depths = depthPasses(operation.depthMm, operation.stepdownMm);
  const passes: ToolpathPass[] = depths.map((zMm) => ({ zMm, points: clone(points), closed: true }));
  const rates = effectiveRates(operation, tool, material);
  const cost = operationCost(passes, [], rates.feedMmMin, rates.plungeMmMin);
  return { operationId: operation.id, name: operation.name, type: operation.type, toolId: tool.id, passes, holes: [], ...cost, warnings: [] };
}

function planPocket(project: CamStudioProject, operation: CamOperation, tool: ToolDefinition, material: CamMaterialProfile): ToolpathOperation {
  if (tool.type !== 'end_mill') {
    throw new Error('Pocket operation requires an end_mill tool type; this 2.5-D planner rejects ball_end_mill and bull_end_mill tools for pockets.');
  }
  const radius = tool.diameterMm / 2;
  const shapes = closedShapes(project.sketch);
  const outer = shapes[0] ?? null;
  let target: ClosedShape | null = null;
  if (operation.targetEntityId) {
    const entity = project.sketch.entities.find((item) => item.id === operation.targetEntityId);
    if (!entity) throw new Error(`Pocket target entity "${operation.targetEntityId}" does not exist.`);
    if (entity.type === 'polyline' && entity.closed) {
      const polygon = normalizeSimplePolygon(entity.points, `Pocket target polygon "${entity.id}"`);
      target = { id: entity.id, kind: 'polyline', entity, area: Math.abs(signedArea(polygon)) };
    } else {
      target = closedShapeOf(entity);
    }
    if (!target) throw new Error(`Pocket target entity "${operation.targetEntityId}" is not a closed rectangle, circle, or closed polyline.`);
    if (outer && target.id === outer.id) {
      throw new Error('Pocket target cannot be the largest outer outline; choose an inner shape.');
    }
  } else {
    target = shapes.find((shape) => shape.id !== outer?.id) ?? null;
    if (!target) {
      const invalidPolyline = project.sketch.entities.find(
        (entity): entity is PolylineEntity => entity.type === 'polyline'
          && entity.closed
          && entity.id !== outer?.id,
      );
      if (invalidPolyline) {
        normalizeSimplePolygon(invalidPolyline.points, `Pocket target polygon "${invalidPolyline.id}"`);
      }
    }
  }
  if (!target) throw new Error('Pocket operation requires a closed rectangle, circle, or closed polyline target entity inside the part.');
  const stepover = Math.max(0.01, tool.diameterMm * (operation.stepoverPercent / 100));
  const depths = depthPasses(operation.depthMm, operation.stepdownMm);
  const rates = effectiveRates(operation, tool, material);
  const passes: ToolpathPass[] = [];
  const warnings: string[] = [];
  if (target.kind === 'rectangle') {
    const rectangle = target.entity as RectangleEntity;
    const minX = radius;
    const maxX = rectangle.width - radius;
    const minY = radius;
    const maxY = rectangle.height - radius;
    if (!(maxX > minX) || !(maxY > minY)) throw new Error('Pocket rectangle is too small for the tool radius.');
    const localPoints = rasterPoints(minX, maxX, minY, maxY, stepover);
    const worldPoints = localPoints.map((point) => transformLocalPoint(point, rectangle.origin, rectangle.rotationDeg ?? 0));
    for (const zMm of depths) passes.push({ zMm, points: clone(worldPoints), closed: false });
  } else if (target.kind === 'circle') {
    const circle = target.entity as CircleEntity;
    const outerRadius = circle.radius - radius;
    if (!(outerRadius > 1e-6)) throw new Error('Pocket circle is too small for the tool radius.');
    const ringRadii: number[] = [];
    let current = Math.min(stepover / 2, outerRadius);
    if (!(current > 0)) current = outerRadius;
    while (current < outerRadius - 1e-9) {
      ringRadii.push(roundMm(current, 6));
      current += stepover;
    }
    ringRadii.push(roundMm(outerRadius, 6));
    for (const zMm of depths) {
      for (const ringRadius of ringRadii) {
        passes.push({ zMm, points: circlePoints(circle.center, ringRadius), closed: true });
      }
    }
  } else {
    const label = `Pocket target polygon "${target.id}"`;
    const polygon = normalizeSimplePolygon((target.entity as PolylineEntity).points, label);
    const rings = pocketPolygonRings(polygon, radius, stepover, label);
    const lastRing = rings[rings.length - 1];
    const corePasses = polygonHasUncoveredCore(lastRing, radius)
      ? polygonCoreRaster(lastRing, stepover, label)
      : [];
    for (const zMm of depths) {
      for (const ring of rings) {
        passes.push({ zMm, points: clone(ring), closed: true });
      }
      for (const corePass of corePasses) {
        passes.push({ zMm, points: clone(corePass), closed: false });
      }
    }
  }
  if (outer) assertPocketClearsOuter(outer, passes, radius);
  const cost = operationCost(passes, [], rates.feedMmMin, rates.plungeMmMin);
  return { operationId: operation.id, name: operation.name, type: operation.type, toolId: tool.id, passes, holes: [], ...cost, warnings };
}

function planDrill(project: CamStudioProject, operation: CamOperation, tool: ToolDefinition, material: CamMaterialProfile): ToolpathOperation {
  if (tool.type !== 'drill') throw new Error('Drill operation requires a drill tool.');
  let circles: CircleEntity[];
  if (operation.targetEntityId) {
    const entity = project.sketch.entities.find((item) => item.id === operation.targetEntityId);
    if (!entity) throw new Error(`Drill target entity "${operation.targetEntityId}" does not exist.`);
    if (entity.type !== 'circle') throw new Error('Drill target entity must be a circle.');
    circles = [entity];
  } else {
    circles = project.sketch.entities.filter((entity): entity is CircleEntity => entity.type === 'circle');
  }
  if (circles.length === 0) throw new Error('Drill operation requires at least one circle in the sketch.');
  const depths = depthPasses(operation.depthMm, operation.stepdownMm);
  const holes: ToolpathHole[] = [];
  const warnings: string[] = [];
  for (const circle of circles) {
    const holeDiameter = circle.radius * 2;
    if (Math.abs(tool.diameterMm - holeDiameter) > 1e-6) {
      warnings.push(
        `Drill tool diameter ${formatMm(tool.diameterMm)} mm differs from hole ${circle.id} diameter ${formatMm(holeDiameter)} mm.`,
      );
    }
    for (const depth of depths) {
      holes.push({ x: roundMm(circle.center.x, 6), y: roundMm(circle.center.y, 6), depthMm: depth });
    }
  }
  const rates = effectiveRates(operation, tool, material);
  const cost = operationCost([], holes, rates.feedMmMin, rates.plungeMmMin);
  return { operationId: operation.id, name: operation.name, type: operation.type, toolId: tool.id, passes: [], holes, ...cost, warnings };
}

function failedMachineValidation(error?: string): MachineValidationResult {
  return {
    passed: false,
    checks: [],
    errors: error ? [error] : [],
    usedToolCount: 0,
    maxCuttingFeedMmMin: null,
    maxPlungeMmMin: null,
    maxSpindleRpm: null,
  };
}

function validateMachineGate(project: CamStudioProject, planned: ToolpathOperation[]): MachineValidationResult {
  const machine = project.machine;
  const material = materialProfileFor(project.material);
  const toolsById = new Map(project.tools.map((tool) => [tool.id, tool]));
  const checks: MachineGateCheck[] = [];
  const errors: string[] = [];
  const safeZ = project.safeZMm;

  // Axes: the browser planner emits only X/Y/Z motion from a 3-axis machine posting model.
  checks.push({
    id: 'axes',
    label: 'Axes',
    passed: machine.axes >= 3,
    detail: `${machine.axes} declared axes; browser planner requires 3 linear axes (X, Y, Z).`,
  });

  const travelMessages: string[] = [];
  const reportedTravel = new Set<string>();
  const noteTravel = (operationId: string, axis: string, value: number, limit: number): void => {
    const key = `${operationId}:${axis}`;
    if (reportedTravel.has(key)) return;
    reportedTravel.add(key);
    travelMessages.push(
      `${operationId}: ${axis} ${formatMm(value)} mm exceeds declared machine travel ±${formatMm(limit)} mm.`,
    );
  };
  if (Math.abs(safeZ) > machine.travelZMm + 1e-9) {
    noteTravel('safe Z', 'Z', safeZ, machine.travelZMm);
  }
  for (const operation of planned) {
    for (const pass of operation.passes) {
      for (const point of pass.points) {
        if (Math.abs(point.x) > machine.travelXMm + 1e-9) noteTravel(operation.operationId, 'X', point.x, machine.travelXMm);
        if (Math.abs(point.y) > machine.travelYMm + 1e-9) noteTravel(operation.operationId, 'Y', point.y, machine.travelYMm);
      }
      if (Math.abs(pass.zMm) > machine.travelZMm + 1e-9) noteTravel(operation.operationId, 'Z', pass.zMm, machine.travelZMm);
    }
    for (const hole of operation.holes) {
      if (Math.abs(hole.x) > machine.travelXMm + 1e-9) noteTravel(operation.operationId, 'X', hole.x, machine.travelXMm);
      if (Math.abs(hole.y) > machine.travelYMm + 1e-9) noteTravel(operation.operationId, 'Y', hole.y, machine.travelYMm);
      if (Math.abs(hole.depthMm) > machine.travelZMm + 1e-9) noteTravel(operation.operationId, 'Z', hole.depthMm, machine.travelZMm);
    }
  }
  for (const message of travelMessages) errors.push(`machine travel: ${message}`);
  checks.push({
    id: 'travel',
    label: 'Travel envelope',
    passed: travelMessages.length === 0,
    detail: travelMessages.length === 0
      ? (planned.length === 0
        ? `Safe Z ${formatMm(safeZ)} mm is within declared travel X ±${formatMm(machine.travelXMm)}, Y ±${formatMm(machine.travelYMm)}, Z ±${formatMm(machine.travelZMm)} mm; no enabled toolpaths.`
        : `All toolpath coordinates are within declared travel X ±${formatMm(machine.travelXMm)}, Y ±${formatMm(machine.travelYMm)}, Z ±${formatMm(machine.travelZMm)} mm.`)
      : travelMessages.join(' '),
  });

  let maxCuttingFeedMmMin: number | null = null;
  let maxPlungeMmMin: number | null = null;
  let maxSpindleRpm: number | null = null;
  const feedMessages: string[] = [];
  const spindleMessages: string[] = [];
  for (const operation of planned) {
    const source = project.operations.find((item) => item.id === operation.operationId);
    const tool = toolsById.get(operation.toolId);
    if (!source || !tool) continue;
    const rates = effectiveRates(source, tool, material);
    maxCuttingFeedMmMin = Math.max(maxCuttingFeedMmMin ?? 0, rates.feedMmMin);
    maxPlungeMmMin = Math.max(maxPlungeMmMin ?? 0, rates.plungeMmMin);
    maxSpindleRpm = Math.max(maxSpindleRpm ?? 0, rates.spindleRpm);
    if (rates.feedMmMin > machine.maxFeedMmMin + 1e-9) {
      feedMessages.push(
        `${source.id}: cutting feed ${formatMm(rates.feedMmMin)} mm/min exceeds machine max feed ${formatMm(machine.maxFeedMmMin)} mm/min.`,
      );
    }
    if (rates.plungeMmMin > machine.maxFeedMmMin + 1e-9) {
      feedMessages.push(
        `${source.id}: plunge feed ${formatMm(rates.plungeMmMin)} mm/min exceeds machine max feed ${formatMm(machine.maxFeedMmMin)} mm/min.`,
      );
    }
    if (rates.spindleRpm > machine.maxSpindleRpm + 1e-9) {
      spindleMessages.push(
        `${source.id}: spindle ${Math.round(rates.spindleRpm)} rpm exceeds machine max spindle ${Math.round(machine.maxSpindleRpm)} rpm.`,
      );
    }
  }
  for (const message of feedMessages) errors.push(`machine feed: ${message}`);
  for (const message of spindleMessages) errors.push(`machine spindle: ${message}`);
  checks.push({
    id: 'feed',
    label: 'Feed limit',
    passed: feedMessages.length === 0,
    detail: feedMessages.length === 0
      ? (maxCuttingFeedMmMin === null
        ? 'No enabled operations to check against the declared feed limit.'
        : `Maximum cutting feed ${formatMm(maxCuttingFeedMmMin)} mm/min and plunge ${formatMm(maxPlungeMmMin ?? 0)} mm/min are within the declared max feed ${formatMm(machine.maxFeedMmMin)} mm/min.`)
      : feedMessages.join(' '),
  });
  checks.push({
    id: 'spindle',
    label: 'Spindle limit',
    passed: spindleMessages.length === 0,
    detail: spindleMessages.length === 0
      ? (maxSpindleRpm === null
        ? 'No enabled operations to check against the declared spindle limit.'
        : `Maximum spindle ${Math.round(maxSpindleRpm)} rpm is within the declared max spindle ${Math.round(machine.maxSpindleRpm)} rpm.`)
      : spindleMessages.join(' '),
  });

  const usedToolIds = new Set(planned.map((operation) => operation.toolId));
  const usedToolCount = usedToolIds.size;
  const post = POSTS.find((item) => item.id === project.postId);
  const postAutomaticToolChange = Boolean(post?.automaticToolChange);
  const toolChangeErrors: string[] = [];
  if (usedToolCount > 1 && !machine.supportsToolChange) {
    toolChangeErrors.push(
      `machine: multi-tool plan (${usedToolCount} tools) requires automatic tool change, but machine "${machine.name}" declares supportsToolChange=false.`,
    );
  }
  if (usedToolCount > 1 && !postAutomaticToolChange) {
    toolChangeErrors.push(
      `post ${project.postId} cannot execute automatic tool changes; multi-tool plan requires linuxcnc or fanuc, or use one tool.`,
    );
  }
  for (const message of toolChangeErrors) errors.push(message);
  checks.push({
    id: 'tool_change',
    label: 'Tool change',
    passed: toolChangeErrors.length === 0,
    detail: usedToolCount <= 1
      ? `No automatic tool change needed (${usedToolCount} tool${usedToolCount === 1 ? '' : 's'} used).`
      : toolChangeErrors.length === 0
        ? `Multi-tool plan (${usedToolCount} tools) is supported by machine "${machine.name}" and post ${project.postId}.`
        : `${toolChangeErrors.join(' ')}`,
  });

  const clearanceFailed = safeZ + 1e-9 < machine.clearanceMm;
  if (clearanceFailed) {
    errors.push(
      `machine clearance: safe Z ${formatMm(safeZ)} mm is below declared clearance ${formatMm(machine.clearanceMm)} mm.`,
    );
  }
  checks.push({
    id: 'clearance',
    label: 'Safe-Z clearance',
    passed: !clearanceFailed,
    detail: clearanceFailed
      ? `Safe Z ${formatMm(safeZ)} mm is below declared clearance ${formatMm(machine.clearanceMm)} mm.`
      : `Safe Z ${formatMm(safeZ)} mm meets declared clearance ${formatMm(machine.clearanceMm)} mm.`,
  });

  return {
    passed: checks.every((check) => check.passed),
    checks,
    errors,
    usedToolCount,
    maxCuttingFeedMmMin: maxCuttingFeedMmMin === null ? null : roundMm(maxCuttingFeedMmMin, 6),
    maxPlungeMmMin: maxPlungeMmMin === null ? null : roundMm(maxPlungeMmMin, 6),
    maxSpindleRpm: maxSpindleRpm === null ? null : roundMm(maxSpindleRpm, 6),
  };
}

export function planCamOperations(project: CamStudioProject): CamStudioPlan {
  const validation = validateCamStudioProject(project);
  if (!validation.ok) {
    return {
      schema: CAM_STUDIO_PLAN_SCHEMA,
      passed: false,
      errors: [validation.error],
      warnings: [],
      operations: [],
      bounds: null,
      estimatedCutLengthMm: 0,
      estimatedTimeSec: 0,
      machineValidation: failedMachineValidation(validation.error),
      material: materialSelectionForInvalidProject(project),
    };
  }
  const clean = validation.project;
  const material = materialSelectionFor(clean);
  const materialProfile = materialProfileFor(clean.material);
  const errors: string[] = [];
  const warnings: string[] = [];
  const planned: ToolpathOperation[] = [];
  const toolsById = new Map(clean.tools.map((tool) => [tool.id, tool]));

  for (const operation of clean.operations) {
    if (!operation.enabled) continue;
    const tool = toolsById.get(operation.toolId);
    if (!tool) {
      errors.push(`Operation ${operation.id} references missing tool "${operation.toolId}".`);
      continue;
    }
    try {
      let result: ToolpathOperation;
      switch (operation.type) {
        case 'facing':
          result = planFacing(clean, operation, tool, materialProfile);
          break;
        case 'profile':
          result = planProfile(clean, operation, tool, materialProfile);
          break;
        case 'pocket':
          result = planPocket(clean, operation, tool, materialProfile);
          break;
        case 'drill':
          result = planDrill(clean, operation, tool, materialProfile);
          break;
      }
      planned.push(result);
      for (const warning of result.warnings) {
        warnings.push(`${operation.id}: ${warning}`);
      }
    } catch (error) {
      errors.push(`${operation.id}: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  for (const error of stockBoundaryErrors(clean, planned)) {
    if (!errors.includes(error)) errors.push(error);
  }
  const machineValidation = validateMachineGate(clean, planned);
  for (const error of machineValidation.errors) {
    if (!errors.includes(error)) errors.push(error);
  }
  if (material.assumed) {
    warnings.push('Material not specified; using aluminum_6061 feeds/speeds as a recorded default assumption. Select a material profile before machining.');
  }

  let minX = Number.POSITIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const operation of planned) {
    for (const pass of operation.passes) {
      for (const point of pass.points) {
        minX = Math.min(minX, point.x);
        maxX = Math.max(maxX, point.x);
        minY = Math.min(minY, point.y);
        maxY = Math.max(maxY, point.y);
      }
    }
    for (const hole of operation.holes) {
      minX = Math.min(minX, hole.x);
      maxX = Math.max(maxX, hole.x);
      minY = Math.min(minY, hole.y);
      maxY = Math.max(maxY, hole.y);
    }
  }
  const bounds = Number.isFinite(minX) && Number.isFinite(minY) && Number.isFinite(maxX) && Number.isFinite(maxY)
    ? { minX: roundMm(minX, 6), minY: roundMm(minY, 6), maxX: roundMm(maxX, 6), maxY: roundMm(maxY, 6) }
    : null;
  const estimatedCutLengthMm = roundMm(planned.reduce((total, operation) => total + operation.cutLengthMm, 0), 6);
  const estimatedTimeSec = roundMm(planned.reduce((total, operation) => total + operation.estimatedTimeSec, 0), 6);
  return {
    schema: CAM_STUDIO_PLAN_SCHEMA,
    passed: errors.length === 0,
    errors,
    warnings,
    operations: planned,
    bounds,
    estimatedCutLengthMm,
    estimatedTimeSec,
    machineValidation,
    material,
  };
}

function stockBoundaryErrors(project: CamStudioProject, planned: ToolpathOperation[]): string[] {
  const errors: string[] = [];
  const stock = project.stock;
  const stockTolerance = 1e-6;
  const stockMinX = stock.originXMm;
  const stockMinY = stock.originYMm;
  const stockMaxX = stockMinX + stock.widthMm;
  const stockMaxY = stockMinY + stock.heightMm;
  const toolsById = new Map(project.tools.map((tool) => [tool.id, tool]));
  for (const operation of planned) {
    const tool = toolsById.get(operation.toolId);
    if (!tool) {
      errors.push(`${operation.operationId}: references unknown tool "${operation.toolId}".`);
      continue;
    }
    const radius = tool.diameterMm / 2;
    let leavesStock = false;
    let belowStock = false;
    let lowestZMm = 0;
    for (const pass of operation.passes) {
      if (pass.zMm < -stock.thicknessMm - stockTolerance && !belowStock) {
        belowStock = true;
        lowestZMm = pass.zMm;
      }
      for (const point of pass.points) {
        if (
          point.x - radius < stockMinX - stockTolerance
          || point.x + radius > stockMaxX + stockTolerance
          || point.y - radius < stockMinY - stockTolerance
          || point.y + radius > stockMaxY + stockTolerance
        ) {
          leavesStock = true;
        }
      }
    }
    for (const hole of operation.holes) {
      if (
        hole.x - radius < stockMinX - stockTolerance
        || hole.x + radius > stockMaxX + stockTolerance
        || hole.y - radius < stockMinY - stockTolerance
        || hole.y + radius > stockMaxY + stockTolerance
      ) {
        leavesStock = true;
      }
      if (hole.depthMm < -stock.thicknessMm - stockTolerance && !belowStock) {
        belowStock = true;
        lowestZMm = hole.depthMm;
      }
    }
    if (leavesStock) {
      errors.push(`${operation.operationId}: toolpath leaves stock XY bounds; verify tool diameter and stock size.`);
    }
    if (belowStock) {
      errors.push(`${operation.operationId}: cutting depth ${formatMm(lowestZMm)} mm cuts below stock bottom ${formatMm(-stock.thicknessMm)} mm.`);
    }
  }
  return errors;
}

export function renderCamGcode(project: CamStudioProject, plan?: CamStudioPlan): string {
  const validation = validateCamStudioProject(project);
  if (!validation.ok) throw new Error(`Invalid CAM studio project: ${validation.error}`);
  const clean = validation.project;
  const computedPlan = plan ?? planCamOperations(clean);
  if (computedPlan.schema !== CAM_STUDIO_PLAN_SCHEMA) throw new Error('CAM plan schema is invalid.');
  if (computedPlan.errors.length > 0 || !computedPlan.passed) {
    throw new Error(`CAM plan has errors: ${computedPlan.errors.join('; ') || 'plan did not pass'}`);
  }
  if (!computedPlan.machineValidation || !computedPlan.machineValidation.passed) {
    const failure = computedPlan.machineValidation?.errors.join('; ') || 'declared machine limits failed';
    throw new Error(`CAM machine limit gate failed: ${failure}`);
  }
  const postId = clean.postId;
  const post = POSTS.find((item) => item.id === postId);
  if (!post) throw new Error(`Unknown CAM post "${String(postId)}".`);
  if (!post.supportsToolLengthOffset) {
    throw new Error(`Post ${postId} cannot safely emit G43 H tool length offsets and G49 cancel; choose linuxcnc or fanuc.`);
  }
  if (computedPlan.operations.length === 0) throw new Error('CAM plan has no toolpaths to export.');
  const boundaryErrors = stockBoundaryErrors(clean, computedPlan.operations);
  if (boundaryErrors.length > 0) {
    throw new Error(`CAM plan has errors: ${boundaryErrors.join('; ')}`);
  }
  const safeZ = clean.safeZMm;
  const material = materialSelectionFor(clean);
  const materialProfile = materialProfileFor(clean.material);
  const isFanuc = postId === 'fanuc';
  const lines: string[] = [];
  let lineNumber = 10;

  const raw = (line: string): void => { lines.push(line); };
  const emit = (line: string, numbered = true): void => {
    if (lineNumber > 99990) throw new Error('G-code line number limit exceeded.');
    if (isFanuc && numbered && !line.startsWith('(')) {
      lines.push(`N${lineNumber} ${line}`);
      lineNumber += 10;
    } else {
      lines.push(line);
    }
  };
  const comment = (text: string): void => { emit(`(${sanitizeComment(text)})`, false); };
  const stopSpindle = isFanuc ? 'M05' : 'M5';
  const spindleOn = (rpm: number): string => `${isFanuc ? 'M03' : 'M3'} S${Math.round(rpm)}`;

  raw('%');
  comment('AEROFORGE CAM STUDIO 1');
  comment(`POST: ${postId.toUpperCase()}`);
  comment(`PROJECT: ${clean.name}`);
  comment(`MATERIAL: ${material.id.toUpperCase()} - ${material.assumed ? 'NOT SPECIFIED; DEFAULT ASSUMPTION' : 'SPECIFIED'}`);
  comment('UNITS: MM');
  comment('STARTING PLAN - DECLARED MACHINE LIMITS ONLY, NOT CERTIFIED');
  emit('G21');
  emit('G90');
  emit('G94');
  emit('G17');
  emit('G40');
  emit('G49');
  emit(clean.workOffset);
  emit(`G0 Z${formatMm(safeZ)}`);

  const toolNumbers = new Map(clean.tools.map((tool, index) => [tool.id, index + 1]));
  let currentToolId: string | null = null;

  for (const planOperation of computedPlan.operations) {
    const source = clean.operations.find((operation) => operation.id === planOperation.operationId);
    if (!source) throw new Error(`Plan operation "${planOperation.operationId}" is not in the project.`);
    const tool = clean.tools.find((item) => item.id === planOperation.toolId);
    if (!tool) throw new Error(`Plan operation "${planOperation.operationId}" references unknown tool "${planOperation.toolId}".`);
    const toolNumber = toolNumbers.get(tool.id);
    if (!toolNumber) throw new Error(`Tool "${tool.id}" has no tool number.`);
    const rates = effectiveRates(source, tool, materialProfile);
    if (![rates.feedMmMin, rates.plungeMmMin, rates.spindleRpm].every((value) => Number.isFinite(value) && value > 0)) {
      throw new Error(`Operation "${source.id}" has invalid feed or spindle values.`);
    }
    comment(`OP: ${source.id} ${source.type}`);
    emit(`G0 Z${formatMm(safeZ)}`);
    if (currentToolId !== tool.id) {
      emit(isFanuc ? `T${toolNumber} M06` : `T${toolNumber} M6`);
      emit(`G43 H${toolNumber}`);
      currentToolId = tool.id;
    }
    emit(spindleOn(rates.spindleRpm));
    emit('M8');

    for (const pass of planOperation.passes) {
      if (pass.points.length === 0) continue;
      const first = pass.points[0];
      emit(`G0 Z${formatMm(safeZ)}`);
      emit(`G0 X${formatMm(first.x)} Y${formatMm(first.y)}`);
      emit(`G1 Z${formatMm(pass.zMm)} F${formatMm(rates.plungeMmMin)}`);
      for (let index = 1; index < pass.points.length; index += 1) {
        const point = pass.points[index];
        emit(`G1 X${formatMm(point.x)} Y${formatMm(point.y)} F${formatMm(rates.feedMmMin)}`);
      }
      if (pass.closed && pass.points.length > 1) {
        emit(`G1 X${formatMm(first.x)} Y${formatMm(first.y)} F${formatMm(rates.feedMmMin)}`);
      }
      emit(`G0 Z${formatMm(safeZ)}`);
    }
    for (const hole of planOperation.holes) {
      emit(`G0 Z${formatMm(safeZ)}`);
      emit(`G0 X${formatMm(hole.x)} Y${formatMm(hole.y)}`);
      emit(`G1 Z${formatMm(hole.depthMm)} F${formatMm(rates.plungeMmMin)}`);
      emit(`G0 Z${formatMm(safeZ)}`);
    }
    emit('M9');
    emit(stopSpindle);
  }
  emit('G49');
  emit('M30');
  raw('%');
  return `${lines.join('\n')}\n`;
}

export function renderSetupSheet(project: CamStudioProject, plan?: CamStudioPlan): string {
  const computedPlan = plan ?? planCamOperations(project);
  const machine = project.machine ?? createDefaultMachineProfile();
  const gate = computedPlan.machineValidation ?? failedMachineValidation();
  const material = computedPlan.material;
  const post = POSTS.find((item) => item.id === project.postId);
  const lines: string[] = [
    `# CAM Setup Sheet — ${project.name}`,
    '',
    'Generated by AeroForge CAM Studio (deterministic browser planner).',
    '',
    '## Stock',
    `- Size: ${formatMm(project.stock.widthMm)} × ${formatMm(project.stock.heightMm)} × ${formatMm(project.stock.thicknessMm)} mm`,
    `- Origin: X ${formatMm(project.stock.originXMm)}, Y ${formatMm(project.stock.originYMm)} mm`,
    '- Top surface: Z = 0 mm; cutting depths are negative.',
    `- Material: ${material.label} (${material.assumed ? 'NOT SPECIFIED — default assumption' : 'specified'})`,
    '',
    '## Machine / Post',
    `- Machine: ${machine.name} (${machine.axes} declared axes)`,
    `- Declared travel: X ±${formatMm(machine.travelXMm)}, Y ±${formatMm(machine.travelYMm)}, Z ±${formatMm(machine.travelZMm)} mm`,
    `- Declared max feed: ${formatMm(machine.maxFeedMmMin)} mm/min; max spindle: ${Math.round(machine.maxSpindleRpm)} rpm`,
    `- Declared clearance: ${formatMm(machine.clearanceMm)} mm; safe Z: ${formatMm(project.safeZMm)} mm`,
    `- Machine automatic tool change: ${machine.supportsToolChange ? 'declared supported' : 'not supported'}`,
    `- Post: ${project.postId}`,
    `- Post automatic tool change: ${post?.automaticToolChange ? 'supported by post' : 'not supported by post'}`,
    `- Post tool length offset: ${post?.supportsToolLengthOffset ? 'G43 H / G49 supported' : 'not supported; G-code export fails closed'}`,
    `- Work offset: ${project.workOffset}`,
    '',
    '## Machine limit gate',
    `- Gate result: ${gate.passed ? 'PASSED' : 'FAILED'}`,
  ];
  if (gate.checks.length === 0) {
    lines.push('- No machine gate checks available.');
  } else {
    for (const check of gate.checks) {
      lines.push(`- ${check.label}: ${check.passed ? 'PASS' : 'FAIL'} — ${check.detail}`);
    }
  }
  lines.push(
    '',
    '## Tools',
    '| Id | Name | Type | Diameter (mm) | Corner radius (mm) | Flutes | Feed (mm/min) | Plunge (mm/min) | Spindle (rpm) |',
    '| --- | --- | --- | --- | --- | --- | --- | --- | --- |',
  );
  for (const tool of project.tools) {
    lines.push(`| ${tool.id} | ${tool.name} | ${tool.type} | ${formatMm(tool.diameterMm)} | ${tool.cornerRadiusMm === undefined ? '—' : formatMm(tool.cornerRadiusMm)} | ${tool.flutes} | ${formatMm(tool.feedMmMin)} | ${formatMm(tool.plungeMmMin)} | ${Math.round(tool.spindleRpm)} |`);
  }
  lines.push('', '## Operations');
  if (project.operations.length === 0) {
    lines.push('- No operations configured.');
  } else {
    project.operations.forEach((operation, index) => {
      const planned = computedPlan.operations.find((item) => item.operationId === operation.id);
      const tool = project.tools.find((item) => item.id === operation.toolId);
      lines.push(
        `${index + 1}. **${operation.name}** (\`${operation.id}\`, ${operation.type}) — ${operation.enabled ? 'enabled' : 'disabled'}, tool \`${operation.toolId}\` (${tool?.type ?? 'unknown tool type'})`,
      );
      lines.push(`   - Depth: ${formatMm(operation.depthMm)} mm; stepdown: ${formatMm(operation.stepdownMm)} mm; stepover: ${formatMm(operation.stepoverPercent)}%`);
      if (planned) {
        lines.push(`   - Toolpath: ${planned.passes.length} pass(es), ${planned.holes.length} hole pass(es), cut length ${formatMm(planned.cutLengthMm)} mm, estimated ${formatMm(planned.estimatedTimeSec)} s`);
        for (const warning of planned.warnings) lines.push(`   - Warning: ${warning}`);
      } else if (operation.enabled) {
        lines.push('   - No toolpath generated.');
      }
    });
  }
  lines.push(
    '',
    '## Summary',
    `- Plan status: ${computedPlan.passed ? 'PASSED' : 'FAILED'}`,
    `- Machine limit gate: ${gate.passed ? 'PASSED' : 'FAILED'}`,
    `- Operations with toolpaths: ${computedPlan.operations.length}`,
    `- Estimated cut length: ${formatMm(computedPlan.estimatedCutLengthMm)} mm`,
    `- Estimated time: ${formatMm(computedPlan.estimatedTimeSec)} s`,
    '- Time estimate = cutting feed time + plunge time from Z0 + 5 s per enabled operation for tool changes and rapids.',
  );
  if (computedPlan.errors.length > 0) {
    lines.push('', '### Errors');
    for (const error of computedPlan.errors) lines.push(`- ${error}`);
  }
  if (computedPlan.warnings.length > 0) {
    lines.push('', '### Warnings');
    for (const warning of computedPlan.warnings) lines.push(`- ${warning}`);
  }
  lines.push(
    '',
    '> This is a deterministic starting CAM plan checked only against the declared machine profile limits above; it is not machine-certified and does not simulate holder collision. Verify tooling, work holding, feeds, speeds, and post-processor requirements before machining.',
    '',
  );
  return lines.join('\n');
}

export function simulateStockRemoval(project: CamStudioProject, plan?: CamStudioPlan, resolution = 60): StockSimulation {
  const validation = validateCamStudioProject(project);
  const requestedResolution = Number.isFinite(resolution) && resolution > 0 ? Math.round(resolution) : 60;
  let cols = Math.min(200, Math.max(8, requestedResolution));
  const validStock = validation.ok;
  const width = validStock ? validation.project.stock.widthMm : 0;
  const height = validStock ? validation.project.stock.heightMm : 0;
  let rows = validStock ? Math.max(1, Math.min(200, Math.round(cols * (height / width)))) : 1;
  while (validStock && cols * rows > 6000) {
    cols = Math.max(4, Math.floor(cols * 0.9));
    rows = Math.max(1, Math.min(200, Math.round(cols * (height / width))));
  }
  if (!validStock) {
    return {
      cols: 1, rows: 1, removedRatio: 0, gougeCount: 0, removedCells: [false], gridWidthMm: 0, gridHeightMm: 0,
      machineGatePassed: false, toolTypes: [],
    };
  }
  const computedPlan = plan ?? planCamOperations(project);
  const removedCells = new Array<boolean>(cols * rows).fill(false);
  const machineGatePassed = Boolean(computedPlan.machineValidation?.passed);
  const toolTypes = [...new Set(computedPlan.operations.map((operation) => validation.project.tools.find((tool) => tool.id === operation.toolId)?.type).filter((type): type is ToolType => type !== undefined))];
  if (computedPlan.operations.length === 0) {
    return {
      cols,
      rows,
      removedRatio: 0,
      gougeCount: 0,
      removedCells,
      gridWidthMm: width,
      gridHeightMm: height,
      machineGatePassed,
      toolTypes,
    };
  }
  const clean = validation.project;
  const minX = clean.stock.originXMm;
  const minY = clean.stock.originYMm;
  const maxX = minX + width;
  const maxY = minY + height;
  const thickness = clean.stock.thicknessMm;
  const cellW = width / cols;
  const cellH = height / rows;
  const sampleStep = Math.max(0.05, Math.min(cellW, cellH) * 0.45);
  const tolerance = 1e-6;
  const toolsById = new Map(clean.tools.map((tool) => [tool.id, tool]));
  let gougeCount = 0;

  const insideStock = (x: number, y: number): boolean => (
    x >= minX - tolerance && x <= maxX + tolerance && y >= minY - tolerance && y <= maxY + tolerance
  );

  const markDisc = (x: number, y: number, radius: number): void => {
    const minCol = Math.max(0, Math.floor((x - radius - minX) / cellW));
    const maxCol = Math.min(cols - 1, Math.floor((x + radius - minX) / cellW));
    const minRow = Math.max(0, Math.floor((y - radius - minY) / cellH));
    const maxRow = Math.min(rows - 1, Math.floor((y + radius - minY) / cellH));
    for (let row = minRow; row <= maxRow; row += 1) {
      const cy = minY + (row + 0.5) * cellH;
      for (let col = minCol; col <= maxCol; col += 1) {
        const cx = minX + (col + 0.5) * cellW;
        if (Math.hypot(cx - x, cy - y) <= radius + tolerance) {
          removedCells[row * cols + col] = true;
        }
      }
    }
  };

  const sampleSegment = (a: Point, b: Point, radius: number, zMm: number): void => {
    const length = Math.hypot(b.x - a.x, b.y - a.y);
    const samples = Math.max(1, Math.ceil(length / sampleStep));
    const belowStock = zMm < -thickness - tolerance;
    for (let index = 0; index <= samples; index += 1) {
      const t = index / samples;
      const x = a.x + (b.x - a.x) * t;
      const y = a.y + (b.y - a.y) * t;
      if (!insideStock(x, y) || belowStock) gougeCount += 1;
      if (insideStock(x, y)) markDisc(x, y, radius);
    }
  };

  for (const planOperation of computedPlan.operations) {
    const tool = toolsById.get(planOperation.toolId);
    if (!tool) continue;
    const radius = tool.diameterMm / 2;
    for (const pass of planOperation.passes) {
      if (pass.points.length === 0) continue;
      if (pass.points.length === 1) {
        sampleSegment(pass.points[0], pass.points[0], radius, pass.zMm);
        continue;
      }
      for (let index = 1; index < pass.points.length; index += 1) {
        sampleSegment(pass.points[index - 1], pass.points[index], radius, pass.zMm);
      }
      if (pass.closed) {
        sampleSegment(pass.points[pass.points.length - 1], pass.points[0], radius, pass.zMm);
      }
    }
    for (const hole of planOperation.holes) {
      if (!insideStock(hole.x, hole.y) || hole.depthMm < -thickness - tolerance) gougeCount += 1;
      if (insideStock(hole.x, hole.y)) markDisc(hole.x, hole.y, radius);
    }
  }

  const removedCount = removedCells.reduce((total, cell) => total + (cell ? 1 : 0), 0);
  return {
    cols,
    rows,
    removedRatio: removedCells.length > 0 ? roundMm(removedCount / removedCells.length, 6) : 0,
    gougeCount,
    removedCells,
    gridWidthMm: width,
    gridHeightMm: height,
    machineGatePassed,
    toolTypes,
  };
}

const CAM_OPERATION_COLORS: Record<CamOperationType, string> = {
  facing: '#00d4ff',
  profile: '#00ff88',
  pocket: '#ffaa00',
  drill: '#ff6b9a',
};

function validatedExportPlan(
  project: CamStudioProject,
  plan: CamStudioPlan | undefined,
): { clean: CamStudioProject; computedPlan: CamStudioPlan } {
  const validation = validateCamStudioProject(project);
  if (!validation.ok) throw new Error(`Invalid CAM studio project: ${validation.error}`);
  const clean = validation.project;
  const computedPlan = plan ?? planCamOperations(clean);
  if (computedPlan.schema !== CAM_STUDIO_PLAN_SCHEMA) throw new Error('CAM plan schema is invalid.');
  if (!computedPlan.passed || computedPlan.errors.length > 0) {
    throw new Error(`CAM plan has errors: ${computedPlan.errors.join('; ') || 'plan did not pass'}`);
  }
  if (!computedPlan.machineValidation || !computedPlan.machineValidation.passed) {
    throw new Error(`CAM machine limit gate failed: ${computedPlan.machineValidation?.errors.join('; ') || 'declared machine limits failed'}`);
  }
  if (computedPlan.operations.length === 0) throw new Error('CAM plan has no toolpaths to export.');
  const boundaryErrors = stockBoundaryErrors(clean, computedPlan.operations);
  if (boundaryErrors.length > 0) {
    throw new Error(`CAM plan has errors: ${boundaryErrors.join('; ')}`);
  }
  return { clean, computedPlan };
}

function exportBounds(clean: CamStudioProject, computedPlan: CamStudioPlan): {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
  padding: number;
} {
  const stock = clean.stock;
  let minX = stock.originXMm;
  let minY = stock.originYMm;
  let maxX = stock.originXMm + stock.widthMm;
  let maxY = stock.originYMm + stock.heightMm;
  if (computedPlan.bounds) {
    minX = Math.min(minX, computedPlan.bounds.minX);
    minY = Math.min(minY, computedPlan.bounds.minY);
    maxX = Math.max(maxX, computedPlan.bounds.maxX);
    maxY = Math.max(maxY, computedPlan.bounds.maxY);
  }
  const span = Math.max(maxX - minX, maxY - minY);
  const padding = Math.max(2, span * 0.05);
  return { minX, minY, maxX, maxY, padding };
}

function camSvgEscape(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function svgNumber(value: number): string {
  return roundMm(value, 4).toString();
}

function dxfPair(code: number, value: string | number): string {
  return `${code}\n${value}\n`;
}

function dxfNumber(value: number): string {
  return roundMm(value, 6).toString();
}

export function exportCamToolpathSvg(project: CamStudioProject, plan?: CamStudioPlan): string {
  const { clean, computedPlan } = validatedExportPlan(project, plan);
  const bounds = exportBounds(clean, computedPlan);
  const minX = bounds.minX - bounds.padding;
  const maxY = bounds.maxY + bounds.padding;
  const width = bounds.maxX - bounds.minX + bounds.padding * 2;
  const height = bounds.maxY - bounds.minY + bounds.padding * 2;
  const tx = (x: number): string => svgNumber(x - minX);
  const ty = (y: number): string => svgNumber(maxY - y);
  const stock = clean.stock;
  const toolsById = new Map(clean.tools.map((tool) => [tool.id, tool]));
  const gate = computedPlan.machineValidation;
  const lines: string[] = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    `<svg xmlns="http://www.w3.org/2000/svg" width="${svgNumber(width)}mm" height="${svgNumber(height)}mm" viewBox="0 0 ${svgNumber(width)} ${svgNumber(height)}">`,
    `  <title>${camSvgEscape(clean.name)} - toolpath preview</title>`,
    `  <desc>AeroForge CAM Studio toolpath preview. Units: mm. Declared machine: ${camSvgEscape(clean.machine.name)}. Machine limit gate: ${gate?.passed ? 'PASSED' : 'FAILED'}. Not certified; no holder-collision simulation.</desc>`,
    `  <rect x="0" y="0" width="${svgNumber(width)}" height="${svgNumber(height)}" fill="#050810" />`,
    `  <rect data-stock="true" x="${tx(stock.originXMm)}" y="${ty(stock.originYMm + stock.heightMm)}" width="${svgNumber(stock.widthMm)}" height="${svgNumber(stock.heightMm)}" fill="none" stroke="#5b6580" stroke-width="0.35" stroke-dasharray="2 1.2" />`,
  ];
  for (const operation of computedPlan.operations) {
    const tool = toolsById.get(operation.toolId);
    const radius = (tool?.diameterMm ?? 0) / 2;
    const color = CAM_OPERATION_COLORS[operation.type];
    lines.push(`  <g data-operation="${camSvgEscape(operation.operationId)}" data-type="${operation.type}" data-tool="${camSvgEscape(operation.toolId)}">`);
    for (const pass of operation.passes) {
      if (pass.points.length === 0) continue;
      const points = pass.closed && pass.points.length > 1 ? [...pass.points, pass.points[0]] : pass.points;
      lines.push(
        `    <polyline points="${points.map((point) => `${tx(point.x)},${ty(point.y)}`).join(' ')}" fill="none" stroke="${color}" stroke-width="0.35" stroke-linejoin="round" stroke-linecap="round" />`,
      );
    }
    for (const hole of operation.holes) {
      lines.push(
        `    <circle cx="${tx(hole.x)}" cy="${ty(hole.y)}" r="${svgNumber(radius)}" fill="none" stroke="${color}" stroke-width="0.35" />`,
      );
    }
    lines.push('  </g>');
  }
  lines.push('</svg>');
  return `${lines.join('\n')}\n`;
}

export function exportCamToolpathDxf(project: CamStudioProject, plan?: CamStudioPlan): string {
  const { clean, computedPlan } = validatedExportPlan(project, plan);
  const bounds = exportBounds(clean, computedPlan);
  const stock = clean.stock;
  const toolsById = new Map(clean.tools.map((tool) => [tool.id, tool]));
  const out: string[] = [
    dxfPair(0, 'SECTION'), dxfPair(2, 'HEADER'),
    dxfPair(9, '$ACADVER'), dxfPair(1, 'AC1009'),
    dxfPair(9, '$DWGCODEPAGE'), dxfPair(3, 'ANSI_1252'),
    dxfPair(9, '$INSUNITS'), dxfPair(70, 4),
    dxfPair(9, '$MEASUREMENT'), dxfPair(70, 1),
    dxfPair(9, '$EXTMIN'), dxfPair(10, dxfNumber(bounds.minX)), dxfPair(20, dxfNumber(bounds.minY)), dxfPair(30, 0),
    dxfPair(9, '$EXTMAX'), dxfPair(10, dxfNumber(bounds.maxX)), dxfPair(20, dxfNumber(bounds.maxY)), dxfPair(30, 0),
    dxfPair(0, 'ENDSEC'),
    dxfPair(0, 'SECTION'), dxfPair(2, 'TABLES'),
    dxfPair(0, 'TABLE'), dxfPair(2, 'LAYER'), dxfPair(70, 3),
  ];
  for (const [name, color] of [['STOCK', 8], ['TOOLPATH', 3], ['HOLES', 1]] as const) {
    out.push(
      dxfPair(0, 'LAYER'), dxfPair(2, name), dxfPair(70, 0), dxfPair(62, color), dxfPair(6, 'CONTINUOUS'),
    );
  }
  out.push(dxfPair(0, 'ENDTAB'), dxfPair(0, 'ENDSEC'), dxfPair(0, 'SECTION'), dxfPair(2, 'ENTITIES'));
  const line = (layer: string, x1: number, y1: number, x2: number, y2: number): void => {
    out.push(
      dxfPair(0, 'LINE'), dxfPair(8, layer),
      dxfPair(10, dxfNumber(x1)), dxfPair(20, dxfNumber(y1)), dxfPair(30, 0),
      dxfPair(11, dxfNumber(x2)), dxfPair(21, dxfNumber(y2)), dxfPair(31, 0),
    );
  };
  const stockX0 = stock.originXMm;
  const stockY0 = stock.originYMm;
  const stockX1 = stockX0 + stock.widthMm;
  const stockY1 = stockY0 + stock.heightMm;
  line('STOCK', stockX0, stockY0, stockX1, stockY0);
  line('STOCK', stockX1, stockY0, stockX1, stockY1);
  line('STOCK', stockX1, stockY1, stockX0, stockY1);
  line('STOCK', stockX0, stockY1, stockX0, stockY0);
  for (const operation of computedPlan.operations) {
    const tool = toolsById.get(operation.toolId);
    for (const pass of operation.passes) {
      for (let index = 1; index < pass.points.length; index += 1) {
        line('TOOLPATH', pass.points[index - 1].x, pass.points[index - 1].y, pass.points[index].x, pass.points[index].y);
      }
      if (pass.closed && pass.points.length > 1) {
        const first = pass.points[0];
        const last = pass.points[pass.points.length - 1];
        line('TOOLPATH', last.x, last.y, first.x, first.y);
      }
    }
    if (tool) {
      for (const hole of operation.holes) {
        out.push(
          dxfPair(0, 'CIRCLE'), dxfPair(8, 'HOLES'),
          dxfPair(10, dxfNumber(hole.x)), dxfPair(20, dxfNumber(hole.y)), dxfPair(30, 0),
          dxfPair(40, dxfNumber(tool.diameterMm / 2)),
        );
      }
    }
  }
  out.push(dxfPair(0, 'ENDSEC'), dxfPair(0, 'EOF'));
  return out.join('');
}
