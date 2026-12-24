// Deterministic 2D CAD sketch model, validation, undo/redo, and file export.
//
// This is an original, self-contained browser sketch layer. It is not a B-rep
// kernel and it does not read or write DWG/STEP. All coordinates are millimetres
// in a right-handed 2D plane (X right, Y up). Every mutation is atomic and
// creates one undo step.

export const CAD_SKETCH_SCHEMA = 'aeroforge.cad-sketch.v1' as const;
export const CAD_SKETCH_STORAGE_KEY = 'aeroforge.cad.sketch.v1' as const;
export const CAD_SKETCH_UNITS = 'mm' as const;

export interface Point {
  x: number;
  y: number;
}

export interface Bounds {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

export interface SketchLayer {
  id: string;
  name: string;
  color: string;
  visible: boolean;
  locked: boolean;
}

interface BaseEntity {
  id: string;
  layer: string;
  color?: string;
}

export interface LineEntity extends BaseEntity {
  type: 'line';
  p1: Point;
  p2: Point;
}

export interface PolylineEntity extends BaseEntity {
  type: 'polyline';
  points: Point[];
  closed: boolean;
}

export interface RectangleEntity extends BaseEntity {
  type: 'rectangle';
  origin: Point;
  width: number;
  height: number;
  rotationDeg?: number;
}

export interface CircleEntity extends BaseEntity {
  type: 'circle';
  center: Point;
  radius: number;
}

export interface ArcEntity extends BaseEntity {
  type: 'arc';
  center: Point;
  radius: number;
  startAngleDeg: number;
  endAngleDeg: number;
}

export interface EllipseEntity extends BaseEntity {
  type: 'ellipse';
  center: Point;
  radiusX: number;
  radiusY: number;
  rotationDeg?: number;
}

export interface SplineEntity extends BaseEntity {
  type: 'spline';
  points: Point[];
  closed?: boolean;
}

export interface TextEntity extends BaseEntity {
  type: 'text';
  position: Point;
  value: string;
  height: number;
  rotationDeg?: number;
}

export interface DimensionEntity extends BaseEntity {
  type: 'dimension';
  start: Point;
  end: Point;
  offset: number;
  label?: string;
}

export type SketchEntity =
  | LineEntity
  | PolylineEntity
  | RectangleEntity
  | CircleEntity
  | ArcEntity
  | EllipseEntity
  | SplineEntity
  | TextEntity
  | DimensionEntity
  | InsertEntity;

export type BlockEntity = Exclude<SketchEntity, InsertEntity>;

export interface InsertEntity extends BaseEntity {
  type: 'insert';
  blockId: string;
  position: Point;
  scaleX: number;
  scaleY: number;
  rotationDeg: number;
}

export interface SketchBlockDefinition {
  id: string;
  name: string;
  entities: BlockEntity[];
}

export type SketchEntityType = SketchEntity['type'];
export interface CadSketchDocument {
  schema: typeof CAD_SKETCH_SCHEMA;
  name: string;
  revision: number;
  units: typeof CAD_SKETCH_UNITS;
  layers: SketchLayer[];
  entities: SketchEntity[];
  blocks: SketchBlockDefinition[];
  nextId: number;
}

export interface CadSketchState {
  document: CadSketchDocument;
  past: CadSketchDocument[];
  future: CadSketchDocument[];
}

export interface CadSketchOperationOutcome {
  ok: boolean;
  state: CadSketchState;
  result?: Record<string, unknown>;
  error?: string;
  code?: string;
}

export interface EntityMeasure {
  length: number;
  area: number;
  bounds: Bounds;
}

const HEX_COLOR = /^#[0-9a-fA-F]{6}$/;
const MAX_HISTORY = 100;

class SketchInputError extends Error {
  code: string;
  constructor(message: string, code = 'invalid_operation') {
    super(message);
    this.name = 'SketchInputError';
    this.code = code;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function fail(state: CadSketchState, error: string, code = 'invalid_operation'): CadSketchOperationOutcome {
  return { ok: false, state, error, code };
}

function assertOnlyKeys(value: Record<string, unknown>, allowed: readonly string[], label: string): void {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) throw new SketchInputError(`${label} has unknown field "${key}".`, 'unknown_field');
  }
}

function requireString(value: unknown, label: string, maxLength = 500): string {
  if (typeof value !== 'string') throw new SketchInputError(`${label} must be a string.`);
  const trimmed = value.trim();
  if (!trimmed) throw new SketchInputError(`${label} must not be empty.`);
  if (trimmed.length > maxLength) throw new SketchInputError(`${label} is too long.`);
  if (/[\r\n]/.test(trimmed)) throw new SketchInputError(`${label} must not contain a newline.`);
  return trimmed;
}

function requireOptionalString(value: unknown, label: string, maxLength = 500): string | undefined {
  if (value === undefined) return undefined;
  return requireString(value, label, maxLength);
}

function requireFinite(value: unknown, label: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new SketchInputError(`${label} must be a finite number.`);
  }
  return value;
}

function requirePositive(value: unknown, label: string): number {
  const number = requireFinite(value, label);
  if (!(number > 0)) throw new SketchInputError(`${label} must be greater than zero.`);
  return number;
}

function requireBoolean(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') throw new SketchInputError(`${label} must be true or false.`);
  return value;
}

function requireColor(value: unknown, label: string): string {
  if (typeof value !== 'string' || !HEX_COLOR.test(value)) {
    throw new SketchInputError(`${label} must be a #rrggbb colour.`);
  }
  return value.toLowerCase();
}

function requirePoint(value: unknown, label: string): Point {
  if (!isRecord(value)) throw new SketchInputError(`${label} must be an {x, y} point.`);
  assertOnlyKeys(value, ['x', 'y'], label);
  return { x: requireFinite(value.x, `${label}.x`), y: requireFinite(value.y, `${label}.y`) };
}

function requireIds(value: unknown): string[] {
  if (!Array.isArray(value) || value.length === 0) {
    throw new SketchInputError('ids must be a non-empty array of entity ids.');
  }
  const ids = value.map((id, index) => requireString(id, `ids[${index}]`, 128));
  return [...new Set(ids)];
}

function requireRequestId(operation: Record<string, unknown>): string | undefined {
  if (!('request_id' in operation)) return undefined;
  return requireString(operation.request_id, 'request_id', 128);
}

function requireObjectType(value: unknown): string {
  return requireString(value, 'op', 64);
}

function requireColorOrUndefined(value: unknown, label: string): string | undefined {
  return value === undefined ? undefined : requireColor(value, label);
}

function defaultLayer(): SketchLayer {
  return { id: 'layer-0', name: '0', color: '#00d4ff', visible: true, locked: false };
}

export function createSketchDocument(name = 'Untitled Sketch'): CadSketchDocument {
  return {
    schema: CAD_SKETCH_SCHEMA,
    name: name.trim() || 'Untitled Sketch',
    revision: 0,
    units: CAD_SKETCH_UNITS,
    layers: [defaultLayer()],
    entities: [],
    blocks: [],
    nextId: 1,
  };
}

export function createSketchState(document: CadSketchDocument = createSketchDocument()): CadSketchState {
  return { document, past: [], future: [] };
}

function nextEntityId(doc: CadSketchDocument): string {
  const used = new Set(doc.entities.map((entity) => entity.id));
  let id = `ent-${doc.nextId}`;
  while (used.has(id)) {
    doc.nextId += 1;
    id = `ent-${doc.nextId}`;
  }
  doc.nextId += 1;
  return id;
}

function nextLayerId(doc: CadSketchDocument): string {
  const used = new Set(doc.layers.map((layer) => layer.id));
  let id = `layer-${doc.nextId}`;
  while (used.has(id)) {
    doc.nextId += 1;
    id = `layer-${doc.nextId}`;
  }
  doc.nextId += 1;
  return id;
}

function nextBlockId(doc: CadSketchDocument): string {
  const used = new Set(doc.blocks.map((block) => block.id));
  let id = `block-${doc.nextId}`;
  while (used.has(id)) {
    doc.nextId += 1;
    id = `block-${doc.nextId}`;
  }
  doc.nextId += 1;
  return id;
}

function requireBlock(doc: CadSketchDocument, reference: string): SketchBlockDefinition {
  const value = reference.trim();
  const block = doc.blocks.find((item) => item.id === value || item.name.toLowerCase() === value.toLowerCase());
  if (!block) throw new SketchInputError(`Block "${value}" does not exist.`, 'block_absent');
  return block;
}

function requirePositiveScale(value: unknown, label: string): number {
  const number = requirePositive(value, label);
  if (number < 1e-6 || number > 1e6) {
    throw new SketchInputError(`${label} must be between 0.000001 and 1000000.`);
  }
  return number;
}

function findLayer(doc: CadSketchDocument, reference: string): SketchLayer | undefined {
  const value = reference.trim();
  return doc.layers.find((layer) => layer.id === value || layer.name === value);
}

function resolveLayer(doc: CadSketchDocument, reference: string | undefined, created: string[]): SketchLayer {
  if (reference === undefined) return doc.layers[0];
  const trimmed = reference.trim();
  if (!trimmed) throw new SketchInputError('layer must not be empty.');
  const existing = findLayer(doc, trimmed);
  if (existing) return existing;
  if (doc.layers.some((layer) => layer.name.toLowerCase() === trimmed.toLowerCase())) {
    throw new SketchInputError(`A layer named "${trimmed}" already exists.`);
  }
  const layer: SketchLayer = {
    id: nextLayerId(doc),
    name: trimmed,
    color: '#00d4ff',
    visible: true,
    locked: false,
  };
  doc.layers.push(layer);
  created.push(layer.id);
  return layer;
}

function requireUnlockedLayer(doc: CadSketchDocument, layerId: string): void {
  const layer = doc.layers.find((item) => item.id === layerId);
  if (!layer) throw new SketchInputError(`Layer "${layerId}" does not exist.`);
  if (layer.locked) throw new SketchInputError(`Layer "${layer.name}" is locked.`);
}

function findEntity(doc: CadSketchDocument, id: string): SketchEntity {
  const entity = doc.entities.find((item) => item.id === id);
  if (!entity) throw new SketchInputError(`Entity "${id}" does not exist.`, 'entity_absent');
  return entity;
}

function commit(state: CadSketchState, next: CadSketchDocument, result: Record<string, unknown>): CadSketchOperationOutcome {
  const past = [...state.past.slice(-(MAX_HISTORY - 1)), state.document];
  return {
    ok: true,
    state: { document: next, past, future: [] },
    result,
  };
}

function addEntity<T extends SketchEntity>(
  state: CadSketchState,
  operation: Record<string, unknown>,
  allowedKeys: readonly string[],
  build: (draft: CadSketchDocument, layer: SketchLayer) => Omit<T, 'id' | 'layer'>,
  idKey: string,
): CadSketchOperationOutcome {
  const draft = clone(state.document);
  const created: string[] = [];
  const layer = resolveLayer(draft, requireOptionalString(operation.layer, 'layer', 128), created);
  if (layer.locked) throw new SketchInputError(`Layer "${layer.name}" is locked.`);
  assertOnlyKeys(operation, allowedKeys, operation.op as string);
  const color = requireColorOrUndefined(operation.color, 'color');
  const template = build(draft, layer);
  const id = nextEntityId(draft);
  const entity = {
    id,
    layer: layer.id,
    ...(color ? { color } : {}),
    ...template,
  } as T;
  draft.entities.push(entity);
  draft.revision += 1;
  return commit(state, draft, {
    entityId: id,
    entity,
    entityCount: draft.entities.length,
    layersCreated: created,
    [idKey]: id,
  });
}

function normalizePointMap(points: unknown, label: string, minimum: number): Point[] {
  if (!Array.isArray(points) || points.length < minimum) {
    throw new SketchInputError(`${label} must contain at least ${minimum} points.`);
  }
  return points.map((point, index) => requirePoint(point, `${label}[${index}]`));
}

