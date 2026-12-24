import { describe, expect, it } from 'vitest';
import {
  CAD_SKETCH_SCHEMA,
  applySketchOperation,
  arcSweepDeg,
  createSketchDocument,
  createSketchState,
  documentBounds,
  exportSketchDxf,
  exportSketchJson,
  exportSketchSvg,
  importSketchDxf,
  importSketchJson,
  insertPointToWorld,
  insertWorldEntities,
  measureEntity,
  validateSketchDocument,
  type CadSketchDocument,
  type CadSketchState,
} from './cadSketch';

function run(state: CadSketchState, operation: unknown) {
  return applySketchOperation(state, operation);
}

function expectOk(state: CadSketchState, operation: unknown) {
  const outcome = run(state, operation);
  if (!outcome.ok) throw new Error(`expected ok, got: ${outcome.error ?? 'unknown'}`);
  return outcome;
}

function addSampleDrawing(state: CadSketchState) {
  let next = state;
  next = expectOk(next, { op: 'add_layer', request_id: 'layers', name: 'detail', color: '#ffaa00' }).state;
  next = expectOk(next, { op: 'add_line', request_id: 'l1', layer: '0', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } }).state;
  next = expectOk(next, { op: 'add_rectangle', request_id: 'l2', layer: 'detail', origin: { x: 20, y: 10 }, width: 30, height: 20 }).state;
  next = expectOk(next, { op: 'add_circle', request_id: 'l3', layer: 'detail', center: { x: 50, y: 50 }, radius: 5 }).state;
  next = expectOk(next, { op: 'add_arc', request_id: 'l4', layer: 'detail', center: { x: 0, y: 0 }, radius: 10, startAngleDeg: 0, endAngleDeg: 90 }).state;
  next = expectOk(next, {
    op: 'add_polyline',
    request_id: 'l5',
    layer: 'detail',
    points: [{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 0, y: 10 }],
    closed: true,
  }).state;
  next = expectOk(next, { op: 'add_text', request_id: 'l6', layer: 'detail', position: { x: 5, y: 5 }, value: 'A&B <test>', height: 4 }).state;
  next = expectOk(next, {
    op: 'add_dimension',
    request_id: 'l7',
    layer: 'detail',
    start: { x: 0, y: 0 },
    end: { x: 10, y: 0 },
    offset: 5,
    label: '10 mm',
  }).state;
  return next;
}

