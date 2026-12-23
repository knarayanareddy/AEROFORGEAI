import { describe, expect, it, vi } from 'vitest';
import {
  parseCadCommandScript,
  runCadCommandScript,
  type CadStudioCommandApi,
  type CadStudioReplyLike,
} from './cadCommandLine';

describe('parseCadCommandScript', () => {
  it('parses drawing commands and aliases into typed CAD Studio operations', () => {
    const script = [
      'LINE 0,0 10,20',
      'L -1.5,2.5 3.5,-4',
      'PLINE 0,0 10,0 10,10 CLOSE',
      'POLYLINE 0,0 5,5',
      'RECTANGLE 120,80 0,0',
      'REC 0,0 10,20',
      'CIRCLE 5,5 2.5',
      'C 1,2 3',
      'ARC 0,0 10 0 90',
      'TEXT 1,2 5 "hello world"',
      'T 0,0 2 "a \\"quoted\\" value"',
      'DIMENSION 0,0 10,0',
      'DIM 0,0 0,10 4',
      'ELLIPSE 1,2 10 5 30',
      'EL 0,0 8 4',
      'SPLINE 0,0 5,5 10,0 CLOSE',
      'SPL 0,0 5,5',
    ].join('\n');
    const { ops, issues } = parseCadCommandScript(script);
    expect(issues).toEqual([]);
    expect(ops).toHaveLength(17);

    expect(ops[0]).toEqual({
      line: 1,
      command: 'LINE',
      op: 'add_line',
      fields: { p1: { x: 0, y: 0 }, p2: { x: 10, y: 20 } },
    });
    expect(ops[1].command).toBe('LINE');
    expect(ops[1].fields).toEqual({ p1: { x: -1.5, y: 2.5 }, p2: { x: 3.5, y: -4 } });
    expect(ops[2]).toEqual({
      line: 3,
      command: 'PLINE',
      op: 'add_polyline',
      fields: { points: [{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 10, y: 10 }], closed: true },
    });
    expect(ops[3].command).toBe('PLINE');
    expect(ops[3].fields).toEqual({ points: [{ x: 0, y: 0 }, { x: 5, y: 5 }], closed: false });
    expect(ops[4]).toEqual({
      line: 5,
      command: 'RECTANGLE',
      op: 'add_rectangle',
      fields: { origin: { x: 0, y: 0 }, width: 120, height: 80 },
    });
    expect(ops[5].command).toBe('RECTANGLE');
    expect(ops[6]).toEqual({
      line: 7,
      command: 'CIRCLE',
      op: 'add_circle',
      fields: { center: { x: 5, y: 5 }, radius: 2.5 },
    });
    expect(ops[7].fields).toEqual({ center: { x: 1, y: 2 }, radius: 3 });
    expect(ops[8]).toEqual({
      line: 9,
      command: 'ARC',
      op: 'add_arc',
      fields: { center: { x: 0, y: 0 }, radius: 10, startAngleDeg: 0, endAngleDeg: 90 },
    });
    expect(ops[9]).toEqual({
      line: 10,
      command: 'TEXT',
      op: 'add_text',
      fields: { position: { x: 1, y: 2 }, value: 'hello world', height: 5 },
    });
    expect(ops[10].fields).toEqual({ position: { x: 0, y: 0 }, value: 'a "quoted" value', height: 2 });
    expect(ops[11]).toEqual({
      line: 12,
      command: 'DIMENSION',
      op: 'add_dimension',
      fields: { start: { x: 0, y: 0 }, end: { x: 10, y: 0 }, offset: 10 },
    });
    expect(ops[12].fields).toEqual({ start: { x: 0, y: 0 }, end: { x: 0, y: 10 }, offset: 4 });
    expect(ops[13]).toEqual({
      line: 14,
      command: 'ELLIPSE',
      op: 'add_ellipse',
      fields: { center: { x: 1, y: 2 }, radiusX: 10, radiusY: 5, rotationDeg: 30 },
    });
    expect(ops[14].fields).toEqual({ center: { x: 0, y: 0 }, radiusX: 8, radiusY: 4, rotationDeg: 0 });
    expect(ops[15]).toEqual({
      line: 16,
      command: 'SPLINE',
      op: 'add_spline',
      fields: { points: [{ x: 0, y: 0 }, { x: 5, y: 5 }, { x: 10, y: 0 }], closed: true },
    });
    expect(ops[16].command).toBe('SPLINE');
    expect(ops[16].fields).toEqual({ points: [{ x: 0, y: 0 }, { x: 5, y: 5 }], closed: false });
  });

  it('parses editing, layer, state, prompt, and export commands', () => {
    const script = [
      'MOVE ent-1,ent-2 10,20',
      'M ALL 5,-2.5',
      'ERASE ent-3',
      'DELETE ALL',
      'LAYER NEW BRACKET #FFAA00',
      'LA NEW Cut',
      'UNDO',
      'U',
      'REDO',
      'STATE',
      'PROMPT rectangle 100 x 50 at 0, 0',
      'EXPORT dxf sketch-out',
      'EXP svg',
    ].join('\n');
    const { ops, issues } = parseCadCommandScript(script);
    expect(issues).toEqual([]);
    expect(ops).toHaveLength(13);

    expect(ops[0]).toEqual({
      line: 1,
      command: 'MOVE',
      op: 'move',
      fields: { ids: ['ent-1', 'ent-2'], dx: 10, dy: 20 },
    });
    expect(ops[1]).toEqual({
      line: 2,
      command: 'MOVE',
      op: 'move',
      fields: { dx: 5, dy: -2.5 },
      targetAll: true,
    });
    expect(ops[2]).toEqual({ line: 3, command: 'ERASE', op: 'delete', fields: { ids: ['ent-3'] } });
    expect(ops[3]).toEqual({ line: 4, command: 'ERASE', op: 'delete', fields: {}, targetAll: true });
    expect(ops[4]).toEqual({
      line: 5,
      command: 'LAYER',
      op: 'add_layer',
      fields: { name: 'BRACKET', color: '#ffaa00' },
    });
    expect(ops[5].fields).toEqual({ name: 'Cut' });
    expect(ops[6]).toEqual({ line: 7, command: 'UNDO', op: 'undo', fields: {} });
    expect(ops[7].command).toBe('UNDO');
    expect(ops[8]).toEqual({ line: 9, command: 'REDO', op: 'redo', fields: {} });
    expect(ops[9]).toEqual({ line: 10, command: 'STATE', op: 'state', fields: {} });
    expect(ops[10]).toEqual({
      line: 11,
      command: 'PROMPT',
      op: 'prompt',
      fields: { prompt: 'rectangle 100 x 50 at 0, 0' },
    });
    expect(ops[11]).toEqual({ line: 12, command: 'EXPORT', op: 'export', fields: { format: 'dxf' } });
    expect(ops[12]).toEqual({ line: 13, command: 'EXPORT', op: 'export', fields: { format: 'svg' } });
  });

  it('ignores blank and comment lines and reports malformed lines with line numbers', () => {
    const script = [
      '; comment',
      '# comment',
      '',
      'BOGUS 1,2',
      'CIRCLE 0,0 -1',
      'LINE 0,0 0,0',
      'RECTANGLE 0,0 5',
      'TEXT 0,0 5 unquoted',
      'MOVE 10,20',
      'LAYER SET x',
      'LAYER NEW x red',
      'EXPORT dwg',
      'PLINE 0,0 CLOSE',
      '',
      'CIRCLE 0,0 nan',
      'TEXT 0,0 5 "unterminated',
    ].join('\n');
    const { ops, issues } = parseCadCommandScript(script);
    expect(ops).toEqual([]);
    expect(issues.map((issue) => issue.line)).toEqual([4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 16]);
    expect(issues.find((issue) => issue.line === 4)?.error).toContain('Unknown command');
    expect(issues.find((issue) => issue.line === 9)?.error).toContain('MOVE');
    expect(issues.find((issue) => issue.line === 16)?.error).toContain('Unterminated');
    for (const issue of issues) {
      expect(issue.text.length).toBeLessThanOrEqual(200);
      expect(issue.error.length).toBeGreaterThan(0);
    }
  });

  it('rejects scripts over the line or character limits', () => {
    const manyLines = parseCadCommandScript(`${'LINE 0,0 1,1\n'.repeat(501)}`);
    expect(manyLines.ops).toEqual([]);
    expect(manyLines.issues).toHaveLength(1);
    expect(manyLines.issues[0].error).toContain('lines');

    const tooManyChars = parseCadCommandScript(`;${'x'.repeat(10_001)}`);
    expect(tooManyChars.ops).toEqual([]);
    expect(tooManyChars.issues).toHaveLength(1);
    expect(tooManyChars.issues[0].error).toContain('characters');
  });

  it('accepts comma-separated entity ids and rejects empty ids', () => {
    const good = parseCadCommandScript('MOVE ent-1,ent-2 1,2');
    expect(good.issues).toEqual([]);
    expect(good.ops[0].fields).toEqual({ ids: ['ent-1', 'ent-2'], dx: 1, dy: 2 });

    const bad = parseCadCommandScript('MOVE ent-1,,ent-2 1,2');
    expect(bad.ops).toEqual([]);
    expect(bad.issues[0].error).toContain('Entity ids');
  });
});