export function applySketchOperation(state: CadSketchState, operation: unknown): CadSketchOperationOutcome {
  try {
    if (!isRecord(operation)) throw new SketchInputError('Operation must be an object.');
    const op = requireObjectType(operation.op);
    requireRequestId(operation);

    switch (op) {
      case 'new': {
        assertOnlyKeys(operation, ['op', 'request_id', 'name'], 'new');
        const name = requireOptionalString(operation.name, 'name', 200) ?? 'Untitled Sketch';
        const next = createSketchDocument(name);
        return commit(state, next, { name: next.name, revision: next.revision, entityCount: 0 });
      }
      case 'clear': {
        assertOnlyKeys(operation, ['op', 'request_id'], 'clear');
        const draft = clone(state.document);
        draft.entities = [];
        draft.revision += 1;
        return commit(state, draft, { entityCount: 0, revision: draft.revision });
      }
      case 'add_line': {
        if ('p1' in operation || 'p2' in operation) {
          // Validation happens after layer resolution in addEntity; keep the
          // same order for all add operations.
        }
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'p1', 'p2'], (draft, layer) => {
          void draft;
          void layer;
          return {
            type: 'line',
            p1: requirePoint(operation.p1, 'p1'),
            p2: requirePoint(operation.p2, 'p2'),
          };
        }, 'id');
      }
      case 'add_polyline': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'points', 'closed'], (draft, layer) => {
          void draft;
          void layer;
          const closed = operation.closed === undefined ? false : requireBoolean(operation.closed, 'closed');
          return {
            type: 'polyline',
            points: normalizePointMap(operation.points, 'points', 2),
            closed,
          };
        }, 'id');
      }
      case 'add_rectangle': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'origin', 'width', 'height', 'rotationDeg'], (draft, layer) => {
          void draft;
          void layer;
          return {
            type: 'rectangle',
            origin: requirePoint(operation.origin, 'origin'),
            width: requirePositive(operation.width, 'width'),
            height: requirePositive(operation.height, 'height'),
            rotationDeg: operation.rotationDeg === undefined ? 0 : requireFinite(operation.rotationDeg, 'rotationDeg'),
          };
        }, 'id');
      }
      case 'add_circle': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'center', 'radius'], (draft, layer) => {
          void draft;
          void layer;
          return {
            type: 'circle',
            center: requirePoint(operation.center, 'center'),
            radius: requirePositive(operation.radius, 'radius'),
          };
        }, 'id');
      }
      case 'add_arc': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'center', 'radius', 'startAngleDeg', 'endAngleDeg'], (draft, layer) => {
          void draft;
          void layer;
          return {
            type: 'arc',
            center: requirePoint(operation.center, 'center'),
            radius: requirePositive(operation.radius, 'radius'),
            startAngleDeg: requireFinite(operation.startAngleDeg, 'startAngleDeg'),
            endAngleDeg: requireFinite(operation.endAngleDeg, 'endAngleDeg'),
          };
        }, 'id');
      }
      case 'add_ellipse': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'center', 'radiusX', 'radiusY', 'rotationDeg'], (draft, layer) => {
          void draft;
          void layer;
          return {
            type: 'ellipse',
            center: requirePoint(operation.center, 'center'),
            radiusX: requirePositive(operation.radiusX, 'radiusX'),
            radiusY: requirePositive(operation.radiusY, 'radiusY'),
            rotationDeg: operation.rotationDeg === undefined ? 0 : requireFinite(operation.rotationDeg, 'rotationDeg'),
          };
        }, 'id');
      }
      case 'add_spline': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'points', 'closed'], (draft, layer) => {
          void draft;
          void layer;
          const closed = operation.closed === undefined ? false : requireBoolean(operation.closed, 'closed');
          return {
            type: 'spline',
            points: normalizePointMap(operation.points, 'points', 2),
            closed,
          };
        }, 'id');
      }
      case 'add_text': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'position', 'value', 'height', 'rotationDeg'], (draft, layer) => {
          void draft;
          void layer;
          return {
            type: 'text',
            position: requirePoint(operation.position, 'position'),
            value: requireString(operation.value, 'value', 500),
            height: requirePositive(operation.height, 'height'),
            rotationDeg: operation.rotationDeg === undefined ? 0 : requireFinite(operation.rotationDeg, 'rotationDeg'),
          };
        }, 'id');
      }
      case 'add_dimension': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'start', 'end', 'offset', 'label'], (draft, layer) => {
          void draft;
          void layer;
          return {
            type: 'dimension',
            start: requirePoint(operation.start, 'start'),
            end: requirePoint(operation.end, 'end'),
            offset: operation.offset === undefined ? 0 : requireFinite(operation.offset, 'offset'),
            ...(operation.label === undefined ? {} : { label: requireString(operation.label, 'label', 200) }),
          };
        }, 'id');
      }
      case 'add_layer': {
        assertOnlyKeys(operation, ['op', 'request_id', 'name', 'color', 'visible', 'locked'], 'add_layer');
        const draft = clone(state.document);
        const name = requireString(operation.name, 'name', 64);
        if (draft.layers.some((layer) => layer.name.toLowerCase() === name.toLowerCase())) {
          throw new SketchInputError(`A layer named "${name}" already exists.`);
        }
        const layer: SketchLayer = {
          id: nextLayerId(draft),
          name,
          color: operation.color === undefined ? '#ffaa00' : requireColor(operation.color, 'color'),
          visible: operation.visible === undefined ? true : requireBoolean(operation.visible, 'visible'),
          locked: operation.locked === undefined ? false : requireBoolean(operation.locked, 'locked'),
        };
        draft.layers.push(layer);
        draft.revision += 1;
        return commit(state, draft, { layerId: layer.id, layer, layerCount: draft.layers.length });
      }
      case 'update_layer': {
        assertOnlyKeys(operation, ['op', 'request_id', 'id', 'name', 'color', 'visible', 'locked'], 'update_layer');
        const draft = clone(state.document);
        const id = requireString(operation.id, 'id', 128);
        const layer = draft.layers.find((item) => item.id === id || item.name === id);
        if (!layer) throw new SketchInputError(`Layer "${id}" does not exist.`, 'layer_absent');
        if (!['name', 'color', 'visible', 'locked'].some((key) => key in operation)) {
          throw new SketchInputError('update_layer needs at least one changed field.');
        }
        if (operation.name !== undefined) {
          const name = requireString(operation.name, 'name', 64);
          if (draft.layers.some((item) => item.id !== layer.id && item.name.toLowerCase() === name.toLowerCase())) {
            throw new SketchInputError(`A layer named "${name}" already exists.`);
          }
          layer.name = name;
        }
        if (operation.color !== undefined) layer.color = requireColor(operation.color, 'color');
        if (operation.visible !== undefined) layer.visible = requireBoolean(operation.visible, 'visible');
        if (operation.locked !== undefined) layer.locked = requireBoolean(operation.locked, 'locked');
        draft.revision += 1;
        return commit(state, draft, { layerId: layer.id, layer });
      }
      case 'move':
      case 'transform': {
        assertOnlyKeys(operation, ['op', 'request_id', 'ids', 'dx', 'dy'], op);
        const ids = requireIds(operation.ids);
        const dx = requireFinite(operation.dx, 'dx');
        const dy = requireFinite(operation.dy, 'dy');
        const draft = clone(state.document);
        const moved: string[] = [];
        for (const id of ids) {
          const entity = findEntity(draft, id);
          requireUnlockedLayer(draft, entity.layer);
          translateEntity(entity, dx, dy);
          moved.push(id);
        }
        draft.revision += 1;
        return commit(state, draft, { changed: moved.length, ids: moved, dx, dy });
      }
      case 'delete': {
        assertOnlyKeys(operation, ['op', 'request_id', 'ids'], 'delete');
        const ids = requireIds(operation.ids);
        const idSet = new Set(ids);
        const draft = clone(state.document);
        const targetIds: string[] = [];
        for (const id of ids) {
          const entity = findEntity(draft, id);
          requireUnlockedLayer(draft, entity.layer);
          targetIds.push(id);
        }
        draft.entities = draft.entities.filter((entity) => !idSet.has(entity.id));
        draft.revision += 1;
        return commit(state, draft, { deleted: targetIds, deletedCount: targetIds.length, entityCount: draft.entities.length });
      }
      case 'set_layer': {
        assertOnlyKeys(operation, ['op', 'request_id', 'ids', 'layer'], 'set_layer');
        const ids = requireIds(operation.ids);
        const layerReference = requireString(operation.layer, 'layer', 128);
        const draft = clone(state.document);
        const created: string[] = [];
        const targetLayer = resolveLayer(draft, layerReference, created);
        if (targetLayer.locked) throw new SketchInputError(`Layer "${targetLayer.name}" is locked.`);
        const changed: string[] = [];
        for (const id of ids) {
          const entity = findEntity(draft, id);
          requireUnlockedLayer(draft, entity.layer);
          entity.layer = targetLayer.id;
          changed.push(id);
        }
        draft.revision += 1;
        return commit(state, draft, {
          changed: changed.length,
          ids: changed,
          layerId: targetLayer.id,
          layersCreated: created,
        });
      }
      case 'define_block': {
        assertOnlyKeys(operation, ['op', 'request_id', 'name', 'ids', 'basePoint', 'layer', 'color'], 'define_block');
        const draft = clone(state.document);
        const name = requireString(operation.name, 'name', 64);
        if (draft.blocks.some((block) => block.name.toLowerCase() === name.toLowerCase())) {
          throw new SketchInputError(`A block named "${name}" already exists.`);
        }
        const ids = requireIds(operation.ids);
        const sourceEntities: SketchEntity[] = [];
        for (const id of ids) {
          const entity = findEntity(draft, id);
          if (entity.type === 'insert') {
            throw new SketchInputError('Cannot define a block from a block insert; explode it first.', 'nested_block');
          }
          requireUnlockedLayer(draft, entity.layer);
          sourceEntities.push(entity);
        }
        let base: Point;
        if (operation.basePoint === undefined) {
          let minX = Number.POSITIVE_INFINITY;
          let minY = Number.POSITIVE_INFINITY;
          let maxX = Number.NEGATIVE_INFINITY;
          let maxY = Number.NEGATIVE_INFINITY;
          for (const entity of sourceEntities) {
            const box = entityBounds(entity, draft);
            minX = Math.min(minX, box.minX);
            minY = Math.min(minY, box.minY);
            maxX = Math.max(maxX, box.maxX);
            maxY = Math.max(maxY, box.maxY);
          }
          base = { x: (minX + maxX) / 2, y: (minY + maxY) / 2 };
        } else {
          base = requirePoint(operation.basePoint, 'basePoint');
        }
        const created: string[] = [];
        const insertLayer = operation.layer !== undefined
          ? resolveLayer(draft, requireString(operation.layer, 'layer', 128), created)
          : draft.layers.find((layer) => layer.id === sourceEntities[0].layer);
        if (!insertLayer) throw new SketchInputError('Block insert layer does not exist.');
        if (insertLayer.locked) throw new SketchInputError(`Layer "${insertLayer.name}" is locked.`);
        const color = requireColorOrUndefined(operation.color, 'color');
        const localEntities = sourceEntities.map((entity) => {
          const copy = clone(entity) as BlockEntity;
          translateEntity(copy, -base.x, -base.y);
          return copy;
        });
        const blockId = nextBlockId(draft);
        const block: SketchBlockDefinition = { id: blockId, name, entities: localEntities };
        draft.blocks.push(block);
        const idSet = new Set(ids);
        const firstIndex = draft.entities.findIndex((entity) => idSet.has(entity.id));
        draft.entities = draft.entities.filter((entity) => !idSet.has(entity.id));
        const insertId = nextEntityId(draft);
        const insert: InsertEntity = {
          id: insertId,
          type: 'insert',
          layer: insertLayer.id,
          ...(color ? { color } : {}),
          blockId,
          position: base,
          scaleX: 1,
          scaleY: 1,
          rotationDeg: 0,
        };
        const insertIndex = Math.max(0, Math.min(draft.entities.length, firstIndex < 0 ? draft.entities.length : firstIndex));
        draft.entities.splice(insertIndex, 0, insert);
        draft.revision += 1;
        return commit(state, draft, {
          blockId,
          blockName: name,
          block,
          entityId: insertId,
          insertId,
          removedIds: ids,
          entityCount: draft.entities.length,
          blockCount: draft.blocks.length,
          layersCreated: created,
        });
      }
      case 'insert_block': {
        return addEntity(state, operation, ['op', 'request_id', 'layer', 'color', 'blockId', 'position', 'rotationDeg', 'scaleX', 'scaleY'], (draft, layer) => {
          const block = requireBlock(draft, requireString(operation.blockId, 'blockId', 128));
          void layer;
          return {
            type: 'insert',
            blockId: block.id,
            position: requirePoint(operation.position, 'position'),
            rotationDeg: operation.rotationDeg === undefined ? 0 : requireFinite(operation.rotationDeg, 'rotationDeg'),
            scaleX: operation.scaleX === undefined ? 1 : requirePositiveScale(operation.scaleX, 'scaleX'),
            scaleY: operation.scaleY === undefined ? 1 : requirePositiveScale(operation.scaleY, 'scaleY'),
          };
        }, 'id');
      }
      case 'explode_block': {
        assertOnlyKeys(operation, ['op', 'request_id', 'id'], 'explode_block');
        const draft = clone(state.document);
        const id = requireString(operation.id, 'id', 128);
        const entity = findEntity(draft, id);
        if (entity.type !== 'insert') throw new SketchInputError('Only a block insert can be exploded.', 'not_insert');
        requireUnlockedLayer(draft, entity.layer);
        requireBlock(draft, entity.blockId);
        const children = insertWorldEntities(draft, entity, {
          layerOverride: entity.layer,
          colorOverride: entity.color,
          idFactory: () => nextEntityId(draft),
        });
        const index = draft.entities.findIndex((item) => item.id === id);
        const entityIds = children.map((child) => child.id);
        draft.entities.splice(index, 1, ...children);
        draft.revision += 1;
        return commit(state, draft, {
          explodedId: id,
          entityIds,
          entityCount: draft.entities.length,
        });
      }
      case 'undo': {
        assertOnlyKeys(operation, ['op', 'request_id'], 'undo');
        if (state.past.length === 0) {
          throw new SketchInputError('Nothing to undo.', 'nothing_to_undo');
        }
        const previous = state.past[state.past.length - 1];
        const nextState: CadSketchState = {
          document: previous,
          past: state.past.slice(0, -1),
          future: [state.document, ...state.future].slice(0, MAX_HISTORY),
        };
        return { ok: true, state: nextState, result: { revision: previous.revision, undone: true } };
      }
      case 'redo': {
        assertOnlyKeys(operation, ['op', 'request_id'], 'redo');
        if (state.future.length === 0) {
          throw new SketchInputError('Nothing to redo.', 'nothing_to_redo');
        }
        const next = state.future[0];
        const nextState: CadSketchState = {
          document: next,
          past: [...state.past, state.document].slice(-MAX_HISTORY),
          future: state.future.slice(1),
        };
        return { ok: true, state: nextState, result: { revision: next.revision, redone: true } };
      }
      case 'import_json': {
        assertOnlyKeys(operation, ['op', 'request_id', 'document'], 'import_json');
        let parsed: unknown = operation.document;
        if (typeof parsed === 'string') {
          try {
            parsed = JSON.parse(parsed);
          } catch {
            throw new SketchInputError('document is not valid JSON.', 'invalid_json');
          }
        }
        const validation = validateSketchDocument(parsed);
        if (!validation.ok) throw new SketchInputError(validation.error, 'invalid_document');
        return {
          ok: true,
          state: createSketchState(validation.document),
          result: { imported: true, entityCount: validation.document.entities.length, revision: validation.document.revision },
        };
      }
      default:
        throw new SketchInputError(`Unknown sketch operation "${op}".`, 'unknown_op');
    }
  } catch (error) {
    if (error instanceof SketchInputError) return fail(state, error.message, error.code);
    return fail(state, error instanceof Error ? error.message : String(error), 'internal_error');
  }
}