describe('CAD sketch model', () => {
  it('creates a deterministic millimetre document with a default layer', () => {
    const doc = createSketchDocument();
    expect(doc.schema).toBe(CAD_SKETCH_SCHEMA);
    expect(doc.units).toBe('mm');
    expect(doc.revision).toBe(0);
    expect(doc.nextId).toBe(1);
    expect(doc.layers).toEqual([{ id: 'layer-0', name: '0', color: '#00d4ff', visible: true, locked: false }]);
    expect(doc.entities).toEqual([]);
    expect(documentBounds(doc)).toBeNull();
  });

  it('adds entities with stable deterministic ids and computes measurements', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'r1', p1: { x: 0, y: 0 }, p2: { x: 3, y: 4 } }).state;
    state = expectOk(state, { op: 'add_rectangle', request_id: 'r2', origin: { x: 0, y: 0 }, width: 100, height: 50 }).state;
    state = expectOk(state, { op: 'add_circle', request_id: 'r3', center: { x: 10, y: 20 }, radius: 5 }).state;
    state = expectOk(state, { op: 'add_arc', request_id: 'r4', center: { x: 0, y: 0 }, radius: 10, startAngleDeg: 0, endAngleDeg: 90 }).state;
    state = expectOk(state, {
      op: 'add_polyline',
      request_id: 'r5',
      points: [{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 0, y: 10 }],
      closed: true,
    }).state;
    state = expectOk(state, { op: 'add_text', request_id: 'r6', position: { x: 5, y: 5 }, value: 'RIB', height: 4 }).state;
    state = expectOk(state, { op: 'add_dimension', request_id: 'r7', start: { x: 0, y: 0 }, end: { x: 10, y: 0 }, offset: 5 }).state;

    const doc = state.document;
    expect(doc.entities.map((entity) => entity.id)).toEqual(['ent-1', 'ent-2', 'ent-3', 'ent-4', 'ent-5', 'ent-6', 'ent-7']);
    expect(doc.revision).toBe(7);
    expect(doc.entities.every((entity) => entity.layer === 'layer-0')).toBe(true);

    const line = doc.entities[0];
    const rect = doc.entities[1];
    const circle = doc.entities[2];
    const arc = doc.entities[3];
    const polyline = doc.entities[4];
    const dimension = doc.entities[6];
    expect(line.type).toBe('line');
    expect(measureEntity(line)).toMatchObject({ length: 5, area: 0, bounds: { minX: 0, minY: 0, maxX: 3, maxY: 4 } });
    expect(measureEntity(rect).length).toBe(300);
    expect(measureEntity(rect).area).toBe(5000);
    expect(measureEntity(rect).bounds).toEqual({ minX: 0, minY: 0, maxX: 100, maxY: 50 });
    expect(measureEntity(circle).length).toBeCloseTo(2 * Math.PI * 5, 6);
    expect(measureEntity(circle).area).toBeCloseTo(Math.PI * 25, 6);
    expect(arcSweepDeg(0, 90)).toBe(90);
    expect(measureEntity(arc).length).toBeCloseTo(5 * Math.PI, 6);
    const arcBounds = measureEntity(arc).bounds;
    expect(arcBounds.minX).toBeCloseTo(0, 6);
    expect(arcBounds.minY).toBeCloseTo(0, 6);
    expect(arcBounds.maxX).toBeCloseTo(10, 6);
    expect(arcBounds.maxY).toBeCloseTo(10, 6);
    expect(measureEntity(polyline).area).toBe(50);
    expect(measureEntity(polyline).length).toBeCloseTo(20 + Math.sqrt(200), 6);
    expect(measureEntity(dimension).length).toBe(10);
    expect(documentBounds(doc)).toEqual({ minX: 0, minY: 0, maxX: 100, maxY: 50 });
  });

  it('auto-creates a missing named layer and supports layer updates', () => {
    let state = createSketchState();
    const added = expectOk(state, { op: 'add_rectangle', request_id: 'r1', layer: 'walls', origin: { x: 0, y: 0 }, width: 10, height: 5 });
    state = added.state;
    expect(added.result?.layersCreated).toEqual(['layer-1']);
    expect(state.document.layers.map((layer) => layer.name)).toEqual(['0', 'walls']);
    const entity = state.document.entities[0];
    expect(entity.layer).toBe('layer-1');

    const updated = expectOk(state, { op: 'update_layer', request_id: 'r2', id: 'layer-1', color: '#ff0000', locked: true });
    expect(updated.state.document.layers[1]).toMatchObject({ color: '#ff0000', locked: true });
  });

  it('rejects invalid operations without changing the state', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'r1', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } }).state;
    const before = JSON.stringify(state);

    const rejected: unknown[] = [
      { op: 'add_circle', request_id: 'b1', center: { x: 0, y: 0 }, radius: -1 },
      { op: 'add_circle', request_id: 'b2', center: { x: '0', y: 0 }, radius: 1 },
      { op: 'add_line', request_id: 'b3', p1: { x: 0, y: 0 }, p2: { x: 1, y: 1 }, extra: true },
      { op: 'add_rectangle', request_id: 'b4', origin: { x: 0, y: 0 }, width: 0, height: 5 },
      { op: 'add_layer', request_id: 'b5', name: '0' },
      { op: 'move', request_id: 'b6', ids: ['missing'], dx: 1, dy: 1 },
      { op: 'delete', request_id: 'b7', ids: [] },
      { op: 'unknown', request_id: 'b9' },
    ];
    for (const operation of rejected) {
      const outcome = run(state, operation);
      expect(outcome.ok).toBe(false);
      expect(outcome.state).toBe(state);
      expect(JSON.stringify(outcome.state)).toBe(before);
    }
    // Undo on a fresh state is rejected without changing anything.
    const fresh = createSketchState();
    const undoEmpty = run(fresh, { op: 'undo', request_id: 'b10' });
    expect(undoEmpty.ok).toBe(false);
    expect(undoEmpty.state).toBe(fresh);
  });

  it('blocks edits on locked layers and allows unlock', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_circle', request_id: 'r1', center: { x: 0, y: 0 }, radius: 5 }).state;
    state = expectOk(state, { op: 'update_layer', request_id: 'r2', id: 'layer-0', locked: true }).state;
    const before = state.document;
    for (const operation of [
      { op: 'add_line', request_id: 'r3', p1: { x: 0, y: 0 }, p2: { x: 1, y: 1 } },
      { op: 'move', request_id: 'r4', ids: ['ent-1'], dx: 1, dy: 0 },
      { op: 'delete', request_id: 'r5', ids: ['ent-1'] },
    ]) {
      const outcome = run(state, operation);
      expect(outcome.ok).toBe(false);
      expect(outcome.state.document).toBe(before);
    }
    state = expectOk(state, { op: 'update_layer', request_id: 'r6', id: 'layer-0', locked: false }).state;
    const moved = expectOk(state, { op: 'move', request_id: 'r7', ids: ['ent-1'], dx: 2, dy: 3 });
    expect(moved.state.document.entities[0]).toMatchObject({ type: 'circle', center: { x: 2, y: 3 } });
  });

  it('undoes and redoes whole documents and clears redo on a new edit', () => {
    let state = createSketchState();
    const initial = state.document;
    state = expectOk(state, { op: 'add_line', request_id: 'r1', p1: { x: 0, y: 0 }, p2: { x: 1, y: 0 } }).state;
    const afterLine = state.document;
    state = expectOk(state, { op: 'add_circle', request_id: 'r2', center: { x: 0, y: 0 }, radius: 2 }).state;
    const afterCircle = state.document;
    expect(state.past).toHaveLength(2);

    const undone = expectOk(state, { op: 'undo', request_id: 'r3' });
    expect(undone.state.document).toEqual(afterLine);
    expect(undone.state.future).toEqual([afterCircle]);
    expect(run(undone.state, { op: 'undo', request_id: 'r4' }).state.document).toEqual(initial);

    const redone = expectOk(undone.state, { op: 'redo', request_id: 'r5' });
    expect(redone.state.document).toEqual(afterCircle);
    const undoneTwice = expectOk(undone.state, { op: 'undo', request_id: 'r6' });
    const branched = expectOk(undoneTwice.state, { op: 'add_text', request_id: 'r7', position: { x: 0, y: 0 }, value: 'X', height: 2 });
    expect(branched.state.future).toEqual([]);
    expect(branched.state.document.entities).toHaveLength(1);
    expect(run(branched.state, { op: 'redo', request_id: 'r8' }).ok).toBe(false);
  });

  it('moves, transforms, deletes, and changes layers atomically', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'r1', p1: { x: 0, y: 0 }, p2: { x: 2, y: 3 } }).state;
    state = expectOk(state, { op: 'add_circle', request_id: 'r2', center: { x: 0, y: 0 }, radius: 1 }).state;
    const moved = expectOk(state, { op: 'transform', request_id: 'r3', ids: ['ent-1', 'ent-2'], dx: 5, dy: -2 });
    state = moved.state;
    expect(state.document.entities[0]).toMatchObject({ type: 'line', p1: { x: 5, y: -2 }, p2: { x: 7, y: 1 } });
    expect(state.document.entities[1]).toMatchObject({ type: 'circle', center: { x: 5, y: -2 } });
    expect(moved.result?.changed).toBe(2);

    const changed = expectOk(state, { op: 'set_layer', request_id: 'r4', ids: ['ent-1'], layer: 'annotations' });
    const annotationLayer = changed.state.document.layers.find((layer) => layer.name === 'annotations');
    expect(annotationLayer).toBeDefined();
    expect(changed.state.document.entities[0].layer).toBe(annotationLayer?.id);
    expect(changed.result?.layersCreated).toEqual([annotationLayer?.id]);

    const deleted = expectOk(changed.state, { op: 'delete', request_id: 'r5', ids: ['ent-2'] });
    expect(deleted.state.document.entities).toHaveLength(1);
    expect(deleted.result?.deletedCount).toBe(1);
  });

  it('clears entities while keeping name and layers', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'r1', p1: { x: 0, y: 0 }, p2: { x: 1, y: 0 } }).state;
    const cleared = expectOk(state, { op: 'clear', request_id: 'r2' });
    expect(cleared.state.document.entities).toEqual([]);
    expect(cleared.state.document.layers).toHaveLength(1);
    expect(cleared.state.document.revision).toBe(2);
    const fresh = expectOk(cleared.state, { op: 'new', request_id: 'r3', name: 'Wing plan' });
    expect(fresh.state.document.name).toBe('Wing plan');
    expect(fresh.state.document.revision).toBe(0);
  });
});

