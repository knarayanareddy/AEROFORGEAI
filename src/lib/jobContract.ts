// Versioned job contract shared by the browser-worker and server-SSE transports.
//
// `browser-euler` is the offline in-browser solver; server jobs use the
// registry envelope, with `su2-wedge` as the built-in engine. Results from one
// engine are never presented as results from another. Both transports emit the
// same normalised event/state shapes so the UI can treat them uniformly without
// treating their physics evidence as interchangeable.
//
// Every parser here fails closed: malformed or unknown records return null and
// the caller drops them. Nothing in this file executes a command or reads a
// hostname from the request.

import type { PipelineEventType } from './phase1Pipeline';

export const JOB_CONTRACT_VERSION = 1 as const;
export const JOB_EVENT_SCHEMA_VERSION = 1 as const;
export const JOB_AUTH_HEADER = 'Authorization';
export const PROJECT_SCOPE_HEADER = 'X-Project-ID';

export const ENGINE_ID_PATTERN = /^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$/;
export const ARTIFACT_NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const MEDIA_TYPE_PATTERN = /^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,63}\/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,63}$/;

export interface BrowserWedgeJobV1 {
  schema: typeof JOB_CONTRACT_VERSION;
  engine: 'browser-euler';
  parameters: {
    mach: number;
    altitudeM: number;
    wedgeAngleDeg: number;
    materialId: string;
    nx?: number;
    ny?: number;
  };
}

export interface Su2WedgeJobV1 {
  schema: typeof JOB_CONTRACT_VERSION;
  engine: 'su2-wedge';
  parameters: {
    kind: 'wedge';
    mach: number;
    theta_deg: number;
    target_mesh_size_m: number;
  };
}

export interface RegisteredEngineJobV1 {
  schema: typeof JOB_CONTRACT_VERSION;
  engine: string;
  parameters: Record<string, unknown>;
}

export type ServerEngineJobV1 = Su2WedgeJobV1 | RegisteredEngineJobV1;
export type JobRequestV1 = BrowserWedgeJobV1 | ServerEngineJobV1;

export type JobStatusV1 = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'cancelling';
export const JOB_STATUSES: readonly JobStatusV1[] = [
  'queued', 'running', 'succeeded', 'failed', 'cancelled', 'cancelling',
];

export type TerminalJobStatusV1 = 'succeeded' | 'failed' | 'cancelled';
export const TERMINAL_STATUSES: readonly TerminalJobStatusV1[] = [
  'succeeded', 'failed', 'cancelled',
];

/** Server event names and the in-browser pipeline event names, normalised. */
export type ServerJobEventV1 =
  | 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'artifacts';
export type JobEventNameV1 = ServerJobEventV1 | PipelineEventType;

export const SERVER_JOB_EVENTS: readonly ServerJobEventV1[] = [
  'queued', 'running', 'succeeded', 'failed', 'cancelled', 'artifacts',
];
export const PIPELINE_EVENTS: readonly PipelineEventType[] = [
  'started', 'stage', 'progress', 'log', 'verdict', 'artifact', 'failed', 'complete',
];

export interface JobEventV1 {
  schema: typeof JOB_EVENT_SCHEMA_VERSION;
  /** Server SSE id, or a monotonic local id for worker-originated events. */
  id: number;
  event: JobEventNameV1;
  data: Record<string, unknown>;
  created: number;
}

export interface SubmitReceiptV1 {
  id: string;
  status: 'queued';
  events_url: string;
}

export interface JobStateV1 {
  id: string;
  status: JobStatusV1;
  engine: string;
  request: Record<string, unknown>;
  created: number;
  updated: number;
  error: string | null;
}

export interface PublishedArtifactV1 {
  name: string;
  media_type: string;
  bytes: number;
  sha256: string;
}

export interface ArtifactDescriptorV1 {
  manifest: 'manifest.json';
  artifacts: PublishedArtifactV1[];
}

export interface JobErrorV1 {
  status: string;
  detail: string;
}

const isObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

const isFiniteNumber = (v: unknown): v is number =>
  typeof v === 'number' && Number.isFinite(v);

const hasName = <T extends string>(v: unknown, names: readonly T[]): v is T =>
  typeof v === 'string' && (names as readonly string[]).includes(v);

export function isJobStatusV1(v: unknown): v is JobStatusV1 {
  return hasName(v, JOB_STATUSES);
}

export function isTerminalStatusV1(v: JobStatusV1): v is TerminalJobStatusV1 {
  return hasName(v, TERMINAL_STATUSES);
}

export function isJobEventV1(raw: unknown): raw is JobEventV1 {
  if (!isObject(raw)) return false;
  return (
    raw.schema === JOB_EVENT_SCHEMA_VERSION &&
    Number.isSafeInteger(raw.id) && (raw.id as number) >= 0 &&
    hasName(raw.event, [...SERVER_JOB_EVENTS, ...PIPELINE_EVENTS]) &&
    isObject(raw.data) &&
    isFiniteNumber(raw.created) && raw.created >= 0
  );
}