function translatePoint(point: Point, dx: number, dy: number): void {
  point.x += dx;
  point.y += dy;
}

function translateEntity(entity: SketchEntity, dx: number, dy: number): void {
  switch (entity.type) {
    case 'line':
      translatePoint(entity.p1, dx, dy);
      translatePoint(entity.p2, dx, dy);
      break;
    case 'polyline':
      for (const point of entity.points) translatePoint(point, dx, dy);
      break;
    case 'rectangle':
      translatePoint(entity.origin, dx, dy);
      break;
    case 'circle':
    case 'arc':
    case 'ellipse':
      translatePoint(entity.center, dx, dy);
      break;
    case 'spline':
      for (const point of entity.points) translatePoint(point, dx, dy);
      break;
    case 'text':
      translatePoint(entity.position, dx, dy);
      break;
    case 'dimension':
      translatePoint(entity.start, dx, dy);
      translatePoint(entity.end, dx, dy);
      break;
    case 'insert':
      translatePoint(entity.position, dx, dy);
      break;
  }
}

function insertAngle(insert: InsertEntity): { cos: number; sin: number } {
  const angle = (insert.rotationDeg * Math.PI) / 180;
  return { cos: Math.cos(angle), sin: Math.sin(angle) };
}

/** Transform a block-local point to world coordinates for an insert. */
export function insertPointToWorld(insert: InsertEntity, point: Point): Point {
  const { cos, sin } = insertAngle(insert);
  const sx = point.x * insert.scaleX;
  const sy = point.y * insert.scaleY;
  return {
    x: insert.position.x + sx * cos - sy * sin,
    y: insert.position.y + sx * sin + sy * cos,
  };
}

/** Transform a world point back into the block-local space of an insert. */
export function worldPointToInsert(insert: InsertEntity, point: Point): Point {
  const { cos, sin } = insertAngle(insert);
  const dx = point.x - insert.position.x;
  const dy = point.y - insert.position.y;
  const localX = dx * cos + dy * sin;
  const localY = -dx * sin + dy * cos;
  return { x: localX / insert.scaleX, y: localY / insert.scaleY };
}

function transformBlockEntityToWorld(entity: BlockEntity, insert: InsertEntity): SketchEntity {
  const transform = (point: Point): Point => insertPointToWorld(insert, point);
  const base = { id: entity.id, layer: entity.layer, ...(entity.color ? { color: entity.color } : {}) };
  const uniformPositive = Math.abs(insert.scaleX - insert.scaleY) <= 1e-9 && insert.scaleX > 0;
  switch (entity.type) {
    case 'line':
      return { ...base, type: 'line', p1: transform(entity.p1), p2: transform(entity.p2) };
    case 'polyline':
      return { ...base, type: 'polyline', points: entity.points.map(transform), closed: entity.closed };
    case 'rectangle': {
      const corners = rectangleCorners(entity).map(transform);
      return { ...base, type: 'polyline', points: corners, closed: true };
    }
    case 'circle': {
      if (uniformPositive) {
        return {
          ...base,
          type: 'circle',
          center: transform(entity.center),
          radius: entity.radius * insert.scaleX,
        };
      }
      return {
        ...base,
        type: 'ellipse',
        center: transform(entity.center),
        radiusX: entity.radius * Math.abs(insert.scaleX),
        radiusY: entity.radius * Math.abs(insert.scaleY),
        rotationDeg: insert.rotationDeg,
      };
    }
    case 'arc': {
      if (uniformPositive) {
        return {
          ...base,
          type: 'arc',
          center: transform(entity.center),
          radius: entity.radius * insert.scaleX,
          startAngleDeg: entity.startAngleDeg + insert.rotationDeg,
          endAngleDeg: entity.endAngleDeg + insert.rotationDeg,
        };
      }
      const sweep = arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg);
      const steps = Math.max(4, Math.min(72, Math.ceil(sweep / 5)));
      const points: Point[] = [];
      for (let index = 0; index <= steps; index += 1) {
        points.push(transform(arcPoint(entity.center, entity.radius, entity.startAngleDeg + (sweep * index) / steps)));
      }
      return { ...base, type: 'polyline', points, closed: false };
    }
    case 'ellipse': {
      if (uniformPositive) {
        return {
          ...base,
          type: 'ellipse',
          center: transform(entity.center),
          radiusX: entity.radiusX * insert.scaleX,
          radiusY: entity.radiusY * insert.scaleX,
          rotationDeg: (entity.rotationDeg ?? 0) + insert.rotationDeg,
        };
      }
      return { ...base, type: 'polyline', points: ellipsePolyline(entity, 72).map(transform), closed: true };
    }
    case 'spline':
      return { ...base, type: 'spline', points: entity.points.map(transform), closed: entity.closed ?? false };
    case 'text':
      return {
        ...base,
        type: 'text',
        position: transform(entity.position),
        value: entity.value,
        height: Math.max(1e-6, entity.height * Math.max(Math.abs(insert.scaleX), Math.abs(insert.scaleY))),
        rotationDeg: (entity.rotationDeg ?? 0) + insert.rotationDeg,
      };
    case 'dimension':
      return {
        ...base,
        type: 'dimension',
        start: transform(entity.start),
        end: transform(entity.end),
        offset: entity.offset * ((Math.abs(insert.scaleX) + Math.abs(insert.scaleY)) / 2),
        ...(entity.label === undefined ? {} : { label: entity.label }),
      };
  }
}

/**
 * Return the world-space geometry of a block insert. Useful for rendering,
 * bounds, hit testing, SVG/DXF flattening, and explode. Blocks cannot contain
 * inserts, so this is a single level.
 */
export function insertWorldEntities(
  doc: CadSketchDocument,
  insert: InsertEntity,
  options: { layerOverride?: string; colorOverride?: string; idFactory?: () => string } = {},
): SketchEntity[] {
  const block = doc.blocks?.find((item) => item.id === insert.blockId);
  if (!block) return [];
  const result: SketchEntity[] = [];
  for (const child of block.entities) {
    if ((child as SketchEntity).type === 'insert') continue;
    const world = transformBlockEntityToWorld(child, insert);
    const next: SketchEntity = {
      ...world,
      ...(options.idFactory ? { id: options.idFactory() } : {}),
      ...(options.layerOverride ? { layer: options.layerOverride } : {}),
    };
    if (options.colorOverride) {
      if ('color' in next && next.color === undefined) next.color = options.colorOverride;
      else if (!('color' in next)) next.color = options.colorOverride;
    }
    result.push(next);
  }
  return result;
}

// ── Validation ───────────────────────────────────────────────────────────────

export type SketchValidationResult =
  | { ok: true; document: CadSketchDocument }
  | { ok: false; error: string };

function validateEntity(
  value: unknown,
  layers: Map<string, SketchLayer>,
  options: { blocks?: Set<string>; allowInsert?: boolean } = {},
): { ok: true; entity: SketchEntity } | { ok: false; error: string } {
  return (() => {
    try {
      if (!isRecord(value)) throw new SketchInputError('Entity must be an object.');
      const type = requireString(value.type, 'entity.type', 32);
      const id = requireString(value.id, 'entity.id', 128);
      const layer = requireString(value.layer, 'entity.layer', 128);
      if (!layers.has(layer)) throw new SketchInputError(`Entity "${id}" references missing layer "${layer}".`);
      const color = requireColorOrUndefined(value.color, 'entity.color');
      const baseKeys = ['id', 'type', 'layer', 'color'];
      let entity: SketchEntity;
      switch (type) {
        case 'line': {
          assertOnlyKeys(value, [...baseKeys, 'p1', 'p2'], 'line');
          entity = { id, type, layer, ...(color ? { color } : {}), p1: requirePoint(value.p1, 'p1'), p2: requirePoint(value.p2, 'p2') };
          break;
        }
        case 'polyline': {
          assertOnlyKeys(value, [...baseKeys, 'points', 'closed'], 'polyline');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            points: normalizePointMap(value.points, 'points', 2),
            closed: requireBoolean(value.closed, 'closed'),
          };
          break;
        }
        case 'rectangle': {
          assertOnlyKeys(value, [...baseKeys, 'origin', 'width', 'height', 'rotationDeg'], 'rectangle');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            origin: requirePoint(value.origin, 'origin'),
            width: requirePositive(value.width, 'width'),
            height: requirePositive(value.height, 'height'),
            rotationDeg: value.rotationDeg === undefined ? 0 : requireFinite(value.rotationDeg, 'rotationDeg'),
          };
          break;
        }
        case 'circle': {
          assertOnlyKeys(value, [...baseKeys, 'center', 'radius'], 'circle');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            center: requirePoint(value.center, 'center'),
            radius: requirePositive(value.radius, 'radius'),
          };
          break;
        }
        case 'arc': {
          assertOnlyKeys(value, [...baseKeys, 'center', 'radius', 'startAngleDeg', 'endAngleDeg'], 'arc');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            center: requirePoint(value.center, 'center'),
            radius: requirePositive(value.radius, 'radius'),
            startAngleDeg: requireFinite(value.startAngleDeg, 'startAngleDeg'),
            endAngleDeg: requireFinite(value.endAngleDeg, 'endAngleDeg'),
          };
          break;
        }
        case 'ellipse': {
          assertOnlyKeys(value, [...baseKeys, 'center', 'radiusX', 'radiusY', 'rotationDeg'], 'ellipse');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            center: requirePoint(value.center, 'center'),
            radiusX: requirePositive(value.radiusX, 'radiusX'),
            radiusY: requirePositive(value.radiusY, 'radiusY'),
            rotationDeg: value.rotationDeg === undefined ? 0 : requireFinite(value.rotationDeg, 'rotationDeg'),
          };
          break;
        }
        case 'spline': {
          assertOnlyKeys(value, [...baseKeys, 'points', 'closed'], 'spline');
          const closed = value.closed === undefined ? false : requireBoolean(value.closed, 'closed');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            points: normalizePointMap(value.points, 'points', 2),
            closed,
          };
          break;
        }
        case 'text': {
          assertOnlyKeys(value, [...baseKeys, 'position', 'value', 'height', 'rotationDeg'], 'text');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            position: requirePoint(value.position, 'position'),
            value: requireString(value.value, 'value', 500),
            height: requirePositive(value.height, 'height'),
            rotationDeg: value.rotationDeg === undefined ? 0 : requireFinite(value.rotationDeg, 'rotationDeg'),
          };
          break;
        }
        case 'dimension': {
          assertOnlyKeys(value, [...baseKeys, 'start', 'end', 'offset', 'label'], 'dimension');
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            start: requirePoint(value.start, 'start'),
            end: requirePoint(value.end, 'end'),
            offset: requireFinite(value.offset, 'offset'),
            ...(value.label === undefined ? {} : { label: requireString(value.label, 'label', 200) }),
          };
          break;
        }
        case 'insert': {
          if (!options.allowInsert) {
            throw new SketchInputError('Block definitions cannot contain other block inserts.', 'nested_block');
          }
          assertOnlyKeys(value, [...baseKeys, 'blockId', 'position', 'scaleX', 'scaleY', 'rotationDeg'], 'insert');
          const blockId = requireString(value.blockId, 'blockId', 128);
          if (!options.blocks || !options.blocks.has(blockId)) {
            throw new SketchInputError(`Entity "${id}" references missing block "${blockId}".`);
          }
          entity = {
            id, type, layer, ...(color ? { color } : {}),
            blockId,
            position: requirePoint(value.position, 'position'),
            scaleX: requirePositiveScale(value.scaleX, 'scaleX'),
            scaleY: requirePositiveScale(value.scaleY, 'scaleY'),
            rotationDeg: value.rotationDeg === undefined ? 0 : requireFinite(value.rotationDeg, 'rotationDeg'),
          };
          break;
        }
        default:
          throw new SketchInputError(`Unknown entity type "${type}".`, 'unknown_entity_type');
      }
      return { ok: true as const, entity };
    } catch (error) {
      return { ok: false as const, error: error instanceof Error ? error.message : String(error) };
    }
  })();
}

