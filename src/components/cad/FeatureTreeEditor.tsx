/* eslint-disable react-refresh/only-export-components -- pure tree helpers are exported for focused unit tests */
// Structured editing for the general-3d feature tree and assembly-3d
// components and mates. The JSON textarea stays the source of truth; every
// structured change is serialized back to it and validated with the same
// frontend contract used by the submit button.

import React, { useEffect, useMemo, useState } from 'react';
import { ArrowDown, ArrowUp, Plus, Trash2 } from 'lucide-react';
import { validateAdvancedTemplateParameters } from '../../lib/advancedCadCam';

export type StructuredCadTemplate = 'general-3d' | 'assembly-3d';
type JsonObject = Record<string, unknown>;
type JsonValue = unknown;

type FieldKind =
  | 'mm'
  | 'number'
  | 'deg'
  | 'boolean'
  | 'select'
  | 'vector3_mm'
  | 'vector3_deg'
  | 'vector3'
  | 'json';

interface SelectOption {
  value: string;
  label: string;
}

interface FeatureField {
  key: string;
  label: string;
  kind: FieldKind;
  min?: number;
  max?: number;
  step?: number;
  options?: SelectOption[];
  placeholder?: string;
  hint?: string;
  defaultValue?: JsonValue;
  visibleWhen?: { key: string; equals: string | boolean };
}

export interface FeatureDefinition {
  type: string;
  label: string;
  base: boolean;
  summary: string;
  fields: FeatureField[];
  defaults: JsonObject;
}

const AXIS_OPTIONS: SelectOption[] = [
  { value: 'x', label: 'X' },
  { value: 'y', label: 'Y' },
  { value: 'z', label: 'Z' },
];

const EXTRUDE_SHAPE_DEFAULTS: Record<string, JsonObject> = {
  rectangle: { height_m: 0.01, width_m: 0.02, depth_m: 0.01 },
  circle: { height_m: 0.01, radius_m: 0.005 },
  polygon: {
    height_m: 0.01,
    points_m: [
      [-0.01, -0.01],
      [0.01, -0.01],
      [0.01, 0.01],
      [-0.01, 0.01],
    ],
  },
};