function fakeApi(
  replies: CadStudioReplyLike[],
  state?: unknown,
): { api: CadStudioCommandApi; requests: Array<Record<string, unknown>> } {
  const requests: Array<Record<string, unknown>> = [];
  const api: CadStudioCommandApi = {
    request: vi.fn((payload: unknown) => {
      requests.push(payload as Record<string, unknown>);
      return replies[requests.length - 1] ?? { ok: true, status: 'completed', result: {} };
    }),
    ...(state === undefined ? {} : { state: () => state }),
  };
  return { api, requests };
}

describe('runCadCommandScript', () => {
  it('runs operations sequentially with unique request ids and captures exports', async () => {
    const content = '0\nSECTION\nEOF\n';
    const { api, requests } = fakeApi([
      { ok: true, status: 'completed', result: { entityId: 'ent-1' } },
      { ok: true, status: 'completed', result: { undone: true } },
      { ok: true, status: 'completed', result: { entityCount: 3, layerCount: 2 } },
      {
        ok: true,
        status: 'completed',
        result: {
          format: 'dxf',
          filename: 'sketch.dxf',
          media_type: 'application/dxf',
          content,
          bytes: content.length,
        },
      },
    ]);
    const result = await runCadCommandScript(api, 'CIRCLE 0,0 5\nUNDO\nSTATE\nEXPORT dxf');
    expect(result.issues).toEqual([]);
    expect(result.entries).toEqual([
      { line: 1, command: 'CIRCLE', ok: true, summary: 'created ent-1' },
      { line: 2, command: 'UNDO', ok: true, summary: 'undone' },
      { line: 3, command: 'STATE', ok: true, summary: 'entities 3 · layers 2' },
      { line: 4, command: 'EXPORT', ok: true, summary: `sketch.dxf · ${content.length} characters` },
    ]);
    expect(requests.map((request) => request.op)).toEqual(['add_circle', 'undo', 'state', 'export']);
    const ids = requests.map((request) => request.request_id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const id of ids) expect(typeof id).toBe('string');
    expect(requests[0]).toMatchObject({ center: { x: 0, y: 0 }, radius: 5, op: 'add_circle' });
    expect(result.lastExport).toEqual({
      filename: 'sketch.dxf',
      content,
      mediaType: 'application/dxf',
    });
  });

  it('stops on the first rejected reply and marks later commands as not run', async () => {
    const { api, requests } = fakeApi([
      { ok: true, status: 'completed', result: { entityId: 'ent-1' } },
      { ok: false, status: 'rejected', error: 'Circle radius must be positive.' },
      { ok: true, status: 'completed', result: { undone: true } },
    ]);
    const result = await runCadCommandScript(api, 'LINE 0,0 1,1\nCIRCLE 0,0 5\nUNDO');
    expect(requests).toHaveLength(2);
    expect(result.entries[0]).toMatchObject({ line: 1, command: 'LINE', ok: true });
    expect(result.entries[1]).toEqual({
      line: 2,
      command: 'CIRCLE',
      ok: false,
      summary: 'Circle radius must be positive.',
    });
    expect(result.entries[2]).toEqual({
      line: 3,
      command: 'UNDO',
      ok: false,
      summary: 'Not run: stopped after an earlier command failed.',
    });
  });

  it('resolves MOVE ALL and ERASE ALL ids through host state()', async () => {
    const state = { entities: [{ id: 'ent-1' }, { id: 'ent-2' }] };
    const { api, requests } = fakeApi(
      [
        { ok: true, status: 'completed', result: { changed: 2 } },
        { ok: true, status: 'completed', result: { deletedCount: 2 } },
      ],
      state,
    );
    const result = await runCadCommandScript(api, 'MOVE ALL 10,0\nERASE ALL');
    expect(requests).toEqual([
      expect.objectContaining({ op: 'move', ids: ['ent-1', 'ent-2'], dx: 10, dy: 0 }),
      expect.objectContaining({ op: 'delete', ids: ['ent-1', 'ent-2'] }),
    ]);
    expect(result.entries.map((entry) => entry.summary)).toEqual([
      'changed 2 entity(ies)',
      'deleted 2 entity(ies)',
    ]);
  });

  it('fails ALL when host state has no entities and when state() is absent', async () => {
    const empty = fakeApi([{ ok: true, status: 'completed', result: {} }], { entities: [] });
    const first = await runCadCommandScript(empty.api, 'MOVE ALL 1,0\nUNDO');
    expect(empty.requests).toHaveLength(0);
    expect(first.entries[0]).toEqual({
      line: 1,
      command: 'MOVE',
      ok: false,
      summary: 'No entities exist for ALL.',
    });
    expect(first.entries[1].summary).toContain('Not run');

    const noState = fakeApi([{ ok: true, status: 'completed', result: {} }]);
    const second = await runCadCommandScript(noState.api, 'ERASE ALL');
    expect(noState.requests).toHaveLength(0);
    expect(second.entries[0].ok).toBe(false);
  });

  it('returns parse issues without blocking valid commands', async () => {
    const { api, requests } = fakeApi([
      { ok: true, status: 'completed', result: { entityId: 'ent-1' } },
      { ok: true, status: 'completed', result: { undone: true } },
    ]);
    const result = await runCadCommandScript(api, 'LINE 0,0 1,1\nBOGUS 1,2\nUNDO');
    expect(requests.map((request) => request.op)).toEqual(['add_line', 'undo']);
    expect(result.issues).toHaveLength(1);
    expect(result.issues[0].line).toBe(2);
    expect(result.entries).toHaveLength(2);
  });

  it('catches thrown host errors and reports oversized scripts without calling the API', async () => {
    const throwing: CadStudioCommandApi = {
      request: () => {
        throw new Error('CAD Studio is not ready.');
      },
    };
    const thrown = await runCadCommandScript(throwing, 'CIRCLE 0,0 5\nUNDO');
    expect(thrown.entries[0]).toEqual({
      line: 1,
      command: 'CIRCLE',
      ok: false,
      summary: 'CAD Studio is not ready.',
    });
    expect(thrown.entries[1].summary).toContain('Not run');

    const request = vi.fn(() => ({ ok: true, status: 'completed', result: {} })) as unknown as CadStudioCommandApi['request'];
    const oversized = await runCadCommandScript({ request }, ';' + 'x'.repeat(10_001));
    expect(request).not.toHaveBeenCalled();
    expect(oversized.entries).toEqual([]);
    expect(oversized.issues).toHaveLength(1);
  });

  it('supports async host replies', async () => {
    const api: CadStudioCommandApi = {
      request: async () => ({ ok: true, status: 'completed', result: { layerId: 'layer-1' } }),
    };
    const result = await runCadCommandScript(api, 'LAYER NEW WALL #00d4ff');
    expect(result.entries[0]).toEqual({
      line: 1,
      command: 'LAYER',
      ok: true,
      summary: 'layer layer-1',
    });
  });
});
