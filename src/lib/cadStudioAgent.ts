// Agent/LLM control layer for the browser CAD Studio sketch.
//
// The dispatcher accepts typed JSON operations, validates each request id and
// caches completed replies for idempotent retries. A deterministic prompt
// parser maps a small documented set of drafting phrases to the same typed
// operations. It never calls a model and never executes generated code.

import {
  applySketchOperation,
  createSketchDocument,
  createSketchState,
  exportSketchDxf,
  exportSketchJson,
  exportSketchSvg,
  importSketchDxf,
  importSketchJson,
  validateSketchDocument,
  type CadSketchDocument,
  type CadSketchState,
  type Point,
} from './cadSketch';

export type CadStudioStatus = 'completed' | 'rejected' | 'failed';

export interface CadStudioReply {
  ok: boolean;
  status: CadStudioStatus;
  request_id?: string;
  result?: Record<string, unknown>;
  state?: CadSketchDocument;
  error?: string;
  code?: string;
}

export interface CadStudioSession {
  state: CadSketchState;
  idempotency: Record<string, CadStudioReply>;
}

export type CadStudioExportFormat = 'dxf' | 'svg' | 'json';

export type CadStudioPromptOperation =
  | { op: 'add_line'; p1: Point; p2: Point }
  | { op: 'add_polyline'; points: Point[]; closed: boolean }
  | { op: 'add_rectangle'; origin: Point; width: number; height: number }
  | { op: 'add_circle'; center: Point; radius: number }
  | { op: 'add_arc'; center: Point; radius: number; startAngleDeg: number; endAngleDeg: number }
  | { op: 'add_ellipse'; center: Point; radiusX: number; radiusY: number; rotationDeg?: number }
  | { op: 'add_spline'; points: Point[]; closed: boolean }
  | { op: 'add_text'; position: Point; value: string; height: number }
  | { op: 'add_dimension'; start: Point; end: Point; offset: number; label?: string }
  | { op: 'add_layer'; name: string; color?: string }
  | { op: 'define_block'; name: string; ids: string[]; basePoint?: Point }
  | { op: 'insert_block'; blockId: string; position: Point; rotationDeg?: number; scaleX?: number; scaleY?: number }
  | { op: 'explode_block'; id: string }
  | { op: 'move'; ids?: string[]; selected?: boolean; dx: number; dy: number }
  | { op: 'delete'; ids?: string[]; selected?: boolean };

export interface CadStudioPromptParse {
  ok: boolean;
  ops: CadStudioPromptOperation[];
  evidence: Record<string, string>;
  defaults: Record<string, string>;
  rejected: Array<{ text: string; reason: string }>;
  hint?: string;
  format?: CadStudioExportFormat;
  error?: string;
}

/** Machine-readable description of the agent surface. Safe to show to an LLM. */
export const CAD_STUDIO_TOOL_SCHEMA = {
  schema: 'aeroforge.cad-studio-tools.v1',
  name: 'aeroforge_cad_studio',
  description:
    'Control the local browser 2D CAD sketch in millimetres with typed JSON operations. Operations are atomic and undoable. No server, LLM, DWG, or STEP editing is implied.',
  transport: {
    browser_api: 'window.aeroforgeCadStudio.request(payload)',
    request_envelope: {
      request_id: 'unique string up to 128 characters; reuse only to retry the same request',
      op: 'operation name',
      selected_ids: 'optional array of selected entity ids for prompt move/delete selected',
      layer: 'optional layer id or name for add operations',
    },
  },
  read_operations: ['state', 'tools', 'export'],
  write_operations: [
    'new',
    'clear',
    'add_line',
    'add_polyline',
    'add_rectangle',
    'add_circle',
    'add_arc',
    'add_ellipse',
    'add_spline',
    'add_text',
    'add_dimension',
    'add_layer',
    'update_layer',
    'define_block',
    'insert_block',
    'explode_block',
    'move',
    'transform',
    'delete',
    'set_layer',
    'undo',
    'redo',
    'import_json',
    'import_dxf',
    'load',
  ],
  prompt_operations: [
    'rectangle W x H at X,Y',
    'circle at X,Y radius R',
    'line from X,Y to X,Y',
    'polyline (X,Y) (X,Y) ... [closed]',
    'text "VALUE" at X,Y [height H]',
    'dimension from X,Y to X,Y [offset O]',
    'arc at X,Y radius R from A to B',
    'ellipse at X,Y radiusX RX radiusY RY [rotation DEG]',
    'spline through (X,Y) (X,Y) ... [closed]',
    'add layer NAME [color #rrggbb]',
    'define block NAME from ID[,ID...] [base X,Y]',
    'insert block NAME at X,Y [rotation DEG] [scale S]',
    'explode block ID',
    'move selected|ID [by] DX,DY',
    'delete selected|ID[,ID...]',
    'export [dxf|svg|json] / save [dxf|svg|json]',
  ],
  entity_types: ['line', 'polyline', 'rectangle', 'circle', 'arc', 'ellipse', 'spline', 'text', 'dimension', 'insert'],
  units: 'mm',
  formats: ['dxf', 'svg', 'json'],
  limitations: [
    '2D drafting only. No fillet, chamfer, extrude, boolean, 3D solid, DWG, or STEP editing.',
    'No arbitrary code execution. Unknown operations are rejected without changing the sketch.',
  ],
} as const;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function cloneReply(reply: CadStudioReply): CadStudioReply {
  return JSON.parse(JSON.stringify(reply)) as CadStudioReply;
}