export const FEATURE_DEFINITIONS: readonly FeatureDefinition[] = [
  {
    type: 'box',
    label: 'Box',
    base: true,
    summary: 'Rectangular prism centred on the work origin.',
    fields: [
      { key: 'length_m', label: 'Length', kind: 'mm', min: 0.1, step: 0.5, hint: 'X size' },
      { key: 'width_m', label: 'Width', kind: 'mm', min: 0.1, step: 0.5, hint: 'Y size' },
      { key: 'height_m', label: 'Height', kind: 'mm', min: 0.1, step: 0.5, hint: 'Z size' },
    ],
    defaults: { type: 'box', length_m: 0.04, width_m: 0.02, height_m: 0.006 },
  },
  {
    type: 'cylinder',
    label: 'Cylinder',
    base: true,
    summary: 'Cylinder with its axis along Z.',
    fields: [
      { key: 'radius_m', label: 'Radius', kind: 'mm', min: 0.1, step: 0.5 },
      { key: 'height_m', label: 'Height', kind: 'mm', min: 0.1, step: 0.5 },
    ],
    defaults: { type: 'cylinder', radius_m: 0.005, height_m: 0.02 },
  },
  {
    type: 'sphere',
    label: 'Sphere',
    base: true,
    summary: 'Sphere centred on the work origin.',
    fields: [{ key: 'radius_m', label: 'Radius', kind: 'mm', min: 0.1, step: 0.5 }],
    defaults: { type: 'sphere', radius_m: 0.005 },
  },
  {
    type: 'cone',
    label: 'Cone',
    base: true,
    summary: 'Frustum with different bottom and top radii.',
    fields: [
      { key: 'bottom_radius_m', label: 'Bottom radius', kind: 'mm', min: 0.1, step: 0.5 },
      { key: 'top_radius_m', label: 'Top radius', kind: 'mm', min: 0, step: 0.5 },
      { key: 'height_m', label: 'Height', kind: 'mm', min: 0.1, step: 0.5 },
    ],
    defaults: { type: 'cone', bottom_radius_m: 0.01, top_radius_m: 0.004, height_m: 0.02 },
  },
  {
    type: 'torus',
    label: 'Torus',
    base: true,
    summary: 'Ring solid; major radius must be greater than minor radius.',
    fields: [
      { key: 'major_radius_m', label: 'Major radius', kind: 'mm', min: 0.1, step: 0.5 },
      { key: 'minor_radius_m', label: 'Minor radius', kind: 'mm', min: 0.1, step: 0.5 },
    ],
    defaults: { type: 'torus', major_radius_m: 0.012, minor_radius_m: 0.0025 },
  },
  {
    type: 'extrude',
    label: 'Extrude',
    base: true,
    summary: 'Extrude a rectangle, circle, or polygon profile along Z.',
    fields: [
      {
        key: 'shape',
        label: 'Profile shape',
        kind: 'select',
        defaultValue: 'rectangle',
        options: [
          { value: 'rectangle', label: 'Rectangle' },
          { value: 'circle', label: 'Circle' },
          { value: 'polygon', label: 'Polygon' },
        ],
      },
      { key: 'height_m', label: 'Extrude height', kind: 'mm', min: 0.1, step: 0.5 },
      { key: 'width_m', label: 'Width', kind: 'mm', min: 0.1, step: 0.5, visibleWhen: { key: 'shape', equals: 'rectangle' } },
      { key: 'depth_m', label: 'Depth', kind: 'mm', min: 0.1, step: 0.5, visibleWhen: { key: 'shape', equals: 'rectangle' } },
      { key: 'radius_m', label: 'Radius', kind: 'mm', min: 0.1, step: 0.5, visibleWhen: { key: 'shape', equals: 'circle' } },
      { key: 'points_m', label: 'Polygon points (JSON, metres)', kind: 'json', visibleWhen: { key: 'shape', equals: 'polygon' } },
    ],
    defaults: { type: 'extrude', shape: 'rectangle', ...EXTRUDE_SHAPE_DEFAULTS.rectangle },
  },
  {
    type: 'revolve',
    label: 'Revolve',
    base: true,
    summary: 'Revolve a [radius_m, axial_m] profile around the Z axis.',
    fields: [
      { key: 'points_m', label: 'Profile points (JSON, [radius_m, axial_m])', kind: 'json' },
      { key: 'angle_deg', label: 'Sweep angle', kind: 'deg', min: 0.1, max: 360, step: 1, defaultValue: 360 },
    ],
    defaults: {
      type: 'revolve',
      points_m: [[0.003, 0], [0.005, 0], [0.005, 0.01], [0.003, 0.01]],
      angle_deg: 360,
    },
  },
  {
    type: 'sweep',
    label: 'Sweep',
    base: true,
    summary: 'Sweep a circle, rectangle, or polygon profile along a path.',
    fields: [
      { key: 'path_m', label: 'Path points (JSON, [[x_m, y_m, z_m], ...])', kind: 'json' },
      { key: 'profile', label: 'Profile (JSON object)', kind: 'json' },
      {
        key: 'transition',
        label: 'Transition',
        kind: 'select',
        defaultValue: 'right',
        options: [
          { value: 'right', label: 'Right (keep profile upright)' },
          { value: 'transformed', label: 'Transformed' },
        ],
      },
    ],
    defaults: {
      type: 'sweep',
      path_m: [[0, 0, 0], [0.01, 0, 0]],
      profile: { shape: 'circle', radius_m: 0.002 },
      transition: 'right',
    },
  },
  {
    type: 'loft',
    label: 'Loft',
    base: true,
    summary: 'Loft between two to eight profiles at distinct heights.',
    fields: [
      { key: 'sections', label: 'Sections (JSON array)', kind: 'json' },
      { key: 'ruled', label: 'Ruled loft', kind: 'boolean', defaultValue: false },
    ],
    defaults: {
      type: 'loft',
      ruled: false,
      sections: [
        { shape: 'circle', z_m: 0, radius_m: 0.005 },
        { shape: 'circle', z_m: 0.01, radius_m: 0.003 },
      ],
    },
  },
  {
    type: 'hole',
    label: 'Hole',
    base: false,
    summary: 'Blind or through cylindrical cut from a point on the solid.',
    fields: [
      { key: 'diameter_m', label: 'Diameter', kind: 'mm', min: 0.1, step: 0.5 },
      { key: 'position_m', label: 'Start position', kind: 'vector3_mm' },
      {
        key: 'axis',
        label: 'Axis',
        kind: 'select',
        defaultValue: 'z',
        options: AXIS_OPTIONS,
      },
      {
        key: 'direction',
        label: 'Direction',
        kind: 'select',
        defaultValue: 'negative',
        options: [
          { value: 'negative', label: 'Negative' },
          { value: 'positive', label: 'Positive' },
        ],
      },
      { key: 'through', label: 'Through hole', kind: 'boolean', defaultValue: true },
      {
        key: 'depth_m',
        label: 'Depth',
        kind: 'mm',
        min: 0.1,
        step: 0.5,
        visibleWhen: { key: 'through', equals: false },
      },
    ],
    defaults: { type: 'hole', diameter_m: 0.005, position_m: [0, 0, 0], through: true },
  },
  {
    type: 'fillet',
    label: 'Fillet',
    base: false,
    summary: 'Round all edges of the current solid.',
    fields: [{ key: 'radius_m', label: 'Fillet radius', kind: 'mm', min: 0.1, step: 0.5 }],
    defaults: { type: 'fillet', radius_m: 0.001 },
  },
  {
    type: 'chamfer',
    label: 'Chamfer',
    base: false,
    summary: 'Chamfer all edges of the current solid.',
    fields: [{ key: 'distance_m', label: 'Chamfer distance', kind: 'mm', min: 0.1, step: 0.5 }],
    defaults: { type: 'chamfer', distance_m: 0.001 },
  },
  {
    type: 'shell',
    label: 'Shell',
    base: false,
    summary: 'Hollow the current solid inward with an optional open face.',
    fields: [
      { key: 'thickness_m', label: 'Wall thickness', kind: 'mm', min: 0.1, step: 0.5 },
      {
        key: 'open_face',
        label: 'Open face',
        kind: 'select',
        defaultValue: 'top',
        options: [
          { value: 'top', label: 'Top' },
          { value: 'bottom', label: 'Bottom' },
          { value: 'front', label: 'Front' },
          { value: 'back', label: 'Back' },
          { value: 'left', label: 'Left' },
          { value: 'right', label: 'Right' },
          { value: 'none', label: 'None (closed shell)' },
        ],
      },
    ],
    defaults: { type: 'shell', thickness_m: 0.001, open_face: 'top' },
  },
  {
    type: 'mirror',
    label: 'Mirror',
    base: false,
    summary: 'Reflect the solid across an origin plane.',
    fields: [
      {
        key: 'plane',
        label: 'Mirror plane',
        kind: 'select',
        options: [
          { value: 'xy', label: 'XY plane' },
          { value: 'xz', label: 'XZ plane' },
          { value: 'yz', label: 'YZ plane' },
        ],
      },
      { key: 'keep_original', label: 'Keep original solid', kind: 'boolean', defaultValue: true },
    ],
    defaults: { type: 'mirror', plane: 'yz', keep_original: true },
  },
  {
    type: 'linear_pattern',
    label: 'Linear pattern',
    base: false,
    summary: 'Union translated copies along a direction vector.',
    fields: [
      { key: 'direction', label: 'Direction (unitless x, y, z)', kind: 'vector3' },
      { key: 'spacing_m', label: 'Spacing', kind: 'mm', min: 0.1, step: 0.5 },
      { key: 'count', label: 'Count', kind: 'number', min: 2, max: 24, step: 1 },
    ],
    defaults: { type: 'linear_pattern', direction: [1, 0, 0], spacing_m: 0.01, count: 2 },
  },
  {
    type: 'circular_pattern',
    label: 'Circular pattern',
    base: false,
    summary: 'Union copies rotated around an origin axis.',
    fields: [
      { key: 'axis', label: 'Axis', kind: 'select', options: AXIS_OPTIONS },
      { key: 'count', label: 'Count', kind: 'number', min: 2, max: 24, step: 1 },
      { key: 'angle_deg', label: 'Total angle', kind: 'deg', min: 0.1, max: 360, step: 1, defaultValue: 360 },
    ],
    defaults: { type: 'circular_pattern', axis: 'z', count: 2, angle_deg: 360 },
  },
  {
    type: 'boolean',
    label: 'Boolean',
    base: false,
    summary: 'Combine the current solid with an inline base tool.',
    fields: [
      {
        key: 'operation',
        label: 'Operation',
        kind: 'select',
        options: [
          { value: 'union', label: 'Union' },
          { value: 'cut', label: 'Cut' },
          { value: 'intersect', label: 'Intersect' },
        ],
      },
      { key: 'tool', label: 'Tool base feature (JSON)', kind: 'json' },
    ],
    defaults: {
      type: 'boolean',
      operation: 'cut',
      tool: { type: 'cylinder', radius_m: 0.002, height_m: 0.01 },
    },
  },
  {
    type: 'translate',
    label: 'Translate',
    base: false,
    summary: 'Move the current solid by a vector.',
    fields: [{ key: 'vector_m', label: 'Translation vector', kind: 'vector3_mm' }],
    defaults: { type: 'translate', vector_m: [0.01, 0, 0] },
  },
  {
    type: 'rotate',
    label: 'Rotate',
    base: false,
    summary: 'Rotate the current solid by X, Y, and Z angles.',
    fields: [{ key: 'angles_deg', label: 'Rotation angles', kind: 'vector3_deg' }],
    defaults: { type: 'rotate', angles_deg: [0, 0, 90] },
  },
];