export function validateSketchDocument(value: unknown): SketchValidationResult {
  try {
    if (!isRecord(value)) throw new SketchInputError('Sketch document must be an object.');
    assertOnlyKeys(value, ['schema', 'name', 'revision', 'units', 'layers', 'entities', 'blocks', 'nextId'], 'document');
    if (value.schema !== CAD_SKETCH_SCHEMA) throw new SketchInputError(`Unsupported sketch schema "${String(value.schema)}".`);
    const name = requireString(value.name, 'name', 200);
    const revision = requireFinite(value.revision, 'revision');
    if (!Number.isInteger(revision) || revision < 0) throw new SketchInputError('revision must be a non-negative integer.');
    if (value.units !== CAD_SKETCH_UNITS) throw new SketchInputError('Sketch units must be "mm".');
    const nextId = requireFinite(value.nextId, 'nextId');
    if (!Number.isInteger(nextId) || nextId < 0) throw new SketchInputError('nextId must be a non-negative integer.');
    if (!Array.isArray(value.layers) || value.layers.length === 0) {
      throw new SketchInputError('layers must contain at least one layer.');
    }
    if (!Array.isArray(value.entities)) throw new SketchInputError('entities must be an array.');

    const layers = new Map<string, SketchLayer>();
    const layerNames = new Set<string>();
    const validatedLayers: SketchLayer[] = [];
    for (let index = 0; index < value.layers.length; index += 1) {
      const raw = value.layers[index];
      if (!isRecord(raw)) throw new SketchInputError(`layers[${index}] must be an object.`);
      assertOnlyKeys(raw, ['id', 'name', 'color', 'visible', 'locked'], `layers[${index}]`);
      const id = requireString(raw.id, `layers[${index}].id`, 128);
      if (layers.has(id)) throw new SketchInputError(`Duplicate layer id "${id}".`);
      const layerName = requireString(raw.name, `layers[${index}].name`, 64);
      if (layerNames.has(layerName.toLowerCase())) throw new SketchInputError(`Duplicate layer name "${layerName}".`);
      const layer: SketchLayer = {
        id,
        name: layerName,
        color: requireColor(raw.color, `layers[${index}].color`),
        visible: requireBoolean(raw.visible, `layers[${index}].visible`),
        locked: requireBoolean(raw.locked, `layers[${index}].locked`),
      };
      layers.set(id, layer);
      layerNames.add(layerName.toLowerCase());
      validatedLayers.push(layer);
    }

    const rawBlocks = value.blocks === undefined ? [] : value.blocks;
    if (!Array.isArray(rawBlocks)) throw new SketchInputError('blocks must be an array.');
    if (rawBlocks.length > 500) throw new SketchInputError('blocks has too many definitions.');
    const blockIds = new Set<string>();
    const blockNames = new Set<string>();
    const validatedBlocks: SketchBlockDefinition[] = [];
    for (let index = 0; index < rawBlocks.length; index += 1) {
      const raw = rawBlocks[index];
      if (!isRecord(raw)) throw new SketchInputError(`blocks[${index}] must be an object.`);
      assertOnlyKeys(raw, ['id', 'name', 'entities'], `blocks[${index}]`);
      const blockId = requireString(raw.id, `blocks[${index}].id`, 128);
      if (blockIds.has(blockId)) throw new SketchInputError(`Duplicate block id "${blockId}".`);
      const blockName = requireString(raw.name, `blocks[${index}].name`, 64);
      if (blockNames.has(blockName.toLowerCase())) throw new SketchInputError(`Duplicate block name "${blockName}".`);
      if (!Array.isArray(raw.entities) || raw.entities.length === 0) {
        throw new SketchInputError(`blocks[${index}].entities must contain at least one entity.`);
      }
      if (raw.entities.length > 2000) throw new SketchInputError(`blocks[${index}].entities has too many entities.`);
      const childIds = new Set<string>();
      const childEntities: BlockEntity[] = [];
      for (let childIndex = 0; childIndex < raw.entities.length; childIndex += 1) {
        const result = validateEntity(raw.entities[childIndex], layers, { allowInsert: false });
        if (!result.ok) throw new SketchInputError(`blocks[${index}].entities[${childIndex}]: ${result.error}`);
        if (result.entity.type === 'insert') throw new SketchInputError(`blocks[${index}] cannot contain block inserts.`);
        if (childIds.has(result.entity.id)) {
          throw new SketchInputError(`Duplicate entity id "${result.entity.id}" in block "${blockName}".`);
        }
        childIds.add(result.entity.id);
        childEntities.push(result.entity as BlockEntity);
      }
      blockIds.add(blockId);
      blockNames.add(blockName.toLowerCase());
      validatedBlocks.push({ id: blockId, name: blockName, entities: childEntities });
    }

    const entityIds = new Set<string>();
    const validatedEntities: SketchEntity[] = [];
    for (let index = 0; index < value.entities.length; index += 1) {
      const result = validateEntity(value.entities[index], layers, { blocks: blockIds, allowInsert: true });
      if (!result.ok) throw new SketchInputError(`entities[${index}]: ${result.error}`);
      if (entityIds.has(result.entity.id)) throw new SketchInputError(`Duplicate entity id "${result.entity.id}".`);
      entityIds.add(result.entity.id);
      validatedEntities.push(result.entity);
    }

    return {
      ok: true,
      document: {
        schema: CAD_SKETCH_SCHEMA,
        name,
        revision,
        units: CAD_SKETCH_UNITS,
        layers: validatedLayers,
        entities: validatedEntities,
        blocks: validatedBlocks,
        nextId,
      },
    };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) };
  }
}

// ── Measurement and bounds ───────────────────────────────────────────────────

export function formatNumber(value: number, decimals = 4): string {
  if (!Number.isFinite(value)) return '0';
  const rounded = Number(value.toFixed(decimals));
  const normalized = Object.is(rounded, -0) ? 0 : rounded;
  return String(normalized);
}

function emptyBounds(): Bounds {
  return {
    minX: Number.POSITIVE_INFINITY,
    minY: Number.POSITIVE_INFINITY,
    maxX: Number.NEGATIVE_INFINITY,
    maxY: Number.NEGATIVE_INFINITY,
  };
}

function includePoint(bounds: Bounds, point: Point): void {
  bounds.minX = Math.min(bounds.minX, point.x);
  bounds.minY = Math.min(bounds.minY, point.y);
  bounds.maxX = Math.max(bounds.maxX, point.x);
  bounds.maxY = Math.max(bounds.maxY, point.y);
}

function finishBounds(bounds: Bounds): Bounds {
  if (!Number.isFinite(bounds.minX)) return { minX: 0, minY: 0, maxX: 0, maxY: 0 };
  return bounds;
}

export function normalizeAngleDeg(angle: number): number {
  const value = angle % 360;
  return value < 0 ? value + 360 : value;
}

export function arcSweepDeg(startAngleDeg: number, endAngleDeg: number): number {
  const raw = endAngleDeg - startAngleDeg;
  if (raw === 0) return 0;
  if (Math.abs(raw) >= 360) return 360;
  let sweep = raw % 360;
  if (sweep < 0) sweep += 360;
  return sweep === 0 ? 360 : sweep;
}

export function rectangleCorners(entity: RectangleEntity): Point[] {
  const angle = ((entity.rotationDeg ?? 0) * Math.PI) / 180;
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  const local = [
    { x: 0, y: 0 },
    { x: entity.width, y: 0 },
    { x: entity.width, y: entity.height },
    { x: 0, y: entity.height },
  ];
  return local.map((point) => ({
    x: entity.origin.x + point.x * c - point.y * s,
    y: entity.origin.y + point.x * s + point.y * c,
  }));
}

export function arcPoint(center: Point, radius: number, angleDeg: number): Point {
  const angle = (angleDeg * Math.PI) / 180;
  return { x: center.x + radius * Math.cos(angle), y: center.y + radius * Math.sin(angle) };
}

/** Sample a rotated ellipse as a closed polyline of points (last point repeats the first). */
export function sampleEllipse(
  center: Point,
  radiusX: number,
  radiusY: number,
  rotationDeg = 0,
  segments = 64,
): Point[] {
  const count = Math.max(8, Math.min(360, Math.round(segments)));
  const rotation = (rotationDeg * Math.PI) / 180;
  const cosR = Math.cos(rotation);
  const sinR = Math.sin(rotation);
  const points: Point[] = [];
  for (let index = 0; index <= count; index += 1) {
    const angle = (index / count) * Math.PI * 2;
    const localX = radiusX * Math.cos(angle);
    const localY = radiusY * Math.sin(angle);
    points.push({
      x: center.x + localX * cosR - localY * sinR,
      y: center.y + localX * sinR + localY * cosR,
    });
  }
  return points;
}

export function ellipsePolyline(entity: EllipseEntity, segments = 64): Point[] {
  return sampleEllipse(entity.center, entity.radiusX, entity.radiusY, entity.rotationDeg ?? 0, segments);
}

function catmullRomPoint(p0: Point, p1: Point, p2: Point, p3: Point, t: number): Point {
  const t2 = t * t;
  const t3 = t2 * t;
  return {
    x: 0.5 * ((2 * p1.x) + (-p0.x + p2.x) * t + (2 * p0.x - 5 * p1.x + 4 * p2.x - p3.x) * t2 + (-p0.x + 3 * p1.x - 3 * p2.x + p3.x) * t3),
    y: 0.5 * ((2 * p1.y) + (-p0.y + p2.y) * t + (2 * p0.y - 5 * p1.y + 4 * p2.y - p3.y) * t2 + (-p0.y + 3 * p1.y - 3 * p2.y + p3.y) * t3),
  };
}

/** Sample a Catmull-Rom curve through the given interpolation points. */
export function sampleSpline(
  points: readonly Point[],
  closed = false,
  samplesPerSegment = 16,
): Point[] {
  if (points.length === 0) return [];
  if (points.length === 1) return [{ ...points[0] }];
  const samples = Math.max(2, Math.min(64, Math.round(samplesPerSegment)));
  const count = points.length;
  const segmentCount = closed ? count : count - 1;
  const at = (index: number): Point => {
    if (closed) {
      const wrapped = ((index % count) + count) % count;
      return points[wrapped];
    }
    if (index < 0) return points[0];
    if (index >= count) return points[count - 1];
    return points[index];
  };
  const result: Point[] = [];
  for (let segment = 0; segment < segmentCount; segment += 1) {
    const p0 = at(segment - 1);
    const p1 = at(segment);
    const p2 = at(segment + 1);
    const p3 = at(segment + 2);
    for (let step = 0; step < samples; step += 1) {
      result.push(catmullRomPoint(p0, p1, p2, p3, step / samples));
    }
  }
  result.push(closed ? { ...points[0] } : { ...points[count - 1] });
  return result;
}

export function splinePoints(entity: SplineEntity, samplesPerSegment = 16): Point[] {
  return sampleSpline(entity.points, entity.closed ?? false, samplesPerSegment);
}

function dimensionGeometry(entity: DimensionEntity): { offsetStart: Point; offsetEnd: Point; labelPoint: Point } {
  const dx = entity.end.x - entity.start.x;
  const dy = entity.end.y - entity.start.y;
  const length = Math.hypot(dx, dy);
  const nx = length > 0 ? -dy / length : 0;
  const ny = length > 0 ? dx / length : 1;
  const offsetStart = { x: entity.start.x + nx * entity.offset, y: entity.start.y + ny * entity.offset };
  const offsetEnd = { x: entity.end.x + nx * entity.offset, y: entity.end.y + ny * entity.offset };
  return {
    offsetStart,
    offsetEnd,
    labelPoint: {
      x: (entity.start.x + entity.end.x) / 2 + nx * entity.offset,
      y: (entity.start.y + entity.end.y) / 2 + ny * entity.offset,
    },
  };
}

export function entityBounds(entity: SketchEntity, doc?: CadSketchDocument): Bounds {
  const bounds = emptyBounds();
  switch (entity.type) {
    case 'line':
      includePoint(bounds, entity.p1);
      includePoint(bounds, entity.p2);
      break;
    case 'polyline':
      for (const point of entity.points) includePoint(bounds, point);
      break;
    case 'rectangle':
      for (const corner of rectangleCorners(entity)) includePoint(bounds, corner);
      break;
    case 'circle':
      includePoint(bounds, { x: entity.center.x - entity.radius, y: entity.center.y - entity.radius });
      includePoint(bounds, { x: entity.center.x + entity.radius, y: entity.center.y + entity.radius });
      break;
    case 'arc': {
      const sweep = arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg);
      includePoint(bounds, arcPoint(entity.center, entity.radius, entity.startAngleDeg));
      includePoint(bounds, arcPoint(entity.center, entity.radius, entity.startAngleDeg + sweep));
      for (const cardinal of [0, 90, 180, 270]) {
        const delta = normalizeAngleDeg(cardinal - entity.startAngleDeg);
        if (delta <= sweep + 1e-9) {
          includePoint(bounds, arcPoint(entity.center, entity.radius, cardinal));
        }
      }
      break;
    }
    case 'ellipse': {
      const rotation = ((entity.rotationDeg ?? 0) * Math.PI) / 180;
      const cosR = Math.cos(rotation);
      const sinR = Math.sin(rotation);
      const halfX = Math.hypot(entity.radiusX * cosR, entity.radiusY * sinR);
      const halfY = Math.hypot(entity.radiusX * sinR, entity.radiusY * cosR);
      includePoint(bounds, { x: entity.center.x - halfX, y: entity.center.y - halfY });
      includePoint(bounds, { x: entity.center.x + halfX, y: entity.center.y + halfY });
      break;
    }
    case 'spline':
      for (const point of splinePoints(entity, 8)) includePoint(bounds, point);
      break;
    case 'text': {
      const width = Math.max(entity.height * 0.6, entity.value.length * entity.height * 0.6);
      const rotation = ((entity.rotationDeg ?? 0) * Math.PI) / 180;
      const c = Math.cos(rotation);
      const s = Math.sin(rotation);
      for (const local of [
        { x: 0, y: 0 },
        { x: width, y: 0 },
        { x: width, y: entity.height },
        { x: 0, y: entity.height },
      ]) {
        includePoint(bounds, {
          x: entity.position.x + local.x * c - local.y * s,
          y: entity.position.y + local.x * s + local.y * c,
        });
      }
      break;
    }
    case 'dimension': {
      const geometry = dimensionGeometry(entity);
      includePoint(bounds, entity.start);
      includePoint(bounds, entity.end);
      includePoint(bounds, geometry.offsetStart);
      includePoint(bounds, geometry.offsetEnd);
      break;
    }
    case 'insert': {
      const children = doc ? insertWorldEntities(doc, entity) : [];
      if (children.length === 0) {
        includePoint(bounds, entity.position);
      } else {
        for (const child of children) {
          const childBox = entityBounds(child, doc);
          includePoint(bounds, { x: childBox.minX, y: childBox.minY });
          includePoint(bounds, { x: childBox.maxX, y: childBox.maxY });
        }
      }
      break;
    }
  }
  return finishBounds(bounds);
}

