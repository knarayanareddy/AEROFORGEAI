// AutoCAD / OpenCADStudio-style command line and script parser for CAD Studio.
//
// The parser maps a small, documented subset of text commands to the existing
// typed CAD Studio operations (src/lib/cadStudioAgent.ts). It never evaluates
// JavaScript, never runs a shell, and never sends anything except whitelisted
// sketch operations to the host API. This is a typed subset, not full
// OpenCADStudio command parity.

export const CAD_COMMAND_SCRIPT_MAX_LINES = 500;
export const CAD_COMMAND_SCRIPT_MAX_CHARS = 10_000;

export interface CadCommandPoint {
  x: number;
  y: number;
}

export interface CadCommandOp {
  /** 1-based source line number in the script. */
  line: number;
  /** Canonical command name, for example LINE or PLINE. */
  command: string;
  /** CAD Studio dispatcher operation name, for example add_line. */
  op: string;
  /** Typed operation fields, without request_id or op. */
  fields: Record<string, unknown>;
  /** When true, the runner resolves ALL entities through the host state(). */
  targetAll?: boolean;
}

export interface CadCommandIssue {
  line: number;
  text: string;
  error: string;
}

export interface CadCommandParseResult {
  ops: CadCommandOp[];
  issues: CadCommandIssue[];
}

export interface CadCommandLogEntry {
  line: number;
  command: string;
  ok: boolean;
  summary: string;
}

export interface CadStudioReplyLike {
  ok: boolean;
  status?: string;
  request_id?: string;
  result?: Record<string, unknown>;
  error?: string;
  code?: string;
}

export interface CadStudioCommandApi {
  request(payload: unknown): CadStudioReplyLike | Promise<CadStudioReplyLike>;
  /** Optional host state() used only to resolve the ALL target. */
  state?(): unknown;
}

export interface CadCommandExport {
  filename: string;
  content: string;
  mediaType: string;
}

export interface CadCommandRunResult {
  entries: CadCommandLogEntry[];
  issues: CadCommandIssue[];
  lastExport: CadCommandExport | null;
}

class CommandLineError extends Error {}

interface Token {
  value: string;
  quoted: boolean;
}