const FEATURE_DEFINITION_BY_TYPE = new Map(
  FEATURE_DEFINITIONS.map((definition) => [definition.type, definition]),
);

function isObjectRecord(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function cloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function cloneParameters(parameters: JsonObject): JsonObject {
  return cloneJson(parameters);
}

export function formatStructuredJson(parameters: JsonObject): string {
  return JSON.stringify(parameters, null, 2);
}

export function parseStructuredJson(text: string): { parameters: JsonObject | null; error: string | null } {
  if (!text.trim()) {
    return { parameters: null, error: 'JSON parameters are empty.' };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch (error) {
    return {
      parameters: null,
      error: `JSON could not be parsed: ${error instanceof Error ? error.message : String(error)}`,
    };
  }
  if (!isObjectRecord(parsed)) {
    return { parameters: null, error: 'CAD parameters must be a JSON object.' };
  }
  return { parameters: parsed, error: null };
}

function featureArray(parameters: JsonObject): unknown[] {
  return Array.isArray(parameters.features) ? parameters.features : [];
}

export function createFeature(type: string): JsonObject {
  const definition = FEATURE_DEFINITION_BY_TYPE.get(type);
  if (!definition) throw new Error(`Unsupported feature type: ${type}`);
  return cloneJson(definition.defaults);
}

export function appendFeature(parameters: JsonObject, type: string): JsonObject {
  const next = cloneParameters(parameters);
  const features = featureArray(next).slice();
  const definition = FEATURE_DEFINITION_BY_TYPE.get(type);
  if (!definition) return next;
  if (features.length === 0 && !definition.base) return next;
  if (features.length >= 24) return next;
  features.push(createFeature(type));
  next.features = features;
  return next;
}

export function removeFeatureAt(parameters: JsonObject, index: number): JsonObject {
  const next = cloneParameters(parameters);
  const features = featureArray(next).slice();
  if (index < 0 || index >= features.length) return next;
  features.splice(index, 1);
  next.features = features;
  return next;
}

export function moveFeature(parameters: JsonObject, index: number, direction: 'up' | 'down'): JsonObject {
  const next = cloneParameters(parameters);
  const features = featureArray(next).slice();
  const target = direction === 'up' ? index - 1 : index + 1;
  if (index < 0 || index >= features.length || target < 0 || target >= features.length) return next;
  const moved = features[index];
  features[index] = features[target];
  features[target] = moved;
  next.features = features;
  return next;
}

export function replaceFeatureAt(parameters: JsonObject, index: number, feature: unknown): JsonObject {
  const next = cloneParameters(parameters);
  const features = featureArray(next).slice();
  if (index < 0 || index >= features.length) return next;
  features[index] = feature;
  next.features = features;
  return next;
}

export function setFeatureField(
  parameters: JsonObject,
  index: number,
  key: string,
  value: JsonValue,
): JsonObject {
  const next = cloneParameters(parameters);
  const features = featureArray(next).slice();
  const current = features[index];
  if (index < 0 || index >= features.length || !isObjectRecord(current)) return next;

  if (current.type === 'extrude' && key === 'shape' && typeof value === 'string' && value in EXTRUDE_SHAPE_DEFAULTS) {
    const updated: JsonObject = {
      type: 'extrude',
      shape: value,
      ...cloneJson(EXTRUDE_SHAPE_DEFAULTS[value]),
    };
    if ('translate_m' in current) updated.translate_m = cloneJson(current.translate_m);
    if ('rotate_deg' in current) updated.rotate_deg = cloneJson(current.rotate_deg);
    features[index] = updated;
    next.features = features;
    return next;
  }

  const updated: JsonObject = { ...current };
  if (value === undefined) {
    delete updated[key];
  } else {
    updated[key] = cloneJson(value);
  }
  if (current.type === 'hole' && key === 'through') {
    if (value === true) {
      delete updated.depth_m;
    } else if (!('depth_m' in updated)) {
      updated.depth_m = 0.002;
    }
  }
  features[index] = updated;
  next.features = features;
  return next;
}

function assemblyComponents(parameters: JsonObject): unknown[] {
  return Array.isArray(parameters.components) ? parameters.components : [];
}

function componentNames(parameters: JsonObject): string[] {
  return assemblyComponents(parameters)
    .filter(isObjectRecord)
    .map((component) => component.name)
    .filter((name): name is string => typeof name === 'string');
}

export function setAssemblyName(parameters: JsonObject, name: string): JsonObject {
  const next = cloneParameters(parameters);
  if (name === '') {
    delete next.name;
  } else {
    next.name = name;
  }
  return next;
}

export function renameAssemblyComponent(parameters: JsonObject, index: number, name: string): JsonObject {
  const next = cloneParameters(parameters);
  const components = assemblyComponents(next).slice();
  const component = components[index];
  if (index < 0 || index >= components.length || !isObjectRecord(component)) return next;
  const previous = component.name;
  components[index] = { ...component, name };
  next.components = components;
  if (typeof previous === 'string' && Array.isArray(next.mates)) {
    next.mates = next.mates.map((mate) => {
      if (!isObjectRecord(mate)) return mate;
      const updated = { ...mate };
      if (updated.component === previous) updated.component = name;
      if (updated.target === previous) updated.target = name;
      return updated;
    });
  }
  return next;
}

export function appendAssemblyMate(parameters: JsonObject): JsonObject {
  const next = cloneParameters(parameters);
  const names = componentNames(next);
  if (names.length < 2) return next;
  const mates = Array.isArray(next.mates) ? next.mates.slice() : [];
  if (mates.length >= 24) return next;
  mates.push({ type: 'coincident', component: names[1], target: names[0] });
  next.mates = mates;
  return next;
}

export function removeMateAt(parameters: JsonObject, index: number): JsonObject {
  const next = cloneParameters(parameters);
  const mates = Array.isArray(next.mates) ? next.mates.slice() : [];
  if (index < 0 || index >= mates.length) return next;
  mates.splice(index, 1);
  next.mates = mates;
  return next;
}

export function setMateField(
  parameters: JsonObject,
  index: number,
  key: string,
  value: JsonValue,
): JsonObject {
  const next = cloneParameters(parameters);
  const mates = Array.isArray(next.mates) ? next.mates.slice() : [];
  const current = mates[index];
  if (index < 0 || index >= mates.length || !isObjectRecord(current)) return next;
  const updated: JsonObject = { ...current };
  if (value === undefined) {
    delete updated[key];
  } else {
    updated[key] = cloneJson(value);
  }
  if (key === 'type') {
    if (value === 'distance') {
      const hasVectorAxis = Array.isArray(updated.axis)
        && updated.axis.length === 3
        && updated.axis.every((item) => typeof item === 'number' && Number.isFinite(item));
      if (!hasVectorAxis) updated.axis = [1, 0, 0];
      if (typeof updated.offset_m !== 'number' || !Number.isFinite(updated.offset_m)) updated.offset_m = 0;
      delete updated.angle_deg;
    } else if (value === 'angle') {
      delete updated.component_point_m;
      delete updated.target_point_m;
      delete updated.offset_m;
      if (updated.axis !== 'x' && updated.axis !== 'y' && updated.axis !== 'z') updated.axis = 'z';
      if (typeof updated.angle_deg !== 'number' || !Number.isFinite(updated.angle_deg)) updated.angle_deg = 0;
    } else if (value === 'coincident') {
      delete updated.axis;
      delete updated.offset_m;
      delete updated.angle_deg;
    }
  }
  mates[index] = updated;
  next.mates = mates;
  return next;
}

function formatNumber(value: number): string {
  if (!Number.isFinite(value)) return '';
  return String(Number(value.toPrecision(12)));
}

function displayValue(value: JsonValue, kind: FieldKind, defaultValue: JsonValue): string {
  const actual = value === undefined ? defaultValue : value;
  if (typeof actual !== 'number' || !Number.isFinite(actual)) return '';
  if (kind === 'mm') return formatNumber(actual * 1000);
  return formatNumber(actual);
}

function parseNumberInput(raw: string, kind: FieldKind): number | undefined {
  if (raw.trim() === '') return undefined;
  const numeric = Number(raw);
  if (!Number.isFinite(numeric)) return undefined;
  if (kind === 'mm') return Number((numeric / 1000).toPrecision(12));
  return numeric;
}

function vectorBase(value: JsonValue, kind: FieldKind): [number, number, number] {
  const fallbackZero = [0, 0, 0];
  if (Array.isArray(value) && value.length === 3 && value.every((item) => typeof item === 'number' && Number.isFinite(item))) {
    const factor = kind === 'vector3_mm' ? 1000 : 1;
    return [
      Number(((value[0] as number) * factor).toPrecision(12)),
      Number(((value[1] as number) * factor).toPrecision(12)),
      Number(((value[2] as number) * factor).toPrecision(12)),
    ];
  }
  return fallbackZero as [number, number, number];
}

function vectorDisplay(value: JsonValue, kind: FieldKind): [string, string, string] {
  if (!Array.isArray(value) || value.length !== 3) return ['', '', ''];
  return [0, 1, 2].map((index) => {
    const item = value[index];
    if (typeof item !== 'number' || !Number.isFinite(item)) return '';
    return formatNumber(kind === 'vector3_mm' ? item * 1000 : item);
  }) as [string, string, string];
}

function updateVectorComponent(
  value: JsonValue,
  kind: FieldKind,
  axisIndex: number,
  raw: string,
): number[] | undefined {
  if (raw.trim() === '') {
    if (!Array.isArray(value) || value.length !== 3) return undefined;
    const next = vectorBase(value, kind);
    next[axisIndex] = 0;
    return kind === 'vector3_mm' ? next.map((item) => Number((item / 1000).toPrecision(12))) : next;
  }
  const numeric = Number(raw);
  if (!Number.isFinite(numeric)) return undefined;
  const next = vectorBase(value, kind);
  next[axisIndex] = numeric;
  return kind === 'vector3_mm' ? next.map((item) => Number((item / 1000).toPrecision(12))) : next;
}

function fieldIsVisible(field: FeatureField, feature: JsonObject): boolean {
  if (!field.visibleWhen) return true;
  const { key, equals } = field.visibleWhen;
  let actual = feature[key];
  if (actual === undefined) {
    if (key === 'through') actual = false;
    else if (key === 'shape') actual = 'rectangle';
  }
  return actual === equals;
}

interface JsonFieldEditorProps {
  label: string;
  value: JsonValue;
  disabled: boolean;
  testId: string;
  onChange: (next: JsonValue) => void;
}

const JsonFieldEditor: React.FC<JsonFieldEditorProps> = ({ label, value, disabled, testId, onChange }) => {
  const serialized = value === undefined ? '' : JSON.stringify(value, null, 2);
  const [draft, setDraft] = useState(serialized);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setDraft(serialized);
    setError(null);
  }, [serialized]);

  return (
    <label className="block">
      <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>{label}</span>
      <textarea
        data-testid={testId}
        className="af-input w-full text-xs font-mono"
        rows={3}
        spellCheck={false}
        value={draft}
        disabled={disabled}
        onChange={(event) => {
          setDraft(event.target.value);
          setError(null);
        }}
        onBlur={() => {
          if (draft.trim() === '') {
            onChange(undefined);
            setError(null);
            return;
          }
          try {
            const parsed: unknown = JSON.parse(draft);
            onChange(parsed);
            setError(null);
          } catch (parseError) {
            setError(parseError instanceof Error ? parseError.message : String(parseError));
          }
        }}
      />
      {error && (
        <span role="alert" className="block text-xs mt-1" style={{ color: '#ff8fa3', fontSize: 10 }}>
          JSON fallback error: {error}
        </span>
      )}
    </label>
  );
};

