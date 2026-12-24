// Typed request builders and validation for the advanced CAD/CAM templates.
//
// These helpers mirror the server-side `aeroforge.cad-request.v1` contract for
// `general-3d`, `step-import-3d`, and `assembly-3d`, plus the required
// advanced CAM process, process parameters, and machine profile. The server
// remains authoritative; this is a fast client-side feedback layer.

import { JOB_CONTRACT_VERSION, type RegisteredEngineJobV1 } from './jobContract';

export const CAD_REQUEST_SCHEMA_ID = 'aeroforge.cad-request.v1' as const;
export const MAX_STEP_BYTES = 2_000_000;

export const ADVANCED_CAD_TEMPLATES = [
  'general-3d',
  'step-import-3d',
  'assembly-3d',
] as const;

export type AdvancedCadTemplate = (typeof ADVANCED_CAD_TEMPLATES)[number];

export const ADVANCED_CAM_PROCESSES = [
  'turning',
  'surface_3d',
  'indexed_4_axis',
  'indexed_5_axis',
  'contour_5_axis',
] as const;

export type AdvancedCamProcess = (typeof ADVANCED_CAM_PROCESSES)[number];

export interface MachineProfileInput {
  name: string;
  axes: number;
  max_travel_mm: { x: number; y: number; z: number };
  max_feed_mm_min: number;
  max_spindle_rpm: number;
  supports_tool_change: boolean;
  max_a_deg?: number | null;
  max_c_deg?: number | null;
  min_clearance_mm?: number;
  max_tool_length_mm?: number | null;
  max_rotary_speed_deg_min?: number | null;
}

export interface AdvancedCamInput {
  process: AdvancedCamProcess;
  processParameters: Record<string, unknown>;
  machine: Record<string, unknown>;
}

export const DRAWING_SHEET_SIZES = ['A0', 'A1', 'A2', 'A3', 'A4'] as const;
export type DrawingSheetSize = (typeof DRAWING_SHEET_SIZES)[number];

export interface DrawingConfigInput {
  title?: string;
  drawing_number?: string;
  revision?: string;
  material?: string;
  project?: string;
  approved_by?: string;
  notes?: string;
  sheet_size?: DrawingSheetSize;
}

export type DrawingConfigWire = DrawingConfigInput;

export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function isAdvancedCadTemplate(value: string): value is AdvancedCadTemplate {
  return (ADVANCED_CAD_TEMPLATES as readonly string[]).includes(value);
}

export function parseJsonObject(text: string, label = 'JSON'): Record<string, unknown> {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch (error) {
    throw new Error(`${label} is not valid JSON: ${error instanceof Error ? error.message : String(error)}`);
  }
  if (!isPlainObject(parsed)) {
    throw new Error(`${label} must be a JSON object.`);
  }
  return parsed;
}

const FINITE = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value);

const POSITIVE = (value: unknown): value is number => FINITE(value) && value > 0;

const MAX_LINEAR_MM = 1_000_000;
const MAX_FEED = 1_000_000;
const MAX_SPINDLE_RPM = 1_000_000;
const MAX_ROTARY_DEG = 360_000;
const MAX_ROTARY_SPEED_DEG_MIN = 1_000_000;
const MAX_SURFACE_GRID = 200;
const MAX_SURFACE_SAMPLES = 50_000;
const MAX_TURNING_POINTS = 200;
const MAX_HOLES = 200;
const MAX_CONTOUR_POINTS = 500;
const MAX_ASSEMBLY_MATES = 24;
const MIN_DIMENSION_M = 0.0001;
const MAX_DIMENSION_M = 10;
const MAX_TRANSLATE_M = 20;
const MAX_ANGLE_DEG = 360;
const MAX_LOFT_SECTIONS = 8;
const MAX_SWEEP_PATH_POINTS = 24;
const MAX_PATTERN_COUNT = 24;
const MAX_POLYGON_POINTS = 64;

function positiveProblem(value: unknown, label: string, maximum = MAX_LINEAR_MM): string | null {
  if (!POSITIVE(value)) return `${label} must be a positive finite number.`;
  if (value > maximum) return `${label} must be at most ${maximum}.`;
  return null;
}

function numberRangeProblem(
  value: unknown,
  label: string,
  low: number,
  high: number,
  lowInclusive = true,
): string | null {
  if (!FINITE(value)) return `${label} must be a finite number.`;
  if (lowInclusive ? value < low : value <= low) {
    return `${label} must be ${lowInclusive ? 'at least' : 'greater than'} ${low}.`;
  }
  if (value > high) return `${label} must be at most ${high}.`;
  return null;
}

function dimensionProblem(value: unknown, label: string): string | null {
  return numberRangeProblem(value, label, MIN_DIMENSION_M, MAX_DIMENSION_M);
}

function keysProblem(
  value: Record<string, unknown>,
  label: string,
  required: readonly string[],
  optional: readonly string[] = [],
): string | null {
  const allowed = new Set([...required, ...optional]);
  const extra = Object.keys(value).filter((key) => !allowed.has(key));
  if (extra.length > 0) return `${label} has unexpected fields: ${extra.sort().join(', ')}.`;
  const missing = required.filter((key) => !(key in value));
  if (missing.length > 0) return `${label} is missing required fields: ${missing.join(', ')}.`;
  return null;
}

function safeNameProblem(
  value: unknown,
  label: string,
  maxLength: number,
  allowDot = false,
): string | null {
  if (typeof value !== 'string' || value.length === 0 || value !== value.trim()) {
    return `${label} must be a non-empty name without leading or trailing spaces.`;
  }
  const pattern = allowDot ? /^[A-Za-z0-9][A-Za-z0-9 ._-]*$/ : /^[A-Za-z0-9][A-Za-z0-9 _-]*$/;
  if (value.length > maxLength || !pattern.test(value) || value.includes('..')) {
    return `${label} must use letters, digits, spaces, ${allowDot ? 'dots, ' : ''}underscores, or hyphens and be at most ${maxLength} characters.`;
  }
  return null;
}

/** Return an error message, or null when the machine profile fits the server contract. */
export function validateMachineProfile(value: unknown): string | null {
  if (!isPlainObject(value)) return 'Machine profile must be a JSON object.';
  const allowed = new Set([
    'name',
    'axes',
    'max_travel_mm',
    'max_feed_mm_min',
    'max_spindle_rpm',
    'supports_tool_change',
    'max_a_deg',
    'max_c_deg',
    'min_clearance_mm',
    'max_tool_length_mm',
    'max_rotary_speed_deg_min',
  ]);
  const extra = Object.keys(value).filter((key) => !allowed.has(key));
  if (extra.length > 0) return `Machine profile has unexpected fields: ${extra.join(', ')}.`;

  const nameProblem = safeNameProblem(value.name, 'Machine profile name', 64, true);
  if (nameProblem) return nameProblem;

  if (typeof value.axes !== 'number' || !Number.isInteger(value.axes) || value.axes < 3 || value.axes > 5) {
    return 'Machine axes must be a whole number between 3 and 5.';
  }
  if (!isPlainObject(value.max_travel_mm)) return 'Machine max_travel_mm must be a JSON object.';
  const travelKeys = Object.keys(value.max_travel_mm);
  if (travelKeys.some((key) => !['x', 'y', 'z'].includes(key)) || travelKeys.length !== 3) {
    return 'Machine max_travel_mm must contain only x, y, and z.';
  }
  for (const axis of ['x', 'y', 'z'] as const) {
    const problem = positiveProblem(value.max_travel_mm[axis], `Machine max_travel_mm.${axis}`);
    if (problem) return problem;
  }
  const feedProblem = positiveProblem(value.max_feed_mm_min, 'Machine max_feed_mm_min');
  if (feedProblem) return feedProblem;
  const spindleProblem = positiveProblem(value.max_spindle_rpm, 'Machine max_spindle_rpm');
  if (spindleProblem) return spindleProblem;
  if (typeof value.supports_tool_change !== 'boolean') {
    return 'Machine supports_tool_change must be true or false.';
  }
  if (value.max_a_deg !== undefined && value.max_a_deg !== null) {
    const problem = positiveProblem(value.max_a_deg, 'Machine max_a_deg', MAX_ROTARY_DEG);
    if (problem) return problem;
  }
  if (value.max_c_deg !== undefined && value.max_c_deg !== null) {
    const problem = positiveProblem(value.max_c_deg, 'Machine max_c_deg', MAX_ROTARY_DEG);
    if (problem) return problem;
  }
  if (value.min_clearance_mm !== undefined) {
    const problem = positiveProblem(value.min_clearance_mm, 'Machine min_clearance_mm');
    if (problem) return problem;
  }
  if (value.max_tool_length_mm !== undefined && value.max_tool_length_mm !== null) {
    const problem = positiveProblem(value.max_tool_length_mm, 'Machine max_tool_length_mm');
    if (problem) return problem;
  }
  if (value.max_rotary_speed_deg_min !== undefined && value.max_rotary_speed_deg_min !== null) {
    const problem = positiveProblem(
      value.max_rotary_speed_deg_min,
      'Machine max_rotary_speed_deg_min',
      MAX_ROTARY_SPEED_DEG_MIN,
    );
    if (problem) return problem;
  }
  return null;
}