export function documentBounds(doc: CadSketchDocument): Bounds | null {
  if (doc.entities.length === 0) return null;
  const bounds = emptyBounds();
  for (const entity of doc.entities) {
    const entityBox = entityBounds(entity, doc);
    bounds.minX = Math.min(bounds.minX, entityBox.minX);
    bounds.minY = Math.min(bounds.minY, entityBox.minY);
    bounds.maxX = Math.max(bounds.maxX, entityBox.maxX);
    bounds.maxY = Math.max(bounds.maxY, entityBox.maxY);
  }
  return finishBounds(bounds);
}

function polygonArea(points: Point[]): number {
  if (points.length < 3) return 0;
  let twice = 0;
  for (let index = 0; index < points.length; index += 1) {
    const a = points[index];
    const b = points[(index + 1) % points.length];
    twice += a.x * b.y - b.x * a.y;
  }
  return Math.abs(twice) / 2;
}

export function measureEntity(entity: SketchEntity, doc?: CadSketchDocument): EntityMeasure {
  const bounds = entityBounds(entity, doc);
  let length = 0;
  let area = 0;
  switch (entity.type) {
    case 'line':
      length = Math.hypot(entity.p2.x - entity.p1.x, entity.p2.y - entity.p1.y);
      break;
    case 'polyline': {
      for (let index = 1; index < entity.points.length; index += 1) {
        const a = entity.points[index - 1];
        const b = entity.points[index];
        length += Math.hypot(b.x - a.x, b.y - a.y);
      }
      if (entity.closed) {
        const first = entity.points[0];
        const last = entity.points[entity.points.length - 1];
        length += Math.hypot(first.x - last.x, first.y - last.y);
        area = polygonArea(entity.points);
      }
      break;
    }
    case 'rectangle':
      length = 2 * (entity.width + entity.height);
      area = entity.width * entity.height;
      break;
    case 'circle':
      length = 2 * Math.PI * entity.radius;
      area = Math.PI * entity.radius * entity.radius;
      break;
    case 'arc':
      length = entity.radius * ((arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg) * Math.PI) / 180);
      break;
    case 'ellipse': {
      const a = Math.max(entity.radiusX, entity.radiusY);
      const b = Math.min(entity.radiusX, entity.radiusY);
      length = Math.PI * (3 * (a + b) - Math.sqrt((3 * a + b) * (a + 3 * b)));
      area = Math.PI * a * b;
      break;
    }
    case 'spline': {
      const curve = splinePoints(entity);
      for (let index = 1; index < curve.length; index += 1) {
        const a = curve[index - 1];
        const b = curve[index];
        length += Math.hypot(b.x - a.x, b.y - a.y);
      }
      if (entity.closed) area = polygonArea(curve);
      break;
    }
    case 'text':
      break;
    case 'dimension':
      length = Math.hypot(entity.end.x - entity.start.x, entity.end.y - entity.start.y);
      break;
    case 'insert': {
      if (doc) {
        for (const child of insertWorldEntities(doc, entity)) {
          const childMeasure = measureEntity(child, doc);
          length += childMeasure.length;
          area += childMeasure.area;
        }
      }
      break;
    }
  }
  return { length, area, bounds };
}

// ── JSON / SVG / DXF ─────────────────────────────────────────────────────────

export function exportSketchJson(doc: CadSketchDocument, pretty = true): string {
  return JSON.stringify(doc, null, pretty ? 2 : 0);
}

export function importSketchJson(input: unknown): CadSketchDocument {
  let parsed: unknown = input;
  if (typeof input === 'string') {
    try {
      parsed = JSON.parse(input);
    } catch {
      throw new Error('Sketch JSON is not valid JSON.');
    }
  }
  const validation = validateSketchDocument(parsed);
  if (!validation.ok) throw new Error(validation.error);
  return validation.document;
}

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function svgColor(entity: SketchEntity, layers: Map<string, SketchLayer>): string {
  return entity.color ?? layers.get(entity.layer)?.color ?? '#00d4ff';
}

function flattenedEntitiesForExport(doc: CadSketchDocument): SketchEntity[] {
  const result: SketchEntity[] = [];
  for (const entity of doc.entities) {
    if (entity.type === 'insert') {
      result.push(...insertWorldEntities(doc, entity, {
        layerOverride: entity.layer,
        colorOverride: entity.color,
      }));
    } else {
      result.push(entity);
    }
  }
  return result;
}

export function exportSketchSvg(doc: CadSketchDocument): string {
  const bounds = documentBounds(doc) ?? { minX: 0, minY: 0, maxX: 200, maxY: 120 };
  const exportEntities = flattenedEntitiesForExport(doc);
  const padding = Math.max(5, Math.max(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY) * 0.08);
  const minX = bounds.minX - padding;
  const maxY = bounds.maxY + padding;
  const width = bounds.maxX - bounds.minX + padding * 2;
  const height = bounds.maxY - bounds.minY + padding * 2;
  const tx = (x: number) => formatNumber(x - minX, 4);
  const ty = (y: number) => formatNumber(maxY - y, 4);
  const layers = new Map(doc.layers.map((layer) => [layer.id, layer]));
  const lines: string[] = [];
  lines.push(`<?xml version="1.0" encoding="UTF-8"?>`);
  lines.push(`<svg xmlns="http://www.w3.org/2000/svg" width="${formatNumber(width)}mm" height="${formatNumber(height)}mm" viewBox="0 0 ${formatNumber(width)} ${formatNumber(height)}">`);
  lines.push(`  <title>${escapeXml(doc.name)}</title>`);
  lines.push(`  <desc>AeroForge CAD Studio sketch export. Units: mm. Client-side export, not a certified CAD kernel.</desc>`);
  lines.push(`  <rect x="0" y="0" width="${formatNumber(width)}" height="${formatNumber(height)}" fill="#050810" />`);

  for (const layer of doc.layers) {
    if (!layer.visible) continue;
    const entities = exportEntities.filter((entity) => entity.layer === layer.id);
    if (entities.length === 0) continue;
    lines.push(`  <g data-layer="${escapeXml(layer.name)}">`);
    for (const entity of entities) {
      const color = svgColor(entity, layers);
      const common = `fill="none" stroke="${color}" stroke-width="1"`;
      switch (entity.type) {
        case 'line':
          lines.push(`    <line x1="${tx(entity.p1.x)}" y1="${ty(entity.p1.y)}" x2="${tx(entity.p2.x)}" y2="${ty(entity.p2.y)}" ${common} />`);
          break;
        case 'polyline':
          lines.push(`    <${entity.closed ? 'polygon' : 'polyline'} points="${entity.points.map((point) => `${tx(point.x)},${ty(point.y)}`).join(' ')}" ${common} />`);
          break;
        case 'rectangle': {
          const corners = rectangleCorners(entity);
          lines.push(`    <polygon points="${corners.map((point) => `${tx(point.x)},${ty(point.y)}`).join(' ')}" ${common} />`);
          break;
        }
        case 'circle':
          lines.push(`    <circle cx="${tx(entity.center.x)}" cy="${ty(entity.center.y)}" r="${formatNumber(entity.radius)}" ${common} />`);
          break;
        case 'arc': {
          const sweep = arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg);
          const start = arcPoint(entity.center, entity.radius, entity.startAngleDeg);
          const end = arcPoint(entity.center, entity.radius, entity.startAngleDeg + sweep);
          const largeArc = sweep > 180 ? 1 : 0;
          lines.push(`    <path d="M ${tx(start.x)} ${ty(start.y)} A ${formatNumber(entity.radius)} ${formatNumber(entity.radius)} 0 ${largeArc} 0 ${tx(end.x)} ${ty(end.y)}" ${common} />`);
          break;
        }
        case 'ellipse': {
          const points = ellipsePolyline(entity, 72).map((point) => `${tx(point.x)},${ty(point.y)}`).join(' ');
          lines.push(`    <polygon points="${points}" ${common} />`);
          break;
        }
        case 'spline': {
          const points = splinePoints(entity).map((point) => `${tx(point.x)},${ty(point.y)}`).join(' ');
          lines.push(`    <${entity.closed ? 'polygon' : 'polyline'} points="${points}" ${common} />`);
          break;
        }
        case 'text': {
          const rotation = -(entity.rotationDeg ?? 0);
          lines.push(`    <text x="${tx(entity.position.x)}" y="${ty(entity.position.y)}" fill="${color}" font-family="monospace" font-size="${formatNumber(entity.height)}" dominant-baseline="text-after-edge" transform="rotate(${formatNumber(rotation)} ${tx(entity.position.x)} ${ty(entity.position.y)})">${escapeXml(entity.value)}</text>`);
          break;
        }
        case 'dimension': {
          const geometry = dimensionGeometry(entity);
          const label = entity.label ?? `${formatNumber(Math.hypot(entity.end.x - entity.start.x, entity.end.y - entity.start.y), 2)} mm`;
          lines.push(`    <line x1="${tx(geometry.offsetStart.x)}" y1="${ty(geometry.offsetStart.y)}" x2="${tx(geometry.offsetEnd.x)}" y2="${ty(geometry.offsetEnd.y)}" ${common} />`);
          lines.push(`    <line x1="${tx(entity.start.x)}" y1="${ty(entity.start.y)}" x2="${tx(geometry.offsetStart.x)}" y2="${ty(geometry.offsetStart.y)}" ${common} stroke-width="0.5" />`);
          lines.push(`    <line x1="${tx(entity.end.x)}" y1="${ty(entity.end.y)}" x2="${tx(geometry.offsetEnd.x)}" y2="${ty(geometry.offsetEnd.y)}" ${common} stroke-width="0.5" />`);
          lines.push(`    <text x="${tx(geometry.labelPoint.x)}" y="${ty(geometry.labelPoint.y)}" fill="${color}" font-family="monospace" font-size="${formatNumber(Math.max(2.5, entity.offset * 0.12))}">${escapeXml(label)}</text>`);
          break;
        }
        case 'insert':
          break;
      }
    }
    lines.push('  </g>');
  }
  lines.push('</svg>');
  return `${lines.join('\n')}\n`;
}

const ACI_PALETTE: Array<{ aci: number; hex: string }> = [
  { aci: 1, hex: '#ff0000' },
  { aci: 2, hex: '#ffff00' },
  { aci: 3, hex: '#00ff00' },
  { aci: 4, hex: '#00ffff' },
  { aci: 5, hex: '#0000ff' },
  { aci: 6, hex: '#ff00ff' },
  { aci: 7, hex: '#ffffff' },
  { aci: 8, hex: '#808080' },
  { aci: 9, hex: '#c0c0c0' },
];

function parseHex(hex: string): [number, number, number] {
  const clean = hex.replace('#', '');
  return [parseInt(clean.slice(0, 2), 16), parseInt(clean.slice(2, 4), 16), parseInt(clean.slice(4, 6), 16)];
}

export function hexToAci(hex: string): number {
  const [r, g, b] = parseHex(hex);
  let best = ACI_PALETTE[0];
  let bestDistance = Number.POSITIVE_INFINITY;
  for (const entry of ACI_PALETTE) {
    const [er, eg, eb] = parseHex(entry.hex);
    const distance = (r - er) ** 2 + (g - eg) ** 2 + (b - eb) ** 2;
    if (distance < bestDistance) {
      best = entry;
      bestDistance = distance;
    }
  }
  return best.aci;
}

function aciToHex(aci: number): string {
  const found = ACI_PALETTE.find((entry) => entry.aci === Math.abs(aci));
  return found ? found.hex : '#00d4ff';
}

function dxfPair(code: number, value: string | number): string {
  return `${code}\n${value}\n`;
}

function dxfNumber(value: number): string {
  return formatNumber(value, 6);
}

interface DxfHandleAllocator {
  take(): string;
  seed(): string;
}

function dxfHandleAllocator(): DxfHandleAllocator {
  let next = 0x100;
  return {
    take: () => (next++).toString(16).toUpperCase(),
    seed: () => next.toString(16).toUpperCase(),
  };
}

function dxfSanitize(value: string): string {
  return value.replace(/[\r\n]+/g, ' ');
}

function dxfLineRecord(
  handle: string,
  owner: string,
  layer: string,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  colorAci?: number,
): string[] {
  return [
    dxfPair(0, 'LINE'),
    dxfPair(5, handle),
    dxfPair(330, owner),
    dxfPair(100, 'AcDbEntity'),
    dxfPair(8, layer),
    ...(colorAci === undefined ? [] : [dxfPair(62, colorAci)]),
    dxfPair(100, 'AcDbLine'),
    dxfPair(10, dxfNumber(x1)), dxfPair(20, dxfNumber(y1)), dxfPair(30, 0),
    dxfPair(11, dxfNumber(x2)), dxfPair(21, dxfNumber(y2)), dxfPair(31, 0),
  ];
}

function dxfTextRecord(
  handle: string,
  owner: string,
  layer: string,
  x: number,
  y: number,
  height: number,
  value: string,
  rotationDeg: number,
  colorAci?: number,
): string[] {
  return [
    dxfPair(0, 'TEXT'),
    dxfPair(5, handle),
    dxfPair(330, owner),
    dxfPair(100, 'AcDbEntity'),
    dxfPair(8, layer),
    ...(colorAci === undefined ? [] : [dxfPair(62, colorAci)]),
    dxfPair(100, 'AcDbText'),
    dxfPair(10, dxfNumber(x)), dxfPair(20, dxfNumber(y)), dxfPair(30, 0),
    dxfPair(40, dxfNumber(height)),
    dxfPair(1, dxfSanitize(value)),
    dxfPair(50, dxfNumber(rotationDeg)),
    dxfPair(7, 'Standard'),
    dxfPair(100, 'AcDbText'),
  ];
}

