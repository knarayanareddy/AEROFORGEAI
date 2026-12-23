// Same-origin client for the optional OpenCADStudio editor bridge.
//
// The browser calls only relative `/v1/cad/editor/...` paths. Authentication
// uses the same host adapter headers as the CAD job panels (`jobServiceAuthHeaders`),
// so no token is stored here and no alternate origin is accepted. When the host
// adapter is unavailable every call fails before any request is sent.

import { isValidArtifactName, type ArtifactDescriptorV1 } from './jobContract';
import {
  jobServiceAuthHeaders,
  resolveJobService,
  type JobServiceResolution,
} from './jobService';

export const CAD_EDITOR_SCHEMA = 'aeroforge.cad-editor.v1' as const;
export const CAD_EDITOR_BASE_PATH = '/v1/cad/editor' as const;

export type CadEditorExportFormat = 'step' | 'dxf' | 'dwg';

export interface CadEditorReady {
  schema: typeof CAD_EDITOR_SCHEMA;
  enabled: boolean;
  available: boolean;
  editorVersion: string | null;
  reason: string | null;
}

export interface CadEditorSession {
  schema: typeof CAD_EDITOR_SCHEMA;
  sessionId: string;
  jobId: string;
  artifactName: string;
  artifactSha256: string;
  editorVersion: string | null;
}

export interface CadEditorSessionState {
  schema: typeof CAD_EDITOR_SCHEMA;
  sessionId: string;
  jobId: string;
  artifactName: string;
  state: Record<string, unknown>;
}

export type CadEditorEdit =
  | { op: 'transform'; handles: string[]; action: 'move'; vector: [number, number] }
  | { op: 'create_entities'; entities: Record<string, unknown>[] }
  | { op: 'undo' }
  | { op: 'redo' };

export interface CadEditorEditResult {
  schema: typeof CAD_EDITOR_SCHEMA;
  sessionId: string;
  ok: boolean;
  result: Record<string, unknown>;
}

export interface CadEditorExportResult {
  schema: typeof CAD_EDITOR_SCHEMA;
  sessionId: string;
  format: CadEditorExportFormat;
  name: string;
  bytes: number;
  sha256: string;
  sourceArtifactSha256: string;
  changed: boolean;
}

export interface CadEditorCloseResult {
  schema: typeof CAD_EDITOR_SCHEMA;
  sessionId: string;
  closed: boolean;
}

export interface CadEditorArtifactPick {
  name: string;
  sha256: string;
}

const SESSION_ID_PATTERN = /^[A-Za-z0-9_-]{8,128}$/;
const JOB_ID_PATTERN = /^[A-Za-z0-9_-]{8,128}$/;
const SHA256_PATTERN = /^[0-9a-f]{64}$/i;
const EDITOR_ARTIFACT_PREFERENCE = ['part.step', 'wedge.step', 'part.dxf', 'wedge.dxf'] as const;
const EXPORT_FORMATS: readonly CadEditorExportFormat[] = ['step', 'dxf', 'dwg'];

type FetchImpl = typeof fetch;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function unexpected(what: string): Error {
  return new Error(`CAD editor service returned an unexpected ${what} response.`);
}

function parseReady(value: unknown): CadEditorReady {
  if (
    !isRecord(value) ||
    value.schema !== CAD_EDITOR_SCHEMA ||
    typeof value.enabled !== 'boolean' ||
    typeof value.available !== 'boolean'
  ) {
    throw unexpected('readiness');
  }
  const editorVersion = value.editor_version ?? null;
  const reason = value.reason ?? null;
  if (editorVersion !== null && typeof editorVersion !== 'string') throw unexpected('readiness');
  if (reason !== null && typeof reason !== 'string') throw unexpected('readiness');
  return {
    schema: CAD_EDITOR_SCHEMA,
    enabled: value.enabled,
    available: value.available,
    editorVersion,
    reason,
  };
}

function parseSession(value: unknown): CadEditorSession {
  if (
    !isRecord(value) ||
    value.schema !== CAD_EDITOR_SCHEMA ||
    typeof value.sessionId !== 'string' ||
    !SESSION_ID_PATTERN.test(value.sessionId) ||
    typeof value.jobId !== 'string' ||
    !JOB_ID_PATTERN.test(value.jobId) ||
    typeof value.artifactName !== 'string' ||
    !isValidArtifactName(value.artifactName) ||
    typeof value.artifactSha256 !== 'string' ||
    !SHA256_PATTERN.test(value.artifactSha256)
  ) {
    throw unexpected('session');
  }
  const editor = isRecord(value.editor) ? value.editor : null;
  const version = editor && typeof editor.version === 'string' ? editor.version : null;
  return {
    schema: CAD_EDITOR_SCHEMA,
    sessionId: value.sessionId,
    jobId: value.jobId,
    artifactName: value.artifactName,
    artifactSha256: value.artifactSha256,
    editorVersion: version,
  };
}