describe('CAD sketch JSON and validation', () => {
  it('round-trips a sketch document and rejects malformed data', () => {
    const state = addSampleDrawing(createSketchState());
    const json = exportSketchJson(state.document);
    expect(importSketchJson(json)).toEqual(state.document);
    expect(exportSketchJson(state.document, false)).not.toContain('\n');

    expect(() => importSketchJson('{not json')).toThrow(/valid JSON/i);
    expect(validateSketchDocument({ ...state.document, schema: 'wrong' }).ok).toBe(false);
    expect(validateSketchDocument({ ...state.document, units: 'm' }).ok).toBe(false);
    expect(validateSketchDocument({ ...state.document, extra: 1 }).ok).toBe(false);
    const badEntity = JSON.parse(json) as { entities: Array<Record<string, unknown>> };
    badEntity.entities[0].unexpected = true;
    expect(validateSketchDocument(badEntity).ok).toBe(false);
    const missingLayer = JSON.parse(json) as { entities: Array<Record<string, unknown>> };
    missingLayer.entities[0].layer = 'layer-missing';
    expect(validateSketchDocument(missingLayer).ok).toBe(false);
    expect(() => importSketchJson(JSON.stringify({ ...state.document, revision: -1 }))).toThrow();
  });

  it('imports JSON through the core operation and resets history', () => {
    const source = addSampleDrawing(createSketchState()).document;
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'r1', p1: { x: 0, y: 0 }, p2: { x: 1, y: 0 } }).state;
    const outcome = expectOk(state, { op: 'import_json', request_id: 'r2', document: exportSketchJson(source) });
    expect(outcome.state.document).toEqual(source);
    expect(outcome.state.past).toEqual([]);
    expect(outcome.state.future).toEqual([]);
    expect(outcome.result?.entityCount).toBe(7);
  });
});