export function exportSketchDxf(doc: CadSketchDocument): string {
  const bounds = documentBounds(doc) ?? { minX: 0, minY: 0, maxX: 0, maxY: 0 };
  const exportEntities = flattenedEntitiesForExport(doc);
  const layers = new Map(doc.layers.map((layer) => [layer.id, layer]));
  const layerName = (id: string) => dxfSanitize(layers.get(id)?.name ?? '0');
  const visibleLayers = doc.layers.filter((layer) => layer.visible);
  const handles = dxfHandleAllocator();

  const dimensionBlockNames = new Map<string, string>();
  let dimensionCounter = 0;
  for (const layer of visibleLayers) {
    for (const entity of doc.entities) {
      if (entity.layer !== layer.id || entity.type !== 'dimension') continue;
      dimensionCounter += 1;
      dimensionBlockNames.set(entity.id, `*D${dimensionCounter}`);
    }
  }

  const tableHandles = {
    vport: handles.take(),
    ltype: handles.take(),
    layer: handles.take(),
    style: handles.take(),
    view: handles.take(),
    ucs: handles.take(),
    appid: handles.take(),
    dimstyle: handles.take(),
    blockRecord: handles.take(),
  };
  const layerRecordHandles = new Map<string, string>();
  for (const layer of doc.layers) layerRecordHandles.set(layer.id, handles.take());
  const standardStyleHandle = handles.take();
  const standardDimStyleHandle = handles.take();
  const appidAcadHandle = handles.take();
  const ltypeHandles = ['ByBlock', 'ByLayer', 'Continuous'].map((name) => ({ name, handle: handles.take() }));
  const vportActiveHandle = handles.take();

  const blockRecordHandles = new Map<string, string>();
  blockRecordHandles.set('*Model_Space', handles.take());
  blockRecordHandles.set('*Paper_Space', handles.take());
  const dimensionBlocks: Array<{ name: string; entity: DimensionEntity; layer: string }> = [];
  for (const layer of visibleLayers) {
    for (const entity of doc.entities) {
      if (entity.layer !== layer.id || entity.type !== 'dimension') continue;
      const blockName = dimensionBlockNames.get(entity.id) ?? '*D1';
      blockRecordHandles.set(blockName, handles.take());
      dimensionBlocks.push({ name: blockName, entity, layer: layerName(entity.layer) });
    }
  }

  const tables: string[] = [];
  const emitTable = (name: string, tableHandle: string, records: string | string[]): void => {
    const entries = typeof records === 'string' ? [records] : records;
    tables.push(
      dxfPair(0, 'TABLE'), dxfPair(2, name), dxfPair(5, tableHandle), dxfPair(330, 0),
      dxfPair(100, 'AcDbSymbolTable'), dxfPair(70, entries.length),
      ...entries, dxfPair(0, 'ENDTAB'),
    );
  };

  emitTable('VPORT', tableHandles.vport, [
    dxfPair(0, 'VPORT'), dxfPair(5, vportActiveHandle), dxfPair(330, tableHandles.vport),
    dxfPair(100, 'AcDbSymbolTableRecord'), dxfPair(100, 'AcDbViewportTableRecord'),
    dxfPair(2, '*Active'), dxfPair(70, 0),
    dxfPair(10, 0), dxfPair(20, 0), dxfPair(11, 1), dxfPair(21, 1), dxfPair(12, 0), dxfPair(22, 0),
    dxfPair(13, 0), dxfPair(23, 0), dxfPair(14, 10), dxfPair(24, 10), dxfPair(15, 10), dxfPair(25, 10),
    dxfPair(16, 0), dxfPair(26, 0), dxfPair(36, 1), dxfPair(17, 0), dxfPair(27, 0), dxfPair(37, 0),
    dxfPair(40, 100), dxfPair(41, 1.5), dxfPair(42, 50), dxfPair(43, 0), dxfPair(44, 0),
    dxfPair(50, 0), dxfPair(51, 0), dxfPair(71, 0), dxfPair(72, 100), dxfPair(73, 1),
    dxfPair(74, 3), dxfPair(75, 0), dxfPair(76, 0), dxfPair(77, 0), dxfPair(78, 0),
  ].join(''));

  emitTable('LTYPE', tableHandles.ltype, ltypeHandles.map((entry) => [
    dxfPair(0, 'LTYPE'), dxfPair(5, entry.handle), dxfPair(330, tableHandles.ltype),
    dxfPair(100, 'AcDbSymbolTableRecord'), dxfPair(100, 'AcDbLinetypeTableRecord'),
    dxfPair(2, entry.name), dxfPair(70, 0), dxfPair(3, ''), dxfPair(72, 65), dxfPair(73, 0), dxfPair(40, 0),
  ].join('')));

  emitTable('LAYER', tableHandles.layer, doc.layers.map((layer) => [
    dxfPair(0, 'LAYER'), dxfPair(5, layerRecordHandles.get(layer.id) ?? ''),
    dxfPair(330, tableHandles.layer), dxfPair(100, 'AcDbSymbolTableRecord'),
    dxfPair(100, 'AcDbLayerTableRecord'), dxfPair(2, dxfSanitize(layer.name)), dxfPair(70, 0),
    dxfPair(62, layer.visible ? hexToAci(layer.color) : -hexToAci(layer.color)),
    dxfPair(6, 'Continuous'),
  ].join('')));

  emitTable('STYLE', tableHandles.style, [
    dxfPair(0, 'STYLE'), dxfPair(5, standardStyleHandle), dxfPair(330, tableHandles.style),
    dxfPair(100, 'AcDbSymbolTableRecord'), dxfPair(100, 'AcDbTextStyleTableRecord'),
    dxfPair(2, 'Standard'), dxfPair(70, 0), dxfPair(40, 0), dxfPair(41, 1), dxfPair(50, 0),
    dxfPair(71, 0), dxfPair(42, 2.5), dxfPair(3, 'txt'), dxfPair(4, ''),
  ].join(''));
  emitTable('VIEW', tableHandles.view, []);
  emitTable('UCS', tableHandles.ucs, []);
  emitTable('APPID', tableHandles.appid, [
    dxfPair(0, 'APPID'), dxfPair(5, appidAcadHandle), dxfPair(330, tableHandles.appid),
    dxfPair(100, 'AcDbSymbolTableRecord'), dxfPair(100, 'AcDbRegAppTableRecord'),
    dxfPair(2, 'ACAD'), dxfPair(70, 0),
  ].join(''));
  emitTable('DIMSTYLE', tableHandles.dimstyle, [
    dxfPair(0, 'DIMSTYLE'), dxfPair(105, standardDimStyleHandle), dxfPair(330, tableHandles.dimstyle),
    dxfPair(100, 'AcDbSymbolTableRecord'), dxfPair(100, 'AcDbDimStyleTableRecord'),
    dxfPair(2, 'Standard'), dxfPair(70, 0), dxfPair(3, ''), dxfPair(4, ''),
    dxfPair(40, 1), dxfPair(41, 2.5), dxfPair(42, 0.625), dxfPair(43, 3.75), dxfPair(44, 1.25),
    dxfPair(45, 0), dxfPair(46, 0), dxfPair(47, 0), dxfPair(48, 0),
    dxfPair(140, 2.5), dxfPair(141, 2.5), dxfPair(142, 0), dxfPair(143, 1), dxfPair(144, 1),
    dxfPair(145, 0), dxfPair(146, 1), dxfPair(147, 0.625), dxfPair(148, 0),
    dxfPair(71, 0), dxfPair(72, 0), dxfPair(73, 0), dxfPair(74, 0), dxfPair(75, 0), dxfPair(76, 0),
    dxfPair(77, 1), dxfPair(78, 8), dxfPair(79, 3), dxfPair(170, 0), dxfPair(171, 3), dxfPair(172, 1),
    dxfPair(173, 0), dxfPair(174, 0), dxfPair(175, 0), dxfPair(176, 0), dxfPair(177, 0), dxfPair(178, 0),
    dxfPair(179, 2), dxfPair(271, 2), dxfPair(272, 2), dxfPair(273, 2), dxfPair(274, 3),
    dxfPair(275, 0), dxfPair(276, 0), dxfPair(277, 2), dxfPair(278, 44), dxfPair(279, 0),
    dxfPair(280, 0), dxfPair(281, 0), dxfPair(282, 0), dxfPair(283, 0), dxfPair(284, 8),
    dxfPair(285, 0), dxfPair(286, 0), dxfPair(288, 0), dxfPair(289, 3), dxfPair(371, -2), dxfPair(372, -2),
  ].join(''));
  emitTable('BLOCK_RECORD', tableHandles.blockRecord, [...blockRecordHandles.entries()].map(([name, handle]) => [
    dxfPair(0, 'BLOCK_RECORD'), dxfPair(5, handle), dxfPair(330, tableHandles.blockRecord),
    dxfPair(100, 'AcDbSymbolTableRecord'), dxfPair(100, 'AcDbBlockTableRecord'), dxfPair(2, name),
  ].join('')));

  const blocks: string[] = [];
  const emitBlockShell = (
    name: string,
    flag: number,
    blockRecordHandle: string,
    body: string[] = [],
    headerLayer = '0',
  ): void => {
    const blockHandle = handles.take();
    const endHandle = handles.take();
    blocks.push(
      dxfPair(0, 'BLOCK'), dxfPair(5, blockHandle), dxfPair(330, blockRecordHandle),
      dxfPair(100, 'AcDbEntity'), dxfPair(8, headerLayer), dxfPair(100, 'AcDbBlockBegin'),
      dxfPair(2, name), dxfPair(70, flag), dxfPair(10, 0), dxfPair(20, 0), dxfPair(30, 0),
      dxfPair(3, name), dxfPair(1, ''),
      ...body,
      dxfPair(0, 'ENDBLK'), dxfPair(5, endHandle), dxfPair(330, blockRecordHandle),
      dxfPair(100, 'AcDbEntity'), dxfPair(8, headerLayer), dxfPair(100, 'AcDbBlockEnd'),
    );
  };

  emitBlockShell('*Model_Space', 0, blockRecordHandles.get('*Model_Space') ?? '');
  emitBlockShell('*Paper_Space', 0, blockRecordHandles.get('*Paper_Space') ?? '');
  for (const item of dimensionBlocks) {
    const blockRecordHandle = blockRecordHandles.get(item.name) ?? '';
    const entity = item.entity;
    const geometry = dimensionGeometry(entity);
    const label = entity.label ?? `${formatNumber(Math.hypot(entity.end.x - entity.start.x, entity.end.y - entity.start.y), 2)} mm`;
    const colorAci = entity.color ? hexToAci(entity.color) : undefined;
    const body: string[] = [
      ...dxfLineRecord(handles.take(), blockRecordHandle, item.layer,
        geometry.offsetStart.x, geometry.offsetStart.y, geometry.offsetEnd.x, geometry.offsetEnd.y, colorAci),
      ...dxfLineRecord(handles.take(), blockRecordHandle, item.layer,
        entity.start.x, entity.start.y, geometry.offsetStart.x, geometry.offsetStart.y, colorAci),
      ...dxfLineRecord(handles.take(), blockRecordHandle, item.layer,
        entity.end.x, entity.end.y, geometry.offsetEnd.x, geometry.offsetEnd.y, colorAci),
      ...dxfTextRecord(handles.take(), blockRecordHandle, item.layer,
        geometry.labelPoint.x, geometry.labelPoint.y,
        Math.max(2.5, Math.abs(entity.offset) * 0.12), label, 0, colorAci),
    ];
    emitBlockShell(item.name, 1, blockRecordHandle, body, '0');
  }

  const entitySection: string[] = [];
  const modelSpaceOwner = blockRecordHandles.get('*Model_Space') ?? '';
  const entityHeader = (
    type: string,
    handle: string,
    layer: string,
    colorAci?: number,
    subclass?: string,
  ): string[] => [
    dxfPair(0, type), dxfPair(5, handle), dxfPair(330, modelSpaceOwner),
    dxfPair(100, 'AcDbEntity'), dxfPair(8, layer),
    ...(colorAci === undefined ? [] : [dxfPair(62, colorAci)]),
    ...(subclass === undefined ? [] : [dxfPair(100, subclass)]),
  ];

  for (const layer of visibleLayers) {
    const entities = exportEntities.filter((entity) => entity.layer === layer.id);
    for (const entity of entities) {
      const layerNameValue = layerName(entity.layer);
      const colorAci = entity.color ? hexToAci(entity.color) : undefined;
      const handle = handles.take();
      switch (entity.type) {
        case 'line':
          entitySection.push(...dxfLineRecord(handle, modelSpaceOwner, layerNameValue,
            entity.p1.x, entity.p1.y, entity.p2.x, entity.p2.y, colorAci));
          break;
        case 'polyline':
          entitySection.push(...entityHeader('LWPOLYLINE', handle, layerNameValue, colorAci, 'AcDbPolyline'));
          entitySection.push(dxfPair(90, entity.points.length), dxfPair(70, entity.closed ? 1 : 0));
          for (const point of entity.points) entitySection.push(dxfPair(10, dxfNumber(point.x)), dxfPair(20, dxfNumber(point.y)));
          break;
        case 'rectangle': {
          const corners = rectangleCorners(entity);
          entitySection.push(...entityHeader('LWPOLYLINE', handle, layerNameValue, colorAci, 'AcDbPolyline'));
          entitySection.push(dxfPair(90, corners.length), dxfPair(70, 1));
          for (const point of corners) entitySection.push(dxfPair(10, dxfNumber(point.x)), dxfPair(20, dxfNumber(point.y)));
          break;
        }
        case 'circle':
          entitySection.push(...entityHeader('CIRCLE', handle, layerNameValue, colorAci, 'AcDbCircle'));
          entitySection.push(
            dxfPair(10, dxfNumber(entity.center.x)), dxfPair(20, dxfNumber(entity.center.y)), dxfPair(30, 0),
            dxfPair(40, dxfNumber(entity.radius)),
          );
          break;
        case 'arc':
          entitySection.push(...entityHeader('ARC', handle, layerNameValue, colorAci, 'AcDbCircle'));
          entitySection.push(dxfPair(10, dxfNumber(entity.center.x)), dxfPair(20, dxfNumber(entity.center.y)), dxfPair(30, 0));
          entitySection.push(dxfPair(40, dxfNumber(entity.radius)), dxfPair(100, 'AcDbArc'));
          entitySection.push(dxfPair(50, dxfNumber(entity.startAngleDeg)), dxfPair(51, dxfNumber(entity.endAngleDeg)));
          break;
        case 'ellipse': {
          const major = Math.max(entity.radiusX, entity.radiusY);
          const minor = Math.min(entity.radiusX, entity.radiusY);
          const angleDeg = (entity.rotationDeg ?? 0) + (entity.radiusY > entity.radiusX ? 90 : 0);
          const angle = (angleDeg * Math.PI) / 180;
          entitySection.push(...entityHeader('ELLIPSE', handle, layerNameValue, colorAci, 'AcDbEllipse'));
          entitySection.push(
            dxfPair(10, dxfNumber(entity.center.x)), dxfPair(20, dxfNumber(entity.center.y)), dxfPair(30, 0),
            dxfPair(11, dxfNumber(major * Math.cos(angle))), dxfPair(21, dxfNumber(major * Math.sin(angle))), dxfPair(31, 0),
            dxfPair(40, dxfNumber(minor / major)),
            dxfPair(41, 0), dxfPair(42, dxfNumber(Math.PI * 2)),
          );
          break;
        }
        case 'spline': {
          const control = entity.points;
          const degree = Math.min(3, Math.max(1, control.length - 1));
          const knots: number[] = [];
          for (let index = 0; index <= degree; index += 1) knots.push(0);
          for (let index = 0; index < control.length - degree - 1; index += 1) knots.push(index + 1);
          for (let index = 0; index <= degree; index += 1) knots.push(control.length - degree);
          entitySection.push(...entityHeader('SPLINE', handle, layerNameValue, colorAci, 'AcDbSpline'));
          entitySection.push(
            dxfPair(210, 0), dxfPair(220, 0), dxfPair(230, 1),
            dxfPair(70, (entity.closed ? 1 : 0) | 8),
            dxfPair(71, degree),
            dxfPair(72, knots.length),
            dxfPair(73, control.length),
            dxfPair(74, 0),
          );
          for (const knot of knots) entitySection.push(dxfPair(40, dxfNumber(knot)));
          for (const point of control) {
            entitySection.push(dxfPair(10, dxfNumber(point.x)), dxfPair(20, dxfNumber(point.y)), dxfPair(30, 0));
          }
          break;
        }
        case 'text':
          entitySection.push(...dxfTextRecord(handle, modelSpaceOwner, layerNameValue,
            entity.position.x, entity.position.y, entity.height, entity.value,
            entity.rotationDeg ?? 0, colorAci));
          break;
        case 'dimension': {
          const geometry = dimensionGeometry(entity);
          const label = entity.label ?? '<>';
          const angleDeg = (Math.atan2(entity.end.y - entity.start.y, entity.end.x - entity.start.x) * 180) / Math.PI;
          entitySection.push(...entityHeader('DIMENSION', handle, layerNameValue, colorAci, 'AcDbDimension'));
          entitySection.push(
            dxfPair(2, dimensionBlockNames.get(entity.id) ?? '*D1'),
            dxfPair(3, 'Standard'),
            dxfPair(10, dxfNumber(geometry.offsetStart.x)), dxfPair(20, dxfNumber(geometry.offsetStart.y)), dxfPair(30, 0),
            dxfPair(11, dxfNumber(geometry.labelPoint.x)), dxfPair(21, dxfNumber(geometry.labelPoint.y)), dxfPair(31, 0),
            dxfPair(70, 33),
            dxfPair(71, 5),
            dxfPair(1, dxfSanitize(label)),
            dxfPair(100, 'AcDbAlignedDimension'),
            dxfPair(13, dxfNumber(entity.start.x)), dxfPair(23, dxfNumber(entity.start.y)), dxfPair(33, 0),
            dxfPair(14, dxfNumber(entity.end.x)), dxfPair(24, dxfNumber(entity.end.y)), dxfPair(34, 0),
            dxfPair(50, dxfNumber(angleDeg)),
            dxfPair(100, 'AcDbRotatedDimension'),
          );
          break;
        }
      }
    }
  }

  const rootDictionaryHandle = handles.take();
  const groupDictionaryHandle = handles.take();
  const objects: string[] = [
    dxfPair(0, 'SECTION'), dxfPair(2, 'OBJECTS'),
    dxfPair(0, 'DICTIONARY'), dxfPair(5, rootDictionaryHandle), dxfPair(330, 0),
    dxfPair(100, 'AcDbDictionary'), dxfPair(281, 1),
    dxfPair(3, 'ACAD_GROUP'), dxfPair(350, groupDictionaryHandle),
    dxfPair(0, 'DICTIONARY'), dxfPair(5, groupDictionaryHandle), dxfPair(330, rootDictionaryHandle),
    dxfPair(100, 'AcDbDictionary'), dxfPair(281, 1),
    dxfPair(0, 'ENDSEC'),
  ];

  const out: string[] = [];
  out.push(dxfPair(0, 'SECTION'), dxfPair(2, 'HEADER'));
  out.push(dxfPair(9, '$ACADVER'), dxfPair(1, 'AC1015'));
  out.push(dxfPair(9, '$DWGCODEPAGE'), dxfPair(3, 'ANSI_1252'));
  out.push(dxfPair(9, '$INSUNITS'), dxfPair(70, 4));
  out.push(dxfPair(9, '$MEASUREMENT'), dxfPair(70, 1));
  out.push(dxfPair(9, '$EXTMIN'), dxfPair(10, dxfNumber(bounds.minX)), dxfPair(20, dxfNumber(bounds.minY)), dxfPair(30, 0));
  out.push(dxfPair(9, '$EXTMAX'), dxfPair(10, dxfNumber(bounds.maxX)), dxfPair(20, dxfNumber(bounds.maxY)), dxfPair(30, 0));
  out.push(dxfPair(9, '$HANDSEED'), dxfPair(5, handles.seed()));
  out.push(dxfPair(0, 'ENDSEC'));
  out.push(dxfPair(0, 'SECTION'), dxfPair(2, 'CLASSES'), dxfPair(0, 'ENDSEC'));
  out.push(dxfPair(0, 'SECTION'), dxfPair(2, 'TABLES'), ...tables, dxfPair(0, 'ENDSEC'));
  out.push(dxfPair(0, 'SECTION'), dxfPair(2, 'BLOCKS'), ...blocks, dxfPair(0, 'ENDSEC'));
  out.push(dxfPair(0, 'SECTION'), dxfPair(2, 'ENTITIES'), ...entitySection, dxfPair(0, 'ENDSEC'));
  out.push(...objects);
  out.push(dxfPair(0, 'EOF'));
  return out.join('');
}