/** Normalise a raw server SSE record. Null means drop it, never guess. */
export function parseServerEvent(raw: unknown): JobEventV1 | null {
  if (!isObject(raw)) return null;
  const event = raw.event;
  if (!hasName(event, SERVER_JOB_EVENTS)) return null;
  const id = raw.id;
  if (typeof id === 'string' && /^\d+$/.test(id)) {
    const parsed = Number(id);
    if (!Number.isSafeInteger(parsed)) return null;
    if (!isObject(raw.data)) return null;
    const data = raw.data;
    const created = isFiniteNumber(raw.created) ? raw.created : Date.now();
    return { schema: JOB_EVENT_SCHEMA_VERSION, id: parsed, event, data, created };
  }
  if (!Number.isSafeInteger(id) || (id as number) < 0) return null;
  const data = isObject(raw.data) ? raw.data : {};
  const created = isFiniteNumber(raw.created) ? raw.created : Date.now();
  return {
    schema: JOB_EVENT_SCHEMA_VERSION,
    id: id as number,
    event,
    data,
    created,
  };
}

export function parseSubmitReceipt(raw: unknown): SubmitReceiptV1 | null {
  if (!isObject(raw)) return null;
  const { id, status, events_url } = raw;
  if (typeof id !== 'string' || !/^[A-Za-z0-9_-]+$/.test(id) || id.length < 8) return null;
  if (status !== 'queued') return null;
  if (typeof events_url !== 'string' || !events_url.startsWith('/v1/jobs/')) return null;
  return { id, status: 'queued', events_url };
}

export function isValidArtifactName(name: string): boolean {
  return ARTIFACT_NAME_PATTERN.test(name);
}

export function parseJobState(raw: unknown): JobStateV1 | null {
  if (!isObject(raw)) return null;
  const { id, status, engine, request, created, updated, error } = raw;
  if (typeof id !== 'string' || id.length === 0) return null;
  if (!isJobStatusV1(status)) return null;
  if (typeof engine !== 'string' || !ENGINE_ID_PATTERN.test(engine)) return null;
  if (!isObject(request)) return null;
  if (!isFiniteNumber(created) || !isFiniteNumber(updated)) return null;
  if (error !== null && typeof error !== 'string') return null;
  return { id, status, engine, request, created, updated, error };
}

export function parseArtifactDescriptor(data: Record<string, unknown>): ArtifactDescriptorV1 | null {
  if (data.manifest !== 'manifest.json') return null;
  if (!Array.isArray(data.artifacts) || data.artifacts.length === 0 || data.artifacts.length > 64) {
    return null;
  }
  const seen = new Set<string>();
  const artifacts: PublishedArtifactV1[] = [];
  for (const raw of data.artifacts) {
    if (!isObject(raw)) return null;
    const { name, media_type, bytes, sha256 } = raw;
    if (typeof name !== 'string' || !ARTIFACT_NAME_PATTERN.test(name) || seen.has(name)) return null;
    if (typeof media_type !== 'string' || !MEDIA_TYPE_PATTERN.test(media_type)) return null;
    if (!Number.isSafeInteger(bytes) || (bytes as number) < 0) return null;
    if (typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256)) return null;
    seen.add(name);
    artifacts.push({ name, media_type, bytes: bytes as number, sha256 });
  }
  return { manifest: 'manifest.json', artifacts };
}

/** Accept both the FastAPI default envelope and the documented stable envelope. */
export function parseJobError(raw: unknown): JobErrorV1 {
  if (!isObject(raw)) return { status: 'server_error', detail: 'unparseable server response' };
  if (isObject(raw.error)) {
    const status = typeof raw.error.status === 'string' ? raw.error.status : 'server_error';
    const detail = typeof raw.error.detail === 'string' ? raw.error.detail : 'server error';
    return { status, detail };
  }
  if (typeof raw.detail === 'string') return { status: 'server_error', detail: raw.detail };
  if (Array.isArray(raw.detail) && raw.detail.length > 0) {
    const messages = raw.detail
      .map((item) => (isObject(item) && typeof item.msg === 'string' ? item.msg : null))
      .filter((message): message is string => message !== null);
    if (messages.length > 0) return { status: 'server_error', detail: messages.join('; ') };
  }
  return { status: 'server_error', detail: 'unparseable server response' };
}

export function isBrowserWedgeJobV1(request: JobRequestV1): request is BrowserWedgeJobV1 {
  return request.schema === JOB_CONTRACT_VERSION && request.engine === 'browser-euler';
}

export function isServerEngineJobV1(request: JobRequestV1): request is ServerEngineJobV1 {
  return (
    request.schema === JOB_CONTRACT_VERSION &&
    typeof request.engine === 'string' &&
    ENGINE_ID_PATTERN.test(request.engine) &&
    request.engine !== 'browser-euler' &&
    isObject(request.parameters)
  );
}

/** The registry envelope accepted by the server. Extra fields are forbidden. */
export function toServerBody(request: ServerEngineJobV1): Record<string, unknown> {
  return {
    engine: request.engine,
    request: request.parameters,
  };
}

/** The offline worker request cannot carry the shared callback. */
export function toWorkerRequest(request: BrowserWedgeJobV1) {
  return {
    mach: request.parameters.mach,
    altitudeM: request.parameters.altitudeM,
    wedgeAngleDeg: request.parameters.wedgeAngleDeg,
    materialId: request.parameters.materialId,
    ...(request.parameters.nx === undefined ? {} : { nx: request.parameters.nx }),
    ...(request.parameters.ny === undefined ? {} : { ny: request.parameters.ny }),
  };
}