function parseSessionState(value: unknown): CadEditorSessionState {
  if (
    !isRecord(value) ||
    value.schema !== CAD_EDITOR_SCHEMA ||
    typeof value.sessionId !== 'string' ||
    typeof value.jobId !== 'string' ||
    typeof value.artifactName !== 'string' ||
    !isRecord(value.state)
  ) {
    throw unexpected('session state');
  }
  return {
    schema: CAD_EDITOR_SCHEMA,
    sessionId: value.sessionId,
    jobId: value.jobId,
    artifactName: value.artifactName,
    state: value.state,
  };
}

function parseEditResult(value: unknown): CadEditorEditResult {
  if (
    !isRecord(value) ||
    value.schema !== CAD_EDITOR_SCHEMA ||
    typeof value.sessionId !== 'string' ||
    typeof value.ok !== 'boolean' ||
    !isRecord(value.result)
  ) {
    throw unexpected('edit');
  }
  return {
    schema: CAD_EDITOR_SCHEMA,
    sessionId: value.sessionId,
    ok: value.ok,
    result: value.result,
  };
}

function parseExportResult(value: unknown): CadEditorExportResult {
  if (
    !isRecord(value) ||
    value.schema !== CAD_EDITOR_SCHEMA ||
    typeof value.sessionId !== 'string' ||
    typeof value.format !== 'string' ||
    !EXPORT_FORMATS.includes(value.format as CadEditorExportFormat) ||
    typeof value.name !== 'string' ||
    !isValidArtifactName(value.name) ||
    typeof value.bytes !== 'number' ||
    !Number.isFinite(value.bytes) ||
    typeof value.sha256 !== 'string' ||
    !SHA256_PATTERN.test(value.sha256) ||
    typeof value.sourceArtifactSha256 !== 'string' ||
    !SHA256_PATTERN.test(value.sourceArtifactSha256) ||
    typeof value.changed !== 'boolean'
  ) {
    throw unexpected('export');
  }
  return {
    schema: CAD_EDITOR_SCHEMA,
    sessionId: value.sessionId,
    format: value.format as CadEditorExportFormat,
    name: value.name,
    bytes: value.bytes,
    sha256: value.sha256,
    sourceArtifactSha256: value.sourceArtifactSha256,
    changed: value.changed,
  };
}

function parseCloseResult(value: unknown): CadEditorCloseResult {
  if (
    !isRecord(value) ||
    value.schema !== CAD_EDITOR_SCHEMA ||
    typeof value.sessionId !== 'string' ||
    typeof value.closed !== 'boolean'
  ) {
    throw unexpected('close');
  }
  return {
    schema: CAD_EDITOR_SCHEMA,
    sessionId: value.sessionId,
    closed: value.closed,
  };
}

function requireSessionId(sessionId: string): string {
  if (typeof sessionId !== 'string' || !SESSION_ID_PATTERN.test(sessionId)) {
    throw new Error('CAD editor session id is invalid.');
  }
  return sessionId;
}

function errorDetail(payload: unknown): string | null {
  if (!isRecord(payload)) return null;
  if (typeof payload.detail === 'string' && payload.detail.trim()) return payload.detail;
  if (typeof payload.error === 'string' && payload.error.trim()) return payload.error;
  if (isRecord(payload.error) && typeof payload.error.detail === 'string' && payload.error.detail.trim()) {
    return payload.error.detail;
  }
  if (typeof payload.message === 'string' && payload.message.trim()) return payload.message;
  return null;
}

async function requestJson<T>(
  path: string,
  options: { method: 'GET' | 'POST' | 'DELETE'; body?: unknown },
  parse: (value: unknown) => T,
  resolution: JobServiceResolution,
  fetchImpl?: FetchImpl,
): Promise<T> {
  if (resolution.mode === 'unavailable') {
    throw new Error(resolution.reason ?? 'Job service is not configured.');
  }
  const headers: Record<string, string> = { ...(await jobServiceAuthHeaders(resolution)) };
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  const init: RequestInit = { method: options.method };
  if (Object.keys(headers).length > 0) init.headers = headers;
  if (options.body !== undefined) init.body = JSON.stringify(options.body);
  const doFetch: FetchImpl = fetchImpl ?? ((...args) => fetch(...args));
  const response = await doFetch(path, init);
  let text = '';
  try {
    text = await response.text();
  } catch {
    text = '';
  }
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text) as unknown;
    } catch {
      payload = null;
    }
  }
  if (!response.ok) {
    const detail = errorDetail(payload);
    throw new Error(`CAD editor service returned ${response.status}${detail ? `: ${detail}` : ''}`);
  }
  if (payload === null) {
    throw new Error('CAD editor service returned an empty or non-JSON response.');
  }
  return parse(payload);
}