interface DxfPair {
  code: number;
  value: string;
}

function parseDxfPairs(text: string): DxfPair[] {
  const lines = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n');
  if (lines.length > 0 && lines[lines.length - 1] === '') lines.pop();
  if (lines.length % 2 !== 0) {
    throw new Error(`Invalid DXF: group code at line ${lines.length} has no value.`);
  }
  const pairs: DxfPair[] = [];
  for (let index = 0; index + 1 < lines.length; index += 2) {
    const rawCode = lines[index].trim();
    if (!/^[+-]?\d+$/.test(rawCode)) throw new Error(`Invalid DXF group code at line ${index + 1}.`);
    const code = Number.parseInt(rawCode, 10);
    if (!Number.isInteger(code)) throw new Error(`Invalid DXF group code at line ${index + 1}.`);
    pairs.push({ code, value: lines[index + 1] });
  }
  return pairs;
}

function numberValue(pairs: DxfPair[], code: number, fallback?: number): number {
  const found = [...pairs].reverse().find((pair) => pair.code === code);
  if (!found) {
    if (fallback !== undefined) return fallback;
    throw new Error(`Missing DXF group code ${code}.`);
  }
  const value = Number(found.value.trim());
  if (!Number.isFinite(value)) throw new Error(`Invalid DXF number for group code ${code}.`);
  return value;
}

function stringValue(pairs: DxfPair[], code: number, fallback = ''): string {
  const found = [...pairs].reverse().find((pair) => pair.code === code);
  return found ? found.value : fallback;
}

interface ImportedDxfLayer {
  name: string;
  color: string;
  visible: boolean;
}

function dxfUnitScale(insUnits: number | null): number {
  if (insUnits === null || insUnits === 0 || insUnits === 4) return 1;
  switch (insUnits) {
    case 1:
      return 25.4;
    case 2:
      return 304.8;
    case 5:
      return 10;
    case 6:
      return 1000;
    default:
      throw new Error(
        `Unsupported DXF $INSUNITS value ${insUnits}. Supported units are unitless, inches, feet, millimetres, centimetres, and metres.`,
      );
  }
}

function parseDxfBulgeValue(value: string): number {
  if (!value.trim()) throw new Error('Invalid DXF: polyline bulge value is empty.');
  const bulge = Number(value.trim());
  if (!Number.isFinite(bulge)) throw new Error('Invalid DXF: polyline bulge value must be finite.');
  return bulge;
}

function bulgedPolylineEntities(
  doc: CadSketchDocument,
  layer: string,
  color: string | undefined,
  vertices: Array<{ x: number; y: number; bulge: number }>,
  closed: boolean,
  unitScale: number,
  kind: 'LWPOLYLINE' | 'POLYLINE',
): SketchEntity[] | null {
  if (!vertices.some((vertex) => Math.abs(vertex.bulge) > 1e-12)) return null;
  const scaledVertices = vertices.map((vertex) => ({
    x: vertex.x * unitScale,
    y: vertex.y * unitScale,
    bulge: vertex.bulge,
  }));
  const segmentPairs: Array<[
    { x: number; y: number; bulge: number },
    { x: number; y: number; bulge: number },
  ]> = [];
  for (let vertexIndex = 0; vertexIndex + 1 < scaledVertices.length; vertexIndex += 1) {
    segmentPairs.push([scaledVertices[vertexIndex], scaledVertices[vertexIndex + 1]]);
  }
  if (closed) segmentPairs.push([scaledVertices[scaledVertices.length - 1], scaledVertices[0]]);
  const generated: SketchEntity[] = [];
  for (const [from, to] of segmentPairs) {
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const chord = Math.hypot(dx, dy);
    if (Math.abs(from.bulge) <= 1e-12) {
      if (chord <= 1e-12) continue;
      generated.push({
        id: nextEntityId(doc),
        type: 'line',
        layer,
        ...(color ? { color } : {}),
        p1: { x: from.x, y: from.y },
        p2: { x: to.x, y: to.y },
      });
      continue;
    }
    if (chord <= 1e-12) {
      throw new Error(`Invalid DXF: ${kind} bulged segment has zero length.`);
    }
    const bulge = from.bulge;
    const radius = (chord * (1 + bulge * bulge)) / (4 * Math.abs(bulge));
    const midX = (from.x + to.x) / 2;
    const midY = (from.y + to.y) / 2;
    const leftX = -dy / chord;
    const leftY = dx / chord;
    const offset = (chord * (1 - bulge * bulge)) / (4 * bulge);
    const center = { x: midX + leftX * offset, y: midY + leftY * offset };
    if (
      !Number.isFinite(radius) ||
      !Number.isFinite(center.x) ||
      !Number.isFinite(center.y)
    ) {
      throw new Error(`Invalid DXF: ${kind} bulge produces non-finite arc geometry.`);
    }
    const fromAngle = normalizeAngleDeg((Math.atan2(from.y - center.y, from.x - center.x) * 180) / Math.PI);
    const toAngle = normalizeAngleDeg((Math.atan2(to.y - center.y, to.x - center.x) * 180) / Math.PI);
    generated.push({
      id: nextEntityId(doc),
      type: 'arc',
      layer,
      ...(color ? { color } : {}),
      center,
      radius,
      startAngleDeg: bulge > 0 ? fromAngle : toAngle,
      endAngleDeg: bulge > 0 ? toAngle : fromAngle,
    });
  }
  return generated;
}