interface VectorInputProps {
  label: string;
  value: JsonValue;
  kind: FieldKind;
  disabled: boolean;
  testId: string;
  onChange: (next: number[] | undefined) => void;
}

const VectorInput: React.FC<VectorInputProps> = ({ label, value, kind, disabled, testId, onChange }) => {
  const displayed = vectorDisplay(value, kind);
  const unit = kind === 'vector3_mm' ? 'mm' : kind === 'vector3_deg' ? 'deg' : '';
  return (
    <fieldset className="rounded-md px-2 py-1.5" style={{ border: '1px solid rgba(0,212,255,0.10)' }}>
      <legend className="text-xs px-1" style={{ color: '#8ba8cc', fontSize: 10 }}>
        {label}{unit ? ` (${unit})` : ''}
      </legend>
      <div className="grid grid-cols-3 gap-2">
        {displayed.map((shown, axisIndex) => (
          <label key={axisIndex} className="block">
            <span className="text-xs" style={{ color: '#7688a6', fontSize: 9 }}>
              {['X', 'Y', 'Z'][axisIndex]}
            </span>
            <input
              data-testid={`${testId}-${['x', 'y', 'z'][axisIndex]}`}
              aria-label={`${label} ${['X', 'Y', 'Z'][axisIndex]}`}
              type="number"
              step={kind === 'vector3_deg' || kind === 'vector3' ? 1 : 0.5}
              className="af-input w-full text-xs"
              value={shown}
              disabled={disabled}
              onChange={(event) => onChange(updateVectorComponent(value, kind, axisIndex, event.target.value))}
            />
          </label>
        ))}
      </div>
    </fieldset>
  );
};