const NUMBER_PATTERN = /^[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?$/;
const ID_LIST_PATTERN = /^[A-Za-z0-9_.:-]+$/;
const HEX_COLOR_PATTERN = /^#[0-9a-fA-F]{6}$/;

const COMMAND_ALIASES: Record<string, string> = {
  LINE: 'LINE',
  L: 'LINE',
  PLINE: 'PLINE',
  PL: 'PLINE',
  POLYLINE: 'PLINE',
  RECTANGLE: 'RECTANGLE',
  REC: 'RECTANGLE',
  RECTANG: 'RECTANGLE',
  CIRCLE: 'CIRCLE',
  C: 'CIRCLE',
  ARC: 'ARC',
  A: 'ARC',
  TEXT: 'TEXT',
  T: 'TEXT',
  DIMENSION: 'DIMENSION',
  DIM: 'DIMENSION',
  ELLIPSE: 'ELLIPSE',
  EL: 'ELLIPSE',
  SPLINE: 'SPLINE',
  SPL: 'SPLINE',
  MOVE: 'MOVE',
  M: 'MOVE',
  ERASE: 'ERASE',
  E: 'ERASE',
  DELETE: 'ERASE',
  LAYER: 'LAYER',
  LA: 'LAYER',
  UNDO: 'UNDO',
  U: 'UNDO',
  REDO: 'REDO',
  STATE: 'STATE',
  PROMPT: 'PROMPT',
  P: 'PROMPT',
  EXPORT: 'EXPORT',
  EXP: 'EXPORT',
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function tokenize(input: string): Token[] {
  const tokens: Token[] = [];
  let index = 0;
  while (index < input.length) {
    while (index < input.length && /\s/.test(input.charAt(index))) index += 1;
    if (index >= input.length) break;
    const char = input.charAt(index);
    if (char === '"') {
      index += 1;
      let value = '';
      let closed = false;
      while (index < input.length) {
        const current = input.charAt(index);
        if (current === '\\' && index + 1 < input.length) {
          value += input.charAt(index + 1);
          index += 2;
          continue;
        }
        if (current === '"') {
          closed = true;
          index += 1;
          break;
        }
        value += current;
        index += 1;
      }
      if (!closed) throw new CommandLineError('Unterminated quoted string.');
      tokens.push({ value, quoted: true });
    } else {
      let value = '';
      while (index < input.length && !/\s/.test(input.charAt(index))) {
        value += input.charAt(index);
        index += 1;
      }
      tokens.push({ value, quoted: false });
    }
  }
  return tokens;
}

function parseNumberToken(token: Token, label: string): number {
  if (token.quoted || !NUMBER_PATTERN.test(token.value)) {
    throw new CommandLineError(`${label} must be a finite number.`);
  }
  const value = Number(token.value);
  if (!Number.isFinite(value)) throw new CommandLineError(`${label} must be a finite number.`);
  return value;
}

function parsePointToken(token: Token, label: string): CadCommandPoint {
  if (token.quoted) throw new CommandLineError(`${label} must use x,y coordinates.`);
  const parts = token.value.split(',');
  if (parts.length !== 2) throw new CommandLineError(`${label} must use x,y coordinates.`);
  const xToken: Token = { value: parts[0], quoted: false };
  const yToken: Token = { value: parts[1], quoted: false };
  return {
    x: parseNumberToken(xToken, `${label}.x`),
    y: parseNumberToken(yToken, `${label}.y`),
  };
}

function expectArgs(args: Token[], count: number, usage: string): void {
  if (args.length !== count) throw new CommandLineError(`Usage: ${usage}`);
}

function expectRange(args: Token[], min: number, max: number, usage: string): void {
  if (args.length < min || args.length > max) throw new CommandLineError(`Usage: ${usage}`);
}

function parsePointList(
  args: Token[],
  minimumPoints: number,
  usage: string,
): { points: CadCommandPoint[]; closed: boolean } {
  let closed = false;
  let end = args.length;
  const last = args[args.length - 1];
  if (last && !last.quoted && last.value.toUpperCase() === 'CLOSE') {
    closed = true;
    end -= 1;
  }
  const points: CadCommandPoint[] = [];
  for (let index = 0; index < end; index += 1) {
    const token = args[index];
    if (!token.quoted && token.value.toUpperCase() === 'CLOSE') {
      throw new CommandLineError('CLOSE must be the last token.');
    }
    points.push(parsePointToken(token, `point ${index + 1}`));
  }
  if (points.length < minimumPoints) throw new CommandLineError(`Usage: ${usage}`);
  return { points, closed };
}

function parseIdList(raw: string): string[] {
  const ids = raw.split(',').map((part) => part.trim());
  if (ids.length === 0 || ids.some((id) => !id || !ID_LIST_PATTERN.test(id))) {
    throw new CommandLineError('Entity ids must be non-empty ids separated by commas.');
  }
  return ids;
}

function parseCommandLine(trimmed: string): { command: string; op: string; fields: Record<string, unknown>; targetAll?: boolean } {
  const tokens = tokenize(trimmed);
  if (tokens.length === 0) throw new CommandLineError('Empty command.');
  const head = tokens[0];
  if (head.quoted) throw new CommandLineError('Command name must not be quoted.');
  const command = COMMAND_ALIASES[head.value.toUpperCase()];
  if (!command) throw new CommandLineError(`Unknown command "${head.value}".`);
  const args = tokens.slice(1);

  switch (command) {
    case 'LINE': {
      expectArgs(args, 2, 'LINE x1,y1 x2,y2');
      const p1 = parsePointToken(args[0], 'p1');
      const p2 = parsePointToken(args[1], 'p2');
      if (p1.x === p2.x && p1.y === p2.y) throw new CommandLineError('LINE needs two different points.');
      return { command, op: 'add_line', fields: { p1, p2 } };
    }
    case 'PLINE': {
      const { points, closed } = parsePointList(args, 2, 'PLINE x1,y1 x2,y2 ... [CLOSE]');
      return { command, op: 'add_polyline', fields: { points, closed } };
    }
    case 'RECTANGLE': {
      expectArgs(args, 2, 'RECTANGLE x1,y1 x2,y2');
      const first = parsePointToken(args[0], 'corner 1');
      const second = parsePointToken(args[1], 'corner 2');
      const width = Math.abs(second.x - first.x);
      const height = Math.abs(second.y - first.y);
      if (!(width > 0) || !(height > 0)) {
        throw new CommandLineError('RECTANGLE needs two different corners.');
      }
      return {
        command,
        op: 'add_rectangle',
        fields: {
          origin: { x: Math.min(first.x, second.x), y: Math.min(first.y, second.y) },
          width,
          height,
        },
      };
    }
    case 'CIRCLE': {
      expectArgs(args, 2, 'CIRCLE x,y r');
      const center = parsePointToken(args[0], 'center');
      const radius = parseNumberToken(args[1], 'radius');
      if (!(radius > 0)) throw new CommandLineError('CIRCLE radius must be greater than zero.');
      return { command, op: 'add_circle', fields: { center, radius } };
    }
    case 'ARC': {
      expectArgs(args, 4, 'ARC cx,cy radius startDeg endDeg');
      const center = parsePointToken(args[0], 'center');
      const radius = parseNumberToken(args[1], 'radius');
      const startAngleDeg = parseNumberToken(args[2], 'startDeg');
      const endAngleDeg = parseNumberToken(args[3], 'endDeg');
      if (!(radius > 0)) throw new CommandLineError('ARC radius must be greater than zero.');
      return { command, op: 'add_arc', fields: { center, radius, startAngleDeg, endAngleDeg } };
    }
    case 'TEXT': {
      expectArgs(args, 3, 'TEXT x,y height "value"');
      const position = parsePointToken(args[0], 'position');
      const height = parseNumberToken(args[1], 'height');
      if (!(height > 0)) throw new CommandLineError('TEXT height must be greater than zero.');
      if (!args[2].quoted) throw new CommandLineError('TEXT value must be a quoted string.');
      if (!args[2].value.trim()) throw new CommandLineError('TEXT value must not be empty.');
      return { command, op: 'add_text', fields: { position, value: args[2].value, height } };
    }
    case 'DIMENSION': {
      expectRange(args, 2, 3, 'DIMENSION x1,y1 x2,y2 [offset]');
      const start = parsePointToken(args[0], 'start');
      const end = parsePointToken(args[1], 'end');
      if (start.x === end.x && start.y === end.y) {
        throw new CommandLineError('DIMENSION endpoints must differ.');
      }
      const offset = args.length === 3 ? parseNumberToken(args[2], 'offset') : 10;
      return { command, op: 'add_dimension', fields: { start, end, offset } };
    }
    case 'ELLIPSE': {
      expectRange(args, 3, 4, 'ELLIPSE x,y radiusX radiusY [rotationDeg]');
      const center = parsePointToken(args[0], 'center');
      const radiusX = parseNumberToken(args[1], 'radiusX');
      const radiusY = parseNumberToken(args[2], 'radiusY');
      if (!(radiusX > 0) || !(radiusY > 0)) {
        throw new CommandLineError('ELLIPSE radii must be greater than zero.');
      }
      const rotationDeg = args.length === 4 ? parseNumberToken(args[3], 'rotationDeg') : 0;
      return { command, op: 'add_ellipse', fields: { center, radiusX, radiusY, rotationDeg } };
    }
    case 'SPLINE': {
      const { points, closed } = parsePointList(args, 2, 'SPLINE x1,y1 x2,y2 ... [CLOSE]');
      return { command, op: 'add_spline', fields: { points, closed } };
    }
    case 'MOVE': {
      expectArgs(args, 2, 'MOVE id[,id...] dx,dy  |  MOVE ALL dx,dy');
      const delta = parsePointToken(args[1], 'delta');
      if (args[0].quoted) throw new CommandLineError('MOVE target must be entity ids or ALL.');
      if (args[0].value.toUpperCase() === 'ALL') {
        return { command, op: 'move', fields: { dx: delta.x, dy: delta.y }, targetAll: true };
      }
      const ids = parseIdList(args[0].value);
      return { command, op: 'move', fields: { ids, dx: delta.x, dy: delta.y } };
    }
    case 'ERASE': {
      expectArgs(args, 1, 'ERASE id[,id...]  |  ERASE ALL');
      if (args[0].quoted) throw new CommandLineError('ERASE target must be entity ids or ALL.');
      if (args[0].value.toUpperCase() === 'ALL') {
        return { command, op: 'delete', fields: {}, targetAll: true };
      }
      return { command, op: 'delete', fields: { ids: parseIdList(args[0].value) } };
    }
    case 'LAYER': {
      expectRange(args, 2, 3, 'LAYER NEW name [#rrggbb]');
      if (args[0].quoted || args[0].value.toUpperCase() !== 'NEW') {
        throw new CommandLineError('Only LAYER NEW name [#rrggbb] is supported.');
      }
      const name = args[1].value.trim();
      if (!name) throw new CommandLineError('LAYER name must not be empty.');
      if (name.length > 64) throw new CommandLineError('LAYER name must be at most 64 characters.');
      const fields: Record<string, unknown> = { name };
      if (args.length === 3) {
        if (args[2].quoted || !HEX_COLOR_PATTERN.test(args[2].value)) {
          throw new CommandLineError('LAYER color must be #rrggbb.');
        }
        fields.color = args[2].value.toLowerCase();
      }
      return { command, op: 'add_layer', fields };
    }
    case 'UNDO':
      expectArgs(args, 0, 'UNDO');
      return { command, op: 'undo', fields: {} };
    case 'REDO':
      expectArgs(args, 0, 'REDO');
      return { command, op: 'redo', fields: {} };
    case 'STATE':
      expectArgs(args, 0, 'STATE');
      return { command, op: 'state', fields: {} };
    case 'PROMPT': {
      const prompt = trimmed.replace(/^\S+\s*/, '').trim();
      if (!prompt) throw new CommandLineError('Usage: PROMPT text');
      return { command, op: 'prompt', fields: { prompt } };
    }
    case 'EXPORT': {
      expectRange(args, 1, 2, 'EXPORT dxf|svg|json [filename]');
      if (args[0].quoted) throw new CommandLineError('EXPORT format must be dxf, svg, or json.');
      const format = args[0].value.toLowerCase();
      if (format !== 'dxf' && format !== 'svg' && format !== 'json') {
        throw new CommandLineError('EXPORT format must be dxf, svg, or json.');
      }
      // The host names the exported file from the sketch name; an optional
      // filename token is accepted for command compatibility but not sent.
      return { command, op: 'export', fields: { format } };
    }
    default:
      throw new CommandLineError(`Unsupported command "${command}".`);
  }
}

export function parseCadCommandScript(script: string): CadCommandParseResult {
  if (typeof script !== 'string') {
    return { ops: [], issues: [{ line: 1, text: '', error: 'Script must be text.' }] };
  }
  if (script.length > CAD_COMMAND_SCRIPT_MAX_CHARS) {
    return {
      ops: [],
      issues: [{
        line: 1,
        text: '',
        error: `Script is too large: ${script.length} characters exceeds the ${CAD_COMMAND_SCRIPT_MAX_CHARS}-character limit.`,
      }],
    };
  }
  const lines = script.split(/\r?\n/);
  if (lines.length > CAD_COMMAND_SCRIPT_MAX_LINES) {
    return {
      ops: [],
      issues: [{
        line: CAD_COMMAND_SCRIPT_MAX_LINES + 1,
        text: '',
        error: `Script is too large: ${lines.length} lines exceeds the ${CAD_COMMAND_SCRIPT_MAX_LINES}-line limit.`,
      }],
    };
  }
  const ops: CadCommandOp[] = [];
  const issues: CadCommandIssue[] = [];
  lines.forEach((rawLine, index) => {
    const lineNumber = index + 1;
    const trimmed = rawLine.trim();
    if (!trimmed || trimmed.startsWith(';') || trimmed.startsWith('#')) return;
    try {
      const parsed = parseCommandLine(trimmed);
      ops.push({
        line: lineNumber,
        command: parsed.command,
        op: parsed.op,
        fields: parsed.fields,
        ...(parsed.targetAll ? { targetAll: true } : {}),
      });
    } catch (error) {
      issues.push({
        line: lineNumber,
        text: trimmed.slice(0, 200),
        error: error instanceof Error ? error.message : String(error),
      });
    }
  });
  return { ops, issues };
}

function summarizeReply(reply: unknown): string {
  if (!isRecord(reply) || reply.ok !== true) {
    if (isRecord(reply)) {
      if (typeof reply.error === 'string' && reply.error.trim()) return reply.error;
      if (typeof reply.code === 'string' && reply.code.trim()) return reply.code;
    }
    return 'Operation rejected.';
  }
  const result = isRecord(reply.result) ? reply.result : {};
  if (typeof result.entityCount === 'number') {
    return `entities ${result.entityCount}${typeof result.layerCount === 'number' ? ` · layers ${result.layerCount}` : ''}`;
  }
  if (typeof result.filename === 'string') {
    return `${result.filename} · ${typeof result.bytes === 'number' ? result.bytes : 0} characters`;
  }
  if (typeof result.applied === 'number') {
    return `applied ${result.applied} operation(s)`;
  }
  if (typeof result.entityId === 'string') return `created ${result.entityId}`;
  if (typeof result.layerId === 'string') return `layer ${result.layerId}`;
  if (typeof result.changed === 'number') return `changed ${result.changed} entity(ies)`;
  if (typeof result.deletedCount === 'number') return `deleted ${result.deletedCount} entity(ies)`;
  if (result.undone) return 'undone';
  if (result.redone) return 'redone';
  return 'completed';
}

let commandRunCounter = 0;

/**
 * Run a parsed command script sequentially through a CAD Studio API. It stops
 * on the first rejected/failed reply and marks remaining commands as not run.
 * Parse issues are returned to the caller and do not stop valid commands.
 */
export async function runCadCommandScript(
  api: CadStudioCommandApi,
  script: string,
): Promise<CadCommandRunResult> {
  const parsed = parseCadCommandScript(script);
  const entries: CadCommandLogEntry[] = [];
  let lastExport: CadCommandExport | null = null;
  let stopped = false;
  let stateLoaded = false;
  let stateValue: unknown;

  const resolveAllIds = (): string[] => {
    if (!stateLoaded) {
      stateLoaded = true;
      try {
        stateValue = api.state ? api.state() : undefined;
      } catch {
        stateValue = undefined;
      }
    }
    if (!isRecord(stateValue) || !Array.isArray(stateValue.entities)) return [];
    const ids: string[] = [];
    for (const entity of stateValue.entities) {
      if (isRecord(entity) && typeof entity.id === 'string' && entity.id) ids.push(entity.id);
    }
    return ids;
  };

  commandRunCounter += 1;
  const runId = `cli-${commandRunCounter}`;

  for (let index = 0; index < parsed.ops.length; index += 1) {
    const item = parsed.ops[index];
    if (stopped) {
      entries.push({
        line: item.line,
        command: item.command,
        ok: false,
        summary: 'Not run: stopped after an earlier command failed.',
      });
      continue;
    }
    let fields: Record<string, unknown> = { ...item.fields };
    if (item.targetAll) {
      const ids = resolveAllIds();
      if (ids.length === 0) {
        entries.push({
          line: item.line,
          command: item.command,
          ok: false,
          summary: 'No entities exist for ALL.',
        });
        stopped = true;
        continue;
      }
      fields = { ...fields, ids };
    }
    const payload = {
      ...fields,
      op: item.op,
      request_id: `${runId}-${item.line}-${index}`,
    };
    let reply: CadStudioReplyLike;
    try {
      reply = await api.request(payload);
    } catch (error) {
      entries.push({
        line: item.line,
        command: item.command,
        ok: false,
        summary: error instanceof Error ? error.message : String(error),
      });
      stopped = true;
      continue;
    }
    const ok = isRecord(reply) && reply.ok === true;
    entries.push({
      line: item.line,
      command: item.command,
      ok,
      summary: summarizeReply(reply),
    });
    if (ok && item.op === 'export' && isRecord(reply) && isRecord(reply.result)) {
      const { filename, content, media_type } = reply.result;
      if (typeof filename === 'string' && typeof content === 'string') {
        lastExport = {
          filename,
          content,
          mediaType: typeof media_type === 'string' ? media_type : 'text/plain',
        };
      }
    }
    if (!ok) stopped = true;
  }

  return { entries, issues: parsed.issues, lastExport };
}