function collectDxfEntities(dxf: string): { layerInfo: Map<string, ImportedDxfLayer>; rawEntities: DxfPair[][]; hasEntities: boolean; unitScale: number } {
  const pairs = parseDxfPairs(dxf);
  const layerInfo = new Map<string, ImportedDxfLayer>();
  const rawEntities: DxfPair[][] = [];
  let section = '';
  let inLayerTable = false;
  let hasEntities = false;
  let insUnits: number | null = null;
  let headerVariable: string | null = null;
  let index = 0;
  while (index < pairs.length) {
    const pair = pairs[index];
    if (pair.code === 0 && pair.value.trim() === 'SECTION') {
      const next = pairs[index + 1];
      if (!next || next.code !== 2) throw new Error('Invalid DXF: SECTION is missing its group code 2 name.');
      section = next.value.trim().toUpperCase();
      if (section === 'ENTITIES') hasEntities = true;
      headerVariable = null;
      index += 2;
      continue;
    }
    if (pair.code === 0 && pair.value.trim() === 'ENDSEC') {
      section = '';
      inLayerTable = false;
      headerVariable = null;
      index += 1;
      continue;
    }
    if (section === 'HEADER') {
      if (pair.code === 9) {
        headerVariable = pair.value.trim().toUpperCase();
      } else if (headerVariable === '$INSUNITS' && pair.code === 70) {
        const rawUnits = pair.value.trim();
        if (!rawUnits) throw new Error('Invalid DXF: $INSUNITS value is empty.');
        const parsedUnits = Number(rawUnits);
        if (!Number.isFinite(parsedUnits) || !Number.isInteger(parsedUnits)) {
          throw new Error(`Invalid DXF: $INSUNITS value ${rawUnits} must be a whole number.`);
        }
        insUnits = parsedUnits;
        headerVariable = null;
      }
      index += 1;
      continue;
    }
    if (section === 'TABLES' && pair.code === 0 && pair.value.trim() === 'TABLE') {
      const next = pairs[index + 1];
      inLayerTable = Boolean(next && next.code === 2 && next.value.trim().toUpperCase() === 'LAYER');
      index += 1;
      continue;
    }
    if (section === 'TABLES' && inLayerTable && pair.code === 0 && pair.value.trim() === 'LAYER') {
      index += 1;
      const record: DxfPair[] = [];
      while (index < pairs.length && !(pairs[index].code === 0)) {
        record.push(pairs[index]);
        index += 1;
      }
      const name = stringValue(record, 2).trim();
      if (name) {
        const rawColor = numberValue(record, 62, 7);
        const flags = Math.abs(Math.trunc(numberValue(record, 70, 0)));
        layerInfo.set(name.toLowerCase(), {
          name,
          color: aciToHex(rawColor),
          visible: rawColor >= 0 && (flags & 1) === 0,
        });
      }
      continue;
    }
    if (section === 'ENTITIES' && pair.code === 0) {
      const type = pair.value.trim().toUpperCase();
      if (type === 'ENDSEC' || type === 'EOF') {
        index += 1;
        continue;
      }
      index += 1;
      const record: DxfPair[] = [];
      while (index < pairs.length && pairs[index].code !== 0) {
        record.push(pairs[index]);
        index += 1;
      }
      rawEntities.push([{ code: 0, value: type }, ...record]);
      continue;
    }
    index += 1;
  }
  return { layerInfo, rawEntities, hasEntities, unitScale: dxfUnitScale(insUnits) };
}

export function importSketchDxf(dxf: string): CadSketchDocument {
  if (typeof dxf !== 'string' || !dxf.trim()) throw new Error('DXF content is empty.');
  const { layerInfo, rawEntities, hasEntities, unitScale } = collectDxfEntities(dxf);
  if (!hasEntities) throw new Error('DXF file has no ENTITIES section.');

  const doc = createSketchDocument('Imported DXF');
  doc.layers = [defaultLayer()];
  const layerIdByName = new Map<string, string>([['0', 'layer-0']]);
  for (const info of layerInfo.values()) {
    const name = info.name;
    if (name.toLowerCase() === '0') {
      doc.layers[0].color = info.color;
      doc.layers[0].visible = info.visible;
      continue;
    }
    const layer: SketchLayer = {
      id: nextLayerId(doc),
      name,
      color: info.color,
      visible: info.visible,
      locked: false,
    };
    doc.layers.push(layer);
    layerIdByName.set(name.toLowerCase(), layer.id);
  }

  const resolveImportedLayer = (name: string): string => {
    const trimmed = name.trim() || '0';
    const key = trimmed.toLowerCase();
    const existing = layerIdByName.get(key);
    if (existing) return existing;
    const layer: SketchLayer = {
      id: nextLayerId(doc),
      name: trimmed,
      color: '#00d4ff',
      visible: true,
      locked: false,
    };
    doc.layers.push(layer);
    layerIdByName.set(key, layer.id);
    return layer.id;
  };

  for (let recordIndex = 0; recordIndex < rawEntities.length; recordIndex += 1) {
    const record = rawEntities[recordIndex];
    const type = record[0].value.trim().toUpperCase();
    const data = record.slice(1);
    const layer = resolveImportedLayer(stringValue(data, 8, '0'));
    const color = data.some((pair) => pair.code === 62) ? aciToHex(numberValue(data, 62, 7)) : undefined;
    let entity: SketchEntity | null = null;
    if (type === 'POLYLINE') {
      const vertices: Array<{ x: number; y: number; bulge: number }> = [];
      let cursor = recordIndex + 1;
      while (cursor < rawEntities.length) {
        const nextType = rawEntities[cursor][0].value.trim().toUpperCase();
        if (nextType === 'VERTEX') {
          const vertexData = rawEntities[cursor].slice(1);
          const x = numberValue(vertexData, 10, Number.NaN);
          const y = numberValue(vertexData, 20, Number.NaN);
          if (Number.isFinite(x) && Number.isFinite(y)) {
            const bulgePair = vertexData.find((pair) => pair.code === 42);
            const bulge = bulgePair ? parseDxfBulgeValue(bulgePair.value) : 0;
            vertices.push({ x, y, bulge });
          }
          cursor += 1;
          continue;
        }
        if (nextType === 'SEQEND') cursor += 1;
        break;
      }
      recordIndex = cursor - 1;
      if (vertices.length >= 2) {
        const flags = data.filter((pair) => pair.code === 70).map((pair) => Number(pair.value.trim()));
        const closed = flags.some((flag) => Number.isFinite(flag) && (Math.abs(flag) & 1) === 1);
        const bulged = bulgedPolylineEntities(
          doc,
          layer,
          color,
          vertices,
          closed,
          unitScale,
          'POLYLINE',
        );
        if (bulged) {
          doc.entities.push(...bulged);
          continue;
        }
        entity = {
          id: nextEntityId(doc),
          type: 'polyline',
          layer,
          ...(color ? { color } : {}),
          points: vertices.map((vertex) => ({ x: vertex.x * unitScale, y: vertex.y * unitScale })),
          closed,
        };
      }
      if (entity) doc.entities.push(entity);
      continue;
    }
    if (type === 'VERTEX' || type === 'SEQEND') continue;
    if (type === 'LINE') {
      entity = {
        id: nextEntityId(doc),
        type: 'line',
        layer,
        ...(color ? { color } : {}),
        p1: { x: numberValue(data, 10, 0) * unitScale, y: numberValue(data, 20, 0) * unitScale },
        p2: { x: numberValue(data, 11, 0) * unitScale, y: numberValue(data, 21, 0) * unitScale },
      };
    } else if (type === 'CIRCLE') {
      entity = {
        id: nextEntityId(doc),
        type: 'circle',
        layer,
        ...(color ? { color } : {}),
        center: { x: numberValue(data, 10, 0) * unitScale, y: numberValue(data, 20, 0) * unitScale },
        radius: numberValue(data, 40, 1) * unitScale,
      };
    } else if (type === 'ARC') {
      entity = {
        id: nextEntityId(doc),
        type: 'arc',
        layer,
        ...(color ? { color } : {}),
        center: { x: numberValue(data, 10, 0) * unitScale, y: numberValue(data, 20, 0) * unitScale },
        radius: numberValue(data, 40, 1) * unitScale,
        startAngleDeg: numberValue(data, 50, 0),
        endAngleDeg: numberValue(data, 51, 90),
      };
    } else if (type === 'LWPOLYLINE') {
      const vertices: Array<{ x: number; y: number; bulge: number }> = [];
      let current: { x: number | null; y: number | null; bulge: number } | null = null;
      const finishVertex = (): void => {
        if (!current) return;
        if (current.x === null || current.y === null) {
          throw new Error('Invalid DXF: LWPOLYLINE vertex is missing an x or y coordinate.');
        }
        vertices.push({ x: current.x, y: current.y, bulge: current.bulge });
        current = null;
      };
      for (const pair of data) {
        if (pair.code === 10) {
          finishVertex();
          const x = numberValue([pair], 10);
          current = { x, y: null, bulge: 0 };
        } else if (pair.code === 20) {
          if (!current) throw new Error('Invalid DXF: LWPOLYLINE y coordinate appears before an x coordinate.');
          current.y = numberValue([pair], 20);
        } else if (pair.code === 42) {
          if (!current) throw new Error('Invalid DXF: LWPOLYLINE bulge appears before a vertex.');
          current.bulge = parseDxfBulgeValue(pair.value);
        }
      }
      finishVertex();
      if (vertices.length >= 2) {
        const flags = data.filter((pair) => pair.code === 70).map((pair) => Number(pair.value.trim()));
        const closed = flags.some((flag) => Number.isFinite(flag) && (Math.abs(flag) & 1) === 1);
        const bulged = bulgedPolylineEntities(
          doc,
          layer,
          color,
          vertices,
          closed,
          unitScale,
          'LWPOLYLINE',
        );
        if (bulged) {
          doc.entities.push(...bulged);
          continue;
        }
        entity = {
          id: nextEntityId(doc),
          type: 'polyline',
          layer,
          ...(color ? { color } : {}),
          points: vertices.map((vertex) => ({
            x: vertex.x * unitScale,
            y: vertex.y * unitScale,
          })),
          closed,
        };
      }
    } else if (type === 'ELLIPSE') {
      const center = { x: numberValue(data, 10, 0), y: numberValue(data, 20, 0) };
      const majorX = numberValue(data, 11, 1);
      const majorY = numberValue(data, 21, 0);
      const ratio = numberValue(data, 40, 1);
      const major = Math.hypot(majorX, majorY);
      if (major > 0 && ratio > 0) {
        const minor = major * ratio;
        const rotationDeg = (Math.atan2(majorY, majorX) * 180) / Math.PI;
        const start = numberValue(data, 41, 0);
        const end = numberValue(data, 42, Math.PI * 2);
        const span = end - start;
        if (Math.abs(span) >= Math.PI * 2 - 1e-6) {
          entity = {
            id: nextEntityId(doc),
            type: 'ellipse',
            layer,
            ...(color ? { color } : {}),
            center,
            radiusX: major,
            radiusY: minor,
            rotationDeg,
          };
        } else if (span > 0) {
          const steps = Math.max(8, Math.min(180, Math.ceil((span / (Math.PI * 2)) * 96)));
          const rotation = (rotationDeg * Math.PI) / 180;
          const cosR = Math.cos(rotation);
          const sinR = Math.sin(rotation);
          const points: Point[] = [];
          for (let index = 0; index <= steps; index += 1) {
            const angle = start + (span * index) / steps;
            const localX = major * Math.cos(angle);
            const localY = minor * Math.sin(angle);
            points.push({
              x: center.x + localX * cosR - localY * sinR,
              y: center.y + localX * sinR + localY * cosR,
            });
          }
          if (points.length >= 2) {
            entity = {
              id: nextEntityId(doc),
              type: 'polyline',
              layer,
              ...(color ? { color } : {}),
              points,
              closed: false,
            };
          }
        }
      }
    } else if (type === 'SPLINE') {
      const xs = data.filter((pair) => pair.code === 10).map((pair) => Number(pair.value.trim()));
      const ys = data.filter((pair) => pair.code === 20).map((pair) => Number(pair.value.trim()));
      const count = Math.min(xs.length, ys.length);
      const points: Point[] = [];
      for (let index = 0; index < count; index += 1) {
        if (Number.isFinite(xs[index]) && Number.isFinite(ys[index])) {
          points.push({ x: xs[index], y: ys[index] });
        }
      }
      if (points.length >= 2) {
        const flags = data.filter((pair) => pair.code === 70).map((pair) => Number(pair.value.trim()));
        const closed = flags.some((flag) => Number.isFinite(flag) && (Math.abs(flag) & 1) === 1);
        entity = {
          id: nextEntityId(doc),
          type: 'spline',
          layer,
          ...(color ? { color } : {}),
          points,
          closed,
        };
      }
    } else if (type === 'TEXT' || type === 'MTEXT') {
      const value = stringValue(data, 1, '').trim();
      if (value) {
        entity = {
          id: nextEntityId(doc),
          type: 'text',
          layer,
          ...(color ? { color } : {}),
          position: { x: numberValue(data, 10, 0) * unitScale, y: numberValue(data, 20, 0) * unitScale },
          value,
          height: numberValue(data, 40, 2.5) * unitScale,
          rotationDeg: numberValue(data, 50, 0),
        };
      }
    } else if (type === 'DIMENSION') {
      const dimensionType = Math.abs(Math.trunc(numberValue(data, 70, 0))) & 7;
      if (dimensionType === 0 || dimensionType === 1) {
        const start = { x: numberValue(data, 13, 0) * unitScale, y: numberValue(data, 23, 0) * unitScale };
        const end = { x: numberValue(data, 14, 0) * unitScale, y: numberValue(data, 24, 0) * unitScale };
        const dx = end.x - start.x;
        const dy = end.y - start.y;
        const length = Math.hypot(dx, dy);
        if (length > 1e-12) {
          const nx = -dy / length;
          const ny = dx / length;
          const hasDefinitionPoint = data.some((pair) => pair.code === 10) && data.some((pair) => pair.code === 20);
          const definitionPoint = hasDefinitionPoint
            ? { x: numberValue(data, 10, 0) * unitScale, y: numberValue(data, 20, 0) * unitScale }
            : { x: numberValue(data, 11, 0) * unitScale, y: numberValue(data, 21, 0) * unitScale };
          const rawOffset = (definitionPoint.x - start.x) * nx + (definitionPoint.y - start.y) * ny;
          const offset = Number.isFinite(rawOffset)
            ? (Math.abs(rawOffset) < 1e-9 ? 0 : Number(rawOffset.toFixed(6)))
            : 0;
          const rawLabel = stringValue(data, 1, '').trim();
          const label = rawLabel && rawLabel !== '<>' ? rawLabel : undefined;
          entity = {
            id: nextEntityId(doc),
            type: 'dimension',
            layer,
            ...(color ? { color } : {}),
            start,
            end,
            offset,
            ...(label ? { label } : {}),
          };
        }
      }
    }
    if (entity) doc.entities.push(entity);
  }

  const validation = validateSketchDocument(doc);
  if (!validation.ok) throw new Error(validation.error);
  return validation.document;
}