function makeReply(
  session: CadStudioSession,
  partial: Omit<CadStudioReply, 'state'>,
): CadStudioReply {
  return { ...partial, state: session.state.document };
}

function cacheReply(session: CadStudioSession, reply: CadStudioReply): CadStudioReply {
  if (reply.request_id) session.idempotency[reply.request_id] = cloneReply(reply);
  return reply;
}

export function createCadStudioSession(initial?: CadSketchDocument | string): CadStudioSession {
  let document = createSketchDocument();
  if (initial !== undefined) {
    try {
      if (typeof initial === 'string') {
        document = importSketchJson(initial);
      } else {
        const validation = validateSketchDocument(initial);
        if (!validation.ok) throw new Error(validation.error);
        document = validation.document;
      }
    } catch {
      document = createSketchDocument();
    }
  }
  return { state: createSketchState(document), idempotency: {} };
}

function requireRequestId(request: Record<string, unknown>): string {
  if (typeof request.request_id !== 'string' || !request.request_id.trim()) {
    throw new Error('request_id is required and must be a non-empty string.');
  }
  const requestId = request.request_id.trim();
  if (requestId.length > 128) throw new Error('request_id must be at most 128 characters.');
  return requestId;
}

function parseSelectedIds(value: unknown): string[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) throw new Error('selected_ids must be an array of strings.');
  return value.map((item) => {
    if (typeof item !== 'string' || !item.trim()) throw new Error('selected_ids must contain non-empty strings.');
    return item.trim();
  });
}