const DRAWING_FIELD_RULES: Array<{
  key: Exclude<keyof DrawingConfigInput, 'sheet_size'>;
  label: string;
  maxLength: number;
  pattern?: RegExp;
}> = [
  { key: 'title', label: 'Drawing title', maxLength: 80 },
  {
    key: 'drawing_number',
    label: 'Drawing number',
    maxLength: 32,
    pattern: /^[A-Za-z0-9][A-Za-z0-9._/-]*$/,
  },
  { key: 'revision', label: 'Drawing revision', maxLength: 8, pattern: /^[A-Za-z0-9]+$/ },
  { key: 'material', label: 'Drawing material', maxLength: 40 },
  { key: 'project', label: 'Drawing project', maxLength: 40 },
  { key: 'approved_by', label: 'Drawing approved by', maxLength: 40 },
  { key: 'notes', label: 'Drawing notes', maxLength: 80 },
];

function printableAsciiProblem(text: string): string | null {
  for (let index = 0; index < text.length; index += 1) {
    const code = text.charCodeAt(index);
    if (code < 32 || code === 127) return 'control characters';
    if (code > 126) return 'printable ASCII';
  }
  return null;
}

/** Return an error message, or null when the drawing settings fit the server contract. */
export function validateDrawingConfig(value: unknown): string | null {
  if (value === undefined) return null;
  if (!isPlainObject(value)) return 'Drawing settings must be a JSON object.';
  const allowed = new Set([
    'title',
    'drawing_number',
    'revision',
    'material',
    'project',
    'approved_by',
    'notes',
    'sheet_size',
  ]);
  const extra = Object.keys(value).filter((key) => !allowed.has(key));
  if (extra.length > 0) return `Drawing settings have unexpected fields: ${extra.join(', ')}.`;
  for (const rule of DRAWING_FIELD_RULES) {
    const field = value[rule.key];
    if (field === undefined) continue;
    if (typeof field !== 'string') return `${rule.label} must be a string.`;
    if (field.length === 0 || field !== field.trim()) {
      return `${rule.label} must be non-empty without leading or trailing spaces.`;
    }
    if (field.length > rule.maxLength) {
      return `${rule.label} must be at most ${rule.maxLength} characters.`;
    }
    const asciiProblem = printableAsciiProblem(field);
    if (asciiProblem === 'control characters') {
      return `${rule.label} must not contain control characters.`;
    }
    if (asciiProblem) return `${rule.label} must contain printable ASCII characters only.`;
    if (rule.pattern && (!rule.pattern.test(field) || field.includes('..'))) {
      return `${rule.label} contains unsupported characters.`;
    }
  }
  if (value.sheet_size !== undefined) {
    if (typeof value.sheet_size !== 'string' || !(DRAWING_SHEET_SIZES as readonly string[]).includes(value.sheet_size)) {
      return 'Drawing sheet_size must be A0, A1, A2, A3, or A4.';
    }
  }
  return null;
}

/** Validate and convert optional drawing settings to the wire shape. */
export function buildDrawingConfig(value?: DrawingConfigInput | null): DrawingConfigWire | undefined {
  if (value === undefined) return undefined;
  if (value === null) throw new Error('Drawing settings must be a JSON object.');
  const problem = validateDrawingConfig(value);
  if (problem) throw new Error(problem);
  const config: DrawingConfigWire = {};
  if (value.title !== undefined) config.title = value.title;
  if (value.drawing_number !== undefined) config.drawing_number = value.drawing_number;
  if (value.revision !== undefined) config.revision = value.revision;
  if (value.material !== undefined) config.material = value.material;
  if (value.project !== undefined) config.project = value.project;
  if (value.approved_by !== undefined) config.approved_by = value.approved_by;
  if (value.notes !== undefined) config.notes = value.notes;
  if (value.sheet_size !== undefined) config.sheet_size = value.sheet_size;
  return Object.keys(config).length > 0 ? config : undefined;
}

export function validateStepBase64(value: unknown): string | null {
  if (typeof value !== 'string' || value.trim().length === 0) {
    return 'STEP data is required. Upload a STEP file or paste base64 STEP data.';
  }
  const clean = value.replace(/\s+/g, '');
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(clean) || clean.length % 4 !== 0) {
    return 'STEP data must be valid base64.';
  }
  const padding = clean.endsWith('==') ? 2 : clean.endsWith('=') ? 1 : 0;
  const decodedBytes = (clean.length / 4) * 3 - padding;
  if (decodedBytes <= 0) return 'STEP data is empty.';
  if (decodedBytes > MAX_STEP_BYTES) {
    return `STEP data must be at most ${MAX_STEP_BYTES} bytes after decoding.`;
  }
  const bytes = base64ToBytes(clean);
  const contentProblem = validateStepContent(bytes, 'STEP data');
  if (contentProblem) return contentProblem;
  return null;
}

function normalizeStepBase64(value: unknown): string {
  const problem = validateStepBase64(value);
  if (problem) throw new Error(problem);
  return (value as string).replace(/\s+/g, '');
}

function asciiBytesEqual(bytes: Uint8Array, offset: number, text: string): boolean {
  if (offset + text.length > bytes.length) return false;
  for (let index = 0; index < text.length; index += 1) {
    if (bytes[offset + index] !== text.charCodeAt(index)) return false;
  }
  return true;
}

function isAsciiWhitespace(byte: number): boolean {
  return byte === 0x20 || (byte >= 0x09 && byte <= 0x0d);
}

function validateStepContent(bytes: Uint8Array, label: string): string | null {
  if (bytes.length === 0) return `${label} is empty.`;
  if (bytes.length > MAX_STEP_BYTES) {
    return `${label} must be at most ${MAX_STEP_BYTES} bytes.`;
  }
  for (let index = 0; index < bytes.length; index += 1) {
    if (bytes[index] === 0) return `${label} contains NUL bytes.`;
  }
  const hasBom = bytes.length >= 3 && bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
  let start = hasBom ? 3 : 0;
  while (start < bytes.length && isAsciiWhitespace(bytes[start])) start += 1;
  if (!asciiBytesEqual(bytes, start, 'ISO-10303-21;')) {
    return `${label} does not start with an ISO-10303-21 STEP header.`;
  }
  const tailStart = Math.max(0, bytes.length - 4096);
  let foundTerminator = false;
  for (let offset = tailStart; offset <= bytes.length - 14; offset += 1) {
    if (asciiBytesEqual(bytes, offset, 'END-ISO-10303-21;')) {
      foundTerminator = true;
      break;
    }
  }
  if (!foundTerminator) {
    return `${label} is missing the END-ISO-10303-21 terminator.`;
  }
  return null;
}

export function validateStepBytes(bytes: Uint8Array): string | null {
  if (bytes.length === 0) return 'STEP file is empty.';
  if (bytes.length > MAX_STEP_BYTES) {
    return `STEP file must be at most ${MAX_STEP_BYTES} bytes.`;
  }
  const problem = validateStepContent(bytes, 'STEP file');
  return problem;
}

const BASE64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function base64ToBytes(clean: string): Uint8Array {
  const padding = clean.endsWith('==') ? 2 : clean.endsWith('=') ? 1 : 0;
  const bytes = new Uint8Array((clean.length / 4) * 3 - padding);
  let output = 0;
  for (let index = 0; index < clean.length; index += 4) {
    const c0 = BASE64_ALPHABET.indexOf(clean[index]);
    const c1 = BASE64_ALPHABET.indexOf(clean[index + 1]);
    const c2 = clean[index + 2] === '=' ? 0 : BASE64_ALPHABET.indexOf(clean[index + 2]);
    const c3 = clean[index + 3] === '=' ? 0 : BASE64_ALPHABET.indexOf(clean[index + 3]);
    const triple = (c0 << 18) | (c1 << 12) | (c2 << 6) | c3;
    if (output < bytes.length) bytes[output++] = (triple >> 16) & 0xff;
    if (output < bytes.length) bytes[output++] = (triple >> 8) & 0xff;
    if (output < bytes.length) bytes[output++] = triple & 0xff;
  }
  return bytes;
}

export function bytesToBase64(bytes: Uint8Array): string {
  let result = '';
  for (let index = 0; index < bytes.length; index += 3) {
    const byte0 = bytes[index];
    const byte1 = index + 1 < bytes.length ? bytes[index + 1] : 0;
    const byte2 = index + 2 < bytes.length ? bytes[index + 2] : 0;
    const triple = (byte0 << 16) | (byte1 << 8) | byte2;
    result += BASE64_ALPHABET[(triple >> 18) & 63];
    result += BASE64_ALPHABET[(triple >> 12) & 63];
    result += index + 1 < bytes.length ? BASE64_ALPHABET[(triple >> 6) & 63] : '=';
    result += index + 2 < bytes.length ? BASE64_ALPHABET[triple & 63] : '=';
  }
  return result;
}

const BASE_FEATURE_TYPES = ['box', 'cylinder', 'sphere', 'cone', 'extrude', 'revolve', 'sweep', 'loft', 'torus'];
const ALL_FEATURE_TYPES = [
  ...BASE_FEATURE_TYPES,
  'hole',
  'fillet',
  'chamfer',
  'shell',
  'mirror',
  'linear_pattern',
  'circular_pattern',
  'boolean',
  'translate',
  'rotate',
];

