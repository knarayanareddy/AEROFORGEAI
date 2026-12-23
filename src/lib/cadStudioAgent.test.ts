import { describe, expect, it } from 'vitest';
import {
  CAD_STUDIO_TOOL_SCHEMA,
  createCadStudioSession,
  dispatchCadStudioRequest,
  parseCadStudioPrompt,
} from './cadStudioAgent';
import { exportSketchDxf, exportSketchJson, exportSketchSvg } from './cadSketch';

describe('CAD Studio prompt parser', () => {
  it('parses rectangle, circle, line, polyline, text, dimension, and arc commands', () => {
    const rectangle = parseCadStudioPrompt('rectangle 120 x 80 at 10, 20');
    expect(rectangle.ok).toBe(true);
    expect(rectangle.ops).toEqual([{ op: 'add_rectangle', origin: { x: 10, y: 20 }, width: 120, height: 80 }]);
    expect(rectangle.evidence).toEqual({ width: '120', height: '80', origin: '10,20' });

    const reverse = parseCadStudioPrompt('draw a 200 x 100 rectangle at -10, -20');
    expect(reverse.ops[0]).toEqual({ op: 'add_rectangle', origin: { x: -10, y: -20 }, width: 200, height: 100 });

    expect(parseCadStudioPrompt('circle at 50, 60 radius 25').ops[0]).toEqual({
      op: 'add_circle', center: { x: 50, y: 60 }, radius: 25,
    });
    expect(parseCadStudioPrompt('line from 0,0 to 100,0').ops[0]).toEqual({
      op: 'add_line', p1: { x: 0, y: 0 }, p2: { x: 100, y: 0 },
    });
    const polyline = parseCadStudioPrompt('polyline (0,0) (10,0) (10,5) closed');
    expect(polyline.ok).toBe(true);
    expect(polyline.ops[0]).toEqual({
      op: 'add_polyline',
      points: [{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 10, y: 5 }],
      closed: true,
    });
    const text = parseCadStudioPrompt('text "RIB NOTE" at 5, 7 height 4');
    expect(text.ops[0]).toEqual({ op: 'add_text', position: { x: 5, y: 7 }, value: 'RIB NOTE', height: 4 });
    expect(parseCadStudioPrompt('dimension from 0,0 to 10,0 offset 5').ops[0]).toEqual({
      op: 'add_dimension', start: { x: 0, y: 0 }, end: { x: 10, y: 0 }, offset: 5,
    });
    expect(parseCadStudioPrompt('arc at 0,0 radius 10 from 0 to 90').ops[0]).toEqual({
      op: 'add_arc', center: { x: 0, y: 0 }, radius: 10, startAngleDeg: 0, endAngleDeg: 90,
    });
  });

  it('parses layer, move, delete, and export/save hints', () => {
    expect(parseCadStudioPrompt('add layer walls color #ff0000').ops[0]).toEqual({
      op: 'add_layer', name: 'walls', color: '#ff0000',
    });
    expect(parseCadStudioPrompt('move selected by 10, -5').ops[0]).toEqual({
      op: 'move', selected: true, dx: 10, dy: -5,
    });
    expect(parseCadStudioPrompt('move ent-3 2.5, 0').ops[0]).toEqual({
      op: 'move', ids: ['ent-3'], dx: 2.5, dy: 0,
    });
    expect(parseCadStudioPrompt('delete selected').ops[0]).toEqual({ op: 'delete', selected: true });
    expect(parseCadStudioPrompt('delete ent-1, ent-2').ops[0]).toEqual({ op: 'delete', ids: ['ent-1', 'ent-2'] });

    const hint = parseCadStudioPrompt('export dxf');
    expect(hint.ok).toBe(true);
    expect(hint.ops).toEqual([]);
    expect(hint.format).toBe('dxf');
    expect(hint.hint).toContain('Export DXF');
  });

  it('rejects unsupported features, missing positions, and unknown prompts without inventing values', () => {
    const fillet = parseCadStudioPrompt('fillet the corner with radius 5');
    expect(fillet.ok).toBe(false);
    expect(fillet.rejected[0].reason).toMatch(/2D drafting only/i);
    for (const prompt of [
      'rectangle 100 x 50',
      'circle radius 10',
      'line 0,0 10,0',
      'polyline (0,0)',
      'text "hello" at 10,20 height -1',
      'make a 2D wedge with a 11 degree ramp',
      '',
    ]) {
      expect(parseCadStudioPrompt(prompt).ok).toBe(false);
    }
    const badRect = parseCadStudioPrompt('rectangle -10 x 50 at 0, 0');
    expect(badRect.ok).toBe(false);
    expect(badRect.rejected).toHaveLength(1);
  });
});