function safeFileName(name: string): string {
  const cleaned = name.trim().toLowerCase().replace(/[^a-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '');
  return cleaned || 'sketch';
}

function exportReply(session: CadStudioSession, formatValue: unknown): CadStudioReply {
  if (formatValue !== 'dxf' && formatValue !== 'svg' && formatValue !== 'json') {
    return {
      ok: false,
      status: 'rejected',
      code: 'invalid_format',
      error: 'format must be one of dxf, svg, or json.',
      state: session.state.document,
    };
  }
  const doc = session.state.document;
  const format: CadStudioExportFormat = formatValue;
  const content = format === 'dxf' ? exportSketchDxf(doc) : format === 'svg' ? exportSketchSvg(doc) : exportSketchJson(doc);
  const mediaType = format === 'dxf' ? 'application/dxf' : format === 'svg' ? 'image/svg+xml' : 'application/json';
  return {
    ok: true,
    status: 'completed',
    result: {
      format,
      filename: `${safeFileName(doc.name)}.${format}`,
      media_type: mediaType,
      content,
      bytes: content.length,
      entity_count: doc.entities.length,
      note: 'Generated locally in the browser. Not a certified CAD kernel.',
    },
    state: doc,
  };
}

function dispatchPrompt(
  session: CadStudioSession,
  request: Record<string, unknown>,
  requestId: string,
  working: CadSketchState,
): CadStudioReply {
  const prompt = request.prompt;
  if (typeof prompt !== 'string' || !prompt.trim()) {
    return cacheReply(session, {
      ok: false,
      status: 'rejected',
      request_id: requestId,
      code: 'invalid_prompt',
      error: 'prompt must be a non-empty string.',
      state: session.state.document,
    });
  }
  const parsed = parseCadStudioPrompt(prompt);
  if (!parsed.ok) {
    return cacheReply(session, {
      ok: false,
      status: 'rejected',
      request_id: requestId,
      code: 'prompt_rejected',
      error: parsed.error ?? 'Prompt could not be parsed.',
      result: { evidence: parsed.evidence, defaults: parsed.defaults, rejected: parsed.rejected },
      state: session.state.document,
    });
  }
  if (parsed.hint) {
    return cacheReply(session, {
      ok: true,
      status: 'completed',
      request_id: requestId,
      result: {
        hint: parsed.hint,
        ...(parsed.format ? { format: parsed.format } : {}),
        evidence: parsed.evidence,
        defaults: parsed.defaults,
        rejected: parsed.rejected,
        applied: 0,
      },
      state: session.state.document,
    });
  }

  let selectedIds: string[] | undefined;
  try {
    selectedIds = parseSelectedIds(request.selected_ids);
  } catch (error) {
    return cacheReply(session, {
      ok: false,
      status: 'rejected',
      request_id: requestId,
      code: 'invalid_selection',
      error: error instanceof Error ? error.message : String(error),
      state: session.state.document,
    });
  }

  const layer = typeof request.layer === 'string' && request.layer.trim() ? request.layer.trim() : undefined;
  const createdIds: string[] = [];
  let applied = 0;
  for (let index = 0; index < parsed.ops.length; index += 1) {
    const parsedOp = parsed.ops[index];
    let operation: Record<string, unknown> = { ...parsedOp };
    if (parsedOp.op === 'move' || parsedOp.op === 'delete') {
      if (parsedOp.selected) {
        if (!selectedIds || selectedIds.length === 0) {
          return cacheReply(session, {
            ok: false,
            status: 'rejected',
            request_id: requestId,
            code: 'no_selection',
            error: `The prompt asks to ${parsedOp.op} the selection, but selected_ids is empty.`,
            result: { evidence: parsed.evidence, defaults: parsed.defaults, rejected: parsed.rejected },
            state: session.state.document,
          });
        }
        operation = { ...parsedOp, ids: selectedIds };
      }
      if (parsedOp.selected) {
        delete operation.selected;
      }
    }
    if (layer && ((/^add_/.test(parsedOp.op) && parsedOp.op !== 'add_layer') || parsedOp.op === 'insert_block' || parsedOp.op === 'define_block')) {
      operation = { ...operation, layer };
    }
    operation = { ...operation, op: parsedOp.op, request_id: `${requestId}#${index}` };
    const outcome = applySketchOperation(working, operation);
    if (!outcome.ok) {
      return cacheReply(session, {
        ok: false,
        status: 'rejected',
        request_id: requestId,
        code: outcome.code,
        error: outcome.error,
        result: { evidence: parsed.evidence, defaults: parsed.defaults, rejected: parsed.rejected, applied },
        state: session.state.document,
      });
    }
    working = outcome.state;
    applied += 1;
    if (typeof outcome.result?.entityId === 'string') createdIds.push(outcome.result.entityId);
    if (Array.isArray(outcome.result?.entityIds)) {
      for (const id of outcome.result.entityIds) {
        if (typeof id === 'string') createdIds.push(id);
      }
    }
    if (typeof outcome.result?.layerId === 'string') createdIds.push(outcome.result.layerId);
  }

  const nextSession: CadStudioSession = { state: working, idempotency: session.idempotency };
  const result: Record<string, unknown> = {
    applied,
    entityIds: createdIds,
    evidence: parsed.evidence,
    defaults: parsed.defaults,
    rejected: parsed.rejected,
    prompt: prompt.trim(),
  };
  const reply = makeReply(nextSession, { ok: true, status: 'completed', request_id: requestId, result });
  session.state = nextSession.state;
  return cacheReply(session, reply);
}

/**
 * Dispatch one agent request. The session is updated in place only when a
 * request succeeds, except for the idempotency cache which remembers settled
 * replies by request_id. A replayed request_id returns the original reply and
 * does not mutate the sketch again.
 */
export function dispatchCadStudioRequest(session: CadStudioSession, request: unknown): CadStudioReply {
  if (!isRecord(request)) {
    return { ok: false, status: 'rejected', code: 'invalid_request', error: 'Request must be a JSON object.', state: session.state.document };
  }
  let requestId: string;
  try {
    requestId = requireRequestId(request);
  } catch (error) {
    return {
      ok: false,
      status: 'rejected',
      code: 'invalid_request_id',
      error: error instanceof Error ? error.message : String(error),
      state: session.state.document,
    };
  }

  const cached = session.idempotency[requestId];
  if (cached) return cloneReply(cached);

  const op = request.op;
  if (typeof op !== 'string' || !op.trim()) {
    return cacheReply(session, {
      ok: false,
      status: 'rejected',
      request_id: requestId,
      code: 'invalid_op',
      error: 'op must be a non-empty string.',
      state: session.state.document,
    });
  }

  try {
    if (op === 'state') {
      return cacheReply(session, makeReply(session, {
        ok: true,
        status: 'completed',
        request_id: requestId,
        result: {
          document: session.state.document,
          entityCount: session.state.document.entities.length,
          layerCount: session.state.document.layers.length,
          blockCount: session.state.document.blocks?.length ?? 0,
          canUndo: session.state.past.length > 0,
          canRedo: session.state.future.length > 0,
        },
      }));
    }
    if (op === 'tools') {
      return cacheReply(session, makeReply(session, {
        ok: true,
        status: 'completed',
        request_id: requestId,
        result: { tools: CAD_STUDIO_TOOL_SCHEMA },
      }));
    }
    if (op === 'export') {
      const reply = exportReply(session, request.format);
      return cacheReply(session, { ...reply, request_id: requestId, state: session.state.document });
    }
    if (op === 'prompt' || op === 'run_prompt') {
      return dispatchPrompt(session, request, requestId, session.state);
    }
    if (op === 'load') {
      if (typeof request.json !== 'string') {
        return cacheReply(session, {
          ok: false,
          status: 'rejected',
          request_id: requestId,
          code: 'invalid_json',
          error: 'load requires a JSON string in json.',
          state: session.state.document,
        });
      }
      const outcome = applySketchOperation(session.state, {
        op: 'import_json',
        request_id: `${requestId}#import`,
        document: request.json,
      });
      if (!outcome.ok) {
        return cacheReply(session, {
          ok: false,
          status: 'rejected',
          request_id: requestId,
          code: outcome.code,
          error: outcome.error,
          state: session.state.document,
        });
      }
      session.state = outcome.state;
      return cacheReply(session, makeReply(session, {
        ok: true,
        status: 'completed',
        request_id: requestId,
        result: outcome.result,
      }));
    }
    if (op === 'import_dxf') {
      if (typeof request.dxf !== 'string') {
        return cacheReply(session, {
          ok: false,
          status: 'rejected',
          request_id: requestId,
          code: 'invalid_dxf',
          error: 'import_dxf requires DXF text in dxf.',
          state: session.state.document,
        });
      }
      let document: CadSketchDocument;
      try {
        document = importSketchDxf(request.dxf);
      } catch (error) {
        return cacheReply(session, {
          ok: false,
          status: 'rejected',
          request_id: requestId,
          code: 'invalid_dxf',
          error: error instanceof Error ? error.message : String(error),
          state: session.state.document,
        });
      }
      const outcome = applySketchOperation(session.state, {
        op: 'import_json',
        request_id: `${requestId}#import`,
        document,
      });
      if (!outcome.ok) {
        return cacheReply(session, {
          ok: false,
          status: 'rejected',
          request_id: requestId,
          code: outcome.code,
          error: outcome.error,
          state: session.state.document,
        });
      }
      session.state = outcome.state;
      return cacheReply(session, makeReply(session, {
        ok: true,
        status: 'completed',
        request_id: requestId,
        result: { ...outcome.result, importedFrom: 'dxf' },
      }));
    }

    const operation: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(request)) {
      if (key !== 'request_id' && key !== 'selected_ids') operation[key] = value;
    }
    operation.request_id = requestId;
    const outcome = applySketchOperation(session.state, operation);
    if (!outcome.ok) {
      return cacheReply(session, makeReply(session, {
        ok: false,
        status: 'rejected',
        request_id: requestId,
        code: outcome.code,
        error: outcome.error,
      }));
    }
    session.state = outcome.state;
    return cacheReply(session, makeReply(session, {
      ok: true,
      status: 'completed',
      request_id: requestId,
      result: outcome.result,
    }));
  } catch (error) {
    return cacheReply(session, makeReply(session, {
      ok: false,
      status: 'failed',
      request_id: requestId,
      code: 'internal_error',
      error: error instanceof Error ? error.message : String(error),
    }));
  }
}