describe('CAD sketch SVG and DXF export/import', () => {
  it('exports deterministic SVG with escaped text and supported geometry', () => {
    const doc = addSampleDrawing(createSketchState()).document;
    const svg = exportSketchSvg(doc);
    expect(svg).toBe(exportSketchSvg(doc));
    expect(svg).toContain('<svg xmlns="http://www.w3.org/2000/svg"');
    expect(svg).toContain('<line');
    expect(svg).toContain('<polygon');
    expect(svg).toContain('<circle');
    expect(svg).toContain('<path');
    expect(svg).toContain('<text');
    expect(svg).toContain('A&amp;B &lt;test&gt;');
    expect(svg).toContain('10 mm');
    expect(svg).toContain('data-layer="detail"');
  });

  it('exports valid ASCII DXF and round-trips basic entities', () => {
    const state = addSampleDrawing(createSketchState());
    const doc = state.document;
    const dxf = exportSketchDxf(doc);
    expect(dxf).toBe(exportSketchDxf(doc));
    expect(dxf).toContain('$ACADVER\n1\nAC1015');
    expect(dxf).toContain('$INSUNITS\n70\n4');
    expect(dxf).toContain('TABLE\n2\nLAYER');
    expect(dxf).toContain('0\nLINE');
    expect(dxf).toContain('0\nLWPOLYLINE');
    expect(dxf).toContain('0\nCIRCLE');
    expect(dxf).toContain('0\nARC');
    expect(dxf).toContain('0\nTEXT');
    expect(dxf).toContain('0\nDIMENSION');
    expect(dxf).toContain('2\n*D1');
    expect(dxf).toContain('0\nBLOCK');
    expect(dxf).toContain('TABLE\n2\nDIMSTYLE');
    expect(dxf.endsWith('0\nEOF\n')).toBe(true);

    const imported = importSketchDxf(dxf);
    expect(imported.entities.map((entity) => entity.type)).toEqual([
      'line', 'polyline', 'circle', 'arc', 'polyline', 'text', 'dimension',
    ]);
    const dimension = imported.entities.find((entity) => entity.type === 'dimension');
    expect(dimension).toMatchObject({
      type: 'dimension',
      start: { x: 0, y: 0 },
      end: { x: 10, y: 0 },
      offset: 5,
      label: '10 mm',
    });
    expect(imported.layers.map((layer) => layer.name)).toEqual(['0', 'detail']);
    const first = imported.entities[0];
    const circle = imported.entities.find((entity) => entity.type === 'circle');
    const text = imported.entities.find((entity) => entity.type === 'text');
    const closedPolylines = imported.entities.filter(
      (entity): entity is Extract<typeof entity, { type: 'polyline' }> => entity.type === 'polyline' && entity.closed,
    );
    expect(first).toMatchObject({ type: 'line', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } });
    expect(circle).toMatchObject({ type: 'circle', center: { x: 50, y: 50 }, radius: 5 });
    expect(text).toMatchObject({ type: 'text', value: 'A&B <test>' });
    expect(closedPolylines.map((entity) => entity.points.length)).toEqual([4, 3]);
    expect(importSketchDxf(dxf)).toEqual(imported);
  });

  it('round-trips native DXF dimension geometry without a custom label and keeps model-space entities separate from blocks', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_rectangle', request_id: 'r1', origin: { x: 0, y: 0 }, width: 40, height: 20 }).state;
    state = expectOk(state, {
      op: 'add_dimension',
      request_id: 'r2',
      start: { x: 0, y: 0 },
      end: { x: 40, y: 0 },
      offset: -7.5,
    }).state;
    const dxf = exportSketchDxf(state.document);
    expect(dxf).toContain('0\nDIMENSION');
    expect(dxf).toContain('1\n40 mm');
    const imported = importSketchDxf(dxf);
    expect(imported.entities.map((entity) => entity.type)).toEqual(['polyline', 'dimension']);
    const dimension = imported.entities.find((entity) => entity.type === 'dimension');
    expect(dimension).toEqual({
      id: 'ent-2',
      type: 'dimension',
      layer: 'layer-0',
      start: { x: 0, y: 0 },
      end: { x: 40, y: 0 },
      offset: -7.5,
    });
  });

  it('exports a structurally valid R2000 DXF with handles, tables, blocks, and dimension subclasses', () => {
    const doc = addSampleDrawing(createSketchState()).document;
    const dxf = exportSketchDxf(doc);
    const lines = dxf.trimEnd().split('\n');
    expect(lines.length % 2).toBe(0);
    const pairs: Array<{ code: number; value: string }> = [];
    for (let index = 0; index < lines.length; index += 2) {
      const code = Number.parseInt(lines[index].trim(), 10);
      expect(Number.isInteger(code)).toBe(true);
      pairs.push({ code, value: lines[index + 1] });
    }
    const sections: string[] = [];
    for (let index = 0; index < pairs.length - 1; index += 1) {
      if (pairs[index].code === 0 && pairs[index].value === 'SECTION' && pairs[index + 1].code === 2) {
        sections.push(pairs[index + 1].value);
      }
    }
    expect(sections).toEqual(['HEADER', 'CLASSES', 'TABLES', 'BLOCKS', 'ENTITIES', 'OBJECTS']);
    expect(dxf).toContain('9\n$HANDSEED\n5\n');
    expect(dxf).toContain('9\n$MEASUREMENT\n70\n1');
    expect(dxf).toContain('9\n$INSUNITS\n70\n4');

    const handles: string[] = [];
    for (let index = 0; index < pairs.length; index += 1) {
      const pair = pairs[index];
      const isSeed = pair.code === 5 && index > 0 && pairs[index - 1].code === 9 && pairs[index - 1].value === '$HANDSEED';
      if (!isSeed && (pair.code === 5 || pair.code === 105)) handles.push(pair.value);
    }
    expect(handles.every((handle) => /^[0-9A-F]+$/.test(handle))).toBe(true);
    expect(new Set(handles).size).toBe(handles.length);
    const seedPair = pairs[pairs.findIndex((pair) => pair.code === 9 && pair.value === '$HANDSEED') + 1];
    const seed = Number.parseInt(seedPair.value, 16);
    const maxHandle = Math.max(...handles.map((handle) => Number.parseInt(handle, 16)));
    expect(seed).toBeGreaterThan(maxHandle);

    const tableNames: string[] = [];
    for (let index = 0; index < pairs.length - 1; index += 1) {
      if (pairs[index].code === 0 && pairs[index].value === 'TABLE' && pairs[index + 1].code === 2) {
        tableNames.push(pairs[index + 1].value);
      }
    }
    expect(tableNames).toEqual([
      'VPORT', 'LTYPE', 'LAYER', 'STYLE', 'VIEW', 'UCS', 'APPID', 'DIMSTYLE', 'BLOCK_RECORD',
    ]);
    expect(dxf).toContain('0\nDIMSTYLE\n105\n');
    expect(dxf).toContain('100\nAcDbDimStyleTableRecord\n2\nStandard');
    expect(dxf).toContain('2\n*Model_Space');
    expect(dxf).toContain('2\n*Paper_Space');
    expect(dxf).toContain('2\n*D1');
    expect(dxf).toContain('100\nAcDbPolyline');
    expect(dxf).toContain('100\nAcDbLine');
    expect(dxf).toContain('100\nAcDbCircle');
    expect(dxf).toContain('100\nAcDbArc');
    expect(dxf).toContain('100\nAcDbText');
    expect(dxf).toContain('100\nAcDbBlockBegin');
    expect(dxf).toContain('100\nAcDbBlockEnd');
    expect(dxf).toContain('100\nAcDbBlockTableRecord');
    expect(dxf).toContain('100\nAcDbDimension');
    expect(dxf).toContain('100\nAcDbAlignedDimension');
    expect(dxf).toContain('100\nAcDbRotatedDimension');
    expect(dxf).toContain('70\n33\n71\n5\n1\n10 mm\n100\nAcDbAlignedDimension');
    expect(dxf).toContain('3\nACAD_GROUP');
  });

  it('round-trips custom and default dimensions, hidden layers, and slanted offsets', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_layer', request_id: 'layers', name: 'detail', color: '#ffaa00' }).state;
    state = expectOk(state, { op: 'add_layer', request_id: 'hidden', name: 'hidden', color: '#ff00ff' }).state;
    state = expectOk(state, {
      op: 'update_layer', request_id: 'hide', id: state.document.layers.find((layer) => layer.name === 'hidden')?.id, visible: false,
    }).state;
    state = expectOk(state, { op: 'add_layer', request_id: 'notes', name: 'notes', color: '#00ff00' }).state;
    const detailLayer = state.document.layers.find((layer) => layer.name === 'detail')?.id;
    const hiddenLayer = state.document.layers.find((layer) => layer.name === 'hidden')?.id;
    const notesLayer = state.document.layers.find((layer) => layer.name === 'notes')?.id;
    state = expectOk(state, { op: 'add_line', request_id: 'hidden-line', layer: hiddenLayer, p1: { x: 0, y: 0 }, p2: { x: 20, y: 0 } }).state;
    state = expectOk(state, {
      op: 'add_dimension', request_id: 'd1', layer: notesLayer,
      start: { x: 0, y: 0 }, end: { x: 30, y: 40 }, offset: 12, label: 'CUSTOM 50',
    }).state;
    state = expectOk(state, {
      op: 'add_dimension', request_id: 'd2', layer: detailLayer,
      start: { x: 10, y: 0 }, end: { x: 10, y: 25 }, offset: -4,
    }).state;
    const dxf = exportSketchDxf(state.document);
    expect(dxf).toContain('2\n*D1');
    expect(dxf).toContain('2\n*D2');
    expect(dxf).toContain('1\nCUSTOM 50');
    expect(dxf).toContain('62\n-6');
    expect(dxf).toContain('\n50\n53.130102\n');

    const imported = importSketchDxf(dxf);
    const hidden = imported.layers.find((layer) => layer.name === 'hidden');
    expect(hidden).toMatchObject({ visible: false, color: '#ff00ff' });
    expect(imported.entities.some((entity) => entity.type === 'line')).toBe(false);
    const dimensions = imported.entities.filter(
      (entity): entity is Extract<typeof entity, { type: 'dimension' }> => entity.type === 'dimension',
    );
    expect(dimensions).toHaveLength(2);
    const custom = dimensions.find((dimension) => dimension.label === 'CUSTOM 50');
    expect(custom).toMatchObject({
      start: { x: 0, y: 0 }, end: { x: 30, y: 40 }, offset: 12, label: 'CUSTOM 50',
    });
    const plain = dimensions.find((dimension) => dimension.label === undefined);
    expect(plain).toMatchObject({
      start: { x: 10, y: 0 }, end: { x: 10, y: 25 }, offset: -4,
    });
    expect(importSketchDxf(dxf)).toEqual(imported);
  });

  it('imports old-style polylines and handles degenerate or malformed dimensions', () => {
    const dxf = [
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'POLYLINE', '8', '0', '70', '1',
      '0', 'VERTEX', '8', '0', '10', '0', '20', '0',
      '0', 'VERTEX', '8', '0', '10', '10', '20', '0',
      '0', 'VERTEX', '8', '0', '10', '10', '20', '5',
      '0', 'SEQEND',
      '0', 'DIMENSION', '8', '0', '70', '33',
      '13', '0', '23', '0', '14', '10', '24', '0', '10', '0', '20', '3', '1', '<>',
      '0', 'DIMENSION', '8', '0', '70', '0',
      '13', '5', '23', '5', '14', '5', '24', '5', '10', '5', '20', '8', '1', 'bad',
      '0', 'DIMENSION', '8', '0', '70', '0',
      '13', '0', '23', '0', '14', '10', '24', '0', '11', '5', '21', '4', '1', 'FALLBACK',
      '0', 'DIMENSION', '8', '0', '70', '3', '13', '0', '23', '0', '14', '10', '24', '0',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    const imported = importSketchDxf(dxf);
    const polyline = imported.entities.find((entity) => entity.type === 'polyline');
    expect(polyline).toMatchObject({
      closed: true,
      points: [{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 10, y: 5 }],
    });
    const dimensions = imported.entities.filter(
      (entity): entity is Extract<typeof entity, { type: 'dimension' }> => entity.type === 'dimension',
    );
    expect(dimensions).toHaveLength(2);
    expect(dimensions[0]).toMatchObject({
      start: { x: 0, y: 0 }, end: { x: 10, y: 0 }, offset: 3,
    });
    expect(dimensions[0].label).toBeUndefined();
    expect(dimensions[1]).toMatchObject({
      start: { x: 0, y: 0 }, end: { x: 10, y: 0 }, offset: 4, label: 'FALLBACK',
    });
  });

  it('matches imported DXF layers case-insensitively without duplicate layers', () => {
    const dxf = [
      '0', 'SECTION', '2', 'TABLES',
      '0', 'TABLE', '2', 'LAYER',
      '0', 'LAYER', '2', 'Details', '62', '1', '70', '0',
      '0', 'LAYER', '2', 'details', '62', '3', '70', '0',
      '0', 'ENDTAB', '0', 'ENDSEC',
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LINE', '8', 'DETAILS', '10', '0', '20', '0', '11', '10', '21', '0',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    const imported = importSketchDxf(dxf);
    expect(imported.layers.map((layer) => layer.name)).toEqual(['0', 'details']);
    expect(imported.entities[0].layer).toBe(imported.layers[1].id);
  });

  it('converts all DXF geometry to millimetres using $INSUNITS and rejects unsupported units', () => {
    const dxf = [
      '0', 'SECTION', '2', 'HEADER',
      '9', '$INSUNITS', '70', '1',
      '0', 'ENDSEC',
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LINE', '8', '0', '10', '0', '20', '0', '11', '1', '21', '0',
      '0', 'CIRCLE', '8', '0', '10', '2', '20', '3', '40', '0.5',
      '0', 'ARC', '8', '0', '10', '2', '20', '3', '40', '1', '50', '0', '51', '90',
      '0', 'TEXT', '8', '0', '10', '1', '20', '2', '40', '0.25', '1', 'INCH TEXT',
      '0', 'LWPOLYLINE', '8', '0', '90', '2', '70', '0', '10', '0', '20', '0', '10', '1', '20', '0',
      '0', 'DIMENSION', '8', '0', '70', '0', '13', '0', '23', '0', '14', '1', '24', '0', '10', '0', '20', '0.2',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    const imported = importSketchDxf(dxf);
    expect(imported.entities.map((entity) => entity.type)).toEqual([
      'line', 'circle', 'arc', 'text', 'polyline', 'dimension',
    ]);
    const line = imported.entities[0];
    expect(line.type === 'line' && line.p2.x).toBeCloseTo(25.4, 9);
    const circle = imported.entities[1];
    expect(circle.type === 'circle' && circle.center.x).toBeCloseTo(50.8, 9);
    expect(circle.type === 'circle' && circle.center.y).toBeCloseTo(76.2, 9);
    expect(circle.type === 'circle' && circle.radius).toBeCloseTo(12.7, 9);
    const arc = imported.entities[2];
    expect(arc.type === 'arc' && arc.radius).toBeCloseTo(25.4, 9);
    const text = imported.entities[3];
    expect(text.type === 'text' && text.position.x).toBeCloseTo(25.4, 9);
    expect(text.type === 'text' && text.height).toBeCloseTo(6.35, 9);
    const polyline = imported.entities[4];
    expect(polyline.type === 'polyline' && polyline.points[1].x).toBeCloseTo(25.4, 9);
    const dimension = imported.entities[5];
    expect(dimension.type === 'dimension' && dimension.end.x).toBeCloseTo(25.4, 9);
    expect(dimension.type === 'dimension' && dimension.offset).toBeCloseTo(5.08, 6);

    for (const [units, scale] of [[2, 304.8], [4, 1], [5, 10], [6, 1000]] as const) {
      const scaledDxf = [
        '0', 'SECTION', '2', 'HEADER', '9', '$INSUNITS', '70', String(units), '0', 'ENDSEC',
        '0', 'SECTION', '2', 'ENTITIES',
        '0', 'LINE', '8', '0', '10', '0', '20', '0', '11', '1', '21', '0',
        '0', 'ENDSEC', '0', 'EOF', '',
      ].join('\n');
      const scaled = importSketchDxf(scaledDxf);
      const scaledLine = scaled.entities[0];
      expect(scaledLine.type === 'line' && scaledLine.p2.x).toBeCloseTo(scale, 9);
    }
    const unitless = importSketchDxf([
      '0', 'SECTION', '2', 'HEADER', '9', '$INSUNITS', '70', '0', '0', 'ENDSEC',
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LINE', '8', '0', '10', '0', '20', '0', '11', '2', '21', '0',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n'));
    const unitlessLine = unitless.entities[0];
    expect(unitlessLine.type === 'line' && unitlessLine.p2.x).toBeCloseTo(2, 9);

    const unsupported = [
      '0', 'SECTION', '2', 'HEADER', '9', '$INSUNITS', '70', '3', '0', 'ENDSEC',
      '0', 'SECTION', '2', 'ENTITIES', '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    expect(() => importSketchDxf(unsupported)).toThrow(/Unsupported DXF \$INSUNITS value 3/);
    const malformed = [
      '0', 'SECTION', '2', 'HEADER', '9', '$INSUNITS', '70', 'nope', '0', 'ENDSEC',
      '0', 'SECTION', '2', 'ENTITIES', '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    expect(() => importSketchDxf(malformed)).toThrow(/whole number/);
  });

  it('imports LWPOLYLINE bulges as arcs with correct centre, radius, and sweep direction', () => {
    const openDxf = [
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LWPOLYLINE', '8', 'Details', '62', '1', '90', '3', '70', '0',
      '10', '0', '20', '0', '42', '1',
      '10', '10', '20', '0',
      '10', '10', '20', '10',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    const open = importSketchDxf(openDxf);
    expect(open.entities.map((entity) => entity.type)).toEqual(['arc', 'line']);
    const arc = open.entities[0];
    expect(arc).toMatchObject({
      type: 'arc',
      color: '#ff0000',
      startAngleDeg: 180,
      endAngleDeg: 0,
    });
    if (arc.type === 'arc') {
      expect(arc.center.x).toBeCloseTo(5, 9);
      expect(arc.center.y).toBeCloseTo(0, 9);
      expect(arc.radius).toBeCloseTo(5, 9);
    }
    const line = open.entities[1];
    expect(line).toMatchObject({ type: 'line', p1: { x: 10, y: 0 }, p2: { x: 10, y: 10 } });

    const closedDxf = [
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LWPOLYLINE', '8', 'Details', '90', '4', '70', '1',
      '10', '0', '20', '0', '42', '-0.414213562373095',
      '10', '10', '20', '0',
      '10', '10', '20', '10',
      '10', '0', '20', '10',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    const closed = importSketchDxf(closedDxf);
    expect(closed.entities.map((entity) => entity.type)).toEqual(['arc', 'line', 'line', 'line']);
    const clockwiseArc = closed.entities[0];
    if (clockwiseArc.type !== 'arc') throw new Error('expected arc');
    expect(clockwiseArc.center.x).toBeCloseTo(5, 9);
    expect(clockwiseArc.center.y).toBeCloseTo(-5, 9);
    expect(clockwiseArc.radius).toBeCloseTo(Math.hypot(5, 5), 9);
    expect(clockwiseArc.startAngleDeg).toBeCloseTo(45, 6);
    expect(clockwiseArc.endAngleDeg).toBeCloseTo(135, 6);
    expect(closed.entities[3]).toMatchObject({
      type: 'line', p1: { x: 0, y: 10 }, p2: { x: 0, y: 0 },
    });

    const malformedBulge = [
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LWPOLYLINE', '8', '0', '90', '2', '70', '0',
      '10', '0', '20', '0', '42', 'nan',
      '10', '10', '20', '0',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    expect(() => importSketchDxf(malformedBulge)).toThrow(/bulge value must be finite/);
  });

  it('imports old-style POLYLINE vertex bulges as arcs and rejects bad bulge values', () => {
    const dxf = [
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'POLYLINE', '8', 'Details', '62', '1', '70', '0',
      '0', 'VERTEX', '8', 'Details', '10', '0', '20', '0', '42', '1',
      '0', 'VERTEX', '8', 'Details', '10', '10', '20', '0',
      '0', 'VERTEX', '8', 'Details', '10', '10', '20', '10',
      '0', 'SEQEND',
      '0', 'ENDSEC', '0', 'EOF', '',
    ].join('\n');
    const imported = importSketchDxf(dxf);
    expect(imported.entities.map((entity) => entity.type)).toEqual(['arc', 'line']);
    const arc = imported.entities[0];
    expect(arc).toMatchObject({
      type: 'arc',
      color: '#ff0000',
      startAngleDeg: 180,
      endAngleDeg: 0,
    });
    if (arc.type === 'arc') {
      expect(arc.center.x).toBeCloseTo(5, 9);
      expect(arc.center.y).toBeCloseTo(0, 9);
      expect(arc.radius).toBeCloseTo(5, 9);
    }
    const bad = dxf.replace('42\n1', '42\nnan');
    expect(() => importSketchDxf(bad)).toThrow(/bulge value must be finite/);
  });

  it('rejects DXF content that is not a drawing or has malformed group codes', () => {
    expect(() => importSketchDxf('')).toThrow();
    expect(() => importSketchDxf('hello')).toThrow();
    expect(() => importSketchDxf('0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n')).toThrow(/ENTITIES/);
    expect(() => importSketchDxf('0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\nextra\n')).toThrow(/no value/);
    expect(() => importSketchDxf('1x\nSECTION\n2\nENTITIES\n0\nENDSEC\n')).toThrow(/Invalid DXF group code/);
    expect(() => importSketchDxf('0\nSECTION\n0\nENDSEC\n')).toThrow(/missing its group code 2/);
  });

  it('keeps a valid full sample document after JSON export', () => {
    const doc: CadSketchDocument = addSampleDrawing(createSketchState()).document;
    expect(validateSketchDocument(JSON.parse(JSON.stringify(doc)))).toEqual({ ok: true, document: doc });
  });
});

describe('CAD sketch ellipse and spline entities', () => {
  it('creates, measures, moves, deletes, and undoes ellipse and spline entities', () => {
    let state = createSketchState();
    const ellipseOutcome = expectOk(state, {
      op: 'add_ellipse', request_id: 'e1', center: { x: 10, y: 20 }, radiusX: 20, radiusY: 10, rotationDeg: 30,
    });
    state = ellipseOutcome.state;
    expect(ellipseOutcome.result?.entityId).toBe('ent-1');
    expect(state.document.entities[0]).toMatchObject({
      type: 'ellipse', center: { x: 10, y: 20 }, radiusX: 20, radiusY: 10, rotationDeg: 30,
    });
    const ellipse = state.document.entities[0];
    const ellipseMeasure = measureEntity(ellipse);
    expect(ellipseMeasure.length).toBeCloseTo(Math.PI * (3 * 30 - Math.sqrt((3 * 20 + 10) * (20 + 3 * 10))), 6);
    expect(ellipseMeasure.area).toBeCloseTo(Math.PI * 200, 6);
    const rotation = (30 * Math.PI) / 180;
    const halfX = Math.hypot(20 * Math.cos(rotation), 10 * Math.sin(rotation));
    const halfY = Math.hypot(20 * Math.sin(rotation), 10 * Math.cos(rotation));
    expect(ellipseMeasure.bounds.minX).toBeCloseTo(10 - halfX, 6);
    expect(ellipseMeasure.bounds.maxX).toBeCloseTo(10 + halfX, 6);
    expect(ellipseMeasure.bounds.minY).toBeCloseTo(20 - halfY, 6);
    expect(ellipseMeasure.bounds.maxY).toBeCloseTo(20 + halfY, 6);

    const splineOutcome = expectOk(state, {
      op: 'add_spline', request_id: 's1', points: [{ x: 0, y: 0 }, { x: 10, y: 10 }, { x: 20, y: 0 }], closed: false,
    });
    state = splineOutcome.state;
    expect(splineOutcome.result?.entityId).toBe('ent-2');
    const spline = state.document.entities[1];
    expect(spline).toMatchObject({ type: 'spline', closed: false });
    const splineMeasure = measureEntity(spline);
    expect(splineMeasure.length).toBeGreaterThan(20);
    expect(splineMeasure.bounds.minY).toBeLessThanOrEqual(0);
    expect(splineMeasure.bounds.maxX).toBeGreaterThanOrEqual(20);

    const moved = expectOk(state, { op: 'move', request_id: 'm1', ids: ['ent-1', 'ent-2'], dx: 5, dy: -3 });
    state = moved.state;
    expect(state.document.entities[0]).toMatchObject({ type: 'ellipse', center: { x: 15, y: 17 } });
    expect(state.document.entities[1].type === 'spline' ? state.document.entities[1].points[0] : null).toEqual({ x: 5, y: -3 });

    const undone = expectOk(state, { op: 'undo', request_id: 'u1' });
    expect(undone.state.document.entities[0]).toMatchObject({ type: 'ellipse', center: { x: 10, y: 20 } });
    const redone = expectOk(undone.state, { op: 'redo', request_id: 'u2' });
    expect(redone.state.document.entities[0]).toMatchObject({ type: 'ellipse', center: { x: 15, y: 17 } });
    const deleted = expectOk(redone.state, { op: 'delete', request_id: 'd1', ids: ['ent-2'] });
    expect(deleted.state.document.entities).toHaveLength(1);
  });

  it('rejects invalid ellipse and spline operations and round-trips JSON', () => {
    let state = createSketchState();
    state = expectOk(state, {
      op: 'add_ellipse', request_id: 'e1', center: { x: 0, y: 0 }, radiusX: 10, radiusY: 5, rotationDeg: 45,
    }).state;
    state = expectOk(state, {
      op: 'add_spline', request_id: 's1', points: [{ x: 0, y: 0 }, { x: 5, y: 5 }, { x: 10, y: 0 }], closed: true,
    }).state;
    const before = JSON.stringify(state);
    for (const operation of [
      { op: 'add_ellipse', request_id: 'b1', center: { x: 0, y: 0 }, radiusX: 0, radiusY: 5 },
      { op: 'add_ellipse', request_id: 'b2', center: { x: 0, y: 0 }, radiusX: 10, radiusY: -2 },
      { op: 'add_ellipse', request_id: 'b3', center: { x: 0, y: 0 }, radiusX: 10, radiusY: 5, extra: 1 },
      { op: 'add_spline', request_id: 'b4', points: [{ x: 0, y: 0 }] },
      { op: 'add_spline', request_id: 'b5', points: [{ x: 0, y: 0 }, { x: 1, y: 1 }], closed: 'yes' },
      { op: 'add_spline', request_id: 'b6', points: [{ x: 'a', y: 0 }, { x: 1, y: 1 }] },
    ]) {
      expect(run(state, operation).ok).toBe(false);
    }
    expect(JSON.stringify(state)).toBe(before);

    const json = exportSketchJson(state.document);
    expect(importSketchJson(json)).toEqual(state.document);
    const bad = JSON.parse(json) as { entities: Array<Record<string, unknown>> };
    bad.entities[0].radiusY = -1;
    expect(validateSketchDocument(bad).ok).toBe(false);
  });

  it('exports and imports ellipse and spline entities in SVG and DXF', () => {
    let state = createSketchState();
    state = expectOk(state, {
      op: 'add_ellipse', request_id: 'e1', center: { x: 10, y: 20 }, radiusX: 20, radiusY: 10, rotationDeg: 30,
    }).state;
    state = expectOk(state, {
      op: 'add_spline', request_id: 's1', points: [{ x: 0, y: 0 }, { x: 10, y: 10 }, { x: 20, y: 0 }], closed: false,
    }).state;
    const doc = state.document;
    const svg = exportSketchSvg(doc);
    expect(svg).toBe(exportSketchSvg(doc));
    expect(svg).toContain('<polygon');
    expect(svg).toContain('<polyline');

    const dxf = exportSketchDxf(doc);
    expect(dxf).toBe(exportSketchDxf(doc));
    expect(dxf).toContain('0\nELLIPSE');
    expect(dxf).toContain('0\nSPLINE');
    const imported = importSketchDxf(dxf);
    const ellipse = imported.entities.find((entity) => entity.type === 'ellipse');
    expect(ellipse).toBeDefined();
    if (ellipse && ellipse.type === 'ellipse') {
      expect(ellipse.center).toEqual({ x: 10, y: 20 });
      expect(ellipse.radiusX).toBeCloseTo(20, 5);
      expect(ellipse.radiusY).toBeCloseTo(10, 5);
      expect(ellipse.rotationDeg).toBeCloseTo(30, 5);
    }
    const spline = imported.entities.find((entity) => entity.type === 'spline');
    expect(spline).toBeDefined();
    if (spline && spline.type === 'spline') {
      expect(spline.closed).toBe(false);
      expect(spline.points).toEqual([{ x: 0, y: 0 }, { x: 10, y: 10 }, { x: 20, y: 0 }]);
    }
  });

  it('defines a block, replaces the source with an insert, and round-trips', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'l1', layer: '0', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } }).state;
    state = expectOk(state, { op: 'add_circle', request_id: 'c1', layer: '0', center: { x: 10, y: 10 }, radius: 5 }).state;
    const defined = expectOk(state, {
      op: 'define_block', request_id: 'b1', name: 'Bolt', ids: ['ent-1', 'ent-2'], layer: '0',
    });
    state = defined.state;
    const doc = state.document;
    expect(doc.blocks).toHaveLength(1);
    const block = doc.blocks[0];
    expect(block.name).toBe('Bolt');
    expect(defined.result?.blockId).toBe(block.id);
    expect(block.entities.map((entity) => entity.id)).toEqual(['ent-1', 'ent-2']);
    expect(block.entities[0]).toMatchObject({ type: 'line', p1: { x: -7.5, y: -7.5 }, p2: { x: 2.5, y: -7.5 } });
    expect(doc.entities).toHaveLength(1);
    const insert = doc.entities[0];
    expect(insert.type).toBe('insert');
    if (insert.type === 'insert') {
      expect(insert.blockId).toBe(block.id);
      expect(insert.position).toEqual({ x: 7.5, y: 7.5 });
      expect(insert.scaleX).toBe(1);
      expect(insert.rotationDeg).toBe(0);
      expect(defined.result?.entityId).toBe(insert.id);
      const children = insertWorldEntities(doc, insert);
      expect(children).toHaveLength(2);
      const worldLine = children.find((entity) => entity.type === 'line');
      expect(worldLine).toMatchObject({ p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } });
      const worldCircle = children.find((entity) => entity.type === 'circle');
      expect(worldCircle).toMatchObject({ center: { x: 10, y: 10 }, radius: 5 });
    }
    expect(documentBounds(doc)).toEqual({ minX: 0, minY: 0, maxX: 15, maxY: 15 });
    const measured = measureEntity(insert, doc);
    expect(measured.length).toBeCloseTo(10 + 2 * Math.PI * 5, 4);
    expect(measured.area).toBeCloseTo(Math.PI * 25, 4);
    const json = exportSketchJson(doc);
    expect(json).toContain('"blocks"');
    expect(importSketchJson(json)).toEqual(doc);
    expect(validateSketchDocument(JSON.parse(json))).toEqual({ ok: true, document: doc });
    const svg = exportSketchSvg(doc);
    expect(svg).toContain('<circle');
    expect(svg).toContain('<line');
    expect(svg).not.toContain('insert');
    const dxf = exportSketchDxf(doc);
    expect(dxf).toContain('0\nCIRCLE');
    expect(dxf).toContain('0\nLINE');
    expect(dxf).not.toContain('\nINSERT\n');
  });

  it('inserts blocks with rotation and scale and explodes them into new entities', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'l1', layer: '0', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } }).state;
    const defined = expectOk(state, {
      op: 'define_block', request_id: 'b1', name: 'Bar', ids: ['ent-1'], basePoint: { x: 0, y: 0 },
    });
    state = defined.state;
    const blockId = defined.result?.blockId as string;
    const inserted = expectOk(state, {
      op: 'insert_block', request_id: 'i1', blockId, position: { x: 100, y: 50 }, rotationDeg: 90, scaleX: 2, scaleY: 1,
    });
    state = inserted.state;
    const insertEntity = state.document.entities.find((entity) => entity.id === inserted.result?.entityId);
    expect(insertEntity).toBeDefined();
    if (insertEntity?.type === 'insert') {
      expect(insertEntity.blockId).toBe(blockId);
      expect(insertPointToWorld(insertEntity, { x: 10, y: 0 })).toEqual({ x: 100, y: 70 });
      const children = insertWorldEntities(state.document, insertEntity);
      expect(children).toHaveLength(1);
      expect(children[0]).toMatchObject({ type: 'line', p1: { x: 100, y: 50 }, p2: { x: 100, y: 70 } });
      expect(entityBoundsOfInsert(state.document, insertEntity)).toEqual({ minX: 100, minY: 50, maxX: 100, maxY: 70 });
      const exploded = expectOk(state, { op: 'explode_block', request_id: 'x1', id: insertEntity.id });
      state = exploded.state;
      expect(exploded.result?.explodedId).toBe(insertEntity.id);
      expect(state.document.entities).toHaveLength(2);
      const newLine = state.document.entities.find((entity) => entity.type === 'line');
      expect(newLine).toMatchObject({ type: 'line', layer: 'layer-0', p1: { x: 100, y: 50 }, p2: { x: 100, y: 70 } });
      expect(newLine?.id).not.toBe(insertEntity.id);
      expect(exploded.result?.entityIds).toEqual([newLine?.id]);
      const undone = expectOk(state, { op: 'undo', request_id: 'u1' });
      expect(undone.state.document.entities.some((entity) => entity.id === insertEntity.id && entity.type === 'insert')).toBe(true);
    }
  });

  it('moves and deletes inserts and rejects nested, duplicate, or invalid blocks', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'l1', layer: '0', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } }).state;
    const defined = expectOk(state, { op: 'define_block', request_id: 'b1', name: 'Link', ids: ['ent-1'], layer: '0' });
    state = defined.state;
    const blockId = defined.result?.blockId as string;
    const insertId = defined.result?.entityId as string;
    state = expectOk(state, { op: 'move', request_id: 'm1', ids: [insertId], dx: 5, dy: -2 }).state;
    expect(state.document.entities[0]).toMatchObject({ type: 'insert', position: { x: 10, y: -2 } });

    const duplicate = run(state, { op: 'define_block', request_id: 'b2', name: 'link', ids: [insertId] });
    expect(duplicate.ok).toBe(false);
    expect(duplicate.error).toMatch(/already exists/i);
    const nested = run(state, { op: 'insert_block', request_id: 'i1', blockId, position: { x: 20, y: 20 } });
    expect(nested.ok).toBe(true);
    state = nested.state;
    const nestedDefine = run(state, { op: 'define_block', request_id: 'b3', name: 'Nested', ids: [state.document.entities[1].id] });
    expect(nestedDefine.ok).toBe(false);
    expect(nestedDefine.code).toBe('nested_block');

    const unknown = run(state, { op: 'insert_block', request_id: 'i2', blockId: 'missing-block', position: { x: 0, y: 0 } });
    expect(unknown.ok).toBe(false);
    const badScale = run(state, { op: 'insert_block', request_id: 'i3', blockId, position: { x: 0, y: 0 }, scaleX: 0 });
    expect(badScale.ok).toBe(false);
    const explodeNonInsert = run(state, { op: 'explode_block', request_id: 'x2', id: 'missing' });
    expect(explodeNonInsert.ok).toBe(false);

    const deleted = expectOk(state, { op: 'delete', request_id: 'd1', ids: [insertId] });
    expect(deleted.state.document.entities).toHaveLength(1);
    expect(deleted.state.document.blocks).toHaveLength(1);

    const withInsertInsideBlock = JSON.parse(exportSketchJson(state.document)) as {
      blocks: Array<{ entities: unknown[] }>;
      entities: Array<Record<string, unknown>>;
    };
    withInsertInsideBlock.blocks[0].entities = [...withInsertInsideBlock.entities.filter((entity) => entity.type === 'insert')];
    expect(validateSketchDocument(withInsertInsideBlock).ok).toBe(false);
    const missingBlockRef = JSON.parse(exportSketchJson(state.document)) as { blocks: unknown[] };
    missingBlockRef.blocks = [];
    expect(validateSketchDocument(missingBlockRef).ok).toBe(false);
  });

  it('accepts older documents without a blocks array', () => {
    let state = createSketchState();
    state = expectOk(state, { op: 'add_line', request_id: 'l1', p1: { x: 0, y: 0 }, p2: { x: 1, y: 1 } }).state;
    const legacy = JSON.parse(exportSketchJson(state.document)) as Record<string, unknown>;
    delete legacy.blocks;
    const validated = validateSketchDocument(legacy);
    expect(validated.ok).toBe(true);
    if (validated.ok) {
      expect(validated.document.blocks).toEqual([]);
      expect(validated.document.entities).toHaveLength(1);
    }
  });
});

function entityBoundsOfInsert(doc: CadSketchDocument, insert: Extract<CadSketchDocument['entities'][number], { type: 'insert' }>) {
  // TypeScript narrowing helper for the test above; exercises measureEntity bounds.
  return measureEntity(insert, doc).bounds;
}