interface GeneralFeatureEditorProps {
  parameters: JsonObject;
  disabled: boolean;
  onParametersChange: (next: JsonObject) => void;
}

const GeneralFeatureTree: React.FC<GeneralFeatureEditorProps> = ({
  parameters,
  disabled,
  onParametersChange,
}) => {
  const features = featureArray(parameters);
  const [addType, setAddType] = useState('box');
  const canAddMore = features.length < 24;
  const baseOnly = features.length === 0;
  const availableAddOptions = FEATURE_DEFINITIONS.filter((definition) => !baseOnly || definition.base);
  const selectedAddType = availableAddOptions.some((definition) => definition.type === addType)
    ? addType
    : availableAddOptions[0]?.type ?? 'box';

  return (
    <div className="mt-2">
      <div className="flex flex-wrap items-end gap-2">
        <label className="block">
          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Add feature</span>
          <select
            data-testid="cad-feature-add-type"
            aria-label="Feature type to add"
            className="af-input text-xs"
            value={selectedAddType}
            disabled={disabled || !canAddMore}
            onChange={(event) => setAddType(event.target.value)}
          >
            {availableAddOptions.map((definition) => (
              <option key={definition.type} value={definition.type}>
                {definition.label} · {definition.type}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          data-testid="cad-feature-add"
          disabled={disabled || !canAddMore}
          onClick={() => onParametersChange(appendFeature(parameters, selectedAddType))}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
          style={{
            background: 'rgba(0,212,255,0.10)',
            border: '1px solid rgba(0,212,255,0.30)',
            color: disabled || !canAddMore ? '#5b6580' : '#00d4ff',
          }}
        >
          <Plus size={12} /> Add feature
        </button>
        <span className="text-xs" style={{ color: '#7688a6', fontSize: 10 }} data-testid="cad-feature-count">
          {features.length} of 24 features
        </span>
      </div>
      {baseOnly && (
        <p className="text-xs mt-1" style={{ color: '#7688a6', fontSize: 10 }}>
          The first feature must be a base feature that creates the solid.
        </p>
      )}

      <div className="space-y-3 mt-3" data-testid="cad-feature-tree-list">
        {features.map((rawFeature, index) => {
          if (!isObjectRecord(rawFeature)) {
            return (
              <div
                key={`invalid-${index}`}
                data-testid={`cad-feature-${index}`}
                className="rounded-md p-3"
                style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(255,143,163,0.35)' }}
              >
                <div className="text-xs font-semibold" style={{ color: '#ff8fa3' }}>
                  Feature {index + 1} is not a JSON object
                </div>
                <p className="text-xs mt-1" style={{ color: '#8ba8cc', fontSize: 10 }}>
                  Fix features[{index}] in the JSON textarea below.
                </p>
              </div>
            );
          }
          const feature = rawFeature;
          const type = typeof feature.type === 'string' ? feature.type : '';
          const definition = FEATURE_DEFINITION_BY_TYPE.get(type);
          if (!definition) {
            return (
              <div
                key={`unknown-${index}`}
                data-testid={`cad-feature-${index}`}
                className="rounded-md p-3"
                style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(255,170,0,0.30)' }}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>
                    Feature {index + 1} · unknown type {type ? `"${type}"` : '(missing)'}
                  </span>
                  <div className="ml-auto flex gap-1">
                    <button
                      type="button"
                      data-testid={`cad-feature-move-up-${index}`}
                      aria-label={`Move feature ${index + 1} up`}
                      disabled={disabled || index === 0}
                      onClick={() => onParametersChange(moveFeature(parameters, index, 'up'))}
                      className="px-2 py-1 rounded text-xs"
                      style={{ background: 'rgba(0,212,255,0.10)', border: '1px solid rgba(0,212,255,0.25)', color: disabled || index === 0 ? '#5b6580' : '#00d4ff' }}
                    >
                      <ArrowUp size={11} />
                    </button>
                    <button
                      type="button"
                      data-testid={`cad-feature-move-down-${index}`}
                      aria-label={`Move feature ${index + 1} down`}
                      disabled={disabled || index === features.length - 1}
                      onClick={() => onParametersChange(moveFeature(parameters, index, 'down'))}
                      className="px-2 py-1 rounded text-xs"
                      style={{ background: 'rgba(0,212,255,0.10)', border: '1px solid rgba(0,212,255,0.25)', color: disabled || index === features.length - 1 ? '#5b6580' : '#00d4ff' }}
                    >
                      <ArrowDown size={11} />
                    </button>
                    <button
                      type="button"
                      data-testid={`cad-feature-remove-${index}`}
                      aria-label={`Remove feature ${index + 1}`}
                      disabled={disabled}
                      onClick={() => onParametersChange(removeFeatureAt(parameters, index))}
                      className="px-2 py-1 rounded text-xs"
                      style={{ background: 'rgba(255,59,92,0.10)', border: '1px solid rgba(255,59,92,0.30)', color: disabled ? '#5b6580' : '#ff8fa3' }}
                    >
                      <Trash2 size={11} />
                    </button>
                  </div>
                </div>
                <JsonFieldEditor
                  label="Feature object (JSON fallback)"
                  value={feature}
                  disabled={disabled}
                  testId={`cad-feature-json-${index}`}
                  onChange={(next) => onParametersChange(replaceFeatureAt(parameters, index, next))}
                />
              </div>
            );
          }

          return (
            <div
              key={`${index}-${type}`}
              data-testid={`cad-feature-${index}`}
              className="rounded-md p-3"
              style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(0,212,255,0.10)' }}
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>
                  {index + 1}. {definition.label}
                </span>
                <span className="text-xs font-mono" style={{ color: '#7688a6', fontSize: 10 }}>
                  {definition.type}
                </span>
                {definition.base && (
                  <span className="text-xs px-1.5 py-0.5 rounded" style={{ color: '#00d4ff', background: 'rgba(0,212,255,0.08)', fontSize: 9 }}>
                    base solid
                  </span>
                )}
                <div className="ml-auto flex gap-1">
                  <button
                    type="button"
                    data-testid={`cad-feature-move-up-${index}`}
                    aria-label={`Move feature ${index + 1} up`}
                    disabled={disabled || index === 0}
                    onClick={() => onParametersChange(moveFeature(parameters, index, 'up'))}
                    className="px-2 py-1 rounded text-xs"
                    style={{ background: 'rgba(0,212,255,0.10)', border: '1px solid rgba(0,212,255,0.25)', color: disabled || index === 0 ? '#5b6580' : '#00d4ff' }}
                  >
                    <ArrowUp size={11} />
                  </button>
                  <button
                    type="button"
                    data-testid={`cad-feature-move-down-${index}`}
                    aria-label={`Move feature ${index + 1} down`}
                    disabled={disabled || index === features.length - 1}
                    onClick={() => onParametersChange(moveFeature(parameters, index, 'down'))}
                    className="px-2 py-1 rounded text-xs"
                    style={{ background: 'rgba(0,212,255,0.10)', border: '1px solid rgba(0,212,255,0.25)', color: disabled || index === features.length - 1 ? '#5b6580' : '#00d4ff' }}
                  >
                    <ArrowDown size={11} />
                  </button>
                  <button
                    type="button"
                    data-testid={`cad-feature-remove-${index}`}
                    aria-label={`Remove feature ${index + 1}`}
                    disabled={disabled}
                    onClick={() => onParametersChange(removeFeatureAt(parameters, index))}
                    className="px-2 py-1 rounded text-xs"
                    style={{ background: 'rgba(255,59,92,0.10)', border: '1px solid rgba(255,59,92,0.30)', color: disabled ? '#5b6580' : '#ff8fa3' }}
                  >
                    <Trash2 size={11} />
                  </button>
                </div>
              </div>
              <p className="text-xs mt-1" style={{ color: '#7688a6', fontSize: 10 }}>{definition.summary}</p>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mt-2">
                {definition.fields.filter((field) => fieldIsVisible(field, feature)).map((field) => {
                  const testBase = `cad-feature-${index}-${field.key}`;
                  if (field.kind === 'json') {
                    return (
                      <div key={field.key} className="md:col-span-2">
                        <JsonFieldEditor
                          label={field.label}
                          value={feature[field.key]}
                          disabled={disabled}
                          testId={testBase}
                          onChange={(next) => onParametersChange(setFeatureField(parameters, index, field.key, next))}
                        />
                      </div>
                    );
                  }
                  if (field.kind === 'vector3_mm' || field.kind === 'vector3_deg' || field.kind === 'vector3') {
                    return (
                      <div key={field.key} className="md:col-span-2">
                        <VectorInput
                          label={field.label}
                          value={feature[field.key]}
                          kind={field.kind}
                          disabled={disabled}
                          testId={testBase}
                          onChange={(next) => onParametersChange(setFeatureField(parameters, index, field.key, next))}
                        />
                      </div>
                    );
                  }
                  if (field.kind === 'boolean') {
                    const actual = feature[field.key] === undefined ? field.defaultValue : feature[field.key];
                    return (
                      <label key={field.key} className="flex items-center gap-2 text-xs" style={{ color: '#cfe4ff' }}>
                        <input
                          data-testid={testBase}
                          type="checkbox"
                          checked={actual === true}
                          disabled={disabled}
                          onChange={(event) => onParametersChange(setFeatureField(parameters, index, field.key, event.target.checked))}
                        />
                        {field.label}
                      </label>
                    );
                  }
                  if (field.kind === 'select') {
                    const actual = feature[field.key] === undefined ? field.defaultValue : feature[field.key];
                    return (
                      <label key={field.key} className="block">
                        <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>{field.label}</span>
                        <select
                          data-testid={testBase}
                          className="af-input w-full text-xs"
                          value={typeof actual === 'string' ? actual : ''}
                          disabled={disabled}
                          onChange={(event) => onParametersChange(setFeatureField(parameters, index, field.key, event.target.value))}
                        >
                          {(field.options ?? []).map((option) => (
                            <option key={option.value} value={option.value}>{option.label}</option>
                          ))}
                        </select>
                      </label>
                    );
                  }
                  const unit = field.kind === 'mm' ? 'mm' : field.kind === 'deg' ? 'deg' : '';
                  return (
                    <label key={field.key} className="block">
                      <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>
                        {field.label}{unit ? ` (${unit})` : ''}{field.hint ? ` · ${field.hint}` : ''}
                      </span>
                      <input
                        data-testid={testBase}
                        type="number"
                        className="af-input w-full text-xs"
                        min={field.min}
                        max={field.max}
                        step={field.step ?? 'any'}
                        placeholder={field.placeholder}
                        value={displayValue(feature[field.key], field.kind, field.defaultValue)}
                        disabled={disabled}
                        onChange={(event) => onParametersChange(setFeatureField(
                          parameters,
                          index,
                          field.key,
                          parseNumberInput(event.target.value, field.kind),
                        ))}
                      />
                    </label>
                  );
                })}
              </div>
            </div>
          );
        })}
        {features.length === 0 && (
          <p className="text-xs" style={{ color: '#ffd27a', fontSize: 10 }}>
            No features yet. Add a base feature such as Box or Cylinder.
          </p>
        )}
      </div>
    </div>
  );
};

interface AssemblyEditorProps {
  parameters: JsonObject;
  disabled: boolean;
  onParametersChange: (next: JsonObject) => void;
}

const AssemblyStructureEditor: React.FC<AssemblyEditorProps> = ({
  parameters,
  disabled,
  onParametersChange,
}) => {
  const components = assemblyComponents(parameters);
  const names = componentNames(parameters);
  const mates = Array.isArray(parameters.mates) ? parameters.mates : [];
  const assemblyName = typeof parameters.name === 'string' ? parameters.name : '';
  const canAddMate = names.length >= 2 && mates.length < 24;

  return (
    <div className="mt-2 space-y-3">
      <label className="block">
        <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Assembly name (optional)</span>
        <input
          data-testid="cad-assembly-name"
          aria-label="Assembly name"
          type="text"
          className="af-input w-full text-xs"
          maxLength={32}
          placeholder="e.g. left-right-pair"
          value={assemblyName}
          disabled={disabled}
          onChange={(event) => onParametersChange(setAssemblyName(parameters, event.target.value))}
        />
      </label>

      <div data-testid="cad-assembly-components">
        <div className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Components</div>
        <div className="space-y-2 mt-1.5">
          {components.map((rawComponent, index) => {
            if (!isObjectRecord(rawComponent)) {
              return (
                <div key={`invalid-component-${index}`} className="text-xs" style={{ color: '#ff8fa3', fontSize: 10 }}>
                  Component {index + 1} must be a JSON object.
                </div>
              );
            }
            const component = rawComponent;
            const componentName = typeof component.name === 'string' ? component.name : '';
            const featureCount = Array.isArray(component.features) ? component.features.length : 0;
            const translation = Array.isArray(component.translation_m)
              ? component.translation_m
                .map((item) => (typeof item === 'number' && Number.isFinite(item) ? formatNumber(item * 1000) : '0'))
                .join(', ')
              : '0, 0, 0';
            const rotation = Array.isArray(component.rotation_deg)
              ? component.rotation_deg
                .map((item) => (typeof item === 'number' && Number.isFinite(item) ? formatNumber(item) : '0'))
                .join(', ')
              : '0, 0, 0';
            return (
              <div
                key={`component-${index}`}
                data-testid={`cad-assembly-component-${index}`}
                className="rounded-md p-2"
                style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(0,212,255,0.10)' }}
              >
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2 items-end">
                  <label className="block">
                    <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Component {index + 1} name</span>
                    <input
                      data-testid={`cad-assembly-component-name-${index}`}
                      type="text"
                      className="af-input w-full text-xs"
                      maxLength={32}
                      value={componentName}
                      disabled={disabled}
                      onChange={(event) => onParametersChange(renameAssemblyComponent(parameters, index, event.target.value))}
                    />
                  </label>
                  <div className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
                    {featureCount} feature{featureCount === 1 ? '' : 's'} · translation [{translation}] mm · rotation [{rotation}] deg
                  </div>
                </div>
                <p className="text-xs mt-1" style={{ color: '#7688a6', fontSize: 9 }}>
                  Edit this component&apos;s feature list in the assembly JSON below.
                </p>
              </div>
            );
          })}
          {components.length === 0 && (
            <p className="text-xs" style={{ color: '#ffd27a', fontSize: 10 }}>
              No components found. Add two to twelve components in the JSON below.
            </p>
          )}
        </div>
      </div>

      <div data-testid="cad-assembly-mates">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>Mates</span>
          <button
            type="button"
            data-testid="cad-mate-add"
            disabled={disabled || !canAddMate}
            onClick={() => onParametersChange(appendAssemblyMate(parameters))}
            className="flex items-center gap-1.5 px-2 py-1 rounded text-xs"
            style={{
              background: 'rgba(0,212,255,0.10)',
              border: '1px solid rgba(0,212,255,0.30)',
              color: disabled || !canAddMate ? '#5b6580' : '#00d4ff',
            }}
          >
            <Plus size={11} /> Add mate
          </button>
          <span className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
            Coincident or distance mates adjust translation; angle mates rotate the component relative to the target around X, Y, or Z.
          </span>
        </div>
        <div className="space-y-2 mt-1.5">
          {mates.map((rawMate, index) => {
            if (!isObjectRecord(rawMate)) {
              return (
                <div key={`invalid-mate-${index}`} className="text-xs" style={{ color: '#ff8fa3', fontSize: 10 }}>
                  Mate {index + 1} must be a JSON object.
                </div>
              );
            }
            const mate = rawMate;
            const mateType = typeof mate.type === 'string' ? mate.type : '';
            const knownType = mateType === 'coincident' || mateType === 'distance' || mateType === 'angle';
            const componentValue = typeof mate.component === 'string' ? mate.component : '';
            const targetValue = typeof mate.target === 'string' ? mate.target : '';
            return (
              <div
                key={`mate-${index}`}
                data-testid={`cad-assembly-mate-${index}`}
                className="rounded-md p-2"
                style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(0,212,255,0.10)' }}
              >
                <div className="flex flex-wrap items-end gap-2">
                  <label className="block">
                    <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Mate {index + 1} type</span>
                    {knownType ? (
                      <select
                        data-testid={`cad-mate-type-${index}`}
                        className="af-input text-xs"
                        value={mateType}
                        disabled={disabled}
                        onChange={(event) => onParametersChange(setMateField(parameters, index, 'type', event.target.value))}
                      >
                        <option value="coincident">Coincident · points meet</option>
                        <option value="distance">Distance · offset along axis</option>
                        <option value="angle">Angle · rotate relative to target</option>
                      </select>
                    ) : (
                      <span className="block text-xs" style={{ color: '#ffd27a', fontSize: 10 }}>
                        Advanced mate type &quot;{mateType || 'missing'}&quot;; edit in JSON.
                      </span>
                    )}
                  </label>
                  <label className="block">
                    <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Component</span>
                    <select
                      data-testid={`cad-mate-component-${index}`}
                      className="af-input text-xs"
                      value={componentValue}
                      disabled={disabled}
                      onChange={(event) => onParametersChange(setMateField(parameters, index, 'component', event.target.value))}
                    >
                      {!names.includes(componentValue) && componentValue !== '' && (
                        <option value={componentValue}>{componentValue}</option>
                      )}
                      {names.map((name) => (
                        <option key={name} value={name}>{name}</option>
                      ))}
                    </select>
                  </label>
                  <label className="block">
                    <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Target</span>
                    <select
                      data-testid={`cad-mate-target-${index}`}
                      className="af-input text-xs"
                      value={targetValue}
                      disabled={disabled}
                      onChange={(event) => onParametersChange(setMateField(parameters, index, 'target', event.target.value))}
                    >
                      {!names.includes(targetValue) && targetValue !== '' && (
                        <option value={targetValue}>{targetValue}</option>
                      )}
                      {names.map((name) => (
                        <option key={name} value={name}>{name}</option>
                      ))}
                    </select>
                  </label>
                  <button
                    type="button"
                    data-testid={`cad-mate-remove-${index}`}
                    aria-label={`Remove mate ${index + 1}`}
                    disabled={disabled}
                    onClick={() => onParametersChange(removeMateAt(parameters, index))}
                    className="ml-auto px-2 py-1 rounded text-xs"
                    style={{ background: 'rgba(255,59,92,0.10)', border: '1px solid rgba(255,59,92,0.30)', color: disabled ? '#5b6580' : '#ff8fa3' }}
                  >
                    <Trash2 size={11} />
                  </button>
                </div>
                {knownType && mateType === 'angle' && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2 mt-2">
                    <label className="block">
                      <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Rotation axis (target frame)</span>
                      <select
                        data-testid={`cad-mate-${index}-angle-axis`}
                        className="af-input w-full text-xs"
                        value={mate.axis === 'x' || mate.axis === 'y' || mate.axis === 'z' ? mate.axis : 'z'}
                        disabled={disabled}
                        onChange={(event) => onParametersChange(setMateField(parameters, index, 'axis', event.target.value))}
                      >
                        <option value="x">X axis</option>
                        <option value="y">Y axis</option>
                        <option value="z">Z axis</option>
                      </select>
                    </label>
                    <label className="block">
                      <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Angle (deg)</span>
                      <input
                        data-testid={`cad-mate-${index}-angle`}
                        type="number"
                        min={-360}
                        max={360}
                        step={1}
                        className="af-input w-full text-xs"
                        value={displayValue(mate.angle_deg, 'deg', 0)}
                        disabled={disabled}
                        onChange={(event) => onParametersChange(setMateField(
                          parameters,
                          index,
                          'angle_deg',
                          parseNumberInput(event.target.value, 'deg'),
                        ))}
                      />
                    </label>
                  </div>
                )}
                {knownType && mateType !== 'angle' && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2 mt-2">
                    <VectorInput
                      label="Component point"
                      value={mate.component_point_m}
                      kind="vector3_mm"
                      disabled={disabled}
                      testId={`cad-mate-${index}-component-point`}
                      onChange={(next) => onParametersChange(setMateField(parameters, index, 'component_point_m', next))}
                    />
                    <VectorInput
                      label="Target point"
                      value={mate.target_point_m}
                      kind="vector3_mm"
                      disabled={disabled}
                      testId={`cad-mate-${index}-target-point`}
                      onChange={(next) => onParametersChange(setMateField(parameters, index, 'target_point_m', next))}
                    />
                    {mateType === 'distance' && (
                      <>
                        <VectorInput
                          label="Offset axis"
                          value={mate.axis}
                          kind="vector3"
                          disabled={disabled}
                          testId={`cad-mate-${index}-axis`}
                          onChange={(next) => onParametersChange(setMateField(parameters, index, 'axis', next))}
                        />
                        <label className="block self-end">
                          <span className="text-xs" style={{ color: '#8ba8cc', fontSize: 10 }}>Offset (mm)</span>
                          <input
                            data-testid={`cad-mate-${index}-offset`}
                            type="number"
                            step={0.5}
                            className="af-input w-full text-xs"
                            value={displayValue(mate.offset_m, 'mm', 0)}
                            disabled={disabled}
                            onChange={(event) => onParametersChange(setMateField(
                              parameters,
                              index,
                              'offset_m',
                              parseNumberInput(event.target.value, 'mm'),
                            ))}
                          />
                        </label>
                      </>
                    )}
                  </div>
                )}
              </div>
            );
          })}
          {mates.length === 0 && (
            <p className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
              No mates. Add a coincident, distance, or angle mate when two or more components exist.
            </p>
          )}
        </div>
      </div>
    </div>
  );
};

export interface FeatureTreeEditorProps {
  template: StructuredCadTemplate;
  value: string;
  onChange: (next: string) => void;
  disabled?: boolean;
}

export const FeatureTreeEditor: React.FC<FeatureTreeEditorProps> = ({
  template,
  value,
  onChange,
  disabled = false,
}) => {
  const parsed = useMemo(() => parseStructuredJson(value), [value]);
  const validationError = useMemo(
    () => (parsed.parameters ? validateAdvancedTemplateParameters(template, parsed.parameters) : null),
    [parsed.parameters, template],
  );
  const error = parsed.error ?? validationError;

  const commitParameters = (next: JsonObject) => onChange(formatStructuredJson(next));

  return (
    <div
      className="rounded-md p-3 mt-2"
      data-testid="cad-structured-editor"
      style={{ background: 'rgba(0,0,0,0.20)', border: '1px solid rgba(0,212,255,0.12)' }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-semibold" style={{ color: '#e8f4ff' }}>
          {template === 'general-3d' ? 'Feature tree editor' : 'Assembly component and mate editor'}
        </span>
        <span className="text-xs" style={{ color: '#7688a6', fontSize: 10 }}>
          Structured edits write back to the JSON below. JSON lengths are metres; length inputs show millimetres.
        </span>
      </div>
      {error && (
        <div
          role="alert"
          data-testid="cad-structured-error"
          className="rounded-md px-2 py-1.5 mt-2 text-xs"
          style={{ color: '#ffd27a', background: 'rgba(255,170,0,0.06)', border: '1px solid rgba(255,170,0,0.25)', fontSize: 10 }}
        >
          {parsed.error ? parsed.error : `Validation: ${validationError}`} The raw JSON is unchanged; fix it in the textarea below.
        </div>
      )}
      {parsed.parameters && template === 'general-3d' && (
        <GeneralFeatureTree
          parameters={parsed.parameters}
          disabled={disabled}
          onParametersChange={commitParameters}
        />
      )}
      {parsed.parameters && template === 'assembly-3d' && (
        <AssemblyStructureEditor
          parameters={parsed.parameters}
          disabled={disabled}
          onParametersChange={commitParameters}
        />
      )}
    </div>
  );
};

export default FeatureTreeEditor;