// ── Deterministic prompt parser ──────────────────────────────────────────────

const NUMBER = '(-?\\d+(?:\\.\\d+)?)';
const POINT = `(-?\\d+(?:\\.\\d+)?)\\s*,\\s*(-?\\d+(?:\\.\\d+)?)`;
const UNSUPPORTED_FEATURE = /\b(fillet|chamfer|extrude|revolve|loft|sweep|boolean|union|subtract|dwg|step|i[g]es|3d|solid)\b/i;

function result(
  ok: boolean,
  ops: CadStudioPromptOperation[],
  evidence: Record<string, string>,
  defaults: Record<string, string> = {},
  rejected: Array<{ text: string; reason: string }> = [],
  error?: string,
): CadStudioPromptParse {
  return { ok, ops, evidence, defaults, rejected, ...(error ? { error } : {}) };
}

function rejectedParse(text: string, reason: string): CadStudioPromptParse {
  return result(false, [], {}, {}, [{ text, reason }], reason);
}

function parsePointPair(xValue: string, yValue: string): Point | null {
  const x = Number(xValue);
  const y = Number(yValue);
  if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
  return { x, y };
}

export function parseCadStudioPrompt(prompt: string): CadStudioPromptParse {
  if (typeof prompt !== 'string' || !prompt.trim()) return rejectedParse('', 'Prompt is empty.');
  const text = prompt.trim();
  if (text.length > 1000) return rejectedParse(text.slice(0, 200), 'Prompt is longer than 1000 characters.');
  if (UNSUPPORTED_FEATURE.test(text)) {
    return rejectedParse(text, 'This workspace is 2D drafting only; fillets, solids, booleans, DWG, and STEP are not supported.');
  }

  // Export/save hints do not mutate the document.
  const exportMatch = /\b(?:export|save)(?:\s+(?:as\s+)?(dxf|svg|json))?\b/i.exec(text);
  if (exportMatch) {
    const format = exportMatch[1]?.toLowerCase() as CadStudioExportFormat | undefined;
    const parsed = result(true, [], {}, {});
    parsed.hint = format
      ? `Use the Export ${format.toUpperCase()} button or request op "export" with format "${format}".`
      : 'Use the Export DXF, Export SVG, or Export JSON button, or request op "export" with a format.';
    parsed.format = format;
    return parsed;
  }

  // add layer NAME [color #rrggbb]
  const layerMatch = new RegExp(`\\b(?:add|new)\\s+layer\\s+([A-Za-z0-9_.-]+)(?:\\s+color\\s+(#[0-9a-fA-F]{6}))?\\b`, 'i').exec(text);
  if (layerMatch) {
    const evidence: Record<string, string> = { name: layerMatch[1] };
    const defaults: Record<string, string> = {};
    const op: CadStudioPromptOperation = { op: 'add_layer', name: layerMatch[1] };
    if (layerMatch[2]) {
      evidence.color = layerMatch[2].toLowerCase();
      op.color = layerMatch[2].toLowerCase();
    } else {
      defaults.color = '#ffaa00';
    }
    return result(true, [op], evidence, defaults);
  }

  // define block NAME from ID[,ID...] [base X,Y]
  const defineBlockMatch = new RegExp(`\\bdefine\\s+block\\s+([A-Za-z0-9_.-]+)\\s+from\\s+([A-Za-z][A-Za-z0-9_-]*(?:\\s*,\\s*[A-Za-z][A-Za-z0-9_-]*)*)(?:\\s+base\\s+${POINT})?`, 'i').exec(text);
  if (defineBlockMatch) {
    const name = defineBlockMatch[1];
    const ids = defineBlockMatch[2].split(/\s*,\s*/).filter(Boolean);
    const op: CadStudioPromptOperation = { op: 'define_block', name, ids };
    const evidence: Record<string, string> = { name, ids: ids.join(',') };
    if (defineBlockMatch[3] !== undefined && defineBlockMatch[4] !== undefined) {
      const basePoint = parsePointPair(defineBlockMatch[3], defineBlockMatch[4]);
      if (!basePoint) return rejectedParse(text, 'Block base point must be numeric.');
      op.basePoint = basePoint;
      evidence.base = `${defineBlockMatch[3]},${defineBlockMatch[4]}`;
    }
    return result(true, [op], evidence);
  }

  // insert block NAME at X,Y [rotation DEG] [scale S]
  const insertBlockMatch = new RegExp(`\\binsert\\s+block\\s+([A-Za-z0-9_.-]+)\\s+(?:at\\s+|into\\s+)?${POINT}(?:\\s+(?:rotation|rot)\\s+${NUMBER}(?:\\s*(?:deg|°))?)?(?:\\s+scale\\s+${NUMBER})?`, 'i').exec(text);
  if (insertBlockMatch) {
    const blockId = insertBlockMatch[1];
    const position = parsePointPair(insertBlockMatch[2], insertBlockMatch[3]);
    const rotationDeg = insertBlockMatch[4] === undefined ? 0 : Number(insertBlockMatch[4]);
    const scale = insertBlockMatch[5] === undefined ? 1 : Number(insertBlockMatch[5]);
    if (!position || !Number.isFinite(rotationDeg) || !Number.isFinite(scale) || !(scale > 0)) {
      return rejectedParse(text, 'Insert block needs numeric position, rotation, and a positive scale.');
    }
    const defaults: Record<string, string> = {};
    if (insertBlockMatch[4] === undefined) defaults.rotationDeg = '0 deg';
    if (insertBlockMatch[5] === undefined) defaults.scale = '1';
    return result(true, [{
      op: 'insert_block',
      blockId,
      position,
      rotationDeg,
      scaleX: scale,
      scaleY: scale,
    }], {
      block: blockId,
      position: `${insertBlockMatch[2]},${insertBlockMatch[3]}`,
      ...(insertBlockMatch[4] === undefined ? {} : { rotationDeg: String(rotationDeg) }),
      ...(insertBlockMatch[5] === undefined ? {} : { scale: String(scale) }),
    }, defaults);
  }

  // explode block ID
  const explodeBlockMatch = /\bexplode\s+block\s+([A-Za-z][A-Za-z0-9_-]*)/i.exec(text);
  if (explodeBlockMatch) {
    return result(true, [{ op: 'explode_block', id: explodeBlockMatch[1] }], { id: explodeBlockMatch[1] });
  }

  // move selected|ID [by] DX,DY
  const moveMatch = new RegExp(`\\bmove\\s+(selected|[A-Za-z][A-Za-z0-9_-]*)\\s+(?:by\\s+)?${POINT}`, 'i').exec(text);
  if (moveMatch) {
    const target = moveMatch[1];
    const dx = Number(moveMatch[2]);
    const dy = Number(moveMatch[3]);
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) return rejectedParse(text, 'Move offsets must be numbers.');
    const op: CadStudioPromptOperation = target.toLowerCase() === 'selected'
      ? { op: 'move', selected: true, dx, dy }
      : { op: 'move', ids: [target], dx, dy };
    return result(true, [op], { target, dx: String(dx), dy: String(dy) });
  }

  // delete selected|ID[,ID...]
  const deleteMatch = /\bdelete\s+(selected|[A-Za-z][A-Za-z0-9_-]*(?:\s*,\s*[A-Za-z][A-Za-z0-9_-]*)*)/i.exec(text);
  if (deleteMatch) {
    const target = deleteMatch[1].trim();
    if (target.toLowerCase() === 'selected') {
      return result(true, [{ op: 'delete', selected: true }], { target: 'selected' });
    }
    const ids = target.split(/\s*,\s*/).filter(Boolean);
    if (ids.length === 0) return rejectedParse(text, 'Delete needs selected or at least one entity id.');
    return result(true, [{ op: 'delete', ids }], { ids: ids.join(',') });
  }

  // line from X,Y to X,Y
  const lineMatch = new RegExp(`\\bline\\s+(?:from\\s+)?${POINT}\\s+to\\s+${POINT}`, 'i').exec(text);
  if (lineMatch) {
    const p1 = parsePointPair(lineMatch[1], lineMatch[2]);
    const p2 = parsePointPair(lineMatch[3], lineMatch[4]);
    if (!p1 || !p2) return rejectedParse(text, 'Line points must be numbers.');
    return result(true, [{ op: 'add_line', p1, p2 }], {
      p1: `${lineMatch[1]},${lineMatch[2]}`,
      p2: `${lineMatch[3]},${lineMatch[4]}`,
    });
  }

  // rectangle W x H at X,Y  OR  W x H rectangle at X,Y
  const rectPatterns = [
    new RegExp(`\\b(?:(?:add|draw|create)\\s+)?(?:a\\s+)?rectangle\\s+${NUMBER}\\s*(?:mm\\s*)?(?:x|×|by)\\s*${NUMBER}(?:\\s*mm)?\\s+at\\s+${POINT}`, 'i'),
    new RegExp(`\\b(?:(?:add|draw|create)\\s+)?(?:a\\s+)?${NUMBER}\\s*(?:mm\\s*)?(?:x|×)\\s*${NUMBER}(?:\\s*mm)?\\s+rectangle\\s+at\\s+${POINT}`, 'i'),
  ];
  for (const pattern of rectPatterns) {
    const match = pattern.exec(text);
    if (!match) continue;
    const width = Number(match[1]);
    const height = Number(match[2]);
    const origin = parsePointPair(match[3], match[4]);
    if (!origin || !Number.isFinite(width) || !Number.isFinite(height) || !(width > 0) || !(height > 0)) {
      return rejectedParse(text, 'Rectangle width, height, and origin must be valid numbers; width and height must be positive.');
    }
    return result(true, [{ op: 'add_rectangle', origin, width, height }], {
      width: String(width),
      height: String(height),
      origin: `${match[3]},${match[4]}`,
    });
  }

  // circle at X,Y radius R  OR  circle center X,Y radius R
  const circleMatch = new RegExp(`\\b(?:add\\s+|draw\\s+)?circle\\s+(?:at\\s+|center\\s+)?${POINT}\\s+radius\\s+${NUMBER}`, 'i').exec(text);
  if (circleMatch) {
    const center = parsePointPair(circleMatch[1], circleMatch[2]);
    const radius = Number(circleMatch[3]);
    if (!center || !Number.isFinite(radius) || !(radius > 0)) {
      return rejectedParse(text, 'Circle center and radius must be numeric; radius must be positive.');
    }
    return result(true, [{ op: 'add_circle', center, radius }], {
      center: `${circleMatch[1]},${circleMatch[2]}`,
      radius: String(radius),
    });
  }

  // polyline (X,Y) (X,Y) ... [closed]
  const polylineMatch = /^\s*(?:(?:add|draw|create)\s+)?polyline\s+([\s\S]+)$/i.exec(text);
  if (polylineMatch) {
    const body = polylineMatch[1];
    const closed = /\bclosed\b/i.test(body);
    const cleaned = body.replace(/\bclosed\b/gi, ' ');
    const points: Point[] = [];
    const pairPattern = new RegExp(`\\(?\\s*${POINT}\\s*\\)?`, 'g');
    for (const match of cleaned.matchAll(pairPattern)) {
      const point = parsePointPair(match[1], match[2]);
      if (point) points.push(point);
    }
    const remainder = cleaned.replace(pairPattern, ' ').replace(/[(),\s]/g, '');
    if (points.length < 2 || remainder.length > 0) {
      return rejectedParse(text, 'Polyline needs two or more X,Y points and no unsupported extra text.');
    }
    return result(true, [{ op: 'add_polyline', points, closed }], {
      points: points.map((point) => `${point.x},${point.y}`).join(' '),
      closed: String(closed),
    });
  }

  // text "VALUE" at X,Y [height H]
  const textMatch = new RegExp(`\\b(?:add\\s+|draw\\s+)?text\\s+(?:"([^"]+)"|'([^']+)'|([^"].*?))\\s+at\\s+${POINT}(?:\\s+height\\s+${NUMBER})?`, 'i').exec(text);
  if (textMatch) {
    const value = (textMatch[1] ?? textMatch[2] ?? textMatch[3] ?? '').trim();
    const position = parsePointPair(textMatch[4], textMatch[5]);
    const height = textMatch[6] === undefined ? 5 : Number(textMatch[6]);
    if (!value || !position || !Number.isFinite(height) || !(height > 0)) {
      return rejectedParse(text, 'Text needs a non-empty value, numeric position, and positive height.');
    }
    const defaults: Record<string, string> = {};
    if (textMatch[6] === undefined) defaults.height = '5 mm';
    return result(true, [{ op: 'add_text', position, value, height }], {
      value,
      position: `${textMatch[4]},${textMatch[5]}`,
      ...(textMatch[6] === undefined ? {} : { height: String(height) }),
    }, defaults);
  }

  // dimension from X,Y to X,Y [offset O]
  const dimensionMatch = new RegExp(`\\bdimension\\s+(?:from\\s+)?${POINT}\\s+to\\s+${POINT}(?:\\s+offset\\s+${NUMBER})?`, 'i').exec(text);
  if (dimensionMatch) {
    const start = parsePointPair(dimensionMatch[1], dimensionMatch[2]);
    const end = parsePointPair(dimensionMatch[3], dimensionMatch[4]);
    const offset = dimensionMatch[5] === undefined ? 10 : Number(dimensionMatch[5]);
    if (!start || !end || !Number.isFinite(offset)) return rejectedParse(text, 'Dimension needs numeric start, end, and offset.');
    const defaults: Record<string, string> = {};
    if (dimensionMatch[5] === undefined) defaults.offset = '10 mm';
    return result(true, [{ op: 'add_dimension', start, end, offset }], {
      start: `${dimensionMatch[1]},${dimensionMatch[2]}`,
      end: `${dimensionMatch[3]},${dimensionMatch[4]}`,
      ...(dimensionMatch[5] === undefined ? {} : { offset: String(offset) }),
    }, defaults);
  }

  // ellipse at X,Y radiusX RX radiusY RY [rotation DEG]
  const ellipseMatch = new RegExp(
    `\\b(?:add\\s+|draw\\s+)?ellipse\\s+(?:at\\s+|center\\s+)?${POINT}\\s+(?:radiusX|rx)\\s*${NUMBER}\\s+(?:radiusY|ry)\\s*${NUMBER}(?:\\s+(?:rotation|rot)\\s*${NUMBER}\\s*(?:deg|°)?)?`,
    'i',
  ).exec(text);
  if (ellipseMatch) {
    const center = parsePointPair(ellipseMatch[1], ellipseMatch[2]);
    const radiusX = Number(ellipseMatch[3]);
    const radiusY = Number(ellipseMatch[4]);
    const rotationDeg = ellipseMatch[5] === undefined ? 0 : Number(ellipseMatch[5]);
    if (
      !center ||
      !Number.isFinite(radiusX) || !(radiusX > 0) ||
      !Number.isFinite(radiusY) || !(radiusY > 0) ||
      !Number.isFinite(rotationDeg)
    ) {
      return rejectedParse(text, 'Ellipse needs a center, positive radiusX and radiusY, and numeric rotation.');
    }
    const defaults: Record<string, string> = {};
    if (ellipseMatch[5] === undefined) defaults.rotationDeg = '0 deg';
    return result(true, [{ op: 'add_ellipse', center, radiusX, radiusY, rotationDeg }], {
      center: `${ellipseMatch[1]},${ellipseMatch[2]}`,
      radiusX: String(radiusX),
      radiusY: String(radiusY),
      ...(ellipseMatch[5] === undefined ? {} : { rotationDeg: String(rotationDeg) }),
    }, defaults);
  }

  // spline (or spline through) (X,Y) (X,Y) ... [closed]
  const splineMatch = /^\s*(?:(?:add|draw|create)\s+)?spline\s+(?:through\s+)?([\s\S]+)$/i.exec(text);
  if (splineMatch) {
    const body = splineMatch[1];
    const closed = /\bclosed\b/i.test(body);
    const cleaned = body.replace(/\bclosed\b/gi, ' ');
    const points: Point[] = [];
    const pairPattern = new RegExp(`\\(?\\s*${POINT}\\s*\\)?`, 'g');
    for (const match of cleaned.matchAll(pairPattern)) {
      const point = parsePointPair(match[1], match[2]);
      if (point) points.push(point);
    }
    const remainder = cleaned.replace(pairPattern, ' ').replace(/[(),\s]/g, '');
    if (points.length < 2 || remainder.length > 0) {
      return rejectedParse(text, 'Spline needs two or more X,Y points and no unsupported extra text.');
    }
    return result(true, [{ op: 'add_spline', points, closed }], {
      points: points.map((point) => `${point.x},${point.y}`).join(' '),
      closed: String(closed),
    });
  }

  // arc at X,Y radius R from A to B
  const arcMatch = new RegExp(`\\b(?:add\\s+|draw\\s+)?arc\\s+(?:at\\s+)?${POINT}\\s+radius\\s+${NUMBER}\\s+(?:from\\s+|start\\s+)?${NUMBER}\\s*(?:deg|°)?\\s+(?:to\\s+|end\\s+)?${NUMBER}\\s*(?:deg|°)?`, 'i').exec(text);
  if (arcMatch) {
    const center = parsePointPair(arcMatch[1], arcMatch[2]);
    const radius = Number(arcMatch[3]);
    const startAngleDeg = Number(arcMatch[4]);
    const endAngleDeg = Number(arcMatch[5]);
    if (!center || !Number.isFinite(radius) || !(radius > 0) || !Number.isFinite(startAngleDeg) || !Number.isFinite(endAngleDeg)) {
      return rejectedParse(text, 'Arc needs a center, positive radius, and numeric start and end angles.');
    }
    return result(true, [{ op: 'add_arc', center, radius, startAngleDeg, endAngleDeg }], {
      center: `${arcMatch[1]},${arcMatch[2]}`,
      radius: String(radius),
      startAngleDeg: String(startAngleDeg),
      endAngleDeg: String(endAngleDeg),
    });
  }

  return rejectedParse(text, 'Prompt does not match a supported drafting command. See the agent tool schema for examples.');
}