function vector3Problem(
  value: unknown,
  label: string,
  low: number,
  high: number,
): string | null {
  if (!Array.isArray(value) || value.length !== 3) {
    return `${label} must be a list of three finite numbers.`;
  }
  for (const [index, component] of value.entries()) {
    const problem = numberRangeProblem(component, `${label}[${index}]`, low, high);
    if (problem) return problem;
  }
  return null;
}

function cross2(origin: number[], first: number[], second: number[]): number {
  return (first[0] - origin[0]) * (second[1] - origin[1]) - (first[1] - origin[1]) * (second[0] - origin[0]);
}

function polygonProblem(value: unknown, label: string, low = -MAX_DIMENSION_M, high = MAX_DIMENSION_M): string | null {
  if (!Array.isArray(value) || value.length < 3 || value.length > MAX_POLYGON_POINTS) {
    return `${label} must contain 3 to ${MAX_POLYGON_POINTS} points.`;
  }
  const points: number[][] = [];
  for (const [index, point] of value.entries()) {
    if (!Array.isArray(point) || point.length !== 2) return `${label}[${index}] must be [x, y].`;
    for (const [axis, coordinate] of point.entries()) {
      const problem = numberRangeProblem(coordinate, `${label}[${index}][${axis}]`, low, high);
      if (problem) return problem;
    }
    points.push([point[0] as number, point[1] as number]);
  }
  for (let first = 0; first < points.length; first += 1) {
    for (let second = first + 1; second < points.length; second += 1) {
      const dx = points[first][0] - points[second][0];
      const dy = points[first][1] - points[second][1];
      if (Math.hypot(dx, dy) <= 1e-12) return `${label} must not contain repeated points.`;
    }
  }
  let areaTwice = 0;
  for (let index = 0; index < points.length; index += 1) {
    const point = points[index];
    const next = points[(index + 1) % points.length];
    areaTwice += point[0] * next[1] - next[0] * point[1];
  }
  if (Math.abs(areaTwice) < 1e-12) return `${label} must enclose a non-zero area.`;
  const onSegment = (start: number[], end: number[], point: number[]): boolean =>
    Math.abs(cross2(start, end, point)) <= 1e-12 &&
    Math.min(start[0], end[0]) - 1e-12 <= point[0] &&
    point[0] <= Math.max(start[0], end[0]) + 1e-12 &&
    Math.min(start[1], end[1]) - 1e-12 <= point[1] &&
    point[1] <= Math.max(start[1], end[1]) + 1e-12;
  const count = points.length;
  for (let first = 0; first < count; first += 1) {
    const a = points[first];
    const b = points[(first + 1) % count];
    for (let second = first + 1; second < count; second += 1) {
      if (second === first || (second + 1) % count === first || (first + 1) % count === second) continue;
      const c = points[second];
      const d = points[(second + 1) % count];
      const abC = cross2(a, b, c);
      const abD = cross2(a, b, d);
      const cdA = cross2(c, d, a);
      const cdB = cross2(c, d, b);
      const proper =
        ((abC > 1e-12 && abD < -1e-12) || (abC < -1e-12 && abD > 1e-12)) &&
        ((cdA > 1e-12 && cdB < -1e-12) || (cdA < -1e-12 && cdB > 1e-12));
      const touching =
        (Math.abs(abC) <= 1e-12 && onSegment(a, b, c)) ||
        (Math.abs(abD) <= 1e-12 && onSegment(a, b, d)) ||
        (Math.abs(cdA) <= 1e-12 && onSegment(c, d, a)) ||
        (Math.abs(cdB) <= 1e-12 && onSegment(c, d, b));
      if (proper || touching) return `${label} must be a simple non-self-intersecting polygon.`;
    }
  }
  return null;
}