describe('CAD Studio agent dispatcher', () => {
  it('handles state, typed operations, and request idempotency', () => {
    const session = createCadStudioSession();
    const stateReply = dispatchCadStudioRequest(session, { request_id: 's1', op: 'state' });
    expect(stateReply.ok).toBe(true);
    expect(stateReply.status).toBe('completed');
    expect(stateReply.result?.entityCount).toBe(0);

    const add = { request_id: 'r1', op: 'add_rectangle', origin: { x: 0, y: 0 }, width: 20, height: 10 };
    const first = dispatchCadStudioRequest(session, add);
    expect(first.ok).toBe(true);
    expect(first.result?.entityId).toBe('ent-1');
    expect(first.state?.entities).toHaveLength(1);

    const replay = dispatchCadStudioRequest(session, add);
    expect(replay).toEqual(first);
    expect(session.state.document.entities).toHaveLength(1);

    const next = dispatchCadStudioRequest(session, { ...add, request_id: 'r2' });
    expect(next.ok).toBe(true);
    expect(next.result?.entityId).toBe('ent-2');
    expect(session.state.document.entities).toHaveLength(2);

    const tools = dispatchCadStudioRequest(session, { request_id: 't1', op: 'tools' });
    expect(tools.ok).toBe(true);
    expect(tools.result?.tools).toEqual(CAD_STUDIO_TOOL_SCHEMA);
  });

  it('rejects bad requests atomically and requires request ids for agents', () => {
    const session = createCadStudioSession();
    const missingId = dispatchCadStudioRequest(session, { op: 'state' });
    expect(missingId.ok).toBe(false);
    expect(missingId.code).toBe('invalid_request_id');

    const invalid = dispatchCadStudioRequest(session, { request_id: 'r1', op: 'add_circle', center: { x: 0, y: 0 }, radius: -2 });
    expect(invalid.ok).toBe(false);
    expect(invalid.status).toBe('rejected');
    expect(session.state.document.entities).toEqual([]);

    const missingEntity = dispatchCadStudioRequest(session, { request_id: 'r2', op: 'move', ids: ['ent-99'], dx: 1, dy: 1 });
    expect(missingEntity.ok).toBe(false);
    expect(session.state.document.revision).toBe(0);

    // Replaying the same rejected request returns the cached rejection.
    expect(dispatchCadStudioRequest(session, { request_id: 'r1', op: 'state' })).toEqual(invalid);
  });

  it('applies deterministic prompts and resolves selected ids for move and delete', () => {
    const session = createCadStudioSession();
    const created = dispatchCadStudioRequest(session, {
      request_id: 'p1',
      op: 'prompt',
      prompt: 'rectangle 120 x 80 at 0, 0',
    });
    expect(created.ok).toBe(true);
    expect(created.result?.applied).toBe(1);
    expect(created.result?.entityIds).toEqual(['ent-1']);
    expect(created.state?.entities[0]).toMatchObject({
      type: 'rectangle', origin: { x: 0, y: 0 }, width: 120, height: 80,
    });

    const noSelection = dispatchCadStudioRequest(session, { request_id: 'p2', op: 'prompt', prompt: 'move selected by 10, 0' });
    expect(noSelection.ok).toBe(false);
    expect(noSelection.code).toBe('no_selection');
    expect(session.state.document.entities[0]).toMatchObject({ origin: { x: 0, y: 0 } });

    const moved = dispatchCadStudioRequest(session, {
      request_id: 'p3',
      op: 'prompt',
      prompt: 'move selected by 10, 5',
      selected_ids: ['ent-1'],
    });
    expect(moved.ok).toBe(true);
    expect(session.state.document.entities[0]).toMatchObject({ origin: { x: 10, y: 5 } });

    const deleted = dispatchCadStudioRequest(session, {
      request_id: 'p4',
      op: 'prompt',
      prompt: 'delete selected',
      selected_ids: ['ent-1'],
    });
    expect(deleted.ok).toBe(true);
    expect(session.state.document.entities).toEqual([]);

    const hint = dispatchCadStudioRequest(session, { request_id: 'p5', op: 'prompt', prompt: 'save dxf' });
    expect(hint.ok).toBe(true);
    expect(hint.result?.applied).toBe(0);
    expect(hint.result?.format).toBe('dxf');
  });

  it('exports DXF, SVG, and JSON and loads JSON without executing code', () => {
    const session = createCadStudioSession();
    dispatchCadStudioRequest(session, { request_id: 'p1', op: 'prompt', prompt: 'line from 0,0 to 50,0' });
    dispatchCadStudioRequest(session, { request_id: 'p2', op: 'prompt', prompt: 'circle at 25,25 radius 10' });

    const dxf = dispatchCadStudioRequest(session, { request_id: 'e1', op: 'export', format: 'dxf' });
    expect(dxf.ok).toBe(true);
    expect(dxf.result?.filename).toBe('untitled-sketch.dxf');
    expect(dxf.result?.content).toBe(exportSketchDxf(session.state.document));

    const svg = dispatchCadStudioRequest(session, { request_id: 'e2', op: 'export', format: 'svg' });
    expect(svg.result?.content).toBe(exportSketchSvg(session.state.document));
    const json = dispatchCadStudioRequest(session, { request_id: 'e3', op: 'export', format: 'json' });
    expect(json.result?.content).toBe(exportSketchJson(session.state.document));

    const badFormat = dispatchCadStudioRequest(session, { request_id: 'e4', op: 'export', format: 'dwg' });
    expect(badFormat.ok).toBe(false);
    expect(badFormat.code).toBe('invalid_format');

    const jsonText = String(json.result?.content);
    const loaded = dispatchCadStudioRequest(session, { request_id: 'l1', op: 'load', json: jsonText });
    expect(loaded.ok).toBe(true);
    expect(loaded.state?.entities).toHaveLength(2);

    const badLoad = dispatchCadStudioRequest(session, { request_id: 'l2', op: 'load', json: '{"schema":"bad"}' });
    expect(badLoad.ok).toBe(false);
    expect(session.state.document.entities).toHaveLength(2);

    const badDxf = dispatchCadStudioRequest(session, { request_id: 'l3', op: 'import_dxf', dxf: 'not a dxf' });
    expect(badDxf.ok).toBe(false);
    expect(badDxf.code).toBe('invalid_dxf');
  });

  it('parses and applies ellipse and spline prompts and typed operations', () => {
    const ellipse = parseCadStudioPrompt('ellipse at 10, 20 radiusX 30 radiusY 15 rotation 45');
    expect(ellipse.ok).toBe(true);
    expect(ellipse.ops[0]).toEqual({
      op: 'add_ellipse', center: { x: 10, y: 20 }, radiusX: 30, radiusY: 15, rotationDeg: 45,
    });
    const defaultEllipse = parseCadStudioPrompt('ellipse at 0,0 rx 10 ry 5');
    expect(defaultEllipse.ok).toBe(true);
    expect(defaultEllipse.ops[0]).toEqual({ op: 'add_ellipse', center: { x: 0, y: 0 }, radiusX: 10, radiusY: 5, rotationDeg: 0 });
    const spline = parseCadStudioPrompt('spline through (0,0) (10,5) (20,0) closed');
    expect(spline.ok).toBe(true);
    expect(spline.ops[0]).toEqual({
      op: 'add_spline', points: [{ x: 0, y: 0 }, { x: 10, y: 5 }, { x: 20, y: 0 }], closed: true,
    });
    expect(parseCadStudioPrompt('ellipse at 0,0 radiusX 0 radiusY 5').ok).toBe(false);
    expect(parseCadStudioPrompt('spline through (0,0)').ok).toBe(false);

    const session = createCadStudioSession();
    const addedEllipse = dispatchCadStudioRequest(session, {
      request_id: 'e1', op: 'add_ellipse', center: { x: 0, y: 0 }, radiusX: 12, radiusY: 6,
    });
    expect(addedEllipse.ok).toBe(true);
    expect(addedEllipse.result?.entityId).toBe('ent-1');
    const addedSpline = dispatchCadStudioRequest(session, {
      request_id: 's1', op: 'add_spline', points: [{ x: 0, y: 0 }, { x: 5, y: 5 }], closed: false,
    });
    expect(addedSpline.ok).toBe(true);
    expect(addedSpline.result?.entityId).toBe('ent-2');
    expect(session.state.document.entities.map((entity) => entity.type)).toEqual(['ellipse', 'spline']);
    expect(CAD_STUDIO_TOOL_SCHEMA.entity_types).toContain('ellipse');
    expect(CAD_STUDIO_TOOL_SCHEMA.entity_types).toContain('spline');
    expect(CAD_STUDIO_TOOL_SCHEMA.write_operations).toContain('add_ellipse');
    expect(CAD_STUDIO_TOOL_SCHEMA.write_operations).toContain('add_spline');
    const bad = dispatchCadStudioRequest(session, {
      request_id: 'b1', op: 'add_ellipse', center: { x: 0, y: 0 }, radiusX: -1, radiusY: 2,
    });
    expect(bad.ok).toBe(false);
    expect(session.state.document.entities).toHaveLength(2);
    const prompt = dispatchCadStudioRequest(session, {
      request_id: 'p1', op: 'prompt', prompt: 'ellipse at 5,5 radiusX 4 radiusY 2',
    });
    expect(prompt.ok).toBe(true);
    expect(prompt.result?.applied).toBe(1);
    expect(session.state.document.entities).toHaveLength(3);
  });

  it('supports define_block, insert_block, and explode_block ops and prompts', () => {
    const session = createCadStudioSession();
    expect(dispatchCadStudioRequest(session, { request_id: 'l1', op: 'add_line', p1: { x: 0, y: 0 }, p2: { x: 10, y: 0 } }).ok).toBe(true);
    expect(dispatchCadStudioRequest(session, { request_id: 'l2', op: 'add_circle', center: { x: 5, y: 5 }, radius: 2 }).ok).toBe(true);
    const defined = dispatchCadStudioRequest(session, {
      request_id: 'b1', op: 'define_block', name: 'Fastener', ids: ['ent-1', 'ent-2'], layer: '0',
    });
    expect(defined.ok).toBe(true);
    expect(defined.result?.blockName).toBe('Fastener');
    expect(session.state.document.blocks).toHaveLength(1);
    expect(session.state.document.entities.map((entity) => entity.type)).toEqual(['insert']);
    const blockId = defined.result?.blockId as string;
    expect(typeof blockId).toBe('string');

    const inserted = dispatchCadStudioRequest(session, {
      request_id: 'i1', op: 'insert_block', blockId, position: { x: 40, y: 20 }, rotationDeg: 30, scaleX: 2, scaleY: 2,
    });
    expect(inserted.ok).toBe(true);
    expect(typeof inserted.result?.entityId).toBe('string');
    expect(session.state.document.entities).toHaveLength(2);

    const parsedInsert = parseCadStudioPrompt('insert block Fastener at 100,200 rotation 45 scale 2');
    expect(parsedInsert.ok).toBe(true);
    expect(parsedInsert.ops[0]).toMatchObject({
      op: 'insert_block',
      blockId: 'Fastener',
      position: { x: 100, y: 200 },
      rotationDeg: 45,
      scaleX: 2,
      scaleY: 2,
    });
    const insertedByPrompt = dispatchCadStudioRequest(session, {
      request_id: 'p1', op: 'prompt', prompt: 'insert block Fastener at 100,200 rotation 45 scale 2', layer: '0',
    });
    expect(insertedByPrompt.ok).toBe(true);
    expect(insertedByPrompt.result?.applied).toBe(1);
    expect(session.state.document.entities).toHaveLength(3);

    const definePrompt = parseCadStudioPrompt('define block Pin from ent-1, ent-2 base 5,5');
    expect(definePrompt.ok).toBe(true);
    expect(definePrompt.ops[0]).toMatchObject({ op: 'define_block', name: 'Pin', ids: ['ent-1', 'ent-2'], basePoint: { x: 5, y: 5 } });
    const originalInsertId = defined.result?.entityId as string;
    const explodePrompt = parseCadStudioPrompt(`explode block ${originalInsertId}`);
    expect(explodePrompt.ok).toBe(true);
    expect(explodePrompt.ops[0]).toEqual({ op: 'explode_block', id: originalInsertId });

    const exploded = dispatchCadStudioRequest(session, { request_id: 'x1', op: 'explode_block', id: originalInsertId });
    expect(exploded.ok).toBe(true);
    expect(Array.isArray(exploded.result?.entityIds)).toBe(true);
    expect(session.state.document.entities.some((entity) => entity.id === originalInsertId)).toBe(false);

    const bad = dispatchCadStudioRequest(session, {
      request_id: 'bad', op: 'insert_block', blockId: 'nope', position: { x: 0, y: 0 },
    });
    expect(bad.ok).toBe(false);
    expect(session.state.document.blocks).toHaveLength(1);
    expect(CAD_STUDIO_TOOL_SCHEMA.entity_types).toContain('insert');
    expect(CAD_STUDIO_TOOL_SCHEMA.write_operations).toEqual(expect.arrayContaining(['define_block', 'insert_block', 'explode_block']));
  });
});