/** Pick the best editable manifest artifact for the OpenCADStudio sidecar. */
export function pickCadEditorArtifact(
  descriptor: ArtifactDescriptorV1 | null | undefined,
): CadEditorArtifactPick | null {
  if (!descriptor || !Array.isArray(descriptor.artifacts)) return null;
  for (const wanted of EDITOR_ARTIFACT_PREFERENCE) {
    const entry = descriptor.artifacts.find((item) => item.name === wanted);
    if (entry) return { name: entry.name, sha256: entry.sha256 };
  }
  return null;
}

export async function getCadEditorReady(
  resolution: JobServiceResolution = resolveJobService(),
  fetchImpl?: FetchImpl,
): Promise<CadEditorReady> {
  return requestJson(
    `${CAD_EDITOR_BASE_PATH}/ready`,
    { method: 'GET' },
    parseReady,
    resolution,
    fetchImpl,
  );
}

export async function openCadEditorSession(
  jobId: string,
  artifactName: string,
  resolution: JobServiceResolution = resolveJobService(),
  fetchImpl?: FetchImpl,
): Promise<CadEditorSession> {
  if (typeof jobId !== 'string' || !JOB_ID_PATTERN.test(jobId)) {
    throw new Error('CAD job id is invalid.');
  }
  if (typeof artifactName !== 'string' || !isValidArtifactName(artifactName)) {
    throw new Error('Artifact name is invalid.');
  }
  return requestJson(
    `${CAD_EDITOR_BASE_PATH}/sessions`,
    { method: 'POST', body: { jobId, artifactName } },
    parseSession,
    resolution,
    fetchImpl,
  );
}

export async function getCadEditorSession(
  sessionId: string,
  resolution: JobServiceResolution = resolveJobService(),
  fetchImpl?: FetchImpl,
): Promise<CadEditorSessionState> {
  const id = requireSessionId(sessionId);
  return requestJson(
    `${CAD_EDITOR_BASE_PATH}/sessions/${encodeURIComponent(id)}`,
    { method: 'GET' },
    parseSessionState,
    resolution,
    fetchImpl,
  );
}

export async function applyCadEditorEdit(
  sessionId: string,
  edit: CadEditorEdit,
  resolution: JobServiceResolution = resolveJobService(),
  fetchImpl?: FetchImpl,
): Promise<CadEditorEditResult> {
  const id = requireSessionId(sessionId);
  if (!isRecord(edit) || typeof edit.op !== 'string') {
    throw new Error('CAD editor edit is invalid.');
  }
  if (edit.op === 'transform') {
    if (
      !Array.isArray(edit.handles) ||
      edit.handles.length === 0 ||
      edit.handles.some((handle) => typeof handle !== 'string' || !handle.trim())
    ) {
      throw new Error('CAD editor move needs at least one entity handle.');
    }
    if (edit.action !== 'move') throw new Error('CAD editor transform action must be move.');
    if (
      !Array.isArray(edit.vector) ||
      edit.vector.length !== 2 ||
      edit.vector.some((value) => typeof value !== 'number' || !Number.isFinite(value))
    ) {
      throw new Error('CAD editor move vector must contain two finite numbers.');
    }
  } else if (edit.op !== 'create_entities' && edit.op !== 'undo' && edit.op !== 'redo') {
    throw new Error('CAD editor edit operation is not supported.');
  }
  return requestJson(
    `${CAD_EDITOR_BASE_PATH}/sessions/${encodeURIComponent(id)}/edits`,
    { method: 'POST', body: edit },
    parseEditResult,
    resolution,
    fetchImpl,
  );
}

export async function exportCadEditorSession(
  sessionId: string,
  format: CadEditorExportFormat,
  resolution: JobServiceResolution = resolveJobService(),
  fetchImpl?: FetchImpl,
): Promise<CadEditorExportResult> {
  const id = requireSessionId(sessionId);
  if (!EXPORT_FORMATS.includes(format)) {
    throw new Error('CAD editor export format is not supported.');
  }
  return requestJson(
    `${CAD_EDITOR_BASE_PATH}/sessions/${encodeURIComponent(id)}/export`,
    { method: 'POST', body: { format } },
    parseExportResult,
    resolution,
    fetchImpl,
  );
}

export async function closeCadEditorSession(
  sessionId: string,
  resolution: JobServiceResolution = resolveJobService(),
  fetchImpl?: FetchImpl,
): Promise<CadEditorCloseResult> {
  const id = requireSessionId(sessionId);
  return requestJson(
    `${CAD_EDITOR_BASE_PATH}/sessions/${encodeURIComponent(id)}`,
    { method: 'DELETE' },
    parseCloseResult,
    resolution,
    fetchImpl,
  );
}