function optionalTransformProblem(raw: Record<string, unknown>, context: string): string | null {
  if ('translate_m' in raw) {
    const problem = vector3Problem(raw.translate_m, `${context}.translate_m`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
    if (problem) return problem;
  }
  if ('rotate_deg' in raw) {
    const problem = vector3Problem(raw.rotate_deg, `${context}.rotate_deg`, -MAX_ANGLE_DEG, MAX_ANGLE_DEG);
    if (problem) return problem;
  }
  return null;
}

function wholeRangeProblem(value: unknown, label: string, low: number, high: number): string | null {
  if (!FINITE(value) || !Number.isInteger(value)) return `${label} must be a whole number.`;
  if (value < low || value > high) return `${label} is outside the allowed range [${low}, ${high}].`;
  return null;
}

function profileShapeProblem(value: unknown, label: string): string | null {
  if (!isPlainObject(value)) return `${label} must be a JSON object.`;
  if (value.shape === 'circle') {
    const keys = keysProblem(value, label, ['shape', 'radius_m']);
    if (keys) return keys;
    return dimensionProblem(value.radius_m, `${label}.radius_m`);
  }
  if (value.shape === 'rectangle') {
    const keys = keysProblem(value, label, ['shape', 'width_m', 'height_m']);
    if (keys) return keys;
    return dimensionProblem(value.width_m, `${label}.width_m`) ?? dimensionProblem(value.height_m, `${label}.height_m`);
  }
  if (value.shape === 'polygon') {
    const keys = keysProblem(value, label, ['shape', 'points_m']);
    if (keys) return keys;
    return polygonProblem(value.points_m, `${label}.points_m`);
  }
  return `${label}.shape must be circle, rectangle, or polygon.`;
}

function baseFeatureProblem(feature: unknown, context: string): string | null {
  if (!isPlainObject(feature)) return `${context} must be a JSON object.`;
  const type = feature.type;
  if (typeof type !== 'string' || !BASE_FEATURE_TYPES.includes(type)) {
    return `${context}: base primitive type must be one of ${BASE_FEATURE_TYPES.join(', ')}.`;
  }
  if (type === 'box') {
    const keys = keysProblem(feature, context, ['type', 'length_m', 'width_m', 'height_m'], ['translate_m', 'rotate_deg']);
    if (keys) return keys;
    for (const key of ['length_m', 'width_m', 'height_m']) {
      const problem = dimensionProblem(feature[key], `${context}.${key}`);
      if (problem) return problem;
    }
    return optionalTransformProblem(feature, context);
  }
  if (type === 'cylinder') {
    const keys = keysProblem(feature, context, ['type', 'radius_m', 'height_m'], ['translate_m', 'rotate_deg']);
    if (keys) return keys;
    return (
      dimensionProblem(feature.radius_m, `${context}.radius_m`) ??
      dimensionProblem(feature.height_m, `${context}.height_m`) ??
      optionalTransformProblem(feature, context)
    );
  }
  if (type === 'sphere') {
    const keys = keysProblem(feature, context, ['type', 'radius_m'], ['translate_m', 'rotate_deg']);
    if (keys) return keys;
    return dimensionProblem(feature.radius_m, `${context}.radius_m`) ?? optionalTransformProblem(feature, context);
  }
  if (type === 'cone') {
    const keys = keysProblem(feature, context, ['type', 'bottom_radius_m', 'top_radius_m', 'height_m'], ['translate_m', 'rotate_deg']);
    if (keys) return keys;
    const bottom = dimensionProblem(feature.bottom_radius_m, `${context}.bottom_radius_m`);
    if (bottom) return bottom;
    const top = numberRangeProblem(feature.top_radius_m, `${context}.top_radius_m`, 0, MAX_DIMENSION_M);
    if (top) return top;
    if (Math.abs((feature.bottom_radius_m as number) - (feature.top_radius_m as number)) < 1e-12) {
      return `${context}: cone radii must differ.`;
    }
    return dimensionProblem(feature.height_m, `${context}.height_m`) ?? optionalTransformProblem(feature, context);
  }
  if (type === 'extrude') {
    const shape = feature.shape;
    if (shape === 'rectangle') {
      const keys = keysProblem(feature, context, ['type', 'shape', 'height_m', 'width_m', 'depth_m'], ['translate_m', 'rotate_deg']);
      if (keys) return keys;
      for (const key of ['height_m', 'width_m', 'depth_m']) {
        const problem = dimensionProblem(feature[key], `${context}.${key}`);
        if (problem) return problem;
      }
    } else if (shape === 'circle') {
      const keys = keysProblem(feature, context, ['type', 'shape', 'height_m', 'radius_m'], ['translate_m', 'rotate_deg']);
      if (keys) return keys;
      const problem = dimensionProblem(feature.height_m, `${context}.height_m`) ?? dimensionProblem(feature.radius_m, `${context}.radius_m`);
      if (problem) return problem;
    } else if (shape === 'polygon') {
      const keys = keysProblem(feature, context, ['type', 'shape', 'height_m', 'points_m'], ['translate_m', 'rotate_deg']);
      if (keys) return keys;
      const problem = dimensionProblem(feature.height_m, `${context}.height_m`) ?? polygonProblem(feature.points_m, `${context}.points_m`);
      if (problem) return problem;
    } else {
      return `${context}: extrude shape must be rectangle, circle, or polygon.`;
    }
    return optionalTransformProblem(feature, context);
  }
  if (type === 'revolve') {
    const keys = keysProblem(feature, context, ['type', 'points_m', 'angle_deg'], ['translate_m', 'rotate_deg']);
    if (keys) return keys;
    if (!Array.isArray(feature.points_m) || feature.points_m.length < 3 || feature.points_m.length > MAX_POLYGON_POINTS) {
      return `${context}.points_m must contain 3 to ${MAX_POLYGON_POINTS} [radius_m, axial_m] points.`;
    }
    const points: number[][] = [];
    for (const [index, point] of feature.points_m.entries()) {
      if (!Array.isArray(point) || point.length !== 2) return `${context}.points_m[${index}] must be [radius_m, axial_m].`;
      const radius = numberRangeProblem(point[0], `${context}.points_m[${index}][0]`, 0, MAX_DIMENSION_M);
      if (radius) return radius;
      const axial = numberRangeProblem(point[1], `${context}.points_m[${index}][1]`, -MAX_DIMENSION_M, MAX_DIMENSION_M);
      if (axial) return axial;
      points.push([point[0] as number, point[1] as number]);
    }
    let areaTwice = 0;
    for (let index = 0; index < points.length; index += 1) {
      const point = points[index];
      const next = points[(index + 1) % points.length];
      areaTwice += point[0] * next[1] - next[0] * point[1];
    }
    if (Math.abs(areaTwice) < 1e-12) return `${context}.points_m must enclose a non-zero area.`;
    const angle = numberRangeProblem(feature.angle_deg, `${context}.angle_deg`, 0, MAX_ANGLE_DEG, false);
    if (angle) return angle;
    return optionalTransformProblem(feature, context);
  }
  if (type === 'sweep') {
    const keys = keysProblem(feature, context, ['type', 'path_m', 'profile'], ['transition', 'translate_m', 'rotate_deg']);
    if (keys) return keys;
    if (!Array.isArray(feature.path_m) || feature.path_m.length < 2 || feature.path_m.length > MAX_SWEEP_PATH_POINTS) {
      return `${context}.path_m must contain 2 to ${MAX_SWEEP_PATH_POINTS} [x_m, y_m, z_m] points.`;
    }
    const path: number[][] = [];
    for (const [index, point] of feature.path_m.entries()) {
      const problem = vector3Problem(point, `${context}.path_m[${index}]`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
      if (problem) return problem;
      path.push(point as number[]);
    }
    for (let index = 1; index < path.length; index += 1) {
      const distance = Math.hypot(
        path[index][0] - path[index - 1][0],
        path[index][1] - path[index - 1][1],
        path[index][2] - path[index - 1][2],
      );
      if (distance <= 1e-9) return `${context}.path_m must not contain repeated consecutive points.`;
    }
    const transition = feature.transition ?? 'right';
    if (transition !== 'right' && transition !== 'transformed') {
      return `${context}.transition must be one of right, transformed.`;
    }
    const profileProblem = profileShapeProblem(feature.profile, `${context}.profile`);
    if (profileProblem) return profileProblem;
    return optionalTransformProblem(feature, context);
  }
  if (type === 'loft') {
    const keys = keysProblem(feature, context, ['type', 'sections'], ['ruled', 'translate_m', 'rotate_deg']);
    if (keys) return keys;
    if (!Array.isArray(feature.sections) || feature.sections.length < 2 || feature.sections.length > MAX_LOFT_SECTIONS) {
      return `${context}.sections must contain 2 to ${MAX_LOFT_SECTIONS} sections.`;
    }
    const zValues: number[] = [];
    for (const [index, section] of feature.sections.entries()) {
      const label = `${context}.sections[${index}]`;
      if (!isPlainObject(section)) return `${label} must be a JSON object.`;
      if (section.shape === 'circle') {
        const sectionKeys = keysProblem(section, label, ['shape', 'z_m', 'radius_m']);
        if (sectionKeys) return sectionKeys;
        const problem = dimensionProblem(section.radius_m, `${label}.radius_m`);
        if (problem) return problem;
      } else if (section.shape === 'rectangle') {
        const sectionKeys = keysProblem(section, label, ['shape', 'z_m', 'width_m', 'height_m']);
        if (sectionKeys) return sectionKeys;
        const problem = dimensionProblem(section.width_m, `${label}.width_m`) ?? dimensionProblem(section.height_m, `${label}.height_m`);
        if (problem) return problem;
      } else if (section.shape === 'polygon') {
        const sectionKeys = keysProblem(section, label, ['shape', 'z_m', 'points_m']);
        if (sectionKeys) return sectionKeys;
        const problem = polygonProblem(section.points_m, `${label}.points_m`);
        if (problem) return problem;
      } else {
        return `${label}.shape must be circle, rectangle, or polygon.`;
      }
      const zProblem = numberRangeProblem(section.z_m, `${label}.z_m`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
      if (zProblem) return zProblem;
      zValues.push(section.z_m as number);
    }
    zValues.sort((a, b) => a - b);
    for (let index = 1; index < zValues.length; index += 1) {
      if (zValues[index] - zValues[index - 1] <= 1e-9) return `${context}.sections z_m values must be distinct.`;
    }
    if (feature.ruled !== undefined && typeof feature.ruled !== 'boolean') {
      return `${context}.ruled must be true or false.`;
    }
    return optionalTransformProblem(feature, context);
  }
  if (type === 'torus') {
    const keys = keysProblem(feature, context, ['type', 'major_radius_m', 'minor_radius_m'], ['translate_m', 'rotate_deg']);
    if (keys) return keys;
    const major = dimensionProblem(feature.major_radius_m, `${context}.major_radius_m`);
    if (major) return major;
    const minor = dimensionProblem(feature.minor_radius_m, `${context}.minor_radius_m`);
    if (minor) return minor;
    if ((feature.major_radius_m as number) <= (feature.minor_radius_m as number)) {
      return `${context}.major_radius_m must be greater than minor_radius_m.`;
    }
    return optionalTransformProblem(feature, context);
  }
  return null;
}

function featureProblem(feature: unknown, index: number): string | null {
  const context = `features[${index}]`;
  if (!isPlainObject(feature)) return `${context} must be a JSON object.`;
  const type = feature.type;
  if (typeof type !== 'string' || !ALL_FEATURE_TYPES.includes(type)) {
    return `${context}: unknown feature type ${String(type)}.`;
  }
  if (BASE_FEATURE_TYPES.includes(type)) return baseFeatureProblem(feature, context);
  if (type === 'shell') {
    const keys = keysProblem(feature, context, ['type', 'thickness_m'], ['open_face']);
    if (keys) return keys;
    const openFace = feature.open_face ?? 'top';
    if (typeof openFace !== 'string' || !['top', 'bottom', 'front', 'back', 'left', 'right', 'none'].includes(openFace)) {
      return `${context}.open_face must be one of top, bottom, front, back, left, right, none.`;
    }
    return dimensionProblem(feature.thickness_m, `${context}.thickness_m`);
  }
  if (type === 'hole') {
    const keys = keysProblem(
      feature,
      context,
      ['type', 'diameter_m', 'position_m'],
      ['axis', 'direction', 'depth_m', 'through'],
    );
    if (keys) return keys;
    const diameter = dimensionProblem(feature.diameter_m, `${context}.diameter_m`);
    if (diameter) return diameter;
    const position = vector3Problem(feature.position_m, `${context}.position_m`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
    if (position) return position;
    const axis = feature.axis ?? 'z';
    if (typeof axis !== 'string' || !['x', 'y', 'z'].includes(axis)) {
      return `${context}.axis must be one of x, y, z.`;
    }
    const direction = feature.direction ?? 'negative';
    if (direction !== 'positive' && direction !== 'negative') {
      return `${context}.direction must be one of positive, negative.`;
    }
    const through = feature.through ?? false;
    if (typeof through !== 'boolean') return `${context}.through must be true or false.`;
    if (through) {
      if ('depth_m' in feature) return `${context}: hole depth_m must be omitted when through is true.`;
      return null;
    }
    if (!('depth_m' in feature)) return `${context}.depth_m is required when through is false.`;
    return dimensionProblem(feature.depth_m, `${context}.depth_m`);
  }
  if (type === 'fillet') {
    const keys = keysProblem(feature, context, ['type', 'radius_m']);
    if (keys) return keys;
    return dimensionProblem(feature.radius_m, `${context}.radius_m`);
  }
  if (type === 'chamfer') {
    const keys = keysProblem(feature, context, ['type', 'distance_m']);
    if (keys) return keys;
    return dimensionProblem(feature.distance_m, `${context}.distance_m`);
  }
  if (type === 'mirror') {
    const keys = keysProblem(feature, context, ['type', 'plane'], ['keep_original']);
    if (keys) return keys;
    if (typeof feature.plane !== 'string' || !['xy', 'xz', 'yz'].includes(feature.plane)) {
      return `${context}.plane must be one of xy, xz, yz.`;
    }
    if (feature.keep_original !== undefined && typeof feature.keep_original !== 'boolean') {
      return `${context}.keep_original must be true or false.`;
    }
    return null;
  }
  if (type === 'linear_pattern') {
    const keys = keysProblem(feature, context, ['type', 'direction', 'spacing_m', 'count']);
    if (keys) return keys;
    const directionProblem = vector3Problem(feature.direction, `${context}.direction`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
    if (directionProblem) return directionProblem;
    const direction = feature.direction as number[];
    if (Math.hypot(direction[0], direction[1], direction[2]) <= 1e-12) {
      return `${context}.direction must be a non-zero vector.`;
    }
    const spacing = numberRangeProblem(feature.spacing_m, `${context}.spacing_m`, 0, MAX_TRANSLATE_M, false);
    if (spacing) return spacing;
    return wholeRangeProblem(feature.count, `${context}.count`, 2, MAX_PATTERN_COUNT);
  }
  if (type === 'circular_pattern') {
    const keys = keysProblem(feature, context, ['type', 'axis', 'count'], ['angle_deg']);
    if (keys) return keys;
    if (typeof feature.axis !== 'string' || !['x', 'y', 'z'].includes(feature.axis)) {
      return `${context}.axis must be one of x, y, z.`;
    }
    const count = wholeRangeProblem(feature.count, `${context}.count`, 2, MAX_PATTERN_COUNT);
    if (count) return count;
    const angle = numberRangeProblem(feature.angle_deg ?? MAX_ANGLE_DEG, `${context}.angle_deg`, 0, MAX_ANGLE_DEG, false);
    return angle;
  }
  if (type === 'boolean') {
    const keys = keysProblem(feature, context, ['type', 'operation', 'tool']);
    if (keys) return keys;
    if (feature.operation !== 'union' && feature.operation !== 'cut' && feature.operation !== 'intersect') {
      return `${context}: boolean operation must be union, cut, or intersect.`;
    }
    return baseFeatureProblem(feature.tool, `${context}.tool`);
  }
  if (type === 'translate') {
    const keys = keysProblem(feature, context, ['type', 'vector_m']);
    if (keys) return keys;
    return vector3Problem(feature.vector_m, `${context}.vector_m`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
  }
  if (type === 'rotate') {
    const keys = keysProblem(feature, context, ['type', 'angles_deg']);
    if (keys) return keys;
    return vector3Problem(feature.angles_deg, `${context}.angles_deg`, -MAX_ANGLE_DEG, MAX_ANGLE_DEG);
  }
  return null;
}

function featuresProblem(value: unknown, context: string): string | null {
  if (!Array.isArray(value) || value.length < 1 || value.length > 24) {
    return `${context} must contain 1 to 24 features.`;
  }
  for (const [index, feature] of value.entries()) {
    const problem = featureProblem(feature, index);
    if (problem) return problem;
  }
  const first = value[0] as Record<string, unknown>;
  if (typeof first.type !== 'string' || !BASE_FEATURE_TYPES.includes(first.type)) {
    return `${context}[0] must be a base primitive.`;
  }
  return null;
}

/** Return an error message, or null when the template parameters fit the server contract. */
export function validateAdvancedTemplateParameters(
  template: AdvancedCadTemplate,
  parameters: unknown,
): string | null {
  if (!isAdvancedCadTemplate(template)) return `Unsupported advanced CAD template: ${String(template)}.`;
  if (!isPlainObject(parameters)) return 'CAD parameters must be a JSON object.';
  const keys = Object.keys(parameters);
  if (template === 'general-3d') {
    if (keys.some((key) => key !== 'features')) return 'general-3d parameters may contain only features.';
    if (!Array.isArray(parameters.features) || parameters.features.length < 1 || parameters.features.length > 24) {
      return 'general-3d features must be a list of 1 to 24 features.';
    }
    return featuresProblem(parameters.features, 'features');
  }
  if (template === 'assembly-3d') {
    if (keys.some((key) => key !== 'components' && key !== 'name' && key !== 'mates')) {
      return 'assembly-3d parameters may contain only components, optional mates, and optional name.';
    }
    if (parameters.name !== undefined) {
      const nameProblem = safeNameProblem(parameters.name, 'Assembly name', 32);
      if (nameProblem) return nameProblem;
    }
    if (!Array.isArray(parameters.components) || parameters.components.length < 2 || parameters.components.length > 12) {
      return 'assembly-3d components must be a list of 2 to 12 components.';
    }
    const names = new Set<string>();
    const exactNames = new Set<string>();
    for (const [index, component] of parameters.components.entries()) {
      const context = `components[${index}]`;
      if (!isPlainObject(component)) return `Assembly component ${index + 1} must be a JSON object.`;
      const componentKeys = keysProblem(component, context, ['name', 'features'], ['translation_m', 'rotation_deg']);
      if (componentKeys) return componentKeys;
      if (typeof component.name !== 'string' || component.name.trim().length === 0) {
        return `Assembly component ${index + 1} needs a name.`;
      }
      const nameProblem = safeNameProblem(component.name, `Assembly component ${index + 1} name`, 32);
      if (nameProblem) return nameProblem;
      if (names.has(component.name.toLowerCase())) return `Assembly component name ${component.name} is duplicated.`;
      names.add(component.name.toLowerCase());
      exactNames.add(component.name);
      const componentFeatures = featuresProblem(component.features, `${context}.features`);
      if (componentFeatures) return componentFeatures;
      if ('translation_m' in component) {
        const problem = vector3Problem(component.translation_m, `${context}.translation_m`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
        if (problem) return problem;
      }
      if ('rotation_deg' in component) {
        const problem = vector3Problem(component.rotation_deg, `${context}.rotation_deg`, -MAX_ANGLE_DEG, MAX_ANGLE_DEG);
        if (problem) return problem;
      }
    }
    if (parameters.mates !== undefined) {
      if (!Array.isArray(parameters.mates) || parameters.mates.length < 1 || parameters.mates.length > MAX_ASSEMBLY_MATES) {
        return `assembly-3d mates must be a list of 1 to ${MAX_ASSEMBLY_MATES} mates.`;
      }
      const dependencies = new Map<string, string[]>();
      for (const [index, mate] of parameters.mates.entries()) {
        const label = `assembly mates[${index}]`;
        if (!isPlainObject(mate)) return `${label} must be a JSON object.`;
        const mateKeys = keysProblem(
          mate,
          label,
          ['type', 'component', 'target'],
          ['component_point_m', 'target_point_m', 'axis', 'offset_m', 'angle_deg'],
        );
        if (mateKeys) return mateKeys;
        if (mate.type !== 'coincident' && mate.type !== 'distance' && mate.type !== 'angle') {
          return `${label}.type must be one of coincident, distance, angle.`;
        }
        if (typeof mate.component !== 'string' || !exactNames.has(mate.component)) {
          return `${label}.component must name an existing component.`;
        }
        if (typeof mate.target !== 'string' || !exactNames.has(mate.target)) {
          return `${label}.target must name an existing component.`;
        }
        const componentKey = mate.component;
        const targetKey = mate.target;
        if (componentKey === targetKey) {
          return `${label}.component and target must differ.`;
        }
        if (mate.type === 'angle') {
          const forbidden = (['component_point_m', 'target_point_m', 'offset_m'] as const).filter(
            (key) => key in mate,
          );
          if (forbidden.length > 0) {
            return `${label}: angle mates must not set ${forbidden.join(', ')}.`;
          }
          if (typeof mate.axis !== 'string' || !['x', 'y', 'z'].includes(mate.axis)) {
            return `${label}.axis must be one of x, y, z for an angle mate.`;
          }
          if (!('angle_deg' in mate)) return `${label}.angle_deg is required for an angle mate.`;
          const angleProblem = numberRangeProblem(mate.angle_deg, `${label}.angle_deg`, -MAX_ANGLE_DEG, MAX_ANGLE_DEG);
          if (angleProblem) return angleProblem;
        } else {
          for (const pointKey of ['component_point_m', 'target_point_m'] as const) {
            if (mate[pointKey] !== undefined) {
              const problem = vector3Problem(mate[pointKey], `${label}.${pointKey}`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
              if (problem) return problem;
            }
          }
          if (mate.type === 'distance') {
            if (!('axis' in mate)) return `${label}.axis is required for a distance mate.`;
            const axisProblem = vector3Problem(mate.axis, `${label}.axis`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
            if (axisProblem) return axisProblem;
            const axis = mate.axis as number[];
            if (Math.hypot(axis[0], axis[1], axis[2]) <= 1e-12) {
              return `${label}.axis must be a non-zero vector.`;
            }
            if (!('offset_m' in mate)) return `${label}.offset_m is required for a distance mate.`;
            const offsetProblem = numberRangeProblem(mate.offset_m, `${label}.offset_m`, -MAX_TRANSLATE_M, MAX_TRANSLATE_M);
            if (offsetProblem) return offsetProblem;
            if ('angle_deg' in mate) return `${label}: distance mates must not set angle_deg.`;
          } else if ('axis' in mate || 'offset_m' in mate || 'angle_deg' in mate) {
            return `${label}: coincident mates must not set axis, offset_m, or angle_deg.`;
          }
        }
        const existingTargets = dependencies.get(componentKey);
        if (existingTargets === undefined) {
          dependencies.set(componentKey, [targetKey]);
        } else {
          existingTargets.push(targetKey);
        }
      }
      const visiting = new Set<string>();
      const visited = new Set<string>();
      const hasCycle = (name: string): boolean => {
        if (visiting.has(name)) return true;
        if (visited.has(name)) return false;
        visiting.add(name);
        for (const targetName of dependencies.get(name) ?? []) {
          if (hasCycle(targetName)) return true;
        }
        visiting.delete(name);
        visited.add(name);
        return false;
      };
      for (const name of exactNames) {
        if (hasCycle(name)) return 'assembly mates must not contain a dependency cycle.';
      }
    }
    return null;
  }
  if (keys.some((key) => key !== 'step_base64' && key !== 'name')) {
    return 'step-import-3d parameters may contain only step_base64 and optional name.';
  }
  const stepProblem = validateStepBase64(parameters.step_base64);
  if (stepProblem) return stepProblem;
  if (parameters.name !== undefined) {
    return safeNameProblem(parameters.name, 'STEP part name', 32);
  }
  return null;
}

export function validateProcessParameters(process: AdvancedCamProcess, parameters: unknown): string | null {
  if (!(ADVANCED_CAM_PROCESSES as readonly string[]).includes(process)) {
    return `Unsupported advanced CAM process: ${String(process)}.`;
  }
  if (!isPlainObject(parameters)) return 'Advanced CAM process parameters must be a JSON object.';
  if (process === 'turning') {
    const keys = keysProblem(
      parameters,
      'turning parameters',
      ['profile', 'stock_diameter_mm', 'feed_mm_per_rev', 'spindle_rpm'],
      ['depth_of_cut_mm', 'finish_allowance_mm'],
    );
    if (keys) return keys;
    if (!Array.isArray(parameters.profile) || parameters.profile.length < 2 || parameters.profile.length > MAX_TURNING_POINTS) {
      return `turning profile must be a list of 2 to ${MAX_TURNING_POINTS} points.`;
    }
    const profile: Array<{ z_mm: number; diameter_mm: number }> = [];
    for (const [index, point] of parameters.profile.entries()) {
      if (!isPlainObject(point)) return `turning profile[${index}] must be a JSON object.`;
      const pointKeys = keysProblem(point, `turning profile[${index}]`, ['z_mm', 'diameter_mm']);
      if (pointKeys) return pointKeys;
      const zProblem = numberRangeProblem(point.z_mm, `turning profile[${index}].z_mm`, -MAX_LINEAR_MM, MAX_LINEAR_MM);
      if (zProblem) return zProblem;
      const diameterProblem = positiveProblem(point.diameter_mm, `turning profile[${index}].diameter_mm`);
      if (diameterProblem) return diameterProblem;
      profile.push({ z_mm: point.z_mm as number, diameter_mm: point.diameter_mm as number });
    }
    const differences = profile.slice(1).map((point, index) => point.z_mm - profile[index].z_mm);
    if (!(differences.every((diff) => diff > 0) || differences.every((diff) => diff < 0))) {
      return 'turning profile z_mm must be strictly monotonic.';
    }
    const stockProblem = positiveProblem(parameters.stock_diameter_mm, 'stock_diameter_mm');
    if (stockProblem) return stockProblem;
    const feedProblem = positiveProblem(parameters.feed_mm_per_rev, 'feed_mm_per_rev', MAX_FEED);
    if (feedProblem) return feedProblem;
    const spindleProblem = positiveProblem(parameters.spindle_rpm, 'spindle_rpm', MAX_SPINDLE_RPM);
    if (spindleProblem) return spindleProblem;
    const depthValue = parameters.depth_of_cut_mm === undefined ? 1 : parameters.depth_of_cut_mm;
    const depthProblem = positiveProblem(depthValue, 'depth_of_cut_mm');
    if (depthProblem) return depthProblem;
    const finishAllowanceValue = parameters.finish_allowance_mm === undefined ? 0 : parameters.finish_allowance_mm;
    const finishAllowanceProblem = numberRangeProblem(
      finishAllowanceValue,
      'finish_allowance_mm',
      0,
      (parameters.stock_diameter_mm as number) / 2,
    );
    if (finishAllowanceProblem) return finishAllowanceProblem;
    const maxProfileDiameter = Math.max(...profile.map((point) => point.diameter_mm));
    const roughTargetDiameter = maxProfileDiameter + (finishAllowanceValue as number);
    const stockDiameter = parameters.stock_diameter_mm as number;
    if (stockDiameter < roughTargetDiameter - 1e-12) {
      return 'turning stock_diameter_mm must cover the profile and finish allowance.';
    }
    if (stockDiameter - roughTargetDiameter < 1e-12 && (finishAllowanceValue as number) > 0) {
      return 'turning finish_allowance_mm leaves no stock for roughing.';
    }
    return null;
  }
  if (process === 'surface_3d') {
    const keys = keysProblem(
      parameters,
      'surface_3d parameters',
      ['surface', 'tool_diameter_mm', 'stepover_mm', 'spindle_rpm', 'feed_mm_min'],
      ['safe_z_mm', 'direction', 'tool_type'],
    );
    if (keys) return keys;
    if (!isPlainObject(parameters.surface)) return 'surface must be a JSON object.';
    const surfaceKeys = keysProblem(parameters.surface, 'surface', ['x_mm', 'y_mm', 'z_mm']);
    if (surfaceKeys) return surfaceKeys;
    const readAxis = (value: unknown, label: string): number[] | string => {
      if (!Array.isArray(value) || value.length < 2 || value.length > MAX_SURFACE_GRID) {
        return `${label} must be a list of 2 to ${MAX_SURFACE_GRID} coordinates.`;
      }
      const result: number[] = [];
      for (const [index, coordinate] of value.entries()) {
        const problem = numberRangeProblem(coordinate, `${label}[${index}]`, -MAX_LINEAR_MM, MAX_LINEAR_MM);
        if (problem) return problem;
        result.push(coordinate as number);
      }
      for (let index = 1; index < result.length; index += 1) {
        if (result[index] <= result[index - 1]) return `${label} must be strictly increasing.`;
      }
      return result;
    };
    const xs = readAxis(parameters.surface.x_mm, 'surface.x_mm');
    if (typeof xs === 'string') return xs;
    const ys = readAxis(parameters.surface.y_mm, 'surface.y_mm');
    if (typeof ys === 'string') return ys;
    const rawZ = parameters.surface.z_mm;
    if (!Array.isArray(rawZ) || rawZ.length !== ys.length) {
      return 'surface.z_mm must have one row per y coordinate.';
    }
    const rows: number[][] = [];
    for (const [rowIndex, row] of rawZ.entries()) {
      if (!Array.isArray(row) || row.length !== xs.length) {
        return `surface.z_mm row ${rowIndex} must have one value per x coordinate.`;
      }
      const values: number[] = [];
      for (const [columnIndex, value] of row.entries()) {
        const problem = numberRangeProblem(
          value,
          `surface.z_mm[${rowIndex}][${columnIndex}]`,
          -MAX_LINEAR_MM,
          MAX_LINEAR_MM,
        );
        if (problem) return problem;
        values.push(value as number);
      }
      rows.push(values);
    }
    const toolProblem = positiveProblem(parameters.tool_diameter_mm, 'tool_diameter_mm');
    if (toolProblem) return toolProblem;
    const stepoverProblem = positiveProblem(parameters.stepover_mm, 'stepover_mm');
    if (stepoverProblem) return stepoverProblem;
    if ((parameters.stepover_mm as number) > (parameters.tool_diameter_mm as number) + 1e-12) {
      return 'surface stepover_mm must not exceed tool_diameter_mm.';
    }
    const spindleProblem = positiveProblem(parameters.spindle_rpm, 'spindle_rpm', MAX_SPINDLE_RPM);
    if (spindleProblem) return spindleProblem;
    const feedProblem = positiveProblem(parameters.feed_mm_min, 'feed_mm_min', MAX_FEED);
    if (feedProblem) return feedProblem;
    const allZ = rows.flat();
    const maxZ = Math.max(...allZ);
    const safeZ = parameters.safe_z_mm === undefined
      ? Math.max(5, maxZ + 5)
      : parameters.safe_z_mm;
    const safeProblem = positiveProblem(safeZ, 'safe_z_mm');
    if (safeProblem) return safeProblem;
    if ((safeZ as number) <= maxZ) {
      return 'surface safe_z_mm must be above the highest surface z value.';
    }
    const sampleCount = (axis: number[]): number => {
      const span = axis[axis.length - 1] - axis[0];
      if (span <= 0) return 1;
      return Math.max(1, Math.ceil(span / (parameters.stepover_mm as number))) + 1;
    };
    if (sampleCount(xs) * sampleCount(ys) > MAX_SURFACE_SAMPLES) {
      return `surface toolpath is too dense; reduce samples to at most ${MAX_SURFACE_SAMPLES}.`;
    }
    const direction = parameters.direction ?? 'x';
    if (direction !== 'x' && direction !== 'y') {
      return "surface direction must be 'x' or 'y'.";
    }
    const toolType = parameters.tool_type ?? 'end_mill';
    if (toolType !== 'end_mill' && toolType !== 'ball_end_mill' && toolType !== 'bull_end_mill') {
      return "surface tool_type must be 'end_mill', 'ball_end_mill', or 'bull_end_mill'.";
    }
    return null;
  }
  if (process === 'contour_5_axis') {
    const keys = keysProblem(
      parameters,
      'contour_5_axis parameters',
      ['path', 'tool_diameter_mm', 'spindle_rpm', 'feed_mm_min'],
      ['safe_z_mm'],
    );
    if (keys) return keys;
    if (!Array.isArray(parameters.path) || parameters.path.length < 2 || parameters.path.length > MAX_CONTOUR_POINTS) {
      return `contour_5_axis path must be a list of 2 to ${MAX_CONTOUR_POINTS} points.`;
    }
    const path: number[][] = [];
    for (const [index, point] of parameters.path.entries()) {
      const label = `contour_5_axis path[${index}]`;
      if (!isPlainObject(point)) return `${label} must be a JSON object.`;
      const pointKeys = keysProblem(point, label, ['x_mm', 'y_mm', 'z_mm', 'a_deg', 'c_deg']);
      if (pointKeys) return pointKeys;
      for (const axis of ['x_mm', 'y_mm', 'z_mm']) {
        const problem = numberRangeProblem(point[axis], `${label}.${axis}`, -MAX_LINEAR_MM, MAX_LINEAR_MM);
        if (problem) return problem;
      }
      const aProblem = numberRangeProblem(point.a_deg, `${label}.a_deg`, -180, 180);
      if (aProblem) return aProblem;
      const cProblem = numberRangeProblem(point.c_deg, `${label}.c_deg`, 0, 360);
      if (cProblem) return cProblem;
      path.push([
        point.x_mm as number,
        point.y_mm as number,
        point.z_mm as number,
        point.a_deg as number,
        point.c_deg as number,
      ]);
    }
    for (let index = 1; index < path.length; index += 1) {
      if (path[index].every((value, axis) => Math.abs(value - path[index - 1][axis]) <= 1e-9)) {
        return `contour_5_axis path must not repeat the same pose consecutively at index ${index}.`;
      }
    }
    const toolProblem = positiveProblem(parameters.tool_diameter_mm, 'tool_diameter_mm');
    if (toolProblem) return toolProblem;
    const spindleProblem = positiveProblem(parameters.spindle_rpm, 'spindle_rpm', MAX_SPINDLE_RPM);
    if (spindleProblem) return spindleProblem;
    const feedProblem = positiveProblem(parameters.feed_mm_min, 'feed_mm_min', MAX_FEED);
    if (feedProblem) return feedProblem;
    const maxZ = Math.max(...path.map((point) => point[2]));
    const safeValue = parameters.safe_z_mm === undefined ? Math.max(5, maxZ + 10) : parameters.safe_z_mm;
    const safeProblem = positiveProblem(safeValue, 'safe_z_mm');
    if (safeProblem) return safeProblem;
    if ((safeValue as number) <= maxZ) {
      return 'contour_5_axis safe_z_mm must be above the highest path z value.';
    }
    return null;
  }
  const isFive = process === 'indexed_5_axis';
  const processLabel = isFive ? 'indexed_5_axis' : 'indexed_4_axis';
  const keys = keysProblem(
    parameters,
    `${processLabel} parameters`,
    ['holes', 'spindle_rpm', 'feed_mm_min', 'plunge_mm_min'],
    ['safe_z_mm'],
  );
  if (keys) return keys;
  if (!Array.isArray(parameters.holes) || parameters.holes.length < 1 || parameters.holes.length > MAX_HOLES) {
    return `${processLabel} holes must be a list of 1 to ${MAX_HOLES} holes.`;
  }
  for (const [index, hole] of parameters.holes.entries()) {
    if (!isPlainObject(hole)) return `${processLabel} holes[${index}] must be a JSON object.`;
    const required = isFive
      ? ['a_deg', 'c_deg', 'x_mm', 'y_mm', 'depth_mm']
      : ['angle_deg', 'x_mm', 'y_mm', 'depth_mm'];
    const holeKeys = keysProblem(hole, `${processLabel} holes[${index}]`, required);
    if (holeKeys) return holeKeys;
    if (isFive) {
      const aProblem = numberRangeProblem(hole.a_deg, `indexed_5_axis holes[${index}].a_deg`, -180, 180);
      if (aProblem) return aProblem;
      const cProblem = numberRangeProblem(hole.c_deg, `indexed_5_axis holes[${index}].c_deg`, 0, 360);
      if (cProblem) return cProblem;
    } else {
      const angleProblem = numberRangeProblem(
        hole.angle_deg,
        `indexed_4_axis holes[${index}].angle_deg`,
        -MAX_ROTARY_DEG,
        MAX_ROTARY_DEG,
      );
      if (angleProblem) return angleProblem;
    }
    for (const axis of ['x_mm', 'y_mm']) {
      const problem = numberRangeProblem(
        hole[axis],
        `${processLabel} holes[${index}].${axis}`,
        -MAX_LINEAR_MM,
        MAX_LINEAR_MM,
      );
      if (problem) return problem;
    }
    const depthProblem = positiveProblem(hole.depth_mm, `${processLabel} holes[${index}].depth_mm`);
    if (depthProblem) return depthProblem;
  }
  const spindleProblem = positiveProblem(parameters.spindle_rpm, 'spindle_rpm', MAX_SPINDLE_RPM);
  if (spindleProblem) return spindleProblem;
  const feedProblem = positiveProblem(parameters.feed_mm_min, 'feed_mm_min', MAX_FEED);
  if (feedProblem) return feedProblem;
  const plungeProblem = positiveProblem(parameters.plunge_mm_min, 'plunge_mm_min', MAX_FEED);
  if (plungeProblem) return plungeProblem;
  const safeValue = parameters.safe_z_mm === undefined ? 10 : parameters.safe_z_mm;
  const safeProblem = positiveProblem(safeValue, 'safe_z_mm');
  if (safeProblem) return safeProblem;
  return null;
}

export function validateAdvancedCamInput(
  process: AdvancedCamProcess,
  processParameters: unknown,
  machine: unknown,
): string | null {
  if (!(ADVANCED_CAM_PROCESSES as readonly string[]).includes(process)) {
    return 'Choose an advanced CAM process: turning, surface_3d, indexed_4_axis, indexed_5_axis, or contour_5_axis.';
  }
  const parameterProblem = validateProcessParameters(process, processParameters);
  if (parameterProblem) return parameterProblem;
  const machineProblem = validateMachineProfile(machine);
  if (machineProblem) return machineProblem;
  const profile = machine as unknown as MachineProfileInput;
  const params = processParameters as Record<string, unknown>;
  if ((params.spindle_rpm as number) > profile.max_spindle_rpm) {
    return `Process spindle_rpm must not exceed machine max_spindle_rpm ${profile.max_spindle_rpm}.`;
  }
  if (process === 'turning') {
    const effectiveFeed = (params.feed_mm_per_rev as number) * (params.spindle_rpm as number);
    if (!Number.isFinite(effectiveFeed) || effectiveFeed > profile.max_feed_mm_min) {
      return `Turning feed rate feed_mm_per_rev * spindle_rpm must not exceed machine max_feed_mm_min ${profile.max_feed_mm_min}.`;
    }
  }
  if ((process === 'surface_3d' || process === 'indexed_4_axis' || process === 'indexed_5_axis' || process === 'contour_5_axis')
    && (params.feed_mm_min as number) > profile.max_feed_mm_min) {
    return `Process feed_mm_min must not exceed machine max_feed_mm_min ${profile.max_feed_mm_min}.`;
  }
  if (process === 'indexed_4_axis' || process === 'indexed_5_axis') {
    if ((params.plunge_mm_min as number) > profile.max_feed_mm_min) {
      return `Process plunge_mm_min must not exceed machine max_feed_mm_min ${profile.max_feed_mm_min}.`;
    }
  }
  if (process === 'indexed_4_axis') {
    if (profile.axes < 4) return 'Indexed 4-axis CAM requires a machine profile with at least 4 axes.';
    if (profile.max_a_deg === undefined || profile.max_a_deg === null) {
      return 'Indexed 4-axis CAM requires a machine max_a_deg rotary limit.';
    }
    for (const hole of params.holes as Array<Record<string, unknown>>) {
      if (Math.abs(hole.angle_deg as number) > profile.max_a_deg) {
        return `Indexed 4-axis hole angle exceeds machine max_a_deg ${profile.max_a_deg}.`;
      }
    }
  }
  if (process === 'indexed_5_axis') {
    if (profile.axes !== 5) return 'Indexed 5-axis CAM requires a machine profile with exactly 5 axes.';
    if (profile.max_a_deg === undefined || profile.max_a_deg === null) {
      return 'Indexed 5-axis CAM requires a machine max_a_deg rotary limit.';
    }
    if (profile.max_c_deg === undefined || profile.max_c_deg === null) {
      return 'Indexed 5-axis CAM requires a machine max_c_deg rotary limit.';
    }
    for (const hole of params.holes as Array<Record<string, unknown>>) {
      if (Math.abs(hole.a_deg as number) > profile.max_a_deg) {
        return `Indexed 5-axis hole A angle exceeds machine max_a_deg ${profile.max_a_deg}.`;
      }
      if (Math.abs(hole.c_deg as number) > profile.max_c_deg) {
        return `Indexed 5-axis hole C angle exceeds machine max_c_deg ${profile.max_c_deg}.`;
      }
    }
  }
  if (process === 'contour_5_axis') {
    if (profile.axes !== 5) return 'Contour 5-axis CAM requires a machine profile with exactly 5 axes.';
    if (profile.max_a_deg === undefined || profile.max_a_deg === null) {
      return 'Contour 5-axis CAM requires a machine max_a_deg rotary limit.';
    }
    if (profile.max_c_deg === undefined || profile.max_c_deg === null) {
      return 'Contour 5-axis CAM requires a machine max_c_deg rotary limit.';
    }
    for (const point of params.path as Array<Record<string, unknown>>) {
      if (Math.abs(point.a_deg as number) > profile.max_a_deg) {
        return `Contour 5-axis point A angle exceeds machine max_a_deg ${profile.max_a_deg}.`;
      }
      if (Math.abs(point.c_deg as number) > profile.max_c_deg) {
        return `Contour 5-axis point C angle exceeds machine max_c_deg ${profile.max_c_deg}.`;
      }
    }
  }
  return null;
}

export const SAMPLE_GENERAL_PARAMETERS: Record<string, unknown> = {
  features: [
    {
      type: 'box',
      length_m: 0.029,
      width_m: 0.029,
      height_m: 0.006,
    },
    {
      type: 'torus',
      major_radius_m: 0.012,
      minor_radius_m: 0.0025,
    },
    {
      type: 'hole',
      diameter_m: 0.005,
      position_m: [0, 0, 0.003],
      through: true,
    },
  ],
};

export const SAMPLE_ASSEMBLY_PARAMETERS: Record<string, unknown> = {
  name: 'left-right-pair',
  components: [
    {
      name: 'left',
      features: [{ type: 'box', length_m: 0.0145, width_m: 0.029, height_m: 0.006 }],
      translation_m: [-0.00725, 0, 0],
    },
    {
      name: 'right',
      features: [{ type: 'box', length_m: 0.0145, width_m: 0.029, height_m: 0.006 }],
      translation_m: [0.00725, 0, 0],
    },
  ],
  mates: [
    {
      type: 'coincident',
      component: 'right',
      target: 'left',
      component_point_m: [-0.00725, 0, 0],
      target_point_m: [0.00725, 0, 0],
    },
  ],
};

export const SAMPLE_SURFACE_PARAMETERS: Record<string, unknown> = {
  surface: {
    x_mm: [-14.5, 0, 14.5],
    y_mm: [-14.5, 0, 14.5],
    z_mm: [
      [-3, 0, 3],
      [-3, 0, 3],
      [-3, 0, 3],
    ],
  },
  direction: 'y',
  tool_type: 'ball_end_mill',
  tool_diameter_mm: 2,
  stepover_mm: 1,
  spindle_rpm: 8000,
  feed_mm_min: 500,
};

export const SAMPLE_TURNING_PARAMETERS: Record<string, unknown> = {
  profile: [
    { z_mm: 3, diameter_mm: 20 },
    { z_mm: 0, diameter_mm: 20 },
    { z_mm: -3, diameter_mm: 29 },
  ],
  stock_diameter_mm: 35,
  feed_mm_per_rev: 0.2,
  spindle_rpm: 2000,
  depth_of_cut_mm: 2,
  finish_allowance_mm: 0.5,
};

export const SAMPLE_INDEXED_PARAMETERS: Record<string, unknown> = {
  holes: [
    { angle_deg: 0, x_mm: -10, y_mm: -8, depth_mm: 3 },
    { angle_deg: 90, x_mm: 10, y_mm: 8, depth_mm: 3 },
  ],
  spindle_rpm: 3000,
  feed_mm_min: 400,
  plunge_mm_min: 100,
  safe_z_mm: 15,
};

export const SAMPLE_INDEXED_5_AXIS_PARAMETERS: Record<string, unknown> = {
  holes: [
    { a_deg: 30, c_deg: 0, x_mm: 8, y_mm: 0, depth_mm: 3 },
    { a_deg: -30, c_deg: 90, x_mm: 0, y_mm: 8, depth_mm: 3 },
  ],
  spindle_rpm: 3000,
  feed_mm_min: 400,
  plunge_mm_min: 100,
  safe_z_mm: 15,
};

export const SAMPLE_CONTOUR_5_AXIS_PARAMETERS: Record<string, unknown> = {
  path: [
    { x_mm: -10, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 0 },
    { x_mm: 0, y_mm: 5, z_mm: 2, a_deg: 15, c_deg: 30 },
    { x_mm: 10, y_mm: 0, z_mm: 0, a_deg: 0, c_deg: 60 },
  ],
  tool_diameter_mm: 3,
  spindle_rpm: 8000,
  feed_mm_min: 600,
  safe_z_mm: 15,
};

export const SAMPLE_MACHINE_PROFILES: Record<AdvancedCamProcess, MachineProfileInput> = {
  surface_3d: {
    name: 'bench-3axis',
    axes: 3,
    max_travel_mm: { x: 200, y: 200, z: 100 },
    max_feed_mm_min: 2000,
    max_spindle_rpm: 12000,
    supports_tool_change: false,
    min_clearance_mm: 1,
    max_tool_length_mm: 50,
  },
  turning: {
    name: 'bench-lathe',
    axes: 3,
    max_travel_mm: { x: 200, y: 200, z: 100 },
    max_feed_mm_min: 2000,
    max_spindle_rpm: 12000,
    supports_tool_change: false,
    min_clearance_mm: 1,
    max_tool_length_mm: 50,
  },
  indexed_4_axis: {
    name: 'bench-4axis-indexed',
    axes: 4,
    max_travel_mm: { x: 200, y: 200, z: 100 },
    max_feed_mm_min: 2000,
    max_spindle_rpm: 12000,
    supports_tool_change: false,
    max_a_deg: 120,
    min_clearance_mm: 1,
    max_tool_length_mm: 50,
  },
  indexed_5_axis: {
    name: 'bench-5axis-indexed',
    axes: 5,
    max_travel_mm: { x: 200, y: 200, z: 100 },
    max_feed_mm_min: 2000,
    max_spindle_rpm: 12000,
    supports_tool_change: false,
    max_a_deg: 120,
    max_c_deg: 360,
    min_clearance_mm: 1,
    max_tool_length_mm: 50,
  },
  contour_5_axis: {
    name: 'bench-5axis-contour',
    axes: 5,
    max_travel_mm: { x: 200, y: 200, z: 100 },
    max_feed_mm_min: 2000,
    max_spindle_rpm: 12000,
    supports_tool_change: false,
    max_a_deg: 120,
    max_c_deg: 360,
    min_clearance_mm: 1,
    max_tool_length_mm: 50,
    max_rotary_speed_deg_min: 3600,
  },
};

export const ADVANCED_TEMPLATE_SAMPLE_JSON: Record<AdvancedCadTemplate, string> = {
  'general-3d': JSON.stringify(SAMPLE_GENERAL_PARAMETERS, null, 2),
  'step-import-3d': '',
  'assembly-3d': JSON.stringify(SAMPLE_ASSEMBLY_PARAMETERS, null, 2),
};

export const ADVANCED_PROCESS_SAMPLE_JSON: Record<AdvancedCamProcess, string> = {
  turning: JSON.stringify(SAMPLE_TURNING_PARAMETERS, null, 2),
  surface_3d: JSON.stringify(SAMPLE_SURFACE_PARAMETERS, null, 2),
  indexed_4_axis: JSON.stringify(SAMPLE_INDEXED_PARAMETERS, null, 2),
  indexed_5_axis: JSON.stringify(SAMPLE_INDEXED_5_AXIS_PARAMETERS, null, 2),
  contour_5_axis: JSON.stringify(SAMPLE_CONTOUR_5_AXIS_PARAMETERS, null, 2),
};

export const ADVANCED_MACHINE_SAMPLE_JSON: Record<AdvancedCamProcess, string> = {
  turning: JSON.stringify(SAMPLE_MACHINE_PROFILES.turning, null, 2),
  surface_3d: JSON.stringify(SAMPLE_MACHINE_PROFILES.surface_3d, null, 2),
  indexed_4_axis: JSON.stringify(SAMPLE_MACHINE_PROFILES.indexed_4_axis, null, 2),
  indexed_5_axis: JSON.stringify(SAMPLE_MACHINE_PROFILES.indexed_5_axis, null, 2),
  contour_5_axis: JSON.stringify(SAMPLE_MACHINE_PROFILES.contour_5_axis, null, 2),
};

export function buildAdvancedCadJob(
  template: AdvancedCadTemplate,
  parameters: Record<string, unknown>,
  cam: AdvancedCamInput,
  drawing?: DrawingConfigInput | null,
): RegisteredEngineJobV1 {
  const preparedParameters: Record<string, unknown> = { ...parameters };
  const parameterProblem = validateAdvancedTemplateParameters(template, preparedParameters);
  if (parameterProblem) throw new Error(parameterProblem);

  const normalizedParameters: Record<string, unknown> = { ...preparedParameters };
  if (template === 'step-import-3d') {
    normalizedParameters.step_base64 = normalizeStepBase64(preparedParameters.step_base64);
  }

  if (!isPlainObject(cam)) throw new Error('Advanced CAM settings are required.');
  const camProblem = validateAdvancedCamInput(cam.process, cam.processParameters, cam.machine);
  if (camProblem) throw new Error(camProblem);
  const drawingConfig = buildDrawingConfig(drawing);

  const request: Record<string, unknown> = {
    schema: CAD_REQUEST_SCHEMA_ID,
    template,
    units: 'm',
    parameters: normalizedParameters,
    cam: {
      process: cam.process,
      process_parameters: cam.processParameters,
      machine: cam.machine,
    },
  };
  if (drawingConfig) request.drawing = drawingConfig;
  return {
    schema: JOB_CONTRACT_VERSION,
    engine: 'cad-parametric',
    parameters: request,
  };
}
